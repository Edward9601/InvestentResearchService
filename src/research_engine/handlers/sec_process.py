"""Thin Lambda entry point for receipt notifications and SQS partial failures."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Protocol, cast
from urllib.parse import unquote_plus

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]

from research_engine.core.config import Settings
from research_engine.core.logging import get_logger, run_log_id, safe_error_context
from research_engine.ingestion.archive import (
    S3ListingStore,
    process_receipt,
    record_scheduled_run_success,
)
from research_engine.ingestion.sec_ingestion import (
    load_raw_bucket_name,
    load_state_bucket_name,
    parse_item_id,
    read_run_scope_origin,
)

logger = get_logger(__name__)

s3_client = cast(
    S3ListingStore,
    boto3.client("s3", config=Config(retries={"max_attempts": 2, "mode": "standard"})),
)


class _ReceiptFailureLoggedError(RuntimeError):
    """Signals that a receipt-scoped failure event was already emitted for this message."""


def _receipt_log_context(receipt: Mapping[str, object]) -> dict[str, object]:
    """Return correlation fields only when they come from validated receipt identity."""
    context: dict[str, object] = {}
    run_id = receipt.get("run_id")
    if isinstance(run_id, str) and run_id:
        # Hash the caller-chosen run ID so logs correlate runs without echoing it.
        context["run_log_id"] = run_log_id(run_id)
    item_id = receipt.get("item_id")
    if isinstance(item_id, str):
        try:
            company, dataset = parse_item_id(item_id)
        except ValueError:
            # Unknown item IDs are untrusted text; omit them rather than logging them.
            pass
        else:
            context["company"] = company
            context["dataset"] = dataset
    return context


class BodyStream(Protocol):
    """Readable body returned by S3."""

    def read(self) -> bytes:
        """Return the complete object bytes."""
        ...


def _read_receipt(s3: S3ListingStore, *, bucket_name: str, key: str) -> Mapping[str, object]:
    """Read one receipt object and add its S3 key for the success marker."""
    if not key.startswith("receipts/"):
        raise ValueError("S3 notification does not reference a receipt")
    response = s3.get_object(Bucket=bucket_name, Key=key)
    body = cast(BodyStream, response.get("Body")).read()
    value = json.loads(body)
    if not isinstance(value, Mapping):
        raise ValueError("invalid receipt object")
    receipt = dict(value)
    receipt["receipt_key"] = key
    return receipt


def _process_notification(
    s3: S3ListingStore,
    *,
    expected_bucket: str,
    state_bucket_name: str,
    notification: Mapping[str, object],
    recorded_runs: set[str],
) -> None:
    records = notification.get("Records")
    if not isinstance(records, list):
        raise ValueError("S3 notification has no Records list")
    for record in records:
        key = _notification_key(record, expected_bucket)
        receipt = _read_receipt(s3, bucket_name=expected_bucket, key=key)
        try:
            _process_receipt_record(
                s3,
                expected_bucket=expected_bucket,
                state_bucket_name=state_bucket_name,
                receipt=receipt,
                recorded_runs=recorded_runs,
            )
        except Exception as exc:
            # Emit a per-receipt event so a run can be traced to this failure. Exception
            # text may contain keys or provider details, so only the mapped reason is logged.
            logger.error(
                "sec_receipt_processing_failed",
                extra=safe_error_context("processing_failed", **_receipt_log_context(receipt)),
            )
            raise _ReceiptFailureLoggedError("receipt processing failed") from exc


def _process_receipt_record(
    s3: S3ListingStore,
    *,
    expected_bucket: str,
    state_bucket_name: str,
    receipt: Mapping[str, object],
    recorded_runs: set[str],
) -> None:
    outcome = process_receipt(s3, bucket_name=expected_bucket, receipt=receipt)
    run_id = receipt.get("run_id")
    if (
        outcome.get("status") == "success"
        and isinstance(run_id, str)
        and read_run_scope_origin(s3, state_bucket_name, run_id) == "scheduled"
        and run_id not in recorded_runs
    ):
        # The create-only marker is durable evidence of a full scheduled run. Skip later
        # sibling receipts only once it exists; before that each success may complete it.
        completed_at = record_scheduled_run_success(
            s3,
            bucket_name=expected_bucket,
            run_id=run_id,
            completed_at=datetime.now(UTC),
        )
        if completed_at is not None:
            recorded_runs.add(run_id)


def _notification_key(record: object, expected_bucket: str) -> str:
    if not isinstance(record, Mapping):
        raise ValueError("invalid S3 notification record")
    s3_record = record.get("s3")
    if not isinstance(s3_record, Mapping):
        raise ValueError("invalid S3 notification details")
    bucket = s3_record.get("bucket")
    object_ref = s3_record.get("object")
    bucket_name = bucket.get("name") if isinstance(bucket, Mapping) else None
    encoded_key = object_ref.get("key") if isinstance(object_ref, Mapping) else None
    if bucket_name != expected_bucket or not isinstance(encoded_key, str):
        raise ValueError("S3 notification bucket or object is invalid")
    return unquote_plus(encoded_key)


def _parse_sqs_notification(record: Mapping[str, object]) -> Mapping[str, object]:
    body = record.get("body")
    if not isinstance(body, str):
        raise ValueError("missing SQS body")
    notification = json.loads(body)
    if not isinstance(notification, Mapping):
        raise ValueError("invalid S3 notification body")
    return notification


def _process_sqs_message(
    record: Mapping[str, object], process: Callable[[Mapping[str, object]], object]
) -> bool:
    try:
        notification = _parse_sqs_notification(record)
        if notification.get("Event") != "s3:TestEvent":
            process(notification)
    except _ReceiptFailureLoggedError:
        # Already logged with receipt correlation; SQS retries only this message.
        return False
    except Exception:
        # SQS retries only this message; effects are idempotent by receipt identity.
        logger.error(
            "sec_receipt_processing_failed",
            extra=safe_error_context("processing_failed"),
        )
        return False
    return True


def process_sqs_handler(
    event: Mapping[str, object],
    context: object,
    *,
    s3: S3ListingStore = s3_client,
    processor: Callable[[Mapping[str, object]], object] | None = None,
    settings: Settings | None = None,
) -> Mapping[str, list[dict[str, str]]]:
    """Process receipt-created S3 notifications and return failed SQS message IDs."""
    del context
    records = event.get("Records")
    if not isinstance(records, list):
        raise ValueError("SQS event has no Records list")

    batch_item_failures: list[dict[str, str]] = []
    recorded_runs: set[str] = set()
    bucket_name: str | None = None
    state_bucket_name: str | None = None

    def process_archived_receipts(notification: Mapping[str, object]) -> None:
        # Resolve each setting lazily once per batch, inside the message retry boundary.
        nonlocal bucket_name, state_bucket_name
        if bucket_name is None:
            bucket_name = load_raw_bucket_name(settings)
        if state_bucket_name is None:
            state_bucket_name = load_state_bucket_name(settings)
        _process_notification(
            s3,
            expected_bucket=bucket_name,
            state_bucket_name=state_bucket_name,
            notification=notification,
            recorded_runs=recorded_runs,
        )

    process = process_archived_receipts if processor is None else processor
    for record in records:
        if not isinstance(record, Mapping):
            batch_item_failures.append({"itemIdentifier": "unknown"})
            continue
        message_id = record.get("messageId")
        failure_id = message_id if isinstance(message_id, str) else "unknown"
        if not _process_sqs_message(record, process):
            batch_item_failures.append({"itemIdentifier": failure_id})

    return {"batchItemFailures": batch_item_failures}


def lambda_handler(
    event: Mapping[str, object], context: object
) -> Mapping[str, list[dict[str, str]]]:
    """AWS Lambda entry point."""
    return process_sqs_handler(event, context)
