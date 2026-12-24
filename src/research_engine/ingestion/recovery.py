"""Restricted, idempotent receipt reconciliation and evidence inspection."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, cast

from research_engine.core.observability import derive_run_status, safe_reason
from research_engine.ingestion.archive import S3Store, verify_raw_version
from research_engine.ingestion.sec_ingestion import parse_item_id

# Maximum age for reconciliation of receipts, beyond which they are considered stale.
MAX_RECONCILIATION_AGE = timedelta(days=14)
_RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_ALLOWED_COMPANIES = frozenset({"AMD", "RDDT"})
_ALLOWED_DATASETS = frozenset({"companyfacts", "submissions"})


@dataclass(frozen=True)
class EvidenceItem:
    """Safe evidence metadata returned to an authorized read-only operator."""

    run_id: str
    item_id: str
    attempt_id: str
    receipt_key: str
    raw_key: str
    raw_version_id: str
    sha256: str
    size: int
    created_at: datetime | None = None
    company: str = ""
    dataset: str = ""
    status: str = "pending"
    attempt_status: str = "pending"
    attempt_count: int = 1
    failure_reason: str | None = None
    retrieved_at: datetime | None = None
    http_status: int | None = None


class ReconciliationError(RuntimeError):
    """Raised when durable run evidence is incomplete or inconsistent."""


class _MalformedReceipt(ReconciliationError):
    """A malformed receipt that prevents a complete evidence listing."""


@dataclass(frozen=True)
class RunReconciliation:
    """Durable run status and receipts old enough to reconcile."""

    run_id: str
    status: str
    item_statuses: Mapping[str, str]
    missing_outcomes: tuple[EvidenceItem, ...]


class EvidenceStore(Protocol):
    """Read-only evidence listing operations."""

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]: ...

    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...


class ReconciliationStore(EvidenceStore, Protocol):
    """Read operations required to inspect durable run state."""

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]: ...


class BodyStream(Protocol):
    """Readable bytes stream returned by S3 get-object."""

    def read(self) -> bytes: ...


type _ReceiptStatus = tuple[str, str | None]


def list_run_receipts(
    s3: EvidenceStore,
    *,
    bucket_name: str,
    run_id: str,
) -> list[EvidenceItem]:
    """
    List receipts for one run without opening raw payloads or source access.
    param: s3: The EvidenceStore instance used for listing receipts.
    param: bucket_name: The name of the S3 bucket where the receipts are stored.
    param: run_id: The unique identifier of the run whose receipts are being listed.
    return: A list of EvidenceItem instances representing the receipts.
    raises: ReconciliationError when any receipt or listing entry is malformed.
    """
    if _RUN_ID_PATTERN.fullmatch(run_id) is None:
        raise ReconciliationError("invalid run identity")

    # Validate all pages before fetching any receipts so a malformed listing never returns a subset.
    contents: list[object] = []
    for page in _list_prefix_pages(s3, bucket_name, f"receipts/{run_id}/", "receipt"):
        if not isinstance(page, list):
            raise ReconciliationError("receipt listing returned an invalid page")
        contents.extend(page)

    receipts = [_read_evidence_item(s3, bucket_name, run_id, entry) for entry in contents]
    outcome_keys = _collect_prefix_keys(s3, bucket_name, f"outcomes/{run_id}/")
    receipts_by_item: dict[str, list[EvidenceItem]] = {}
    for item in receipts:
        receipts_by_item.setdefault(item.item_id, []).append(item)

    attempt_outcomes = {
        (item.item_id, item.attempt_id): _read_attempt_outcome(
            s3,
            bucket_name,
            f"outcomes/{run_id}/{item.item_id}/{item.attempt_id}.json",
            outcome_keys,
        )
        for item in receipts
    }

    success_keys = _collect_prefix_keys(s3, bucket_name, f"item-success/{run_id}/")
    item_states = {
        item_id: _read_item_state(
            s3,
            bucket_name,
            f"item-success/{run_id}/{item_id}.json",
            success_keys,
            attempts,
            attempt_outcomes,
        )
        for item_id, attempts in receipts_by_item.items()
    }

    enriched: list[EvidenceItem] = []
    for item in receipts:
        item_status, failure_reason = item_states[item.item_id]
        attempt_status, _ = attempt_outcomes[(item.item_id, item.attempt_id)]
        enriched.append(
            replace(
                item,
                status=item_status,
                attempt_status=attempt_status,
                attempt_count=len(receipts_by_item[item.item_id]),
                failure_reason=failure_reason,
            )
        )
    return enriched


def _read_attempt_outcome(
    s3: EvidenceStore, bucket_name: str, outcome_key: str, outcome_keys: set[str]
) -> _ReceiptStatus:
    if outcome_key not in outcome_keys:
        return "pending", None
    response = s3.get_object(Bucket=bucket_name, Key=outcome_key)
    body = _read_body(response.get("Body"))
    try:
        outcome = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ReconciliationError("receipt outcome is invalid") from exc
    if not isinstance(outcome, dict) or outcome.get("status") not in {"success", "failed"}:
        raise ReconciliationError("receipt outcome status is invalid")
    if outcome["status"] == "success":
        return "success", None
    reason = outcome.get("reason")
    if not isinstance(reason, str):
        raise ReconciliationError("receipt failure reason is invalid")
    return "failed", safe_reason(reason)


def _read_item_state(
    s3: EvidenceStore,
    bucket_name: str,
    success_key: str,
    success_keys: set[str],
    attempts: list[EvidenceItem],
    attempt_outcomes: Mapping[tuple[str, str], _ReceiptStatus],
) -> _ReceiptStatus:
    if success_key in success_keys:
        response = s3.get_object(Bucket=bucket_name, Key=success_key)
        try:
            marker = json.loads(_read_body(response.get("Body")))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ReconciliationError("item success marker is invalid") from exc
        receipt_keys = {item.receipt_key for item in attempts}
        if not isinstance(marker, dict) or marker.get("receipt_key") not in receipt_keys:
            raise ReconciliationError("item success marker does not reference a listed receipt")
        return "success", None

    # A successful attempt is not a successful item until its durable marker exists.
    statuses = [attempt_outcomes[(item.item_id, item.attempt_id)] for item in attempts]
    if any(status in {"pending", "success"} for status, _ in statuses):
        return "pending", None
    return "failed", next(
        (reason for status, reason in reversed(statuses) if status == "failed"), None
    )


def _read_receipt_document(s3: EvidenceStore, bucket_name: str, key: str) -> dict[str, object]:
    raw = s3.get_object(Bucket=bucket_name, Key=key)
    body_stream = raw.get("Body")
    body = cast(BodyStream, body_stream).read() if body_stream is not None else None
    if not isinstance(body, bytes):
        raise _MalformedReceipt("receipt body is unavailable")
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise _MalformedReceipt("receipt body is invalid") from exc
    if not isinstance(value, dict):
        raise _MalformedReceipt("receipt body is invalid")
    if not all(
        isinstance(value.get(field), str)
        for field in ("run_id", "item_id", "attempt_id", "raw_key", "raw_version_id", "sha256")
    ):
        raise _MalformedReceipt("receipt identity is invalid")
    return value


def _read_evidence_item(
    s3: EvidenceStore, bucket_name: str, run_id: str, entry: object
) -> EvidenceItem:
    if not isinstance(entry, Mapping):
        raise _MalformedReceipt("receipt listing contains an invalid entry")
    key = entry.get("Key")
    if not isinstance(key, str):
        raise _MalformedReceipt("receipt listing contains an invalid key")

    value = _read_receipt_document(s3, bucket_name, key)
    size = value.get("size")
    http_status = value.get("http_status")
    retrieved_at_value = value.get("retrieved_at")
    if (
        not isinstance(size, int)
        or isinstance(size, bool)
        or size <= 0
        or not isinstance(http_status, int)
        or isinstance(http_status, bool)
        or not 100 <= http_status <= 599
        or not isinstance(retrieved_at_value, str)
        or value["run_id"] != run_id
    ):
        raise _MalformedReceipt("receipt metadata is invalid")
    try:
        retrieved_at = datetime.fromisoformat(retrieved_at_value)
        company, dataset = parse_item_id(str(value["item_id"]))
    except (ValueError, TypeError) as exc:
        raise _MalformedReceipt("receipt metadata is invalid") from exc
    if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
        raise _MalformedReceipt("receipt retrieval time is invalid")
    if (
        not re.fullmatch(r"[0-9a-f]{64}", str(value["sha256"]))
        or not str(value["raw_key"]).startswith("raw/")
        or not str(value["raw_version_id"])
    ):
        raise _MalformedReceipt("receipt evidence reference is invalid")
    expected_key = f"receipts/{run_id}/{value['item_id']}/{value['attempt_id']}.json"
    if key != expected_key:
        raise _MalformedReceipt("receipt key does not match its identity")
    created_at = entry.get("LastModified")
    if created_at is not None and not isinstance(created_at, datetime):
        raise _MalformedReceipt("receipt creation time is invalid")

    return EvidenceItem(
        run_id=run_id,
        item_id=str(value["item_id"]),
        attempt_id=str(value["attempt_id"]),
        receipt_key=key,
        raw_key=str(value["raw_key"]),
        raw_version_id=str(value["raw_version_id"]),
        sha256=str(value["sha256"]),
        size=size,
        created_at=created_at,
        company=company,
        dataset=dataset,
        retrieved_at=retrieved_at,
        http_status=http_status,
    )


def inspect_run_reconciliation(
    s3: ReconciliationStore,
    *,
    state_bucket_name: str,
    evidence_bucket_name: str,
    run_id: str,
    now: datetime,
    minimum_age: timedelta,
) -> RunReconciliation:
    """
    Derive run and item status and select only old receipts without outcomes.

    param: s3: S3 operations used to read immutable run evidence.
    param: state_bucket_name: Bucket containing the immutable run-scope binding.
    param: evidence_bucket_name: Bucket containing receipts, outcomes, and success markers.
    param: run_id: The run identity to inspect.
    param: now: Time used to evaluate the bounded processing interval.
    param: minimum_age: Minimum receipt age before it can be requeued.
    return: Durable run status and missing-outcome receipts ready for operator action.
    raises: ReconciliationError when the durable scope or evidence is invalid.
    """
    if _RUN_ID_PATTERN.fullmatch(run_id) is None:
        raise ReconciliationError("invalid run identity")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ReconciliationError("reconciliation time must be timezone-aware")
    if minimum_age <= timedelta(0) or minimum_age > MAX_RECONCILIATION_AGE:
        raise ReconciliationError("reconciliation age is outside the supported bound")

    expected_items = _read_expected_items(s3, state_bucket_name, run_id)
    receipts = list_run_receipts(s3, bucket_name=evidence_bucket_name, run_id=run_id)
    outcome_statuses = _read_outcome_statuses(s3, evidence_bucket_name, run_id, expected_items)
    success_keys = _collect_prefix_keys(s3, evidence_bucket_name, f"item-success/{run_id}/")

    missing_outcomes: list[EvidenceItem] = []
    receipts_by_item: dict[str, list[EvidenceItem]] = {item_id: [] for item_id in expected_items}
    maturity_cutoff = now.astimezone(UTC) - minimum_age
    for receipt in receipts:
        if receipt.item_id not in expected_items:
            raise ReconciliationError("receipt is outside the bound run scope")
        if receipt.created_at is None or receipt.created_at.tzinfo is None:
            raise ReconciliationError("receipt creation time is unavailable")
        receipts_by_item[receipt.item_id].append(receipt)
        attempt = (receipt.item_id, receipt.attempt_id)
        if (
            attempt not in outcome_statuses
            and receipt.created_at.astimezone(UTC) <= maturity_cutoff
        ):
            missing_outcomes.append(receipt)

    item_statuses = {
        item_id: _reconciled_item_status(
            [
                outcome_statuses.get((item_id, receipt.attempt_id))
                for receipt in receipts_by_item[item_id]
            ],
            has_success_marker=f"item-success/{run_id}/{item_id}.json" in success_keys,
        )
        for item_id in sorted(expected_items)
    }
    mapped_statuses = {item_id: {"status": status} for item_id, status in item_statuses.items()}
    return RunReconciliation(
        run_id=run_id,
        status=derive_run_status(mapped_statuses),
        item_statuses=item_statuses,
        missing_outcomes=tuple(missing_outcomes),
    )


def _read_expected_items(s3: ReconciliationStore, state_bucket_name: str, run_id: str) -> set[str]:
    invalid_scope = "run scope binding is invalid"
    binding_response = s3.get_object(
        Bucket=state_bucket_name,
        Key=f"run-scope/{run_id}.json",
    )
    binding_body = _read_body(binding_response.get("Body"))
    try:
        binding = json.loads(binding_body)
        scope = json.loads(binding["canonical_scope"])
    except (json.JSONDecodeError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise ReconciliationError(invalid_scope) from exc
    if (
        not isinstance(binding, dict)
        or binding.get("run_id") != run_id
        or not isinstance(scope, dict)
        or not isinstance(scope.get("companies"), list)
        or not isinstance(scope.get("datasets"), list)
    ):
        raise ReconciliationError(invalid_scope)
    companies = scope["companies"]
    datasets = scope["datasets"]
    if (
        not companies
        or not all(isinstance(company, str) for company in companies)
        or not all(isinstance(dataset, str) for dataset in datasets)
        or len(set(companies)) != len(companies)
        or not set(companies).issubset(_ALLOWED_COMPANIES)
        or not datasets
        or not set(datasets).issubset(_ALLOWED_DATASETS)
        or len(set(datasets)) != len(datasets)
    ):
        raise ReconciliationError(invalid_scope)
    return {f"{company.lower()}-{dataset}" for company in companies for dataset in datasets}


def _read_outcome_statuses(
    s3: ReconciliationStore, bucket_name: str, run_id: str, expected_items: set[str]
) -> dict[tuple[str, str], str]:
    outcome_keys = _collect_prefix_keys(s3, bucket_name, f"outcomes/{run_id}/")
    outcome_statuses: dict[tuple[str, str], str] = {}
    for key in outcome_keys:
        parts = key.split("/")
        if len(parts) != 4 or parts[2] not in expected_items or not parts[3].endswith(".json"):
            continue
        response = s3.get_object(Bucket=bucket_name, Key=key)
        try:
            outcome = json.loads(_read_body(response.get("Body")))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ReconciliationError("run outcome is invalid") from exc
        status = outcome.get("status") if isinstance(outcome, dict) else None
        if not isinstance(status, str) or status not in {"success", "failed"}:
            raise ReconciliationError("run outcome status is invalid")
        outcome_statuses[(parts[2], parts[3][:-5])] = status
    return outcome_statuses


def _reconciled_item_status(outcomes: list[str | None], *, has_success_marker: bool) -> str:
    if has_success_marker:
        return "success"
    if outcomes and all(status == "failed" for status in outcomes):
        return "failed"
    # A missing outcome or a success without its required marker is still pending.
    return "pending"


def _read_body(value: object) -> bytes:
    """Read one S3 response body and reject malformed clients explicitly."""
    if value is None:
        raise ReconciliationError("S3 response body is unavailable")
    body = cast(BodyStream, value).read()
    if not isinstance(body, bytes):
        raise ReconciliationError("S3 response body is invalid")
    return body


def _collect_prefix_keys(s3: EvidenceStore, bucket_name: str, prefix: str) -> set[str]:
    """Collect every key under a prefix without silently truncating paginated results."""
    keys: set[str] = set()
    for contents in _list_prefix_pages(s3, bucket_name, prefix, "evidence"):
        if not isinstance(contents, list):
            raise ReconciliationError("evidence listing returned an invalid page")
        keys.update(
            key
            for entry in contents
            if isinstance(entry, Mapping) and isinstance((key := entry.get("Key")), str)
        )
    return keys


def _list_prefix_pages(
    s3: EvidenceStore, bucket_name: str, prefix: str, listing: str
) -> Iterator[object]:
    """Yield each page for validation before following its continuation token."""
    request: dict[str, object] = {"Bucket": bucket_name, "Prefix": prefix}
    while True:
        response = s3.list_objects_v2(**request)
        yield response.get("Contents", [])
        if response.get("IsTruncated") is not True:
            return
        next_token = response.get("NextContinuationToken")
        if not isinstance(next_token, str) or next_token == request.get("ContinuationToken"):
            raise ReconciliationError(f"{listing} listing pagination is invalid")
        request["ContinuationToken"] = next_token


def download_verified_evidence(
    s3: S3Store,
    *,
    bucket_name: str,
    item: EvidenceItem,
    destination: Path,
) -> Path:
    """
    Download one exact raw version and verify checksum and size locally.
    param: s3: The S3 store instance used for downloading the raw version.
    param: bucket_name: The name of the S3 bucket where the raw version is stored.
    param: item: The EvidenceItem instance representing the raw version to be downloaded.
    param: destination: The local file path where the downloaded raw version will be saved.
    return: The local file path of the downloaded raw version.
    """
    body = verify_raw_version(
        s3,
        bucket_name=bucket_name,
        key=item.raw_key,
        version_id=item.raw_version_id,
        sha256=item.sha256,
        size=item.size,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(body)
    return destination


def requeue_missing_outcomes(
    receipts: Iterable[EvidenceItem],
    *,
    has_outcome: Callable[[EvidenceItem], bool],
    requeue: Callable[[EvidenceItem], None],
) -> int:
    """
    Requeue only receipts missing outcomes; successful duplicate requeues are harmless.
    param: receipts: An iterable of EvidenceItem instances representing the receipts to be checked.
    param: has_outcome: Returns True when the EvidenceItem already has an outcome.
    param: requeue: A callable that takes an EvidenceItem and requeues it for processing.
    return: The number of receipts that were requeued.
    """
    count = 0
    for receipt in receipts:
        if not has_outcome(receipt):
            requeue(receipt)
            count += 1
    return count
