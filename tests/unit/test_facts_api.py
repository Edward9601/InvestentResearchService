import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from importlib import import_module
from types import ModuleType
from typing import TypedDict
from urllib.parse import urlencode

import pytest

_ISSUER = "https://cognito.example.test/pool"
_CLIENT_ID = "test-client"
_REQUEST_ID = "lookup-request-1"
_CANARY = "DO-NOT-EXPOSE credentials and raw/archive.json"


class _Response(TypedDict):
    statusCode: int
    headers: dict[str, str]
    body: str


class _Reader:
    def __init__(self, *pages: object, error: Exception | None = None) -> None:
        self.calls: list[object] = []
        self._pages = iter(pages)
        self._error = error

    def read(self, query: object) -> object:
        self.calls.append(query)
        if self._error is not None:
            raise self._error
        return next(self._pages)


@pytest.fixture(scope="module")
def api() -> ModuleType:
    """Load the T009 contract types without preventing pytest collection."""
    return import_module("research_engine.api.facts_api")


@pytest.fixture(scope="module")
def lookup() -> ModuleType:
    """Load the T010 handler at test setup."""
    return import_module("research_engine.handlers.facts_lookup")


def _event(
    query: str = "",
    *,
    company: str = "AMD",
    invalid_claim: tuple[str, str] | None = None,
    trusted: bool = True,
) -> dict[str, object]:
    claims = {"iss": _ISSUER, "client_id": _CLIENT_ID, "token_use": "access", "scope": "facts/read"}
    if invalid_claim is not None:
        key, value = invalid_claim
        claims[key] = value
    context = {"authorizer": {"jwt": {"claims": claims, "scopes": [claims["scope"]]}}}
    return {
        "version": "2.0",
        "rawQueryString": query,
        "pathParameters": {"company": company},
        "headers": {"authorization": f"Bearer {_CANARY}"},
        "requestContext": context if trusted else {},
    }


def _handle(
    lookup: ModuleType,
    event: dict[str, object],
    reader: _Reader,
    *,
    clock: Callable[[], datetime] = lambda: datetime(2026, 3, 9, 3, 30, tzinfo=UTC),
) -> _Response:
    response: _Response = lookup.handle_lookup(
        event,
        reader=reader,
        clock=clock,
        issuer=_ISSUER,
        client_id=_CLIENT_ID,
        request_id=_REQUEST_ID,
    )
    return response


def _conflict_page(api: ModuleType) -> object:
    facts = import_module("research_engine.normalization.facts")
    key = facts.FactKey(
        provider="sec_edgar",
        cik="0000002488",
        taxonomy="us-gaap",
        concept="Assets",
        unit="USD",
        valid_kind="instant",
        valid_start=None,
        valid_end=date(2025, 12, 31),
    )
    item = facts.FactConflict(key=key, code="unresolved_version_order")
    return api.FactPage(items=(item,), next_key=key)


def _assert_error(response: _Response, status: int, code: str) -> None:
    assert response["statusCode"] == status
    assert json.loads(response["body"]) == {"error": {"code": code, "request_id": _REQUEST_ID}}
    assert _CANARY not in response["body"]


def test_explicit_lookup_parameters_are_reflected_for_an_authorized_user_without_groups(
    api: ModuleType, lookup: ModuleType
) -> None:
    response = _handle(
        lookup,
        _event("as_of=2026-03-07&period_from=2025-12-31&period_to=2025-12-31&limit=1"),
        _Reader(_conflict_page(api)),
    )

    assert response["statusCode"] == 200
    assert {key.lower(): value for key, value in response["headers"].items()}["cache-control"] == (
        "no-store"
    )
    body = json.loads(response["body"])
    assert body["company"] == "AMD"
    assert body["as_of"] == "2026-03-07"
    assert body["as_of_defaulted"] is False
    assert body["timezone"] == "America/New_York"
    assert body["period_from"] == body["period_to"] == "2025-12-31"
    assert body["status"] == "conflict"
    (item,) = body["items"]
    assert item["kind"] == "conflict"
    assert item["code"] == "unresolved_version_order"
    assert "amount" not in item


def test_defaulted_eastern_date_is_frozen_on_continuation_and_cursor_binds_the_query(
    api: ModuleType, lookup: ModuleType
) -> None:
    reader = _Reader(_conflict_page(api), api.FactPage(items=(), next_key=None))
    parameters = "period_from=2025-12-31&limit=1"
    first = _handle(lookup, _event(parameters), reader)
    assert first["statusCode"] == 200
    body = json.loads(first["body"])
    assert body["as_of"] == "2026-03-08"
    assert body["as_of_defaulted"] is True
    assert body["period_to"] is None
    cursor = body["next_cursor"]
    assert isinstance(cursor, str)
    assert cursor
    cursor_parameter = urlencode({"cursor": cursor})

    for company, query in (
        ("RDDT", parameters),
        ("AMD", "period_from=2025-12-30&limit=1"),
        ("AMD", "period_from=2025-12-31&period_to=2026-01-01&limit=1"),
        ("AMD", "period_from=2025-12-31&limit=2"),
        ("AMD", f"{parameters}&as_of=2026-03-09"),
    ):
        _assert_error(
            _handle(lookup, _event(f"{query}&{cursor_parameter}", company=company), reader),
            400,
            "invalid_input",
        )
    assert len(reader.calls) == 1

    next_page = _handle(
        lookup,
        _event(f"{parameters}&{cursor_parameter}"),
        reader,
        clock=lambda: datetime(2026, 3, 9, 5, tzinfo=UTC),
    )
    assert next_page["statusCode"] == 200
    body = json.loads(next_page["body"])
    assert body["as_of"] == "2026-03-08"
    assert body["as_of_defaulted"] is True
    assert body["status"] == "ok"
    assert body["items"] == []
    assert body["next_cursor"] is None
    assert len(reader.calls) == 2


@pytest.mark.parametrize(
    ("company", "query"),
    [
        ("amd", ""),
        ("AMD", "as_of=2026-02-30"),
        ("AMD", "as_of=2026-03-07&as_of=2026-03-08"),
        ("AMD", "period_from=2026-03-08&period_to=2026-03-07"),
        ("AMD", "limit=0"),
        ("AMD", "limit=201"),
        ("AMD", "unknown=1"),
        ("AMD", "cursor=%21not-a-cursor"),
    ],
)
def test_invalid_lookup_rejects_input_before_reading(
    lookup: ModuleType, company: str, query: str
) -> None:
    reader = _Reader()
    _assert_error(_handle(lookup, _event(query, company=company), reader), 400, "invalid_input")
    assert reader.calls == []


@pytest.mark.parametrize(
    "claim",
    [
        None,
        ("iss", "wrong-issuer"),
        ("client_id", "wrong-client"),
        ("token_use", "id"),
        ("scope", "facts/write"),
    ],
)
def test_untrusted_or_unauthorized_context_never_reads_facts(
    lookup: ModuleType, claim: tuple[str, str] | None
) -> None:
    reader = _Reader()
    response = _handle(lookup, _event(invalid_claim=claim, trusted=claim is not None), reader)
    assert response["statusCode"] in {401, 403}
    assert "items" not in json.loads(response["body"])
    assert _CANARY not in response["body"]
    assert reader.calls == []


@pytest.mark.parametrize(
    ("status", "code"),
    [(404, "no_eligible_evidence"), (503, "read_unavailable"), (500, "read_failure")],
)
def test_empty_result_and_read_failures_have_distinct_safe_envelopes(
    api: ModuleType, lookup: ModuleType, status: int, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    if status == 404:
        reader = _Reader(api.FactPage(items=(), next_key=None))
    elif status == 503:
        reader = _Reader(error=api.ReadUnavailableError(_CANARY))
    else:
        reader = _Reader(error=RuntimeError(_CANARY))

    _assert_error(_handle(lookup, _event(company="RDDT"), reader), status, code)
    assert len(reader.calls) == 1
    assert _CANARY not in caplog.text
