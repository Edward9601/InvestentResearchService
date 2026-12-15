"""Runtime orchestration for rate-gated SEC capture and deferred retries."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import quote
from uuid import uuid4

from research_engine.core.archive import (
    RetrievalReceipt,
    S3ListingStore,
    capture_raw_object,
    create_receipt,
)
from research_engine.core.rate_state import (
    RateState,
    RateStateError,
    load_rate_state,
    persist_rate_state,
)
from research_engine.core.sec_client import SecClient
from research_engine.core.sec_ingestion import COMPANY_CIKS, FetchEvent, IngestionConfig


class Scheduler(Protocol):
    """EventBridge Scheduler operations used by deferred requests."""

    def create_schedule(self, **kwargs: object) -> Mapping[str, object]: ...


def _object_exists(s3: S3ListingStore, *, bucket_name: str, key: str) -> bool:
    """Check an exact key by listing its prefix, avoiding missing-key GET 403s."""
    response = s3.list_objects_v2(Bucket=bucket_name, Prefix=key)
    contents = response.get("Contents", [])
    if not isinstance(contents, list):
        raise RuntimeError("invalid evidence listing response")
    return any(isinstance(entry, Mapping) and entry.get("Key") == key for entry in contents)


def _success_marker_exists(
    s3: S3ListingStore, *, bucket_name: str, run_id: str, item_id: str
) -> bool:
    return _object_exists(
        s3,
        bucket_name=bucket_name,
        key=f"item-success/{run_id}/{item_id}.json",
    )


def _has_pending_receipt(
    s3: S3ListingStore,
    *,
    bucket_name: str,
    run_id: str,
    item_id: str,
) -> bool:
    """Prevent refetching while an existing receipt has not reached processing."""
    prefix = f"receipts/{quote(run_id, safe='-_.:')}/{item_id}/"
    response = s3.list_objects_v2(Bucket=bucket_name, Prefix=prefix)
    contents = response.get("Contents", [])
    if not isinstance(contents, list):
        raise RuntimeError("invalid receipt listing response")
    for entry in contents:
        key = entry.get("Key") if isinstance(entry, Mapping) else None
        if not isinstance(key, str):
            continue
        attempt_id = key.rsplit("/", 1)[-1].removesuffix(".json")
        outcome_key = f"outcomes/{run_id}/{item_id}/{attempt_id}.json"
        if not _object_exists(s3, bucket_name=bucket_name, key=outcome_key):
            return True
    return False


def _schedule_deferred_retry(
    scheduler: Scheduler,
    *,
    event: FetchEvent,
    not_before: datetime,
    fetch_lambda_arn: str,
    scheduler_role_arn: str,
    scheduler_dlq_arn: str,
) -> str:
    """Create an idempotent, one-time retry at or after the durable cooldown."""
    scheduled_at = not_before.astimezone(UTC).replace(microsecond=0)
    if scheduled_at < not_before.astimezone(UTC):
        scheduled_at += timedelta(seconds=1)
    input_body = json.dumps(event.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    identity = f"{event.run_id}|{event.company}|{scheduled_at.isoformat()}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    name = f"sec-retry-{digest[:40]}"
    scheduler.create_schedule(
        Name=name,
        GroupName="default",
        ClientToken=digest[:64],
        ScheduleExpression=f"at({scheduled_at.strftime('%Y-%m-%dT%H:%M:%S')})",
        ScheduleExpressionTimezone="UTC",
        FlexibleTimeWindow={"Mode": "OFF"},
        ActionAfterCompletion="DELETE",
        Target={
            "Arn": fetch_lambda_arn,
            "RoleArn": scheduler_role_arn,
            "Input": input_body,
            "RetryPolicy": {"MaximumEventAgeInSeconds": 3600, "MaximumRetryAttempts": 1},
            "DeadLetterConfig": {"Arn": scheduler_dlq_arn},
        },
    )
    return name


def fetch_company(
    event: FetchEvent,
    *,
    config: IngestionConfig,
    s3: S3ListingStore,
    sec_client: SecClient,
    scheduler: Scheduler,
    fetch_lambda_arn: str,
    scheduler_role_arn: str,
    scheduler_dlq_arn: str,
    now: datetime,
) -> Mapping[str, object]:
    """Fetch, rate-gate, and archive this company's requested SEC datasets."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("fetch time must be timezone-aware")
    completed: list[str] = []
    for dataset in event.datasets:
        item_id = f"{event.company.lower()}-{dataset}"
        if _success_marker_exists(
            s3,
            bucket_name=config.raw_bucket_name,
            run_id=event.run_id,
            item_id=item_id,
        ):
            completed.append(item_id)
            continue
        if _has_pending_receipt(
            s3,
            bucket_name=config.raw_bucket_name,
            run_id=event.run_id,
            item_id=item_id,
        ):
            return {
                "run_id": event.run_id,
                "status": "pending_receipt",
                "completed_items": completed,
            }

        state = load_rate_state(s3, bucket_name=config.state_bucket_name)
        if state.unresolved_attempt_id is not None:
            raise RateStateError("unresolved SEC attempt requires operator review")
        if state.not_before > now:
            schedule_name = _schedule_deferred_retry(
                scheduler,
                event=event,
                not_before=state.not_before,
                fetch_lambda_arn=fetch_lambda_arn,
                scheduler_role_arn=scheduler_role_arn,
                scheduler_dlq_arn=scheduler_dlq_arn,
            )
            return {
                "run_id": event.run_id,
                "status": "deferred",
                "scheduled_retry": schedule_name,
                "completed_items": completed,
            }

        attempt_id = uuid4().hex
        next_allowed_at = now + timedelta(seconds=1 / config.max_requests_per_second)
        reservation = RateState(
            not_before=next_allowed_at,
            unresolved_attempt_id=attempt_id,
            revision=state.revision,
        )
        reservation_revision = persist_rate_state(
            s3,
            bucket_name=config.state_bucket_name,
            state=reservation,
        )

        response = sec_client.get(
            cik=COMPANY_CIKS[event.company],
            dataset=dataset,
            now=now,
        )
        cooldown_until = (
            response.retrieved_at + timedelta(seconds=response.retry_after_seconds)
            if response.retry_after_seconds is not None
            else next_allowed_at
        )
        persist_rate_state(
            s3,
            bucket_name=config.state_bucket_name,
            state=RateState(
                not_before=max(next_allowed_at, cooldown_until),
                unresolved_attempt_id=None,
                revision=reservation_revision,
            ),
        )

        captured = capture_raw_object(
            s3,
            bucket_name=config.raw_bucket_name,
            body=response.body,
            max_bytes=config.max_response_bytes,
        )
        retrieved_at = response.retrieved_at
        receipt_key = f"receipts/{quote(event.run_id, safe='-_.:')}/{item_id}/{attempt_id}.json"
        receipt = RetrievalReceipt(
            receipt_key=receipt_key,
            raw_key=captured.key,
            raw_version_id=captured.version_id,
            run_id=event.run_id,
            item_id=item_id,
            attempt_id=attempt_id,
            sha256=captured.sha256,
            size=captured.size,
            http_status=response.status,
            retrieved_at=retrieved_at,
        )
        create_receipt(s3, bucket_name=config.raw_bucket_name, receipt=receipt)
        completed.append(item_id)

        if response.retry_after_seconds is not None:
            state_after_response = load_rate_state(s3, bucket_name=config.state_bucket_name)
            if state_after_response.not_before > now:
                schedule_name = _schedule_deferred_retry(
                    scheduler,
                    event=event,
                    not_before=state_after_response.not_before,
                    fetch_lambda_arn=fetch_lambda_arn,
                    scheduler_role_arn=scheduler_role_arn,
                    scheduler_dlq_arn=scheduler_dlq_arn,
                )
                return {
                    "run_id": event.run_id,
                    "status": "deferred",
                    "scheduled_retry": schedule_name,
                    "completed_items": completed,
                }

    return {"run_id": event.run_id, "status": "captured", "completed_items": completed}
