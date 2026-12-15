"""Content-addressed SEC archive, receipts, outcomes, and evidence reads."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, cast

from botocore.exceptions import ClientError  # type: ignore[import-untyped]


class ArchiveError(RuntimeError):
    """Raised for lost, mismatched, or uncertain archive writes."""


class S3Store(Protocol):
    """S3 operations needed for immutable evidence."""

    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...

    def put_object(self, **kwargs: object) -> Mapping[str, object]: ...


class S3ListingStore(S3Store, Protocol):
    """S3 operations needed to reconcile scheduled-run evidence."""

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]: ...


class BodyStream(Protocol):
    """Readable bytes stream returned by S3 get-object."""

    def read(self) -> bytes: ...


@dataclass(frozen=True)
class CapturedObject:
    """Exact raw bytes and their verified S3 location."""

    key: str
    version_id: str
    sha256: str
    size: int


@dataclass(frozen=True)
class RetrievalReceipt:
    """Immutable evidence reference for one completed response."""

    receipt_key: str
    raw_key: str
    raw_version_id: str
    run_id: str
    item_id: str
    attempt_id: str
    sha256: str
    size: int
    http_status: int
    retrieved_at: datetime


SCHEDULED_RUN_ITEM_IDS = frozenset(
    {
        "amd-companyfacts",
        "amd-submissions",
        "rddt-companyfacts",
        "rddt-submissions",
    }
)


def sha256_hex(body: bytes) -> str:
    """Compute a lowercase SHA-256 digest."""
    return hashlib.sha256(body).hexdigest()


def capture_raw_object(
    s3: S3Store,
    *,
    bucket_name: str,
    body: bytes,
    max_bytes: int,
) -> CapturedObject:
    """
    Conditionally create a complete content-addressed raw object.
    param: s3: The S3 client used to interact with the storage backend.
    param: bucket_name: The name of the S3 bucket where the raw object is stored.
    param: body: The raw bytes of the object to be captured.
    param: max_bytes: The maximum allowed size of the raw object in bytes.
    return: A CapturedObject representing the stored raw object.
    raise ArchiveError: If the raw object could not be captured or verified.
    """
    if not body:
        raise ArchiveError("empty SEC response is not a completed body")
    if len(body) > max_bytes:
        raise ArchiveError("SEC response exceeds configured size limit")
    digest = sha256_hex(body)
    key = f"raw/{digest}"
    try:
        existing = s3.put_object(
            Bucket=bucket_name,
            Key=key,
            Body=body,
            IfNoneMatch="*",
            ChecksumSHA256=base64.b64encode(bytes.fromhex(digest)).decode("ascii"),
            ContentType="application/octet-stream",
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code not in {"PreconditionFailed", "412"}:
            raise ArchiveError("raw object write failed") from exc
        existing = s3.get_object(Bucket=bucket_name, Key=key)

    version_id = existing.get("VersionId")
    if not isinstance(version_id, str):
        raise ArchiveError("lost acknowledgment while capturing raw object")

    exact = s3.get_object(Bucket=bucket_name, Key=key, VersionId=version_id)
    body_stream = exact.get("Body")
    exact_body = cast(BodyStream, body_stream).read() if body_stream is not None else None
    if not isinstance(exact_body, bytes):
        raise ArchiveError("raw object verification failed")
    if exact_body != body:
        raise ArchiveError("raw object checksum mismatch")
    if sha256_hex(exact_body) != digest or len(exact_body) != len(body):
        raise ArchiveError("raw object integrity mismatch")
    return CapturedObject(
        key=key,
        version_id=version_id,
        sha256=digest,
        size=len(exact_body),
    )


def create_receipt(
    s3: S3Store,
    *,
    bucket_name: str,
    receipt: RetrievalReceipt,
) -> bool:
    """
    Create an immutable receipt, returning true if newly created.
    param: s3: The S3 client used to interact with the storage backend.
    param: bucket_name: The name of the S3 bucket where the receipt is stored.
    param: receipt: The retrieval receipt to be recorded.
    return: True if the receipt was newly created, False if it already existed.
    raise ArchiveError: If the receipt could not be written due to an unexpected error.
    """
    body = json.dumps(
        {
            "run_id": receipt.run_id,
            "item_id": receipt.item_id,
            "attempt_id": receipt.attempt_id,
            "raw_key": receipt.raw_key,
            "raw_version_id": receipt.raw_version_id,
            "sha256": receipt.sha256,
            "size": receipt.size,
            "http_status": receipt.http_status,
            "retrieved_at": receipt.retrieved_at.isoformat(),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    try:
        s3.put_object(
            Bucket=bucket_name,
            Key=receipt.receipt_key,
            Body=body,
            IfNoneMatch="*",
            ContentType="application/json",
        )
        return True
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"PreconditionFailed", "412"}:
            return False
        raise ArchiveError("immutable receipt write failed") from exc


def verify_raw_version(
    s3: S3Store,
    *,
    bucket_name: str,
    key: str,
    version_id: str,
    sha256: str,
    size: int,
) -> bytes:
    """
    Read and verify exactly the raw object version referenced by a receipt.

    param: s3: The S3 client used to interact with the storage backend.
    param: bucket_name: The name of the S3 bucket where the raw object is stored.
    param: key: The S3 key of the raw object.
    param: version_id: The version ID of the raw object to verify.
    param: sha256: The expected SHA-256 hash of the raw object.
    param: size: The expected size of the raw object in bytes.
    return: The raw object body as bytes if verification succeeds.
    raise ArchiveError: If the raw object is unavailable or fails integrity verification.
    """
    try:
        response = s3.get_object(Bucket=bucket_name, Key=key, VersionId=version_id)
    except ClientError as exc:
        raise ArchiveError("referenced raw object version unavailable") from exc
    body_stream = response.get("Body")
    body = cast(BodyStream, body_stream).read() if body_stream is not None else None
    if not isinstance(body, bytes):
        raise ArchiveError("referenced raw object body unavailable")
    if len(body) != size or sha256_hex(body) != sha256:
        raise ArchiveError("referenced raw object failed integrity verification")
    return body


def record_outcome(
    s3: S3Store,
    *,
    bucket_name: str,
    run_id: str,
    item_id: str,
    attempt_id: str,
    outcome: Mapping[str, object],
    success_receipt_key: str | None = None,
) -> bool:
    """
    Append an outcome and, for success, conditionally create a single success marker.

    param: s3: The S3 client used to interact with the storage backend.
    param: bucket_name: The name of the S3 bucket where outcomes and success markers are stored.
    param: run_id: The identifier of the run.
    param: item_id: The identifier of the item within the run.
    param: attempt_id: The identifier of the attempt for the item.
    param: outcome: A mapping representing the outcome to be recorded.
    param: success_receipt_key: The S3 key of the success receipt, if applicable.
    return: True if the outcome was recorded successfully, False otherwise.
    """
    outcome_key = f"outcomes/{run_id}/{item_id}/{attempt_id}.json"
    outcome_body = json.dumps(outcome, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        s3.put_object(
            Bucket=bucket_name,
            Key=outcome_key,
            Body=outcome_body,
            IfNoneMatch="*",
            ContentType="application/json",
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code not in {"PreconditionFailed", "412"}:
            raise ArchiveError("outcome write failed") from exc
    if outcome.get("status") == "success" and success_receipt_key is not None:
        marker = json.dumps(
            {"receipt_key": success_receipt_key},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            s3.put_object(
                Bucket=bucket_name,
                Key=f"item-success/{run_id}/{item_id}.json",
                Body=marker,
                IfNoneMatch="*",
                ContentType="application/json",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code not in {"PreconditionFailed", "412"}:
                raise ArchiveError("success marker write failed") from exc
    return True


def record_scheduled_run_success(
    s3: S3ListingStore,
    *,
    bucket_name: str,
    run_id: str,
    completed_at: datetime,
) -> datetime | None:
    """
    Conditionally record full scheduled success after all four item markers exist.
    This function checks for the existence of success markers for all required items in a scheduled run.
    If all markers are found, it records a success marker for the entire run.
    param: s3: The S3 client used to interact with the storage backend.
    param: bucket_name: The name of the S3 bucket where success markers are stored.
    param: run_id: The identifier of the scheduled run.
    param: completed_at: The timestamp when the scheduled run was completed.
    return: The completion time in UTC if the success marker was recorded, otherwise None.
    """
    if not run_id.startswith("scheduled-"):
        raise ValueError("scheduled run identity must use the reserved scheduled- prefix")
    if completed_at.tzinfo is None or completed_at.utcoffset() is None:
        raise ValueError("scheduled run completion time must be timezone-aware")

    response = s3.list_objects_v2(
        Bucket=bucket_name,
        Prefix=f"item-success/{run_id}/",
    )
    contents = response.get("Contents", [])
    if not isinstance(contents, list):
        raise ArchiveError("scheduled success marker listing failed")
    # Gather the set of found success markers for the scheduled run.
    found = {
        key
        for item in contents
        if isinstance(item, Mapping)
        if isinstance((key := item.get("Key")), str)
    }
    required = {f"item-success/{run_id}/{item_id}.json" for item_id in SCHEDULED_RUN_ITEM_IDS}
    # Partial and manual runs cannot refresh the stale-run alarm.
    if not required.issubset(found):
        return None

    marker = json.dumps(
        {
            "run_id": run_id,
            "status": "success",
            "completed_at": completed_at.astimezone(UTC).isoformat(),
            "item_ids": sorted(SCHEDULED_RUN_ITEM_IDS),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    marker_key = f"scheduled-run-success/{run_id}.json"
    try:
        # A create-only marker prevents duplicate SQS deliveries refreshing the heartbeat.
        s3.put_object(
            Bucket=bucket_name,
            Key=marker_key,
            Body=marker,
            IfNoneMatch="*",
            ContentType="application/json",
        )
        return completed_at.astimezone(UTC)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"PreconditionFailed", "412"}:
            # Reuse the stored time so an SQS retry cannot make an old run appear new.
            try:
                existing_response = s3.get_object(Bucket=bucket_name, Key=marker_key)
            except ClientError as read_exc:
                raise ArchiveError("existing scheduled run marker could not be read") from read_exc
            body_stream = existing_response.get("Body")
            if body_stream is None:
                raise ArchiveError("existing scheduled run marker body is unavailable") from exc
            try:
                existing_marker = json.loads(cast(BodyStream, body_stream).read())
            except (json.JSONDecodeError, UnicodeDecodeError) as parse_exc:
                raise ArchiveError("existing scheduled run marker is invalid") from parse_exc
            if (
                not isinstance(existing_marker, Mapping)
                or existing_marker.get("run_id") != run_id
                or existing_marker.get("status") != "success"
            ):
                raise ArchiveError("existing scheduled run marker is invalid") from exc
            existing_time = existing_marker.get("completed_at")
            if not isinstance(existing_time, str):
                raise ArchiveError("existing scheduled run marker has no completion time") from exc
            try:
                parsed_time = datetime.fromisoformat(existing_time)
            except ValueError as parse_exc:
                raise ArchiveError("existing scheduled run marker time is invalid") from parse_exc
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                raise ArchiveError(
                    "existing scheduled run marker time is not timezone-aware"
                ) from exc
            return parsed_time.astimezone(UTC)
        raise ArchiveError("scheduled run success marker write failed") from exc


def process_receipt(
    s3: S3Store,
    *,
    bucket_name: str,
    receipt: Mapping[str, object],
) -> Mapping[str, object]:
    """
    Verify a receipt's exact raw version, validate SEC identity, and record outcome.
    param: s3: The S3 client used to interact with the storage backend.
    param: bucket_name: The name of the S3 bucket where the raw object is stored.
    param: receipt: The retrieval receipt containing metadata about the raw object and retrieval attempt.
    return: A mapping representing the outcome of processing the receipt.
    raise ArchiveError: If the receipt is invalid or the raw object fails verification.
    """
    required = ("run_id", "item_id", "attempt_id", "raw_key", "raw_version_id", "sha256", "size")
    # Check that all required string fields are present in the receipt.
    if not all(isinstance(receipt.get(field), str) for field in required[:6]):
        raise ArchiveError("invalid receipt identity")
    receipt_size = receipt.get("size")
    # Check that the size field is a valid integer.
    if not isinstance(receipt_size, int):
        raise ArchiveError("invalid receipt size")
    raw_key = str(receipt["raw_key"])
    raw_version_id = str(receipt["raw_version_id"])
    sha256 = str(receipt["sha256"])
    size = receipt_size
    body = verify_raw_version(s3, bucket_name=bucket_name, key=raw_key,
        version_id=raw_version_id,
        sha256=sha256,
        size=size,
    )

    http_status = receipt.get("http_status")
    item_id = str(receipt["item_id"])
    company = "AMD" if item_id.startswith("AMD-") or item_id.startswith("amd-") else "RDDT"
    if not isinstance(http_status, int):
        outcome_status = "failed"
        reason = "integrity_mismatch"
    elif http_status != 200:
        outcome_status = "failed"
        reason = "http_error"
    else:
        try:
            parsed = json.loads(body)
            returned_cik = parsed.get("cik") if isinstance(parsed, dict) else None
            expected = {"AMD": "0000002488", "RDDT": "0001713445"}[company]
            normalized = str(returned_cik).zfill(10) if isinstance(returned_cik, (int, str)) else ""
            if normalized != expected:
                outcome_status = "failed"
                reason = "cik_mismatch"
            else:
                outcome_status = "success"
                reason = "validated"
        except (json.JSONDecodeError, UnicodeDecodeError):
            outcome_status = "failed"
            reason = "invalid_json"

    run_id = str(receipt["run_id"])
    attempt_id = str(receipt["attempt_id"])
    outcome: dict[str, object] = {
        "status": outcome_status,
        "reason": reason,
        "http_status": http_status,
        "sha256": sha256,
        "size": size,
    }
    success_receipt_key = str(receipt.get("receipt_key", ""))
    record_outcome(
        s3,
        bucket_name=bucket_name,
        run_id=run_id,
        item_id=item_id,
        attempt_id=attempt_id,
        outcome=outcome,
        success_receipt_key=success_receipt_key if outcome_status == "success" else None,
    )
    return outcome
