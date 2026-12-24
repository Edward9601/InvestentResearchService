"""Bounded, archive-only operator command that queues SEC normalization work by reference.

The command never calls the SEC or the fetch function. It reads archive listings and
outcome bodies, selects attempts whose Spec 001 outcome succeeded, and (only with
``--submit``) sends one reference-only message per attempt to the normalization queue.
Operator scope is archive read plus send access to that one queue.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4

import boto3  # type: ignore[import-untyped]
from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-untyped]

from research_engine.core.logging import get_logger, safe_error_context
from research_engine.ingestion.archive import BodyStream
from research_engine.ingestion.sec_ingestion import parse_item_id
from research_engine.normalization.sec_normalization import replay_message_body

logger = get_logger(__name__)

DEFAULT_MAX_ITEMS = 100
MAX_ITEMS_LIMIT = 1_000
SEND_BATCH_SIZE = 10  # SQS SendMessageBatch accepts at most ten entries.

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_RECEIPT_KEY = re.compile(
    r"receipts/(?P<run>[A-Za-z0-9][A-Za-z0-9._:-]{0,127})"
    r"/(?P<item>[a-z]+-[a-z]+)"
    r"/(?P<attempt>[A-Za-z0-9][A-Za-z0-9._:-]{0,255})\.json\Z"
)


class ReplayError(RuntimeError):
    """Raised when selection or enumeration cannot be completed; carries a safe reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class EvidenceReader(Protocol):
    """Read-only S3 operations the replay needs."""

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]: ...

    def list_object_versions(self, **kwargs: object) -> Mapping[str, object]: ...

    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...


class QueueSender(Protocol):
    """The single SQS operation the replay may use."""

    def send_message_batch(self, **kwargs: object) -> Mapping[str, object]: ...


@dataclass(frozen=True)
class ReplayItem:
    """One exact successful outcome version to normalize."""

    outcome_key: str
    outcome_version_id: str


@dataclass(frozen=True)
class ReplayPlan:
    """What a bounded archive selection contains, before anything is sent."""

    receipts_selected: int
    eligible: tuple[ReplayItem, ...]
    skipped_failed_outcome: int
    missing_outcomes: int
    invalid_items: int


@dataclass(frozen=True)
class ReplayReport:
    """Safe counts for the operator; an accepted submission is not completed normalization."""

    mode: str
    correlation_id: str
    receipts_selected: int
    eligible: int
    skipped_failed_outcome: int
    missing_outcomes: int
    invalid_items: int
    enqueued: int
    send_failed: int
    complete: bool
    reason: str | None

    @property
    def succeeded(self) -> bool:
        """Success requires complete listings, readable outcomes and fully accepted sends."""
        return self.complete and self.invalid_items == 0 and self.send_failed == 0

    def as_json(self) -> str:
        """Serialize the report without keys, version IDs or payloads."""
        return json.dumps(
            {
                "mode": self.mode,
                "correlation_id": self.correlation_id,
                "receipts_selected": self.receipts_selected,
                "eligible": self.eligible,
                "skipped_failed_outcome": self.skipped_failed_outcome,
                "missing_outcomes": self.missing_outcomes,
                "invalid_items": self.invalid_items,
                "enqueued": self.enqueued,
                "send_failed": self.send_failed,
                "complete": self.complete,
                "succeeded": self.succeeded,
                "reason": self.reason,
            },
            sort_keys=True,
        )


def _pages(
    s3: EvidenceReader, bucket_name: str, prefix: str
) -> Iterator[Sequence[Mapping[str, object]]]:
    """Yield every ListObjectsV2 page, failing closed on a broken continuation."""
    request: dict[str, object] = {"Bucket": bucket_name, "Prefix": prefix}
    while True:
        try:
            response = s3.list_objects_v2(**request)
        except (ClientError, BotoCoreError) as exc:
            raise ReplayError("incomplete_listing", "receipt listing failed") from exc
        contents = response.get("Contents", [])
        if not isinstance(contents, list):
            raise ReplayError("incomplete_listing", "receipt listing page is invalid")
        yield [entry for entry in contents if isinstance(entry, Mapping)]
        if response.get("IsTruncated") is not True:
            return
        token = response.get("NextContinuationToken")
        # A missing or repeated token would loop forever or silently drop the remainder.
        if not isinstance(token, str) or token == request.get("ContinuationToken"):
            raise ReplayError("incomplete_listing", "receipt listing pagination is invalid")
        request["ContinuationToken"] = token


def _outcome_version_pages(
    s3: EvidenceReader, bucket_name: str, run_id: str
) -> Iterator[Sequence[object]]:
    request: dict[str, object] = {"Bucket": bucket_name, "Prefix": f"outcomes/{run_id}/"}
    while True:
        try:
            response = s3.list_object_versions(**request)
        except (ClientError, BotoCoreError) as exc:
            raise ReplayError("incomplete_listing", "outcome listing failed") from exc
        entries = response.get("Versions", [])
        if not isinstance(entries, list):
            raise ReplayError("incomplete_listing", "outcome listing page is invalid")
        yield entries
        if response.get("IsTruncated") is not True:
            return
        key_marker = response.get("NextKeyMarker")
        version_marker = response.get("NextVersionIdMarker")
        if (
            not isinstance(key_marker, str)
            or not isinstance(version_marker, str)
            or (key_marker, version_marker)
            == (request.get("KeyMarker"), request.get("VersionIdMarker"))
        ):
            raise ReplayError("incomplete_listing", "outcome listing pagination is invalid")
        request["KeyMarker"] = key_marker
        request["VersionIdMarker"] = version_marker


def _outcome_versions(s3: EvidenceReader, bucket_name: str, run_id: str) -> dict[str, list[str]]:
    """Map each outcome key under a run to its version IDs, following every page."""
    versions: dict[str, list[str]] = {}
    for entries in _outcome_version_pages(s3, bucket_name, run_id):
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            key, version = entry.get("Key"), entry.get("VersionId")
            if isinstance(key, str) and isinstance(version, str):
                versions.setdefault(key, []).append(version)
    return versions


def _receipt_keys(
    s3: EvidenceReader, bucket_name: str, run_ids: Sequence[str], manifest_keys: Sequence[str]
) -> Iterator[str]:
    for run_id in run_ids:
        if _RUN_ID.fullmatch(run_id) is None:
            raise ReplayError("invalid_reference", "run identity is invalid")
        for page in _pages(s3, bucket_name, f"receipts/{run_id}/"):
            for entry in page:
                key = entry.get("Key")
                if isinstance(key, str):
                    yield key
    yield from manifest_keys


def _receipt_key_parts(key: str) -> tuple[str, str, str] | None:
    match = _RECEIPT_KEY.fullmatch(key)
    if match is None:
        return None
    item_id = match.group("item")
    try:
        parse_item_id(item_id)
    except ValueError:
        return None
    return match.group("run"), item_id, match.group("attempt")


def _select_receipts(
    s3: EvidenceReader,
    bucket_name: str,
    run_ids: Sequence[str],
    manifest_keys: Sequence[str],
    max_items: int,
) -> tuple[list[tuple[str, str, str]], int]:
    """Return bounded (run, item, attempt) selections and a count of malformed keys."""
    selected: list[tuple[str, str, str]] = []
    invalid = 0

    for key in _receipt_keys(s3, bucket_name, run_ids, manifest_keys):
        triple = _receipt_key_parts(key)
        if triple is None:
            invalid += 1
            continue
        if triple not in selected:
            selected.append(triple)
        # Fail closed: a selection larger than the bound is narrowed by the operator, not cut.
        if len(selected) > max_items:
            raise ReplayError("selection_too_large", "selection exceeds the configured bound")

    return selected, invalid


def plan_replay(
    s3: EvidenceReader,
    *,
    bucket_name: str,
    run_ids: Sequence[str],
    manifest_keys: Sequence[str],
    max_items: int,
) -> ReplayPlan:
    """
    Select bounded archive attempts and classify them by their Spec 001 outcome.

    param: s3: Read-only archive access.
    param: bucket_name: The approved evidence bucket.
    param: run_ids: Runs whose receipts are enumerated in full.
    param: manifest_keys: Individual receipt keys from an operator manifest.
    param: max_items: Upper bound on selected attempts.
    return: Eligible successful outcome versions plus counts of everything not enqueued.
    raises ReplayError: If listings are incomplete or the selection exceeds the bound.
    """
    if not 1 <= max_items <= MAX_ITEMS_LIMIT:
        raise ReplayError("selection_too_large", "bound is outside the supported range")
    selected, invalid = _select_receipts(s3, bucket_name, run_ids, manifest_keys, max_items)
    versions_by_run: dict[str, dict[str, list[str]]] = {}
    eligible: list[ReplayItem] = []
    failed_outcomes = 0
    missing = 0
    for run_id, item_id, attempt_id in selected:
        if run_id not in versions_by_run:
            versions_by_run[run_id] = _outcome_versions(s3, bucket_name, run_id)
        outcome_key = f"outcomes/{run_id}/{item_id}/{attempt_id}.json"
        versions = versions_by_run[run_id].get(outcome_key, [])
        if not versions:
            # No outcome yet: Spec 001 reconciliation must produce one; never infer success.
            missing += 1
            continue
        if len(versions) != 1:
            # Outcomes are create-only; several versions means the archive is inconsistent.
            invalid += 1
            continue
        status = _outcome_status(s3, bucket_name, outcome_key, versions[0])
        if status == "success":
            eligible.append(ReplayItem(outcome_key, versions[0]))
        elif status == "failed":
            failed_outcomes += 1
        else:
            invalid += 1
    return ReplayPlan(
        receipts_selected=len(selected),
        eligible=tuple(eligible),
        skipped_failed_outcome=failed_outcomes,
        missing_outcomes=missing,
        invalid_items=invalid,
    )


def _outcome_status(s3: EvidenceReader, bucket_name: str, key: str, version_id: str) -> str | None:
    try:
        response = s3.get_object(Bucket=bucket_name, Key=key, VersionId=version_id)
        stream = response.get("Body")
        body = cast(BodyStream, stream).read() if stream is not None else None
    except (ClientError, BotoCoreError) as exc:
        raise ReplayError("incomplete_listing", "outcome read failed") from exc
    try:
        outcome = json.loads(body) if isinstance(body, bytes) else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    status = outcome.get("status") if isinstance(outcome, Mapping) else None
    return status if status in {"success", "failed"} else None


def send_work(
    sqs: QueueSender,
    *,
    queue_url: str,
    items: Sequence[ReplayItem],
    correlation_id: str,
) -> tuple[int, int]:
    """Send reference-only messages and return (accepted, failed) counts."""
    accepted = 0
    failed = 0
    for chunk in batched(items, SEND_BATCH_SIZE, strict=False):
        entries = [
            {
                "Id": str(index),
                "MessageBody": replay_message_body(
                    item.outcome_key, item.outcome_version_id, correlation_id
                ),
            }
            for index, item in enumerate(chunk)
        ]
        try:
            response = sqs.send_message_batch(QueueUrl=queue_url, Entries=entries)
        except (ClientError, BotoCoreError):
            failed += len(chunk)
            continue
        successful = response.get("Successful", [])
        # Anything not positively acknowledged counts as failed, including malformed replies.
        acknowledged = {
            entry.get("Id")
            for entry in (successful if isinstance(successful, list) else [])
            if isinstance(entry, Mapping)
        }
        ok = sum(1 for entry in entries if entry["Id"] in acknowledged)
        accepted += ok
        failed += len(chunk) - ok
    return accepted, failed


def run_replay(
    s3: EvidenceReader,
    sqs: QueueSender | None,
    *,
    bucket_name: str,
    queue_url: str | None,
    run_ids: Sequence[str],
    manifest_keys: Sequence[str],
    max_items: int,
    submit: bool,
    correlation_id: str | None = None,
) -> ReplayReport:
    """
    Plan a replay and, only when ``submit`` is set, enqueue it.

    param: s3: Read-only archive access.
    param: sqs: Queue sender; required only when submitting.
    param: bucket_name: The approved evidence bucket.
    param: queue_url: The normalization queue URL; required only when submitting.
    param: run_ids: Runs to enumerate.
    param: manifest_keys: Receipt keys from a manifest.
    param: max_items: Upper bound on selected attempts.
    param: submit: False (the default at the CLI) previews counts without sending anything.
    param: correlation_id: Replay correlation ID; generated when omitted.
    return: Counts and an overall success flag; incomplete listings or sends are non-success.
    """
    started = time.perf_counter()
    replay_id = correlation_id or uuid4().hex
    mode = "submit" if submit else "preview"
    try:
        plan = plan_replay(
            s3,
            bucket_name=bucket_name,
            run_ids=run_ids,
            manifest_keys=manifest_keys,
            max_items=max_items,
        )
    except ReplayError as error:
        report = ReplayReport(mode, replay_id, 0, 0, 0, 0, 0, 0, 0, False, error.reason)
        _log(report, started, submit)
        return report

    enqueued = 0
    send_failed = 0
    reason: str | None = None
    if submit:
        if sqs is None or not queue_url:
            raise ValueError("submit requires a queue sender and queue URL")
        enqueued, send_failed = send_work(
            sqs, queue_url=queue_url, items=plan.eligible, correlation_id=replay_id
        )
        if send_failed:
            reason = "send_failed"
    if reason is None and plan.invalid_items:
        reason = "invalid_reference"
    report = ReplayReport(
        mode=mode,
        correlation_id=replay_id,
        receipts_selected=plan.receipts_selected,
        eligible=len(plan.eligible),
        skipped_failed_outcome=plan.skipped_failed_outcome,
        missing_outcomes=plan.missing_outcomes,
        invalid_items=plan.invalid_items,
        enqueued=enqueued,
        send_failed=send_failed,
        complete=True,
        reason=reason,
    )
    _log(report, started, submit)
    return report


def _log(report: ReplayReport, started: float, submit: bool) -> None:
    context: dict[str, object] = {
        "replay_correlation_id": report.correlation_id,
        "enqueued": report.enqueued,
        "skipped": report.skipped_failed_outcome + report.missing_outcomes,
        "failed": report.send_failed + report.invalid_items,
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }
    if not report.succeeded:
        logger.error(
            "sec_normalization_replay_failed",
            extra=safe_error_context(report.reason or "processing_failed", **context),
        )
    elif submit:
        logger.info("sec_normalization_replay_submitted", extra=context)


def _read_manifest(path: Path) -> list[str]:
    """Read one receipt key per line, ignoring blank lines and comments."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-bucket", required=True)
    parser.add_argument("--queue-url")
    parser.add_argument("--run-id", action="append", default=[], dest="run_ids")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--max-items", type=int, default=DEFAULT_MAX_ITEMS)
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Enqueue the selection. Without it the command only previews counts.",
    )
    parser.add_argument("--region")
    args = parser.parse_args(argv)
    if not args.run_ids and args.manifest is None:
        parser.error("provide at least one --run-id or a --manifest")
    if not 1 <= args.max_items <= MAX_ITEMS_LIMIT:
        parser.error(f"--max-items must be between 1 and {MAX_ITEMS_LIMIT}")
    if args.submit and not args.queue_url:
        parser.error("--queue-url is required with --submit")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Preview or submit a bounded replay; return a non-zero status unless fully successful."""
    args = _arguments(argv)
    s3 = cast(EvidenceReader, boto3.client("s3", region_name=args.region))
    sqs = cast(QueueSender, boto3.client("sqs", region_name=args.region)) if args.submit else None
    manifest_keys = _read_manifest(args.manifest) if args.manifest else []
    report = run_replay(
        s3,
        sqs,
        bucket_name=args.evidence_bucket,
        queue_url=args.queue_url,
        run_ids=args.run_ids,
        manifest_keys=manifest_keys,
        max_items=args.max_items,
        submit=args.submit,
    )
    print(report.as_json())
    return 0 if report.succeeded else 1


if __name__ == "__main__":
    sys.exit(main())
