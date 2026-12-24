"""Application configuration loaded only through this module."""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, PositiveInt


class EnvironmentVariable(StrEnum):
    """Supported Lambda environment variable names."""

    APP_ENV = "APP_ENV"  # Deployment environment used for safe operational context.
    SEC_FACTS_RUNTIME_HOST = "SEC_FACTS_RUNTIME_HOST"  # Transaction-pooled PostgreSQL hostname.
    SEC_FACTS_MIGRATION_HOST = "SEC_FACTS_MIGRATION_HOST"  # Direct PostgreSQL migration hostname.
    SEC_FACTS_DATABASE_NAME = "SEC_FACTS_DATABASE_NAME"  # PostgreSQL database name.
    SEC_FACTS_WORKER_USERNAME = "SEC_FACTS_WORKER_USERNAME"  # SQL login used by the fact writer.
    SEC_FACTS_WORKER_CREDENTIAL_PARAMETER = (
        "SEC_FACTS_WORKER_CREDENTIAL_PARAMETER"  # Exact SSM SecureString name or ARN for writer.
    )
    SEC_FACTS_READER_USERNAME = "SEC_FACTS_READER_USERNAME"  # SQL login used by the fact reader.
    SEC_FACTS_READER_CREDENTIAL_PARAMETER = (
        "SEC_FACTS_READER_CREDENTIAL_PARAMETER"  # Exact SSM SecureString name or ARN for reader.
    )
    SEC_FACTS_MIGRATOR_USERNAME = "SEC_FACTS_MIGRATOR_USERNAME"  # SQL migration login.
    SEC_FACTS_MIGRATOR_CREDENTIAL_PARAMETER = (
        "SEC_FACTS_MIGRATOR_CREDENTIAL_PARAMETER"  # SSM SecureString name or ARN for migrator.
    )
    SEC_FACTS_USER_POOL_ISSUER = "SEC_FACTS_USER_POOL_ISSUER"  # Trusted Cognito issuer URL.
    SEC_FACTS_APP_CLIENT_ID = "SEC_FACTS_APP_CLIENT_ID"  # Approved Cognito app client audience.
    SEC_FACTS_CONNECT_TIMEOUT_SECONDS = (
        "SEC_FACTS_CONNECT_TIMEOUT_SECONDS"  # Maximum time allowed to establish a DB connection.
    )
    SEC_FACTS_STATEMENT_TIMEOUT_MS = (
        "SEC_FACTS_STATEMENT_TIMEOUT_MS"  # Maximum execution time for one SQL statement.
    )
    SEC_FACTS_CONNECT_MAX_ATTEMPTS = (
        "SEC_FACTS_CONNECT_MAX_ATTEMPTS"  # Total connection attempts, including the first attempt.
    )
    SEC_FACTS_RETRY_BASE_DELAY_SECONDS = (
        "SEC_FACTS_RETRY_BASE_DELAY_SECONDS"  # Initial ceiling for exponential retry backoff.
    )
    SEC_FACTS_RETRY_MAX_DELAY_SECONDS = (
        "SEC_FACTS_RETRY_MAX_DELAY_SECONDS"  # Upper bound for exponential retry backoff.
    )
    SEC_RAW_BUCKET_NAME = "SEC_RAW_BUCKET_NAME"  # S3 bucket containing immutable SEC evidence.
    SEC_STATE_BUCKET_NAME = "SEC_STATE_BUCKET_NAME"  # S3 bucket containing ingestion state.
    SEC_SCHEDULER_ROLE_ARN = "SEC_SCHEDULER_ROLE_ARN"  # IAM role assumed by EventBridge Scheduler.
    SEC_SCHEDULER_DLQ_ARN = (
        "SEC_SCHEDULER_DLQ_ARN"  # SQS dead-letter queue for scheduled invocations.
    )
    SEC_MAX_RESPONSE_BYTES = (
        "SEC_MAX_RESPONSE_BYTES"  # Maximum SEC response size accepted for archival.
    )
    SEC_MAX_REQUESTS_PER_SECOND = (
        "SEC_MAX_REQUESTS_PER_SECOND"  # Maximum outbound SEC request rate.
    )


ENVIRONMENT_FIELDS: Mapping[EnvironmentVariable, str] = {
    EnvironmentVariable.APP_ENV: "environment",
    EnvironmentVariable.SEC_FACTS_RUNTIME_HOST: "sec_facts_runtime_host",
    EnvironmentVariable.SEC_FACTS_MIGRATION_HOST: "sec_facts_migration_host",
    EnvironmentVariable.SEC_FACTS_DATABASE_NAME: "sec_facts_database_name",
    EnvironmentVariable.SEC_FACTS_WORKER_USERNAME: "sec_facts_worker_username",
    EnvironmentVariable.SEC_FACTS_WORKER_CREDENTIAL_PARAMETER: (
        "sec_facts_worker_credential_parameter"
    ),
    EnvironmentVariable.SEC_FACTS_READER_USERNAME: "sec_facts_reader_username",
    EnvironmentVariable.SEC_FACTS_READER_CREDENTIAL_PARAMETER: (
        "sec_facts_reader_credential_parameter"
    ),
    EnvironmentVariable.SEC_FACTS_MIGRATOR_USERNAME: "sec_facts_migrator_username",
    EnvironmentVariable.SEC_FACTS_MIGRATOR_CREDENTIAL_PARAMETER: (
        "sec_facts_migrator_credential_parameter"
    ),
    EnvironmentVariable.SEC_FACTS_USER_POOL_ISSUER: "sec_facts_user_pool_issuer",
    EnvironmentVariable.SEC_FACTS_APP_CLIENT_ID: "sec_facts_app_client_id",
    EnvironmentVariable.SEC_FACTS_CONNECT_TIMEOUT_SECONDS: ("sec_facts_connect_timeout_seconds"),
    EnvironmentVariable.SEC_FACTS_STATEMENT_TIMEOUT_MS: "sec_facts_statement_timeout_ms",
    EnvironmentVariable.SEC_FACTS_CONNECT_MAX_ATTEMPTS: "sec_facts_connect_max_attempts",
    EnvironmentVariable.SEC_FACTS_RETRY_BASE_DELAY_SECONDS: ("sec_facts_retry_base_delay_seconds"),
    EnvironmentVariable.SEC_FACTS_RETRY_MAX_DELAY_SECONDS: ("sec_facts_retry_max_delay_seconds"),
    EnvironmentVariable.SEC_RAW_BUCKET_NAME: "raw_bucket_name",
    EnvironmentVariable.SEC_STATE_BUCKET_NAME: "state_bucket_name",
    EnvironmentVariable.SEC_SCHEDULER_ROLE_ARN: "scheduler_role_arn",
    EnvironmentVariable.SEC_SCHEDULER_DLQ_ARN: "scheduler_dlq_arn",
    EnvironmentVariable.SEC_MAX_RESPONSE_BYTES: "sec_max_response_bytes",
    EnvironmentVariable.SEC_MAX_REQUESTS_PER_SECOND: "sec_max_requests_per_second",
}

RAW_BUCKET_ENVIRONMENT_NAMES: tuple[EnvironmentVariable, ...] = (
    EnvironmentVariable.SEC_RAW_BUCKET_NAME,
)

STATE_BUCKET_ENVIRONMENT_NAMES: tuple[EnvironmentVariable, ...] = (
    EnvironmentVariable.SEC_STATE_BUCKET_NAME,
)

SEC_INGESTION_ENVIRONMENT_NAMES: tuple[EnvironmentVariable, ...] = (
    EnvironmentVariable.SEC_RAW_BUCKET_NAME,
    EnvironmentVariable.SEC_STATE_BUCKET_NAME,
    EnvironmentVariable.SEC_SCHEDULER_ROLE_ARN,
    EnvironmentVariable.SEC_SCHEDULER_DLQ_ARN,
    EnvironmentVariable.SEC_MAX_RESPONSE_BYTES,
    EnvironmentVariable.SEC_MAX_REQUESTS_PER_SECOND,
)


class Settings(BaseModel):
    """Non-secret application settings."""

    environment: Literal["dev", "staging", "prod"] = "dev"
    sec_facts_runtime_host: str | None = None
    sec_facts_migration_host: str | None = None
    sec_facts_database_name: str | None = None
    sec_facts_worker_username: str | None = None
    sec_facts_worker_credential_parameter: str | None = None
    sec_facts_reader_username: str | None = None
    sec_facts_reader_credential_parameter: str | None = None
    sec_facts_migrator_username: str | None = None
    sec_facts_migrator_credential_parameter: str | None = None
    sec_facts_user_pool_issuer: str | None = None
    sec_facts_app_client_id: str | None = None
    sec_facts_connect_timeout_seconds: PositiveInt = 15
    sec_facts_statement_timeout_ms: PositiveInt = 30_000
    sec_facts_connect_max_attempts: PositiveInt = 3
    sec_facts_retry_base_delay_seconds: float = 0.1
    sec_facts_retry_max_delay_seconds: float = 1.0
    sec_max_response_bytes: PositiveInt | None = None
    sec_max_requests_per_second: PositiveInt | None = None
    raw_bucket_name: str | None = None
    state_bucket_name: str | None = None
    scheduler_role_arn: str | None = None
    scheduler_dlq_arn: str | None = None


def get_settings(
    overrides: Mapping[str, object] | None = None,
    *,
    environment_names: Collection[EnvironmentVariable] | None = None,
) -> Settings:
    """Build typed settings from only the requested Lambda environment variables."""
    selected_names = tuple(ENVIRONMENT_FIELDS) if environment_names is None else environment_names
    unknown_names = set(selected_names) - set(ENVIRONMENT_FIELDS)
    if unknown_names:
        raise ValueError("unknown environment configuration names")

    values: dict[str, object] = {}
    for environment_name in selected_names:
        field_name = ENVIRONMENT_FIELDS[environment_name]
        if environment_name in os.environ:
            values[field_name] = os.environ[environment_name]
    values.update(overrides or {})
    return Settings.model_validate(values)
