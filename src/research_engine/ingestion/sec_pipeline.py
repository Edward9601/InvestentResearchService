"""Runtime orchestration for rate-gated SEC capture and deferred retries."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import quote
from uuid import uuid4

from botocore.exceptions import ClientError  # type: ignore[import-untyped]

from research_engine.core.logging import get_logger, run_log_id
from research_engine.ingestion.archive import (
    RetrievalReceipt,
    S3ListingStore,
    capture_raw_object,
    create_receipt,
)
from research_engine.ingestion.rate_state import (
    RateState,
    RateStateError,
    load_rate_state,
    persist_rate_state,
)
from research_engine.ingestion.sec_client import SecClient, SecResponseTooLarge
from research_engine.ingestion.sec_ingestion import (
    COMPANY_CIKS,
    Dataset,
    FetchEvent,
    IngestionConfig,
    item_id_for,
)

logger = get_logger(__name__)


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


def _load_reservable_rate_state(s3: S3ListingStore, bucket_name: str) -> RateState:
    """Block new sends while the collector has an unresolved attempt."""
    state = load_rate_state(s3, bucket_name=bucket_name)
    if state.unresolved_attempt_id is not None:
        raise RateStateError("unresolved SEC attempt requires operator review")
    return state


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
    try:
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
    except ClientError as exc:
        # The name is derived from run, company and time, so a conflict means a duplicate
        # delivery already created this exact retry; failing would push the event to the DLQ.
        if exc.response.get("Error", {}).get("Code") != "ConflictException":
            raise
    return name


def _require_aware(value: datetime) -> datetime:
    """Return a fetch time unchanged, rejecting naive values that make gate checks ambiguous."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("fetch time must be timezone-aware")
    return value


def _fetch_item(
    event: FetchEvent,
    dataset: Dataset,
    *,
    config: IngestionConfig,
    s3: S3ListingStore,
    sec_client: SecClient,
    current: datetime,
    completed: list[str],
    failed: list[str],
    pending: list[str],
) -> datetime | None:
    """
    Skip, gate, or capture one dataset, appending its item id to the matching outcome list.

    Returns when the shared send gate reopens if the remaining items must be deferred,
    otherwise None.
    """
    item_id = item_id_for(event.company, dataset)
    if _success_marker_exists(
        s3,
        bucket_name=config.raw_bucket_name,
        run_id=event.run_id,
        item_id=item_id,
    ):
        completed.append(item_id)
        return None
    if _has_pending_receipt(
        s3,
        bucket_name=config.raw_bucket_name,
        run_id=event.run_id,
        item_id=item_id,
    ):
        # The stored receipt will be processed without a new request; skipping only
        # this item keeps a duplicate or early retry from stalling the other dataset.
        pending.append(item_id)
        return None

    state = _load_reservable_rate_state(s3, config.state_bucket_name)
    if state.not_before > current:
        return state.not_before
    retry_at, http_status = _capture_item(event, dataset, config, s3, sec_client, state, current)
    # A throttling or error response is archived as evidence but is not a collected
    # dataset, so report it separately instead of implying the item is done.
    (completed if 200 <= http_status < 300 else failed).append(item_id)
    return retry_at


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
    clock: Callable[[], datetime] | None = None,
) -> Mapping[str, object]:
    """
    Fetch, rate-gate, and archive this company's requested SEC datasets.

    `now` is the invocation start. When `clock` is supplied it is re-read before each item,
    so the shared send gate is compared with real elapsed time rather than a stale start time.
    """
    _require_aware(now)
    completed: list[str] = []
    failed: list[str] = []
    pending: list[str] = []
    for dataset in event.datasets:
        # A download can take seconds; comparing the gate with the invocation start time would
        # make every later item look rate-limited by the reservation made for the previous one.
        current = _require_aware(now if clock is None else clock())
        retry_at = _fetch_item(
            event,
            dataset,
            config=config,
            s3=s3,
            sec_client=sec_client,
            current=current,
            completed=completed,
            failed=failed,
            pending=pending,
        )
        if retry_at is not None:
            logger.warning(
                "sec_fetch_rate_state_deferred",
                extra={
                    "company": event.company,
                    "dataset": dataset,
                    "run_log_id": run_log_id(event.run_id),
                    "not_before": retry_at.astimezone(UTC).isoformat(),
                },
            )
            schedule_name = _schedule_deferred_retry(
                scheduler,
                event=event,
                not_before=retry_at,
                fetch_lambda_arn=fetch_lambda_arn,
                scheduler_role_arn=scheduler_role_arn,
                scheduler_dlq_arn=scheduler_dlq_arn,
            )
            return {
                "run_id": event.run_id,
                "status": "deferred",
                "scheduled_retry": schedule_name,
                "completed_items": completed,
                "failed_items": failed,
                "pending_items": pending,
            }

    if pending:
        status = "pending_receipt"
    elif failed:
        status = "captured_with_errors"
    else:
        status = "captured"
    return {
        "run_id": event.run_id,
        "status": status,
        "completed_items": completed,
        "failed_items": failed,
        "pending_items": pending,
    }


def _capture_item(
    event: FetchEvent,
    dataset: Dataset,
    config: IngestionConfig,
    s3: S3ListingStore,
    sec_client: SecClient,
    state: RateState,
    now: datetime,
) -> tuple[datetime | None, int]:
    """
    Reserve and archive one attempt.

    Returns the retry time if the response imposed a cooldown, and the HTTP status received.
    """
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

    try:
        response = sec_client.get(
            cik=COMPANY_CIKS[event.company],
            dataset=dataset,
        )
    except SecResponseTooLarge:
        # The request completed, so its outcome is known; resolving the reservation
        # avoids blocking every later send on a false "unresolved attempt".
        persist_rate_state(
            s3,
            bucket_name=config.state_bucket_name,
            state=RateState(
                not_before=next_allowed_at,
                unresolved_attempt_id=None,
                revision=reservation_revision,
            ),
        )
        raise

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
    item_id = item_id_for(event.company, dataset)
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
        retrieved_at=response.retrieved_at,
    )
    if create_receipt(s3, bucket_name=config.raw_bucket_name, receipt=receipt):
        logger.info(
            "sec_fetch_receipt_created",
            extra={
                "company": event.company,
                "dataset": dataset,
                "run_log_id": run_log_id(event.run_id),
            },
        )

    if response.retry_after_seconds is None:
        return None, response.status
    state_after_response = load_rate_state(s3, bucket_name=config.state_bucket_name)
    retry_at = state_after_response.not_before if state_after_response.not_before > now else None
    return retry_at, response.status
