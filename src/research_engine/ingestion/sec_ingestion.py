"""Typed SEC ingestion events, configuration, and retry-safe scope binding."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from botocore.exceptions import ClientError  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError, model_validator

from research_engine.core.config import (
    RAW_BUCKET_ENVIRONMENT_NAMES,
    SEC_INGESTION_ENVIRONMENT_NAMES,
    STATE_BUCKET_ENVIRONMENT_NAMES,
    Settings,
    get_settings,
)

Dataset = Literal["companyfacts", "submissions"]
Company = Literal["AMD", "RDDT"]
RunOrigin = Literal["manual", "scheduled"]

COMPANY_CIKS: Mapping[Company, str] = {
    "AMD": "0000002488",
    "RDDT": "0001713445",
}
DATASETS: tuple[Dataset, Dataset] = ("companyfacts", "submissions")
# Top-level object each SEC dataset must carry: XBRL facts, or the filing index.
REQUIRED_DATASET_KEYS: Mapping[Dataset, str] = {"companyfacts": "facts", "submissions": "filings"}

SEC_USER_AGENT_PARAMETER_NAME = "/research-engine/sec/user-agent"
_INVALID_ENVIRONMENT = "invalid environment configuration"
_INVALID_SCOPE_BINDING = "invalid run scope binding"

# Run IDs become S3 key segments; forbidding "/" and other separators keeps one run from
# writing into another run's prefix. Scheduler IDs look like scheduled-2026-12-11T12:00:00Z.
RUN_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"


def item_id_for(company: Company, dataset: Dataset) -> str:
    """
    Return the stable item ID used in receipt, outcome and success-marker keys.
    param: company: The company for which the item ID is generated.
    param: dataset: The dataset for which the item ID is generated.
    return: The stable item ID string.
    """
    return f"{company.lower()}-{dataset}"


def parse_item_id(item_id: str) -> tuple[Company, Dataset]:
    """
    Map an item ID back to its company and dataset.
    param: item_id: The item ID to parse.
    return: A tuple containing the company and dataset.
    raises: ValueError if the item is not one of the admitted company/dataset pairs.
    """
    for company in COMPANY_CIKS:
        for dataset in DATASETS:
            if item_id == item_id_for(company, dataset):
                return company, dataset
    raise ValueError("unknown SEC item")


class ConfigurationError(RuntimeError):
    """Raised when required source configuration is unavailable or invalid."""


class RunScopeConflict(RuntimeError):
    """Raised when a run identity is reused for a different canonical scope."""


class FetchEvent(BaseModel):
    """A manual or scheduled request for one company in a shared canonical scope."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=128, pattern=RUN_ID_PATTERN)
    company: Company
    canonical_scope: tuple[Company, ...] = Field(min_length=1, max_length=2)
    datasets: tuple[Dataset, ...] = DATASETS
    origin: RunOrigin = "manual"

    @model_validator(mode="after")
    def validate_scope(self) -> FetchEvent:
        """Reject unknown, duplicate, or inconsistent company selections."""
        if len(set(self.canonical_scope)) != len(self.canonical_scope):
            raise ValueError("canonical_scope must not contain duplicate companies")
        if self.company not in self.canonical_scope:
            raise ValueError("company must be included in canonical_scope")
        if len(set(self.datasets)) != len(self.datasets):
            raise ValueError("datasets must not contain duplicates")
        if not self.datasets:
            raise ValueError("datasets must not be empty")
        # The scheduled-run success marker requires every item, so a partial scheduled run
        # could never complete; reject it instead of binding a scope that cannot succeed.
        if self.origin == "scheduled" and set(self.datasets) != set(DATASETS):
            raise ValueError("scheduled runs must cover every dataset")
        return self

    def canonical_scope_key(self) -> str:
        """Return an ordered, canonical representation for CAS binding."""
        ordered = [company for company in ("AMD", "RDDT") if company in self.canonical_scope]
        # Include the selected datasets so reusing a run ID with a different selection conflicts.
        selected = [dataset for dataset in DATASETS if dataset in self.datasets]
        return json.dumps(
            {"companies": ordered, "datasets": selected},
            sort_keys=True,
            separators=(",", ":"),
        )


class ReceiptReference(BaseModel):
    """A safe reference to immutable receipt and raw-object evidence."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=128)
    item_id: str = Field(min_length=1, max_length=256)
    attempt_id: str = Field(min_length=1, max_length=256)
    receipt_key: str = Field(min_length=1)
    raw_key: str = Field(min_length=1)
    raw_version_id: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: PositiveInt
    http_status: int = Field(default=200, ge=100, le=599)


def sha256_hex(body: bytes) -> str:
    """Compute the integrity digest for a complete archived entity body."""
    return hashlib.sha256(body).hexdigest()


def validate_complete_body(body: bytes, max_bytes: int) -> str:
    """Validate an entity body before parsing or claiming archive completion."""
    if not body:
        raise ValueError("empty SEC response body")
    if len(body) > max_bytes:
        raise ValueError("SEC response exceeds configured size limit")
    return sha256_hex(body)


def validate_response_identity(
    body: bytes,
    *,
    http_status: int,
    company: Company,
    dataset: Dataset,
) -> dict[str, object]:
    """Validate completed SEC responses and return evidence-safe diagnostics."""
    if http_status != 200:
        return {"status": "failed", "reason": "http_error", "http_status": http_status}
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("invalid SEC JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("SEC JSON must be an object")

    returned_cik = parsed.get("cik")
    if isinstance(returned_cik, int):
        normalized_cik = str(returned_cik).zfill(10)
    elif isinstance(returned_cik, str):
        normalized_cik = returned_cik.zfill(10)
    else:
        normalized_cik = ""
    if normalized_cik != COMPANY_CIKS[company]:
        return {"status": "failed", "reason": "cik_mismatch", "dataset": dataset}
    # A body with the right CIK but no dataset payload is a stub or the wrong endpoint's
    # response; it must not satisfy the item or count toward scheduled-run success.
    if not isinstance(parsed.get(REQUIRED_DATASET_KEYS[dataset]), dict):
        return {"status": "failed", "reason": "shape_mismatch", "dataset": dataset}
    return {"status": "success", "dataset": dataset}


class IngestionConfig(BaseModel):
    """Validated, non-secret ingestion configuration."""

    model_config = ConfigDict(extra="forbid")

    sec_user_agent: str = Field(min_length=3, max_length=512)
    raw_bucket_name: str = Field(min_length=3, max_length=63)
    state_bucket_name: str = Field(min_length=3, max_length=63)
    scheduler_role_arn: str = Field(min_length=20, max_length=2048)
    scheduler_dlq_arn: str = Field(min_length=20, max_length=2048)
    max_response_bytes: PositiveInt = Field(le=268_435_456)
    max_requests_per_second: PositiveInt = Field(le=10)

    @model_validator(mode="after")
    def validate_user_agent(self) -> IngestionConfig:
        """Fail closed unless the configured identity is descriptive."""
        lowered = self.sec_user_agent.lower()
        if "contact:" not in lowered or "@" not in lowered:
            raise ValueError("sec_user_agent must contain a contact value")
        return self


@dataclass(frozen=True)
class RunScopeBinding:
    """Immutable binding stored before source access."""

    run_id: str
    canonical_scope: str
    origin: RunOrigin | None


def parse_fetch_event(raw_event: Mapping[str, object]) -> FetchEvent:
    """Parse and validate a Scheduler or manual fetch event."""
    try:
        return FetchEvent.model_validate(raw_event)
    except ValidationError as exc:
        raise ConfigurationError("invalid fetch event") from exc


def load_ingestion_config(
    ssm_client: object,
    *,
    settings: Settings | None = None,
) -> IngestionConfig:
    """
    Load the secure User-Agent and validate deployment configuration.
    param: ssm_client: The Boto3 SSM client used to fetch the secure parameters.
    param: settings: Optional environment settings to override the default configuration.
    return: An instance of IngestionConfig containing the validated ingestion configuration.
    raises: ConfigurationError if any required configuration is missing or invalid.
    """
    try:
        selected_settings = (
            get_settings(environment_names=SEC_INGESTION_ENVIRONMENT_NAMES)
            if settings is None
            else settings
        )
    except (ValidationError, ValueError) as exc:
        raise ConfigurationError(_INVALID_ENVIRONMENT) from exc
    try:
        response = ssm_client.get_parameter(  # type: ignore[attr-defined]
            Name=SEC_USER_AGENT_PARAMETER_NAME,
            WithDecryption=True,
        )
        parameter = response.get("Parameter")
        value = parameter.get("Value") if isinstance(parameter, Mapping) else None
        if not isinstance(value, str) or not value.strip():
            raise ConfigurationError("missing Parameter Store configuration: user_agent")
    except ConfigurationError:
        raise
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "unknown")
        if code in {"ParameterNotFound", "AccessDeniedException", "AccessDenied"}:
            raise ConfigurationError(
                "missing Parameter Store configuration or denied access: user_agent"
            ) from exc
        raise ConfigurationError(f"Parameter Store access denied or unavailable: {code}") from exc
    except Exception as exc:
        raise ConfigurationError("unable to read Parameter Store configuration") from exc

    raw_bucket_name = selected_settings.raw_bucket_name
    state_bucket_name = selected_settings.state_bucket_name
    scheduler_role_arn = selected_settings.scheduler_role_arn
    scheduler_dlq_arn = selected_settings.scheduler_dlq_arn
    max_response_bytes = selected_settings.sec_max_response_bytes
    max_requests_per_second = selected_settings.sec_max_requests_per_second
    # Missing deployment variables must fail closed before any source request.
    if (
        raw_bucket_name is None
        or state_bucket_name is None
        or scheduler_role_arn is None
        or scheduler_dlq_arn is None
        or max_response_bytes is None
        or max_requests_per_second is None
    ):
        raise ConfigurationError("missing environment configuration")

    try:
        return IngestionConfig(
            sec_user_agent=value,
            raw_bucket_name=raw_bucket_name,
            state_bucket_name=state_bucket_name,
            scheduler_role_arn=scheduler_role_arn,
            scheduler_dlq_arn=scheduler_dlq_arn,
            max_response_bytes=max_response_bytes,
            max_requests_per_second=max_requests_per_second,
        )
    except (ValidationError, ValueError) as exc:
        raise ConfigurationError("invalid ingestion configuration") from exc


def load_raw_bucket_name(settings: Settings | None = None) -> str:
    """
    Load and validate the evidence bucket from Lambda environment configuration.
    param: settings: Optional environment settings to override the default configuration.
    return: The name of the raw bucket as a string.
    raises: ConfigurationError if the raw bucket name is missing or invalid.
    """
    try:
        selected_settings = (
            get_settings(environment_names=RAW_BUCKET_ENVIRONMENT_NAMES)
            if settings is None
            else settings
        )
    except (ValidationError, ValueError) as exc:
        raise ConfigurationError(_INVALID_ENVIRONMENT) from exc
    value = selected_settings.raw_bucket_name
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError("missing environment configuration: raw_bucket")
    return value


def load_state_bucket_name(settings: Settings | None = None) -> str:
    """
    Load and validate the run-scope state bucket from Lambda environment settings.
    param: settings: Optional environment settings to override the default configuration.
    return: The name of the state bucket as a string.
    raises: ConfigurationError if the state bucket name is missing or invalid.
    """
    try:
        selected_settings = (
            get_settings(environment_names=STATE_BUCKET_ENVIRONMENT_NAMES)
            if settings is None
            else settings
        )
    except (ValidationError, ValueError) as exc:
        raise ConfigurationError(_INVALID_ENVIRONMENT) from exc
    value = selected_settings.state_bucket_name
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError("missing environment configuration: state_bucket")
    return value


def canonical_scope(scope: tuple[Company, ...]) -> tuple[Company, ...]:
    """
    Normalize a watchlist without silently changing it.
    param: scope: A tuple of companies representing the watchlist.
    return: A tuple of companies filtered to include only recognized companies.
    """
    return tuple(company for company in ("AMD", "RDDT") if company in scope)


def bind_run_scope(
    s3_client: object,
    bucket_name: str,
    event: FetchEvent,
) -> RunScopeBinding:
    """
    CAS-bind a run ID to its canonical scope before any source call.
    param: s3_client: The S3 client used to interact with the bucket.
    param: bucket_name: The name of the S3 bucket where the binding is stored.
    param: event: The fetch event containing the run ID and canonical scope.
    return: A RunScopeBinding object representing the binding.
    raises: ConfigurationError if the binding cannot be created or verified.
    """
    key = f"run-scope/{event.run_id}.json"
    scope = event.canonical_scope_key()
    try:
        s3_client.put_object(  # type: ignore[attr-defined]
            Bucket=bucket_name,
            Key=key,
            Body=json.dumps(
                {
                    "run_id": event.run_id,
                    "canonical_scope": scope,
                    "origin": event.origin,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
            IfNoneMatch="*",
            ContentType="application/json",
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"PreconditionFailed", "412"}:
            return _read_run_scope_binding(s3_client, bucket_name, key, event, scope)
        raise ConfigurationError("unable to create run scope binding") from exc

    return RunScopeBinding(run_id=event.run_id, canonical_scope=scope, origin=event.origin)


def _read_run_scope_binding(
    s3_client: object,
    bucket_name: str,
    key: str,
    event: FetchEvent,
    scope: str,
) -> RunScopeBinding:
    """Accept an existing conditional-create binding only when its scope matches."""
    try:
        response = s3_client.get_object(Bucket=bucket_name, Key=key)  # type: ignore[attr-defined]
    except ClientError as exc:
        raise ConfigurationError("unable to verify run scope binding") from exc

    body = response["Body"].read()
    if not isinstance(body, bytes):
        raise ConfigurationError(_INVALID_SCOPE_BINDING)
    try:
        recorded = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ConfigurationError(_INVALID_SCOPE_BINDING) from exc
    if not isinstance(recorded, dict) or recorded.get("canonical_scope") != scope:
        raise RunScopeConflict(event.run_id)
    recorded_origin = recorded.get("origin")
    if recorded_origin is not None and recorded_origin not in {"manual", "scheduled"}:
        raise ConfigurationError("invalid run origin binding")
    if recorded_origin is not None and recorded_origin != event.origin:
        raise RunScopeConflict(event.run_id)
    return RunScopeBinding(
        run_id=event.run_id,
        canonical_scope=scope,
        origin=recorded_origin,
    )


def read_run_scope_origin(s3_client: object, bucket_name: str, run_id: str) -> RunOrigin | None:
    """
    Read the immutable origin, treating pre-origin bindings as legacy and unknown.
    param: bucket_name: The name of the S3 bucket containing the run scope binding.
    param: run_id: The ID of the run for which to read the origin.
    return: The run origin if available, otherwise None.
    """
    try:
        response = s3_client.get_object(  # type: ignore[attr-defined]
            Bucket=bucket_name,
            Key=f"run-scope/{run_id}.json",
        )
    except ClientError as exc:
        raise ConfigurationError("unable to read run scope binding") from exc

    body_stream = response.get("Body") if isinstance(response, Mapping) else None
    if body_stream is None or not hasattr(body_stream, "read"):
        raise ConfigurationError("run scope binding body is unavailable")
    body = cast(_ReadableBody, body_stream).read()
    if not isinstance(body, bytes):
        raise ConfigurationError("run scope binding body is invalid")
    try:
        recorded = json.loads(body)
        scope = json.loads(recorded["canonical_scope"])
    except (json.JSONDecodeError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise ConfigurationError(_INVALID_SCOPE_BINDING) from exc
    if (
        not isinstance(recorded, dict)
        or recorded.get("run_id") != run_id
        or not isinstance(scope, dict)
        or not isinstance(scope.get("companies"), list)
        or not isinstance(scope.get("datasets"), list)
    ):
        raise ConfigurationError(_INVALID_SCOPE_BINDING)
    origin = recorded.get("origin")
    if origin is None:
        return None
    if origin not in {"manual", "scheduled"}:
        raise ConfigurationError("invalid run origin binding")
    return cast(RunOrigin, origin)


class _ReadableBody(Protocol):
    """Minimal interface exposed by the S3 response stream."""

    def read(self) -> bytes: ...
