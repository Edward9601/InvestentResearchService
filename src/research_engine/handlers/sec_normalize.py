"""Thin SQS Lambda entry point that normalizes archived SEC evidence by reference."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import cast

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]

from research_engine.core.config import EnvironmentVariable, Settings, get_settings
from research_engine.core.database import (
    DatabaseRole,
    ParameterStore,
    PostgresConnectionFactory,
    load_database_endpoint,
)
from research_engine.core.logging import get_logger, safe_error_context
from research_engine.core.observability import emf_metric
from research_engine.ingestion.archive import S3Store
from research_engine.ingestion.sec_ingestion import load_raw_bucket_name
from research_engine.normalization.postgres_fact_writer import PostgresFactWriter
from research_engine.normalization.sec_normalization import (
    NormalizationOutcome,
    NormalizationWriter,
    ResultCode,
    WorkReference,
    normalize_work,
    references_from_message_body,
)

logger = get_logger(__name__)

# Module-scope clients are reused across warm invocations; database connections are not.
s3_client = cast(
    S3Store,
    boto3.client("s3", config=Config(retries={"max_attempts": 2, "mode": "standard"})),
)
_PARAMETER_STORE = cast(ParameterStore, boto3.client("ssm"))


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _build_writer(settings: Settings | None) -> NormalizationWriter:
    """Create the worker-role writer; credentials are fetched per connection, not here."""
    endpoint = load_database_endpoint(DatabaseRole.WORKER, settings=settings)
    return PostgresFactWriter(
        PostgresConnectionFactory(endpoint, DatabaseRole.WORKER, _PARAMETER_STORE)
    )


def _receive_count(record: Mapping[str, object]) -> int | None:
    attributes = record.get("attributes")
    value = attributes.get("ApproximateReceiveCount") if isinstance(attributes, Mapping) else None
    try:
        return int(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _emit_metric(outcome: NormalizationOutcome, environment: str) -> None:
    """Emit one low-cardinality EMF counter per definitive or retryable result."""
    print(
        emf_metric(
            metric_name="NormalizationResults",
            value=1.0,
            dimensions={"Environment": environment, "Result": outcome.code.value},
        ),
        flush=True,
    )


def _process_references(
    references: Iterable[WorkReference],
    *,
    s3: S3Store,
    bucket_name: str,
    writer: NormalizationWriter,
    clock: Callable[[], datetime],
    record: Mapping[str, object],
    environment: str,
) -> bool:
    # A failed reference retries its SQS message; committed sibling references are no-ops
    # on redelivery, so this loop must process every reference even after one fails.
    needs_retry = False
    for reference in references:
        try:
            outcome = normalize_work(
                reference,
                s3=s3,
                bucket_name=bucket_name,
                writer=writer,
                clock=clock,
                receive_count=_receive_count(record),
            )
        except Exception:
            logger.error(
                "sec_normalization_retryable_failure",
                extra=safe_error_context(
                    "processing_failed", work_log_id=reference.reference_fingerprint
                ),
            )
            needs_retry = True
            continue
        _emit_metric(outcome, environment)
        if outcome.code is ResultCode.RETRYABLE_FAILURE:
            needs_retry = True
    return needs_retry


def process_sqs_handler(
    event: Mapping[str, object],
    context: object,
    *,
    s3: S3Store = s3_client,
    writer: NormalizationWriter | None = None,
    settings: Settings | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> Mapping[str, list[dict[str, str]]]:
    """
    Normalize each SQS message independently and report only messages that need a retry.

    param: event: The SQS event; each body is an S3 outcome notification or a replay reference.
    param: context: The Lambda context (unused).
    param: s3: Read access to the evidence bucket.
    param: writer: Optional writer override; defaults to the worker-role PostgreSQL writer.
    param: settings: Optional settings override for tests.
    param: clock: Source of the aware recording time.
    return: ``batchItemFailures`` naming only retryable or unexpectedly failed messages.
    raises ValueError: If the event is not an SQS batch.
    """
    del context
    records = event.get("Records")
    if not isinstance(records, list):
        raise ValueError("SQS event has no Records list")

    environment = (
        settings.environment
        if settings is not None
        else get_settings(environment_names=(EnvironmentVariable.APP_ENV,)).environment
    )
    failures: list[dict[str, str]] = []
    bucket_name: str | None = None
    active_writer = writer
    for record in records:
        if not isinstance(record, Mapping):
            failures.append({"itemIdentifier": "unknown"})
            continue
        message_id = record.get("messageId")
        failure_id = message_id if isinstance(message_id, str) else "unknown"
        try:
            if bucket_name is None:
                bucket_name = load_raw_bucket_name(settings)
            if active_writer is None:
                active_writer = _build_writer(settings)
            references = references_from_message_body(
                record.get("body"), expected_bucket=bucket_name
            )
        except Exception:
            # Configuration or parsing faults must fail this message, never ack it unseen.
            logger.error(
                "sec_normalization_retryable_failure",
                extra=safe_error_context("processing_failed"),
            )
            failures.append({"itemIdentifier": failure_id})
            continue

        if _process_references(
            references,
            s3=s3,
            bucket_name=bucket_name,
            writer=active_writer,
            clock=clock,
            record=record,
            environment=environment,
        ):
            failures.append({"itemIdentifier": failure_id})
    return {"batchItemFailures": failures}


def lambda_handler(
    event: Mapping[str, object], context: object
) -> Mapping[str, list[dict[str, str]]]:
    """AWS Lambda entry point."""
    return process_sqs_handler(event, context)
