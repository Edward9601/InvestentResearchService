"""Application configuration loaded only through this module."""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, PositiveInt


class EnvironmentVariable(StrEnum):
    """Supported Lambda environment variable names."""

    APP_ENV = "APP_ENV"
    SEC_RAW_BUCKET_NAME = "SEC_RAW_BUCKET_NAME"
    SEC_STATE_BUCKET_NAME = "SEC_STATE_BUCKET_NAME"
    SEC_SCHEDULER_ROLE_ARN = "SEC_SCHEDULER_ROLE_ARN"
    SEC_SCHEDULER_DLQ_ARN = "SEC_SCHEDULER_DLQ_ARN"
    SEC_MAX_RESPONSE_BYTES = "SEC_MAX_RESPONSE_BYTES"
    SEC_MAX_REQUESTS_PER_SECOND = "SEC_MAX_REQUESTS_PER_SECOND"


ENVIRONMENT_FIELDS: Mapping[EnvironmentVariable, str] = {
    EnvironmentVariable.APP_ENV: "environment",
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
