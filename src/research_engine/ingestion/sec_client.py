"""Bounded SEC HTTP client and durable shared-rate coordination."""

from __future__ import annotations

import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Protocol


class HttpTransport(Protocol):
    """Minimal injectable HTTP transport used by the SEC client."""

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> HttpResponse:
        """Fetch one URL and return only status, headers, and bounded entity bytes."""
        ...


class LimitedBodyStream(Protocol):
    """Readable HTTP body that accepts a maximum read size."""

    def read(self, size: int, /) -> bytes: ...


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


def _verified_tls_context() -> ssl.SSLContext:
    """Return a client TLS context that requires a trusted certificate and matching hostname."""
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    # These equal the secure defaults; pinning them keeps SEC server authentication explicit
    # so a later edit cannot silently weaken certificate or hostname verification.
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    return context


class UrllibTlsTransport:
    """
    TLS transport with explicit verification, timeout, and no redirects.
    param: url: The URL to fetch.
    param: headers: A mapping of HTTP headers to include in the request.
    param: timeout_seconds: The maximum number of seconds to wait for the response.
    return: An HttpResponse instance containing the status, headers, and body of the response.
    """

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> HttpResponse:
        """Read at most the configured response limit plus one detection byte."""
        request = urllib.request.Request(url, headers=dict(headers), method="GET")
        opener = urllib.request.build_opener(
            NoRedirectHandler,
            urllib.request.HTTPSHandler(context=_verified_tls_context()),
        )
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                status = int(response.status)
                response_headers = dict(response.headers.items())
                body = _read_bounded(response, max_response_bytes)
                return HttpResponse(status=status, headers=response_headers, body=body)
        except urllib.error.HTTPError as exc:
            try:
                body = _read_bounded(exc, max_response_bytes)
            finally:
                exc.close()
            return HttpResponse(status=int(exc.code), headers=dict(exc.headers.items()), body=body)


def _read_bounded(response: LimitedBodyStream, max_response_bytes: int) -> bytes:
    """Read through EOF, retaining at most the configured limit plus one byte."""
    if max_response_bytes < 1:
        raise ValueError("maximum response size must be positive")
    body = bytearray()
    while True:
        remaining = max_response_bytes + 1 - len(body)
        chunk = response.read(min(65_536, remaining))
        if not isinstance(chunk, bytes):
            raise SecClientError("SEC transport returned a non-byte response body")
        if not chunk:
            return bytes(body)
        body.extend(chunk)
        if len(body) > max_response_bytes:
            raise SecResponseTooLarge("SEC response exceeds configured size limit")


class SecClientError(RuntimeError):
    """Raised for bounded or uncertain SEC transport conditions."""


class SecResponseTooLarge(SecClientError):
    """Raised when a completed SEC response exceeds the configured size limit."""


# Longest provider cooldown honored. Larger values are clamped rather than ignored so an
# unusually long Retry-After still pauses sends instead of falling back to the 1-second gate.
MAX_RETRY_AFTER_SECONDS = 86_400

# Statuses that signal throttling or blocking. The SEC usually omits Retry-After on these, and
# its documented block lasts about ten minutes, so back off for that long rather than letting
# the next dataset or a duplicate delivery hit an endpoint that just refused us.
THROTTLE_STATUSES = frozenset({403, 429, 503})
DEFAULT_THROTTLE_COOLDOWN_SECONDS = 600


def _header_value(headers: Mapping[str, str], name: str) -> str | None:
    """Look up a header case-insensitively; HTTP field names are not case-sensitive."""
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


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
    Parse and bound Retry-After while rejecting malformed or past values.

    Accepts delta-seconds or an RFC 7231 HTTP-date (ISO 8601 is also tolerated).
    param: value: The Retry-After header value, or None if absent.
    param: now: The timezone-aware time used to convert an absolute date into a delay.
    return: Seconds to wait (clamped to MAX_RETRY_AFTER_SECONDS), or None if invalid.
    """
    if value is None:
        return None
    value = value.strip()
    # RFC 9110 delta-seconds is ASCII digits only; int() would also accept "+5" and "1_000".
    if value.isascii() and value.isdigit():
        seconds = int(value)
    else:
        # Anything else must be an HTTP-date (ISO 8601 is tolerated) or it is ignored.
        target = _parse_retry_after_date(value)
        if target is None:
            return None
        seconds = int((target - now.astimezone(UTC)).total_seconds())
    if seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


def _parse_retry_after_date(value: str) -> datetime | None:
    """Parse an absolute Retry-After date as an aware UTC datetime."""
    try:
        target = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            target = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if target.tzinfo is None or target.utcoffset() is None:
        return None
    return target.astimezone(UTC)


def sec_url(company_cik: str, dataset: str) -> str:
    """Build a fixed SEC endpoint URL for an explicit CIK and dataset."""
    if dataset == "companyfacts":
        return f"https://data.sec.gov/api/xbrl/companyfacts/CIK{company_cik}.json"
    if dataset == "submissions":
        return f"https://data.sec.gov/submissions/CIK{company_cik}.json"
    raise SecClientError("unsupported SEC dataset")


class SecClient:
    """Serial SEC client: one send per call, no redirects, bounded response size."""

    def __init__(
        self,
        *,
        user_agent: str,
        transport: HttpTransport,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 10_485_760,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """
        Initialize the SEC client with the given configuration.
        param: user_agent: The User-Agent string to use for SEC requests.
        param: transport: The HTTP transport to use for sending requests.
        param: timeout_seconds: The maximum time to wait for a response.
        param: max_response_bytes: The maximum allowed response size in bytes.
        param: clock: Optional callable to get the current time, defaults to UTC now.
        raises: SecClientError if the User-Agent is invalid.
        """
        if not user_agent or "@" not in user_agent:
            raise SecClientError("SEC User-Agent must include contact identity")
        self._user_agent = user_agent
        self._transport = transport
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)

    def get(
        self,
        *,
        cik: str,
        dataset: str,
    ) -> SecResponse:
        """
        Perform exactly one transport send and return the bounded response.

        Retries are deliberately left to the durable rate gate and Scheduler so that
        no unaccounted request reaches the SEC.
        param: cik: The Central Index Key (CIK) of the company.
        param: dataset: The SEC dataset to query.
        raises: SecResponseTooLarge for a completed but oversized body;
            SecClientError when the send failed or its outcome is unknown.
        """
        url = sec_url(cik, dataset)
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": self._user_agent,
        }
        try:
            response = self._transport.get(
                url,
                headers,
                self._timeout_seconds,
                self._max_response_bytes,
            )
        except SecResponseTooLarge:
            raise
        except Exception as exc:
            raise SecClientError("SEC transport attempt failed") from exc
        if len(response.body) > self._max_response_bytes:
            raise SecResponseTooLarge("SEC response exceeds configured size limit")
        retrieved_at = self._clock()
        if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
            raise SecClientError("response completion time must be timezone-aware")
        retrieved_at = retrieved_at.astimezone(UTC)
        retry_after = parse_retry_after(
            _header_value(response.headers, "Retry-After"), retrieved_at
        )
        if retry_after is None and response.status in THROTTLE_STATUSES:
            # A missing, malformed or already-past header must not silently remove the cooldown.
            retry_after = DEFAULT_THROTTLE_COOLDOWN_SECONDS
        return SecResponse(
            status=response.status,
            body=response.body,
            retrieved_at=retrieved_at,
            retry_after_seconds=retry_after,
        )
