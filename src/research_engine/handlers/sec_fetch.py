"""Thin Lambda entry point for the SEC fetch and archive flow."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, cast

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]

from research_engine.core.config import Settings
from research_engine.core.logging import get_logger, run_log_id
from research_engine.ingestion.archive import S3ListingStore
from research_engine.ingestion.sec_client import HttpTransport, SecClient, UrllibTlsTransport
from research_engine.ingestion.sec_ingestion import (
    RunScopeConflict,
    bind_run_scope,
    load_ingestion_config,
    parse_fetch_event,
)
from research_engine.ingestion.sec_pipeline import Scheduler, fetch_company

logger = get_logger(__name__)

ssm_client = boto3.client("ssm", config=Config(retries={"max_attempts": 2, "mode": "standard"}))
# boto3's untyped factory cannot expose these service-specific methods to Pylance.
s3_client = cast(
    S3ListingStore,
    boto3.client("s3", config=Config(retries={"max_attempts": 2, "mode": "standard"})),
)
scheduler_client = cast(
    Scheduler,
    boto3.client("scheduler", config=Config(retries={"max_attempts": 2, "mode": "standard"})),
)


def fetch_handler(
    event: Mapping[str, object],
    context: object,
    *,
    ssm: object = ssm_client,
    s3: S3ListingStore = s3_client,
    scheduler: Scheduler = scheduler_client,
    transport: HttpTransport | None = None,
    processor: Callable[[Any], Mapping[str, object]] | None = None,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> Mapping[str, object]:
    """
    Validate, bind and process one company's SEC collection event.
    param: event: The raw event data received by the Lambda function.
    param: context: The Lambda context object.
    param: ssm: The SSM client used to fetch ingestion configuration.
    param: s3: The S3 client used for listing and storing objects.
    param: scheduler: The Scheduler client used for scheduling tasks.
    param: transport: Optional custom HTTP transport for the SEC client.
    param: processor: Optional custom processor function for the bound event.
    param: now: Optional current datetime for testing or overriding.
    return: A mapping containing the result of the fetch operation.
    """
    parsed_event = parse_fetch_event(event)
    # A syntactically valid run ID can still contain caller-supplied sensitive data.
    log_context = {
        "company": parsed_event.company,
        "origin": parsed_event.origin,
        "run_log_id": run_log_id(parsed_event.run_id),
    }
    logger.info("sec_fetch_run_started", extra=log_context)
    config = load_ingestion_config(ssm, settings=settings)
    try:
        binding = bind_run_scope(s3, config.state_bucket_name, parsed_event)
    except RunScopeConflict as exc:
        logger.warning("sec_fetch_run_scope_conflict", extra=log_context)
        return {"run_id": exc.args[0], "status": "run_scope_conflict"}

    bound_event = {"event": parsed_event.model_dump(mode="json"), "binding": binding.__dict__}
    if processor is not None:
        return dict(processor(bound_event))

    selected_transport = transport if transport is not None else UrllibTlsTransport()
    client = SecClient(
        user_agent=config.sec_user_agent,
        transport=selected_transport,
        max_response_bytes=config.max_response_bytes,
    )
    function_arn = getattr(context, "invoked_function_arn", "")
    result = fetch_company(
        parsed_event,
        config=config,
        s3=s3,
        sec_client=client,
        scheduler=scheduler,
        fetch_lambda_arn=function_arn if isinstance(function_arn, str) else "",
        scheduler_role_arn=config.scheduler_role_arn,
        scheduler_dlq_arn=config.scheduler_dlq_arn,
        now=datetime.now(UTC) if now is None else now,
        # Production re-reads the real clock per item; an injected `now` stays fixed for tests.
        clock=(lambda: datetime.now(UTC)) if now is None else None,
    )
    logger.info(
        "sec_fetch_completed",
        extra={**log_context, "status": result.get("status")},
    )
    return result


def lambda_handler(event: Mapping[str, object], context: object) -> Mapping[str, object]:
    """
    AWS Lambda entry point.
    param: event: The raw event data received by the Lambda function.
    param: context: The Lambda context object.
    return: A mapping containing the result of the fetch operation.
    """
    return fetch_handler(event, context)
