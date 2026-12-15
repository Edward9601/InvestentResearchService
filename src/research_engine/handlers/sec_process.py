"""Thin Lambda entry point for receipt notifications and SQS partial failures."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast
from urllib.parse import unquote_plus

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]

from research_engine.core.archive import (
    S3ListingStore,
    process_receipt,
    record_scheduled_run_success,
)
from research_engine.core.config import APP_ENVIRONMENT_NAMES, Settings, get_settings
from research_engine.core.observability import emf_metric
from research_engine.core.sec_ingestion import load_raw_bucket_name

s3_client = cast(
    S3ListingStore,
    boto3.client("s3", config=Config(retries={"max_attempts": 2, "mode": "standard"})),
)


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
    notification: Mapping[str, object],
    environment: str,
    emitted_heartbeats: set[str],
) -> None:
    records = notification.get("Records")
    if not isinstance(records, list):
        raise ValueError("S3 notification has no Records list")
    for record in records:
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
        key = unquote_plus(encoded_key)
        receipt = _read_receipt(s3, bucket_name=expected_bucket, key=key)
        outcome = process_receipt(s3, bucket_name=expected_bucket, receipt=receipt)
        run_id = receipt.get("run_id")
        if (
            outcome.get("status") == "success"
            and isinstance(run_id, str)
            and run_id.startswith("scheduled-")
            and run_id not in emitted_heartbeats
        ):
            observed_at = datetime.now(UTC)
            heartbeat_at = record_scheduled_run_success(
                s3,
                bucket_name=expected_bucket,
                run_id=run_id,
                completed_at=observed_at,
            )
            # A delayed retry of an old run must not clear the current stale-run alarm.
            if heartbeat_at is None or heartbeat_at < observed_at - timedelta(hours=26):
                continue
            emitted_heartbeats.add(run_id)
            # Replays use the immutable completion time so they cannot refresh staleness.
            print(
                emf_metric(
                    metric_name="ScheduledRunHeartbeat",
                    value=1,
                    dimensions={"service": "sec-ingestion", "environment": environment},
                    timestamp=heartbeat_at,
                )
            )


def process_sqs_handler(
    event: Mapping[str, object],
    context: object,
    *,
    s3: S3ListingStore = s3_client,
    processor: Callable[[Mapping[str, object]], object] | None = None,
    environment: str = "dev",
    settings: Settings | None = None,
) -> Mapping[str, list[dict[str, str]]]:
    """Process receipt-created S3 notifications and return failed SQS message IDs."""
    del context
    records = event.get("Records")
    if not isinstance(records, list):
        raise ValueError("SQS event has no Records list")

    batch_item_failures: list[dict[str, str]] = []
    emitted_heartbeats: set[str] = set()
    bucket_name: str | None = None
    for record in records:
        if not isinstance(record, Mapping):
            batch_item_failures.append({"itemIdentifier": "unknown"})
            continue
        message_id = record.get("messageId")
        failure_id = message_id if isinstance(message_id, str) else "unknown"
        try:
            body = record.get("body")
            if not isinstance(body, str):
                raise ValueError("missing SQS body")
            notification = json.loads(body)
            if not isinstance(notification, Mapping):
                raise ValueError("invalid S3 notification body")
            if notification.get("Event") == "s3:TestEvent":
                continue
            if processor is not None:
                processor(notification)
            else:
                if bucket_name is None:
                    bucket_name = load_raw_bucket_name(settings)
                _process_notification(
                    s3,
                    expected_bucket=bucket_name,
                    notification=notification,
                    environment=environment,
                    emitted_heartbeats=emitted_heartbeats,
                )
        except Exception:
            # SQS retries the message; processing effects are idempotent by receipt identity.
            batch_item_failures.append({"itemIdentifier": failure_id})

    return {"batchItemFailures": batch_item_failures}


def lambda_handler(
    event: Mapping[str, object], context: object
) -> Mapping[str, list[dict[str, str]]]:
    """AWS Lambda entry point."""
    environment = get_settings(environment_names=APP_ENVIRONMENT_NAMES).environment
    return process_sqs_handler(event, context, environment=environment)
