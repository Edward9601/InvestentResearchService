"""Durable shared SEC rate and unresolved-attempt state."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, cast

from botocore.exceptions import ClientError  # type: ignore[import-untyped]


class RateStateError(RuntimeError):
    """Raised when shared rate state is missing, corrupt, conflicting, or uncertain."""


@dataclass(frozen=True)
class RateState:
    """Collector-wide send gate and unresolved attempt marker."""

    not_before: datetime
    unresolved_attempt_id: str | None
    revision: str


class S3TextStore(Protocol):
    """S3 operations required for conditional rate-state persistence."""

    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...

    def put_object(self, **kwargs: object) -> Mapping[str, object]: ...


class BodyStream(Protocol):
    """Readable bytes stream returned by S3 get-object."""

    def read(self) -> bytes: ...


def parse_rate_state(body: bytes, revision: str) -> RateState:
    """
    Validate a state record and reject naive or malformed cooldown data.
    param: body: The raw JSON bytes representing the rate state.
    param: revision: The ETag revision string associated with the state.
    return: A validated RateState instance.
    """
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RateStateError("corrupt shared rate state") from exc
    if not isinstance(value, dict):
        raise RateStateError("invalid shared rate state")
    not_before = value.get("not_before")
    unresolved = value.get("unresolved_attempt_id")
    if not isinstance(not_before, str):
        raise RateStateError("invalid shared rate state")
    try:
        parsed = datetime.fromisoformat(not_before.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RateStateError("invalid shared rate state") from exc
    if parsed.tzinfo is None:
        raise RateStateError("invalid shared rate state")
    if unresolved is not None and not isinstance(unresolved, str):
        raise RateStateError("invalid shared rate state")
    return RateState(
        not_before=parsed.astimezone(UTC),
        unresolved_attempt_id=unresolved,
        revision=revision,
    )


def load_rate_state(
    s3: S3TextStore,
    *,
    bucket_name: str,
    key: str = "rate-state/current.json",
) -> RateState:
    """
    Load shared state and fail closed for missing or unreadable state.
    param: s3: The S3 text store instance used for loading the state.
    param: bucket_name: The name of the S3 bucket where the state is stored.
    param: key: The key of the state object within the S3 bucket.
    return: The loaded RateState instance.
    """
    try:
        response = s3.get_object(Bucket=bucket_name, Key=key)
        body_stream = response.get("Body")
        body = cast(BodyStream, body_stream).read() if body_stream is not None else None
        if not isinstance(body, bytes):
            raise RateStateError("invalid shared rate state")
        etag = response.get("ETag")
        revision = etag.strip('"') if isinstance(etag, str) else ""
        if not revision:
            raise RateStateError("uncertain shared rate state revision")
        return parse_rate_state(body, revision)
    except RateStateError:
        raise
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        raise RateStateError(f"unable to load shared rate state: {code}") from exc


def persist_rate_state(
    s3: S3TextStore,
    *,
    bucket_name: str,
    state: RateState,
    key: str = "rate-state/current.json",
) -> str:
    """
    Persist state through a conditional write and return its next ETag revision.
    param: s3: The S3 text store instance used for persisting the state.
    param: bucket_name: The name of the S3 bucket where the state is stored.
    param: state: The RateState instance to be persisted.
    param: key: The key of the state object; must match the key used to load it.
    return: The next ETag revision string after the successful write.
    """
    body = json.dumps(
        {
            "not_before": state.not_before.isoformat().replace("+00:00", "Z"),
            "unresolved_attempt_id": state.unresolved_attempt_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    try:
        response = s3.put_object(
            Bucket=bucket_name,
            Key=key,
            Body=body,
            IfMatch=state.revision,
            ContentType="application/json",
        )
        etag = response.get("ETag")
        if not isinstance(etag, str):
            raise RateStateError("lost acknowledgment while updating shared rate state")
        return etag.strip('"')
    except RateStateError:
        raise
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"PreconditionFailed", "412", "ConditionalRequestConflict"}:
            raise RateStateError("conflicting shared rate state update") from exc
        raise RateStateError("unable to persist shared rate state") from exc
