"""Thin API Gateway handler for authenticated, read-only SEC facts lookups."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast

import boto3  # type: ignore[import-untyped]

from research_engine.api.facts_api import handle_lookup
from research_engine.core.config import EnvironmentVariable, get_settings
from research_engine.core.database import (
    DatabaseRole,
    ParameterStore,
    PostgresConnectionFactory,
    load_database_endpoint,
)
from research_engine.core.logging import get_logger
from research_engine.normalization.postgres_fact_reader import PostgresFactReader

logger = get_logger(__name__)
_PARAMETER_STORE = cast(ParameterStore, boto3.client("ssm"))
_API_SETTINGS = (
    EnvironmentVariable.SEC_FACTS_USER_POOL_ISSUER,
    EnvironmentVariable.SEC_FACTS_APP_CLIENT_ID,
    EnvironmentVariable.SEC_FACTS_RUNTIME_HOST,
    EnvironmentVariable.SEC_FACTS_DATABASE_NAME,
    EnvironmentVariable.SEC_FACTS_READER_USERNAME,
    EnvironmentVariable.SEC_FACTS_READER_CREDENTIAL_PARAMETER,
    EnvironmentVariable.SEC_FACTS_CONNECT_TIMEOUT_SECONDS,
    EnvironmentVariable.SEC_FACTS_STATEMENT_TIMEOUT_MS,
    EnvironmentVariable.SEC_FACTS_CONNECT_MAX_ATTEMPTS,
    EnvironmentVariable.SEC_FACTS_RETRY_BASE_DELAY_SECONDS,
    EnvironmentVariable.SEC_FACTS_RETRY_MAX_DELAY_SECONDS,
)


def _request_id(event: Mapping[str, object], context: object) -> str:
    request_context = event.get("requestContext")
    if isinstance(request_context, Mapping):
        request_id = request_context.get("requestId")
        if isinstance(request_id, str) and request_id:
            return request_id
    runtime_id = getattr(context, "aws_request_id", None)
    return runtime_id if isinstance(runtime_id, str) and runtime_id else "unknown"


def _configuration_error(request_id: str) -> dict[str, object]:
    return {
        "statusCode": 500,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(
            {"error": {"code": "read_failure", "request_id": request_id}},
            separators=(",", ":"),
            sort_keys=True,
        ),
    }


def lambda_handler(event: Mapping[str, object], context: object) -> dict[str, object]:
    """Validate the API event and delegate the lookup to the read-only service."""
    request_id = _request_id(event, context)
    try:
        settings = get_settings(environment_names=_API_SETTINGS)
        if not settings.sec_facts_user_pool_issuer or not settings.sec_facts_app_client_id:
            raise ValueError("trusted Cognito configuration is missing")
        endpoint = load_database_endpoint(DatabaseRole.READER, settings=settings)
        connection_factory = PostgresConnectionFactory(
            endpoint,
            DatabaseRole.READER,
            _PARAMETER_STORE,
        )
    except Exception as error:
        # Configuration diagnostics must never include environment or credential values.
        logger.error(
            "facts_lookup_configuration_failure",
            extra={"request_id": request_id, "error_type": type(error).__name__},
        )
        return _configuration_error(request_id)

    return handle_lookup(
        event,
        reader=PostgresFactReader(connection_factory),
        clock=lambda: datetime.now(UTC),
        issuer=settings.sec_facts_user_pool_issuer,
        client_id=settings.sec_facts_app_client_id,
        request_id=request_id,
    )
