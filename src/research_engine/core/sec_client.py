"""Bounded SEC HTTP client and durable shared-rate coordination."""

from __future__ import annotations

import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import Message
from typing import Protocol


class HttpTransport(Protocol):
    """Minimal injectable HTTP transport used by the SEC client."""

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout_seconds: float,
    ) -> HttpResponse:
        """Fetch one URL and return only status, headers, and complete entity bytes."""
        ...


@dataclass(frozen=True)
class HttpResponse:
    """A completed HTTP response, including provider status and headers."""

    status: int
    headers: Mapping[str, str]
    body: bytes


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject provider redirects instead of issuing unaccounted automatic requests."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> None:
        del req, fp, code, msg, headers, newurl
        return None


class UrllibTlsTransport:
    """
    TLS transport with explicit verification, timeout, and no redirects.
    param: url: The URL to fetch.
    param: headers: A mapping of HTTP headers to include in the request.
    param: timeout_seconds: The maximum number of seconds to wait for the response.
    return: An HttpResponse instance containing the status, headers, and body of the response.
    """

    def get(self, url: str, headers: Mapping[str, str], timeout_seconds: float) -> HttpResponse:
        request = urllib.request.Request(url, headers=dict(headers), method="GET")
        opener = urllib.request.build_opener(
            NoRedirectHandler,
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                status = int(response.status)
                response_headers = dict(response.headers.items())
                body = response.read()
                return HttpResponse(status=status, headers=response_headers, body=body)
        except urllib.error.HTTPError as exc:
            body = exc.read()
            return HttpResponse(status=int(exc.code), headers=dict(exc.headers.items()), body=body)


class SecClientError(RuntimeError):
    """Raised for bounded or uncertain SEC transport conditions."""


@dataclass(frozen=True)
class SecAttemptReservation:
    """
    Durable reservation written before a send.
    param: attempt_id: The unique identifier of the SEC attempt.
    param: run_id: The unique identifier of the run.
    param: item_id: The unique identifier of the item being sent.
    param: reserved_at: The timestamp when the reservation was made.
    param: next_allowed_at: The timestamp when the next attempt is allowed.
    param: state: The current state of the reservation, defaulting to "unresolved".
    """

    attempt_id: str
    run_id: str
    item_id: str
    reserved_at: datetime
    next_allowed_at: datetime
    state: str = "unresolved"


@dataclass(frozen=True)
class SecResponse:
    """
    Result of one completed or bounded SEC attempt.
    param: status: The HTTP status code of the SEC response.
    param: body: The raw bytes of the SEC response body.
    param: retrieved_at: The timestamp when the response was retrieved.
    param: retry_after_seconds: The number of seconds to wait before retrying, if applicable.
    """

    status: int
    body: bytes
    retrieved_at: datetime
    retry_after_seconds: int | None


def parse_retry_after(value: str | None, now: datetime) -> int | None:
    """
    Parse and bound Retry-After while rejecting malformed or stale values.
    param: value: The value of the Retry-After header as a string, or None if not present.
    param: now: The current timestamp used to calculate the retry delay.
    return: The number of seconds to wait before retrying, or None if the value is invalid or out of bounds.
    """
    if value is None:
        return None
    value = value.strip()
    try:
        seconds = int(value)
    except ValueError:
        try:
            target = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if target.tzinfo is None:
                return None
            seconds = int((target.astimezone(UTC) - now).total_seconds())
        except (ValueError, OverflowError):
            return None
    if seconds < 0 or seconds > 3600:
        return None
    return seconds


def sec_url(company_cik: str, dataset: str) -> str:
    """Build a fixed SEC endpoint URL for an explicit CIK and dataset."""
    if dataset == "companyfacts":
        return f"https://data.sec.gov/api/xbrl/companyfacts/CIK{company_cik}.json"
    if dataset == "submissions":
        return f"https://data.sec.gov/submissions/CIK{company_cik}.json"
    raise SecClientError("unsupported SEC dataset")


class SecClient:
    """Serial SEC client with no redirects and bounded transport behavior."""

    def __init__(
        self,
        *,
        user_agent: str,
        transport: HttpTransport,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 10_485_760,
        max_attempts: int = 2,
    ) -> None:
        if not user_agent or "@" not in user_agent:
            raise SecClientError("SEC User-Agent must include contact identity")
        self._user_agent = user_agent
        self._transport = transport
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._max_attempts = max_attempts

    def get(
        self,
        *,
        cik: str,
        dataset: str,
        now: datetime,
    ) -> SecResponse:
        """Perform at most one transport send per attempt with a bounded response."""
        url = sec_url(cik, dataset)
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": self._user_agent,
        }
        last_error: Exception | None = None
        for attempt in range(self._max_attempts):
            del attempt
            try:
                response = self._transport.get(url, headers, self._timeout_seconds)
            except Exception as exc:
                last_error = exc
                break
            if len(response.body) > self._max_response_bytes:
                raise SecClientError("SEC response exceeds configured size limit")
            retry_after = parse_retry_after(response.headers.get("Retry-After"), now)
            return SecResponse(
                status=response.status,
                body=response.body,
                retrieved_at=now,
                retry_after_seconds=retry_after,
            )
        raise SecClientError("SEC transport attempt failed") from last_error
