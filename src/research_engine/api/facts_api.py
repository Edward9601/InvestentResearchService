"""HTTP API request validation, pagination binding, and safe response serialization."""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Protocol, cast
from urllib.parse import parse_qsl

from research_engine.normalization.facts import (
    EvidenceReference,
    FactConflict,
    FactKey,
    FactPage,
    FactQuery,
    ReadFailureError,
    ReadUnavailableError,
    ResolvedFact,
    format_amount,
)

_COMPANY_CIK = {"AMD": "0000002488", "RDDT": "0001713445"}
_ALLOWED_PARAMETERS = frozenset({"as_of", "period_from", "period_to", "limit", "cursor"})
_CURSOR_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
_MAX_CURSOR_LENGTH = 2048
_MAX_QUERY_LENGTH = 4096
_CURSOR_MALFORMED = "cursor is malformed"
_CURSOR_KEY_MALFORMED = "cursor key is malformed"


class FactsReader(Protocol):
    """The typed reader interface consumed by the application edge."""

    def read(self, query: FactQuery) -> FactPage:
        """Return one page of facts and conflicts for a validated query."""
        ...


@dataclass(frozen=True)
class _Cursor:
    """Decoded and validated cursor payload for pagination."""

    company: str
    as_of: date
    as_of_defaulted: bool
    period_from: date | None
    period_to: date | None
    limit: int
    after_key: FactKey


@dataclass(frozen=True)
class _ParsedRequest:
    query: FactQuery
    as_of_defaulted: bool


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _parse_date(value: str, name: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{name} must be an ISO calendar date") from error
    if parsed.isoformat() != value:
        raise ValueError(f"{name} must be an ISO calendar date")
    return parsed


def _key_payload(key: FactKey) -> dict[str, str | None]:
    return {
        "provider": key.provider,
        "cik": key.cik,
        "taxonomy": key.taxonomy,
        "concept": key.concept,
        "unit": key.unit,
        "valid_kind": key.valid_kind,
        "valid_start": None if key.valid_start is None else key.valid_start.isoformat(),
        "valid_end": key.valid_end.isoformat(),
    }


def _parse_key(value: object) -> FactKey:
    if not isinstance(value, Mapping):
        raise ValueError(_CURSOR_KEY_MALFORMED)
    fields = ("provider", "cik", "taxonomy", "concept", "unit", "valid_kind", "valid_end")
    if any(not isinstance(value.get(field), str) for field in fields):
        raise ValueError(_CURSOR_KEY_MALFORMED)
    start_value = value.get("valid_start")
    if start_value is not None and not isinstance(start_value, str):
        raise ValueError(_CURSOR_KEY_MALFORMED)
    return FactKey(
        provider=cast(str, value["provider"]),
        cik=cast(str, value["cik"]),
        taxonomy=cast(str, value["taxonomy"]),
        concept=cast(str, value["concept"]),
        unit=cast(str, value["unit"]),
        valid_kind=cast(str, value["valid_kind"]),
        valid_start=None if start_value is None else _parse_date(start_value, "cursor"),
        valid_end=_parse_date(cast(str, value["valid_end"]), "cursor"),
    )


def _encode_cursor(parsed: _ParsedRequest, key: FactKey) -> str:
    query = parsed.query
    body = {
        "version": 1,
        "company": query.company,
        "as_of": query.as_of.isoformat(),
        "as_of_defaulted": parsed.as_of_defaulted,
        "period_from": None if query.period_from is None else query.period_from.isoformat(),
        "period_to": None if query.period_to is None else query.period_to.isoformat(),
        "limit": query.limit,
        "after_key": _key_payload(key),
    }
    encoded = base64.urlsafe_b64encode(
        json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).decode("ascii")
    return encoded.rstrip("=")


def _decode_cursor(value: str) -> _Cursor:
    if len(value) > _MAX_CURSOR_LENGTH or not _CURSOR_PATTERN.fullmatch(value):
        raise ValueError(_CURSOR_MALFORMED)
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
        payload = json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(_CURSOR_MALFORMED) from error
    if not isinstance(payload, Mapping) or payload.get("version") != 1:
        raise ValueError(_CURSOR_MALFORMED)
    company = payload.get("company")
    as_of_value = payload.get("as_of")
    defaulted = payload.get("as_of_defaulted")
    period_from_value = payload.get("period_from")
    period_to_value = payload.get("period_to")
    limit = payload.get("limit")
    if (
        not isinstance(company, str)
        or company not in _COMPANY_CIK
        or not isinstance(as_of_value, str)
        or not isinstance(defaulted, bool)
        or (period_from_value is not None and not isinstance(period_from_value, str))
        or (period_to_value is not None and not isinstance(period_to_value, str))
        or not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= 200
    ):
        raise ValueError(_CURSOR_MALFORMED)
    period_from = (
        None if period_from_value is None else _parse_date(period_from_value, "period_from")
    )
    period_to = None if period_to_value is None else _parse_date(period_to_value, "period_to")
    if period_from is not None and period_to is not None and period_from > period_to:
        raise ValueError("cursor period bounds are invalid")
    return _Cursor(
        company=company,
        as_of=_parse_date(as_of_value, "as_of"),
        as_of_defaulted=defaulted,
        period_from=period_from,
        period_to=period_to,
        limit=limit,
        after_key=_parse_key(payload.get("after_key")),
    )


def _parse_company(event: Mapping[str, object]) -> str:
    """Return the supported company ticker from the path, or raise ValueError."""
    path_parameters = _mapping(event.get("pathParameters"))
    company = path_parameters.get("company")
    if not isinstance(company, str) or company not in _COMPANY_CIK:
        raise ValueError("company is unsupported")
    return company


def _parse_query_parameters(event: Mapping[str, object]) -> dict[str, str]:
    """Return the allow-listed, non-empty, non-repeated query parameters, or raise ValueError."""
    raw_query = event.get("rawQueryString", "")
    if not isinstance(raw_query, str) or len(raw_query) > _MAX_QUERY_LENGTH:
        raise ValueError("query string is invalid")
    try:
        query_pairs = parse_qsl(
            raw_query,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=8,
            encoding="utf-8",
            errors="strict",
        )
    # UnicodeDecodeError subclasses ValueError, so this also covers strict percent-decoding.
    except ValueError as error:
        raise ValueError("query string is invalid") from error
    parameters: dict[str, str] = {}
    for name, value in query_pairs:
        # Unknown or repeated names are rejected so a cursor cannot be paired with ambiguity.
        if name not in _ALLOWED_PARAMETERS or name in parameters:
            raise ValueError("query parameters are invalid")
        parameters[name] = value
        if not value:
            raise ValueError("query parameters cannot be empty")
    return parameters


def _parse_bound_cursor(parameters: Mapping[str, str], company: str) -> _Cursor | None:
    """Decode the optional cursor and require it to belong to the requested company."""
    cursor_value = parameters.get("cursor")
    if cursor_value is None:
        return None
    cursor = _decode_cursor(cursor_value)
    if cursor.company != company:
        raise ValueError("cursor query binding does not match")
    return cursor


def _resolve_as_of(
    parameters: Mapping[str, str],
    cursor: _Cursor | None,
    *,
    clock: Callable[[], datetime],
) -> date:
    """Resolve as_of from the request, the cursor, or today's New York date, in that order."""
    # A continuation must not re-resolve a defaulted as_of, or later pages could shift days.
    if cursor is not None and "as_of" not in parameters:
        return cursor.as_of
    if "as_of" in parameters:
        return _parse_date(parameters["as_of"], "as_of")
    now = clock()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("clock must return a timezone-aware datetime")
    from zoneinfo import ZoneInfo

    return now.astimezone(ZoneInfo("America/New_York")).date()


def _optional_date(parameters: Mapping[str, str], name: str) -> date | None:
    """Parse an optional ISO date parameter, returning None when it is absent."""
    value = parameters.get(name)
    return None if value is None else _parse_date(value, name)


def _parse_limit(parameters: Mapping[str, str]) -> int:
    """Parse the page size; isdecimal alone would accept non-ASCII digits that int() converts."""
    limit_value = parameters.get("limit", "100")
    if not limit_value.isascii() or not limit_value.isdecimal():
        raise ValueError("limit must be an integer")
    limit = int(limit_value)
    if not 1 <= limit <= 200:
        raise ValueError("limit is outside the supported range")
    return limit


def _parse_request(event: Mapping[str, object], *, clock: Callable[[], datetime]) -> _ParsedRequest:
    company = _parse_company(event)
    parameters = _parse_query_parameters(event)
    cursor = _parse_bound_cursor(parameters, company)

    as_of_defaulted = "as_of" not in parameters
    as_of = _resolve_as_of(parameters, cursor, clock=clock)
    period_from = _optional_date(parameters, "period_from")
    period_to = _optional_date(parameters, "period_to")
    limit = _parse_limit(parameters)
    if period_from is not None and period_to is not None and period_from > period_to:
        raise ValueError("period_from cannot be after period_to")

    if cursor is not None and (
        cursor.as_of != as_of
        or cursor.as_of_defaulted != as_of_defaulted
        or cursor.period_from != period_from
        or cursor.period_to != period_to
        or cursor.limit != limit
    ):
        raise ValueError("cursor query binding does not match")

    query = FactQuery(
        company=company,
        cik=_COMPANY_CIK[company],
        as_of=as_of,
        period_from=period_from,
        period_to=period_to,
        limit=limit,
        after_key=None if cursor is None else cursor.after_key,
    )
    return _ParsedRequest(query=query, as_of_defaulted=as_of_defaulted)


def _safe_evidence(evidence: EvidenceReference) -> dict[str, object]:
    return {
        "provider": evidence.provider,
        "dataset": evidence.dataset,
        "accession": evidence.accession,
        "retrieved_at": _format_timestamp(evidence.retrieved_at),
        "receipt_key": evidence.receipt_key,
        "receipt_version_id": evidence.receipt_version_id,
        "raw_key": evidence.raw_key,
        "raw_version_id": evidence.raw_version_id,
        "sha256": evidence.sha256,
        "size_bytes": evidence.size_bytes,
    }


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _serialize_item(item: ResolvedFact | FactConflict) -> dict[str, object]:
    key = item.key
    key_data = {
        "taxonomy": key.taxonomy,
        "concept": key.concept,
        "unit": key.unit,
        "period": {
            "kind": key.valid_kind,
            "start": None if key.valid_start is None else key.valid_start.isoformat(),
            "end": key.valid_end.isoformat(),
        },
    }
    if isinstance(item, FactConflict):
        return {"kind": "conflict", "key": key_data, "code": item.code}
    return {
        "kind": "fact",
        "key": key_data,
        "amount": format_amount(item.amount),
        "accession": item.accession,
        "known_at": _format_timestamp(item.known_at),
        "public_availability": {
            "date": item.public_date.isoformat(),
            "precision": "date" if item.public_at is None else "instant",
            "timestamp": None if item.public_at is None else _format_timestamp(item.public_at),
        },
        "value_evidence": _safe_evidence(item.value_evidence),
        "disclosure_evidence": _safe_evidence(item.disclosure_evidence),
        **(
            {}
            if item.exact_time_evidence is None
            else {"exact_time_evidence": _safe_evidence(item.exact_time_evidence)}
        ),
    }


def _response(status: int, body: Mapping[str, object]) -> dict[str, object]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(body, separators=(",", ":"), sort_keys=True),
    }


def _error(status: int, code: str, request_id: str) -> dict[str, object]:
    return _response(status, {"error": {"code": code, "request_id": request_id}})


def _authorized(event: Mapping[str, object], issuer: str, client_id: str) -> bool:
    request_context = _mapping(event.get("requestContext"))
    authorizer = _mapping(request_context.get("authorizer"))
    jwt = _mapping(authorizer.get("jwt"))
    claims = _mapping(jwt.get("claims"))
    if (
        claims.get("iss") != issuer
        or claims.get("client_id") != client_id
        or claims.get("token_use") != "access"
    ):
        return False
    claim_scope = claims.get("scope")
    scopes = jwt.get("scopes")
    claim_scopes = set(claim_scope.split()) if isinstance(claim_scope, str) else set()
    trusted_scopes = (
        set(scopes)
        if isinstance(scopes, list) and all(isinstance(scope, str) for scope in scopes)
        else set()
    )
    return "facts/read" in claim_scopes | trusted_scopes


def _page_status(items: tuple[ResolvedFact | FactConflict, ...]) -> str:
    """Summarize a page as all conflicts, a mix of facts and conflicts, or facts only."""
    kinds = {isinstance(item, FactConflict) for item in items}
    if kinds == {True}:
        return "conflict"
    if True in kinds:
        return "partial"
    # Includes an empty continuation page, which is a valid end of results.
    return "ok"


def handle_lookup(
    event: Mapping[str, object],
    *,
    reader: FactsReader,
    clock: Callable[[], datetime],
    issuer: str,
    client_id: str,
    request_id: str,
) -> dict[str, object]:
    """Validate a trusted request, resolve one page, and return a safe HTTP response."""
    if not _authorized(event, issuer, client_id):
        return _error(403, "forbidden", request_id)
    try:
        parsed = _parse_request(event, clock=clock)
    except ValueError:
        return _error(400, "invalid_input", request_id)

    try:
        page = reader.read(parsed.query)
    except ReadUnavailableError:
        return _error(503, "read_unavailable", request_id)
    except ReadFailureError:
        return _error(500, "read_failure", request_id)
    except Exception as error:
        # Exception messages may contain SQL parameters or evidence; emit only its type.
        from research_engine.core.logging import get_logger

        get_logger(__name__).error(
            "facts_lookup_read_failure",
            extra={"request_id": request_id, "error_type": type(error).__name__},
        )
        return _error(500, "read_failure", request_id)

    if not page.items and parsed.query.after_key is None:
        return _error(404, "no_eligible_evidence", request_id)
    status = _page_status(page.items)
    body: dict[str, object] = {
        "company": parsed.query.company,
        "as_of": parsed.query.as_of.isoformat(),
        "as_of_defaulted": parsed.as_of_defaulted,
        "period_from": (
            None if parsed.query.period_from is None else parsed.query.period_from.isoformat()
        ),
        "period_to": (
            None if parsed.query.period_to is None else parsed.query.period_to.isoformat()
        ),
        "timezone": "America/New_York",
        "status": status,
        "items": [_serialize_item(item) for item in page.items],
        "next_cursor": (None if page.next_key is None else _encode_cursor(parsed, page.next_key)),
    }
    return _response(200, body)


__all__ = [
    "FactPage",
    "FactQuery",
    "ReadFailureError",
    "ReadUnavailableError",
    "handle_lookup",
]
