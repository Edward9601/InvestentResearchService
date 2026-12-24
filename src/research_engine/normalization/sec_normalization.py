"""Normalize archived SEC receipts into append-only, evidence-linked fact records.

The service admits only successful Spec 001 attempt outcomes, re-verifies the pinned receipt
and raw object bytes, parses companyfacts values and filing-date evidence, and hands one
atomic batch per receipt to an injected writer. It never calls the SEC and never writes to
the Spec 001 archive.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import cast
from urllib.parse import unquote_plus

from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-untyped]

from research_engine.core.logging import get_logger, run_log_id, safe_error_context
from research_engine.ingestion.archive import ArchiveError, BodyStream, S3Store, verify_raw_version
from research_engine.ingestion.sec_ingestion import COMPANY_CIKS, Company, Dataset, parse_item_id
from research_engine.normalization.fact_store import FactWriter

logger = get_logger(__name__)

# Bump when parsing rules change so reprocessing under new rules gets its own attempt identity.
NORMALIZER_REVISION = "sec-normalizer-1"
REPLAY_SCHEMA_VERSION = 1
# Reserve this exact versioned reference for the dev check; it must never admit evidence.
MISSING_OUTCOME_KEY = "outcomes/normalization-live-check/amd-companyfacts/missing-evidence.json"
MISSING_OUTCOME_VERSION = "null"
PROVIDER = "sec_edgar"
COMPANYFACTS_FILED_FIELD = "companyfacts.facts.filed"
SUBMISSIONS_FILING_DATE_FIELD = "submissions.filings.recent.filingDate"

_OUTCOME_KEY = re.compile(
    r"outcomes/(?P<run>[A-Za-z0-9][A-Za-z0-9._:-]{0,127})"
    r"/(?P<item>[a-z]+-[a-z]+)"
    r"/(?P<attempt>[A-Za-z0-9][A-Za-z0-9._:-]{0,255})\.json\Z"
)
_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}\Z", re.ASCII)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
# S3 answers these when the pinned object or version definitively does not exist.
_MISSING_CODES = frozenset({"NoSuchKey", "NoSuchVersion", "404", "NotFound"})
_INVALID_REFERENCE_CODES = frozenset({"InvalidArgument", "InvalidRequest"})
_MAX_TEXT_LENGTH = 256
# Keep amounts well inside PostgreSQL numeric limits; larger values are corrupt, not facts.
_MAX_DIGITS = 38
_MAX_EXPONENT = 30


class NormalizationOrigin(StrEnum):
    """How a unit of normalization work reached the worker."""

    LIVE = "live"
    REPLAY = "replay"


class ResultCode(StrEnum):
    """Result classes this worker can produce for a work reference."""

    COMPLETED = "completed"
    REJECTED = "rejected"
    WITHHELD = "withheld"
    RETRYABLE_FAILURE = "retryable_failure"


class WriteUnavailableError(RuntimeError):
    """Raised by a writer when a transient database failure prevents a commit."""


class WriteFailureError(RuntimeError):
    """Raised by a writer when an unexpected database failure prevents a commit."""


class _Rejected(Exception):
    """Internal control flow for definitive, non-retryable validation failures."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Retry(Exception):
    """Internal control flow for failures that must be redelivered."""

    def __init__(self, reason: str = "dependency_unavailable") -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class WorkReference:
    """A reference-only unit of work: the exact outcome object and its version.

    ``outcome_key`` is None when the message could not be parsed into a reference; the
    fingerprint then identifies the unusable input without storing it.
    """

    origin: NormalizationOrigin
    outcome_key: str | None
    outcome_version_id: str | None
    reference_fingerprint: str
    replay_correlation_id: str | None = None


@dataclass(frozen=True)
class VerifiedReceiptRecord:
    """A receipt and raw object whose pinned versions and bytes were re-verified."""

    verified_receipt_id: str
    dataset: str
    cik: str
    run_id: str
    item_id: str
    attempt_id: str
    receipt_key: str
    receipt_version_id: str
    outcome_key: str
    outcome_version_id: str
    raw_key: str
    raw_version_id: str
    raw_sha256: str
    raw_size_bytes: int
    http_status: int
    retrieved_at: datetime


@dataclass(frozen=True)
class FactVersionRecord:
    """One exact SEC-reported numeric value for a period, concept, unit and accession."""

    fact_version_id: str
    cik: str
    taxonomy: str
    concept: str
    reported_unit: str
    amount: Decimal
    accession: str
    valid_kind: str
    valid_start: date | None
    valid_end: date


@dataclass(frozen=True)
class DisclosureRecord:
    """A retained claim of a filing's public Eastern date (never an inferred timestamp)."""

    disclosure_assertion_id: str
    cik: str
    accession: str
    public_date_et: date
    public_at_utc: datetime | None
    source_field: str


@dataclass(frozen=True)
class AttemptRecord:
    """Immutable operational record of one definitive normalization result."""

    normalization_attempt_id: str
    origin: NormalizationOrigin
    outcome_key: str | None
    outcome_version_id: str | None
    reference_fingerprint: str | None
    verified_receipt_id: str | None
    result_code: ResultCode
    facts_seen: int
    facts_withheld: int
    disclosures_seen: int
    recorded_at: datetime
    normalizer_revision: str


@dataclass(frozen=True)
class NormalizationBatch:
    """Everything committed atomically for one receipt (or one rejected reference)."""

    receipt: VerifiedReceiptRecord | None
    facts: tuple[FactVersionRecord, ...]
    disclosures: tuple[DisclosureRecord, ...]
    attempt: AttemptRecord


@dataclass(frozen=True)
class WriteResult:
    """Rows newly committed by a batch; replayed identities count as zero."""

    facts_written: int
    disclosures_written: int
    attempt_recorded: bool


@dataclass(frozen=True)
class NormalizationOutcome:
    """Classified result for one work reference, with only log-safe fields."""

    code: ResultCode
    reason: str | None
    work_log_id: str
    company: str | None
    dataset: str | None
    origin: NormalizationOrigin
    facts_seen: int = 0
    facts_written: int = 0
    facts_withheld: int = 0
    disclosures_seen: int = 0
    duration_ms: int = 0


type NormalizationWriter = FactWriter[NormalizationBatch, WriteResult]


@dataclass(frozen=True)
class _ParsedPayload:
    facts: tuple[FactVersionRecord, ...]
    disclosures: tuple[DisclosureRecord, ...]
    facts_seen: int
    facts_withheld: int
    disclosures_seen: int


@dataclass(frozen=True)
class _Prepared:
    receipt: VerifiedReceiptRecord
    parsed: _ParsedPayload


def _digest(*parts: str) -> str:
    """Hash typed fields with length prefixes so adjacent fields cannot be re-split."""
    hasher = hashlib.sha256()
    for part in parts:
        encoded = part.encode("utf-8")
        hasher.update(len(encoded).to_bytes(8, "big"))
        hasher.update(encoded)
    return hasher.hexdigest()


def canonical_amount(amount: Decimal) -> str:
    """Return one exact text form for numerically equal decimals (1.0, 1.00 and 1E0 agree).

    ``Decimal.normalize`` is avoided because it rounds to the active context precision.
    """
    sign, digits, exponent = amount.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError("amount must be finite")
    if not any(digits):
        return "0"
    trimmed = list(digits)
    while len(trimmed) > 1 and trimmed[-1] == 0:
        trimmed.pop()
        exponent += 1
    return format(Decimal((sign, tuple(trimmed), exponent)), "f")


def make_reference(
    origin: NormalizationOrigin,
    outcome_key: str,
    outcome_version_id: str | None,
    *,
    replay_correlation_id: str | None = None,
) -> WorkReference:
    """Build a work reference whose fingerprint is a stable hash of key and version."""
    return WorkReference(
        origin=origin,
        outcome_key=outcome_key,
        outcome_version_id=outcome_version_id,
        reference_fingerprint=_digest("reference", outcome_key, outcome_version_id or ""),
        replay_correlation_id=replay_correlation_id,
    )


def unusable_reference(origin: NormalizationOrigin, material: bytes) -> WorkReference:
    """Identify an unparsable message by hash so it can be recorded without its content."""
    return WorkReference(
        origin=origin,
        outcome_key=None,
        outcome_version_id=None,
        reference_fingerprint=hashlib.sha256(material).hexdigest(),
    )


def replay_message_body(
    outcome_key: str, outcome_version_id: str, replay_correlation_id: str
) -> str:
    """Serialize the reference-only replay message shared by the replay command and worker."""
    return json.dumps(
        {
            "schema_version": REPLAY_SCHEMA_VERSION,
            "outcome_key": outcome_key,
            "outcome_version_id": outcome_version_id,
            "replay_correlation_id": replay_correlation_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def references_from_message_body(body: object, *, expected_bucket: str) -> list[WorkReference]:
    """
    Turn one SQS message body into work references.

    param: body: The raw SQS body; anything other than text is treated as unusable.
    param: expected_bucket: The only bucket whose notifications are trusted.
    return: References to process; an S3 test event yields none and unusable input yields
        one reference with no key, so it is recorded as rejected rather than retried forever.
    """
    if not isinstance(body, str):
        return [unusable_reference(NormalizationOrigin.LIVE, repr(type(body)).encode("utf-8"))]
    material = body.encode("utf-8")
    try:
        message = json.loads(body)
    except json.JSONDecodeError:
        return [unusable_reference(NormalizationOrigin.LIVE, material)]
    if not isinstance(message, Mapping):
        return [unusable_reference(NormalizationOrigin.LIVE, material)]
    if message.get("Event") == "s3:TestEvent":
        return []
    if "schema_version" in message:
        return [_replay_reference(message, material)]
    records = message.get("Records")
    if not isinstance(records, list) or not records:
        return [unusable_reference(NormalizationOrigin.LIVE, material)]
    return [_notification_reference(record, expected_bucket) for record in records]


def _replay_reference(message: Mapping[str, object], material: bytes) -> WorkReference:
    key = message.get("outcome_key")
    version = message.get("outcome_version_id")
    correlation = message.get("replay_correlation_id")
    if (
        message.get("schema_version") != REPLAY_SCHEMA_VERSION
        or not isinstance(key, str)
        or not isinstance(version, str)
        or not key
        or not version
    ):
        return unusable_reference(NormalizationOrigin.REPLAY, material)
    return make_reference(
        NormalizationOrigin.REPLAY,
        key,
        version,
        replay_correlation_id=correlation if isinstance(correlation, str) else None,
    )


def _notification_reference(record: object, expected_bucket: str) -> WorkReference:
    material = json.dumps(record, sort_keys=True, default=str).encode("utf-8")
    if not isinstance(record, Mapping):
        return unusable_reference(NormalizationOrigin.LIVE, material)
    s3_record = record.get("s3")
    bucket = s3_record.get("bucket") if isinstance(s3_record, Mapping) else None
    object_ref = s3_record.get("object") if isinstance(s3_record, Mapping) else None
    bucket_name = bucket.get("name") if isinstance(bucket, Mapping) else None
    encoded_key = object_ref.get("key") if isinstance(object_ref, Mapping) else None
    version = object_ref.get("versionId") if isinstance(object_ref, Mapping) else None
    # Never read an object from a bucket other than the approved evidence bucket.
    if bucket_name != expected_bucket or not isinstance(encoded_key, str):
        return unusable_reference(NormalizationOrigin.LIVE, material)
    # S3 URL-encodes event keys; decode exactly once, like the producer's key rules expect.
    return make_reference(
        NormalizationOrigin.LIVE,
        unquote_plus(encoded_key),
        version if isinstance(version, str) and version else None,
    )


def _text(value: object) -> str | None:
    """Accept bounded, NUL-free text; PostgreSQL text cannot store NUL characters."""
    if isinstance(value, str) and value and len(value) <= _MAX_TEXT_LENGTH and "\x00" not in value:
        return value
    return None


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _decimal_amount(value: object) -> Decimal | None:
    """Accept only exact finite JSON numbers; reject booleans, strings, NaN and absurd sizes."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, Decimal):
        amount = value
    else:
        return None
    if not amount.is_finite():
        return None
    _, digits, exponent = amount.as_tuple()
    if not isinstance(exponent, int):
        return None
    if len(digits) > _MAX_DIGITS or abs(exponent) > _MAX_EXPONENT:
        return None
    return amount


def _fact_record(
    cik: str,
    taxonomy: str,
    concept: str,
    unit: str,
    entry: Mapping[str, object],
) -> FactVersionRecord | None:
    amount = _decimal_amount(entry.get("val"))
    end = _parse_date(entry.get("end"))
    accession = entry.get("accn")
    if (
        amount is None
        or end is None
        or not isinstance(accession, str)
        or not _ACCESSION.fullmatch(accession)
    ):
        return None
    raw_start = entry.get("start")
    start: date | None = None
    kind = "instant"
    if raw_start is not None:
        # Durations need a valid start no later than the end; a point never carries a start.
        start = _parse_date(raw_start)
        if start is None or start > end:
            return None
        kind = "duration"
    return FactVersionRecord(
        fact_version_id=_digest(
            "fact_version",
            PROVIDER,
            cik,
            taxonomy,
            concept,
            unit,
            kind,
            "" if start is None else start.isoformat(),
            end.isoformat(),
            accession,
            canonical_amount(amount),
        ),
        cik=cik,
        taxonomy=taxonomy,
        concept=concept,
        reported_unit=unit,
        amount=amount,
        accession=accession,
        valid_kind=kind,
        valid_start=start,
        valid_end=end,
    )


def _disclosure_record(
    cik: str, accession: str, public_date: date, source_field: str
) -> DisclosureRecord:
    # Date-only evidence: the exact public time stays null, never a fabricated midnight.
    return DisclosureRecord(
        disclosure_assertion_id=_digest(
            "disclosure",
            PROVIDER,
            cik,
            accession,
            public_date.isoformat(),
            "",
            source_field,
        ),
        cik=cik,
        accession=accession,
        public_date_et=public_date,
        public_at_utc=None,
        source_field=source_field,
    )


def _companyfact_units(
    facts_node: Mapping[str, object],
) -> Iterator[tuple[str, str, str, object]]:
    for taxonomy, concepts in facts_node.items():
        for concept, concept_node in _mapping_items(concepts):
            units = concept_node.get("units") if isinstance(concept_node, Mapping) else None
            for unit, entries in _mapping_items(units):
                yield taxonomy, concept, unit, entries


def _companyfact_rows(
    facts_node: Mapping[str, object],
) -> Iterator[tuple[str, str, str, Mapping[str, object]] | None]:
    for taxonomy, concept, unit, entries in _companyfact_units(facts_node):
        tax, con, uni = _text(taxonomy), _text(concept), _text(unit)
        if tax is None or con is None or uni is None or not isinstance(entries, list):
            # A malformed container hides an unknown number of values; count it once.
            yield None
            continue
        for entry in entries:
            yield (tax, con, uni, entry) if isinstance(entry, Mapping) else None


def _parse_companyfacts(payload: Mapping[str, object], cik: str) -> _ParsedPayload:
    facts_node = cast(Mapping[str, object], payload["facts"])
    facts: dict[str, FactVersionRecord] = {}
    disclosures: dict[str, DisclosureRecord] = {}
    proved_accessions: set[str] = set()
    seen = 0
    dropped = 0
    disclosure_entries = 0
    for row in _companyfact_rows(facts_node):
        seen += 1
        if row is None:
            dropped += 1
            continue
        taxonomy, concept, unit, entry = row
        filed = entry.get("filed")
        if filed is not None:
            disclosure_entries += 1
        record = _fact_record(cik, taxonomy, concept, unit, entry)
        if record is None:
            dropped += 1
            continue
        facts[record.fact_version_id] = record
        public_date = _parse_date(filed)
        if public_date is not None:
            disclosure = _disclosure_record(
                cik, record.accession, public_date, COMPANYFACTS_FILED_FIELD
            )
            disclosures[disclosure.disclosure_assertion_id] = disclosure
            proved_accessions.add(record.accession)
    # A fact whose accession has no filing date in this receipt is kept as verified value
    # evidence but withheld: a later independently verified filing link can make it usable.
    unproved = sum(1 for fact in facts.values() if fact.accession not in proved_accessions)
    return _ParsedPayload(
        facts=tuple(facts.values()),
        disclosures=tuple(disclosures.values()),
        facts_seen=seen,
        facts_withheld=dropped + unproved,
        disclosures_seen=disclosure_entries,
    )


def _mapping_items(value: object) -> list[tuple[str, object]]:
    return list(value.items()) if isinstance(value, Mapping) else []


def _parse_submissions(payload: Mapping[str, object], cik: str) -> _ParsedPayload:
    filings = cast(Mapping[str, object], payload["filings"])
    recent = filings.get("recent")
    if recent is None:
        recent = {}
    if not isinstance(recent, Mapping):
        raise _Rejected("invalid_payload")
    accessions = recent.get("accessionNumber")
    filing_dates = recent.get("filingDate")
    if accessions is None and filing_dates is None:
        return _ParsedPayload((), (), 0, 0, 0)
    # The columns are parallel arrays; a length mismatch means the pairing cannot be trusted.
    if (
        not isinstance(accessions, list)
        or not isinstance(filing_dates, list)
        or len(accessions) != len(filing_dates)
    ):
        raise _Rejected("invalid_payload")
    disclosures: dict[str, DisclosureRecord] = {}
    withheld = 0
    for accession, filing_date in zip(accessions, filing_dates, strict=True):
        public_date = _parse_date(filing_date)
        if (
            not isinstance(accession, str)
            or not _ACCESSION.fullmatch(accession)
            or (public_date is None)
        ):
            withheld += 1
            continue
        # acceptanceDateTime is deliberately ignored: it is acceptance metadata, not proof of
        # when the public could see the filing.
        disclosure = _disclosure_record(cik, accession, public_date, SUBMISSIONS_FILING_DATE_FIELD)
        disclosures[disclosure.disclosure_assertion_id] = disclosure
    return _ParsedPayload(
        facts=(),
        disclosures=tuple(disclosures.values()),
        facts_seen=0,
        facts_withheld=withheld,
        disclosures_seen=len(accessions),
    )


def _payload_cik(payload: Mapping[str, object]) -> str:
    value = payload.get("cik")
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value).zfill(10)
    if isinstance(value, str):
        return value.zfill(10)
    return ""


def _read_object(
    s3: S3Store, bucket_name: str, key: str, version_id: str | None
) -> tuple[bytes, str | None]:
    """Read one object and classify S3 failures as definitive or retryable."""
    request: dict[str, object] = {"Bucket": bucket_name, "Key": key}
    if version_id is not None:
        request["VersionId"] = version_id
    try:
        response = s3.get_object(**request)
        stream = response.get("Body")
        body = cast(BodyStream, stream).read() if stream is not None else None
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in _MISSING_CODES:
            raise _Rejected("evidence_missing") from exc
        if code in _INVALID_REFERENCE_CODES:
            raise _Rejected("invalid_reference") from exc
        # Throttling, 5xx and AccessDenied (S3's answer for some missing keys) are not
        # definitive; redelivery lets them resolve and the DLQ alarm exposes the rest.
        raise _Retry() from exc
    except BotoCoreError as exc:
        raise _Retry() from exc
    if not isinstance(body, bytes):
        raise _Retry()
    version = response.get("VersionId")
    return body, version if isinstance(version, str) and version else None


def _json_object(body: bytes, reason: str, *, exact_numbers: bool = False) -> Mapping[str, object]:
    try:
        if exact_numbers:
            # Parse numbers as exact decimals, never binary floats; NaN/Infinity stay non-finite
            # so the per-value check can withhold them instead of failing the whole document.
            value = json.loads(body, parse_float=Decimal, parse_constant=Decimal)
        else:
            value = json.loads(body)
    except ValueError as exc:
        raise _Rejected(reason) from exc
    if not isinstance(value, Mapping):
        raise _Rejected(reason)
    return value


def _verify_raw(
    s3: S3Store,
    bucket_name: str,
    *,
    key: str,
    version_id: str,
    sha256: str,
    size: int,
) -> bytes:
    """Verify the pinned raw version with the Spec 001 helper and classify its failures."""
    try:
        return verify_raw_version(
            s3,
            bucket_name=bucket_name,
            key=key,
            version_id=version_id,
            sha256=sha256,
            size=size,
        )
    except ArchiveError as exc:
        cause = exc.__cause__
        if isinstance(cause, ClientError):
            code = cause.response.get("Error", {}).get("Code")
            if code in _MISSING_CODES:
                raise _Rejected("evidence_missing") from exc
            raise _Retry() from exc
        if "integrity verification" in str(exc):
            raise _Rejected("integrity_mismatch") from exc
        raise _Retry() from exc
    except BotoCoreError as exc:
        raise _Retry() from exc


def _prepare(
    work: WorkReference,
    key_parts: tuple[str, str, str],
    company: Company,
    dataset: Dataset,
    *,
    s3: S3Store,
    bucket_name: str,
) -> _Prepared:
    """Verify one successful outcome, its receipt and raw bytes, then parse the payload."""
    run_id, item_id, attempt_id = key_parts
    outcome_key = cast(str, work.outcome_key)
    outcome_version = cast(str, work.outcome_version_id)

    outcome_body, _ = _read_object(s3, bucket_name, outcome_key, outcome_version)
    if _is_missing_probe(work):
        # An unexpected object at the reserved reference is a failed check, even if well-formed.
        raise _Rejected("invalid_reference")
    outcome = _json_object(outcome_body, "invalid_reference")
    # Failed Spec 001 outcomes are definitive source failures; they never become facts.
    if outcome.get("status") != "success":
        raise _Rejected("source_failure")
    outcome_sha = outcome.get("sha256")
    outcome_size = outcome.get("size")
    outcome_status = outcome.get("http_status")
    if (
        not isinstance(outcome_sha, str)
        or not _SHA256.fullmatch(outcome_sha)
        or not isinstance(outcome_size, int)
        or isinstance(outcome_size, bool)
        or outcome_size < 0
        or not isinstance(outcome_status, int)
        or isinstance(outcome_status, bool)
    ):
        raise _Rejected("invalid_reference")

    # The outcome does not carry its receipt key; derive it with the producer's path rules.
    receipt_key = f"receipts/{run_id}/{item_id}/{attempt_id}.json"
    receipt_body, receipt_version = _read_object(s3, bucket_name, receipt_key, None)
    if receipt_version is None:
        # Without an object version the exact receipt cannot be pinned as evidence.
        raise _Rejected("receipt_mismatch")
    receipt = _json_object(receipt_body, "receipt_mismatch")

    retrieved_text = receipt.get("retrieved_at")
    http_status = receipt.get("http_status")
    size = receipt.get("size")
    try:
        retrieved_at = (
            datetime.fromisoformat(retrieved_text) if isinstance(retrieved_text, str) else None
        )
    except ValueError:
        retrieved_at = None
    raw_key = receipt.get("raw_key")
    raw_version = receipt.get("raw_version_id")
    if (
        receipt.get("run_id") != run_id
        or receipt.get("item_id") != item_id
        or receipt.get("attempt_id") != attempt_id
        or receipt.get("sha256") != outcome_sha
        or size != outcome_size
        or isinstance(size, bool)
        or http_status != outcome_status
        or not isinstance(http_status, int)
        or isinstance(http_status, bool)
        or not 200 <= http_status <= 299
        # Raw objects are content addressed, so the key must be derived from the digest.
        or not isinstance(raw_key, str)
        or raw_key != f"raw/{outcome_sha}"
        or not isinstance(raw_version, str)
        or not raw_version
        or retrieved_at is None
        or retrieved_at.tzinfo is None
        or retrieved_at.utcoffset() is None
    ):
        raise _Rejected("receipt_mismatch")

    raw_body = _verify_raw(
        s3,
        bucket_name,
        key=raw_key,
        version_id=raw_version,
        sha256=outcome_sha,
        size=outcome_size,
    )
    payload = _json_object(raw_body, "invalid_payload", exact_numbers=True)
    expected_cik = COMPANY_CIKS[company]
    # Filer validation: the payload must belong to the company the item names.
    if _payload_cik(payload) != expected_cik:
        raise _Rejected("wrong_filer")
    required_key = "facts" if dataset == "companyfacts" else "filings"
    if not isinstance(payload.get(required_key), Mapping):
        raise _Rejected("invalid_payload")
    parsed = (
        _parse_companyfacts(payload, expected_cik)
        if dataset == "companyfacts"
        else _parse_submissions(payload, expected_cik)
    )
    verified = VerifiedReceiptRecord(
        verified_receipt_id=_digest("verified_receipt", receipt_key, receipt_version),
        dataset=dataset,
        cik=expected_cik,
        run_id=run_id,
        item_id=item_id,
        attempt_id=attempt_id,
        receipt_key=receipt_key,
        receipt_version_id=receipt_version,
        outcome_key=outcome_key,
        outcome_version_id=outcome_version,
        raw_key=raw_key,
        raw_version_id=raw_version,
        raw_sha256=outcome_sha,
        raw_size_bytes=outcome_size,
        http_status=http_status,
        retrieved_at=retrieved_at.astimezone(UTC),
    )
    return _Prepared(receipt=verified, parsed=parsed)


def _is_missing_probe(work: WorkReference) -> bool:
    return (work.outcome_key, work.outcome_version_id) == (
        MISSING_OUTCOME_KEY,
        MISSING_OUTCOME_VERSION,
    )


def _attempt_id(work: WorkReference) -> str:
    if work.outcome_key is not None and work.outcome_version_id is not None:
        return _digest(
            "attempt", "outcome", work.outcome_key, work.outcome_version_id, NORMALIZER_REVISION
        )
    return _digest("attempt", "reference", work.reference_fingerprint, NORMALIZER_REVISION)


def _attempt(
    work: WorkReference,
    code: ResultCode,
    recorded_at: datetime,
    *,
    receipt: VerifiedReceiptRecord | None = None,
    parsed: _ParsedPayload | None = None,
) -> AttemptRecord:
    has_outcome = work.outcome_key is not None and work.outcome_version_id is not None
    return AttemptRecord(
        normalization_attempt_id=_attempt_id(work),
        origin=work.origin,
        outcome_key=work.outcome_key if has_outcome else None,
        outcome_version_id=work.outcome_version_id if has_outcome else None,
        reference_fingerprint=None if has_outcome else work.reference_fingerprint,
        verified_receipt_id=None if receipt is None else receipt.verified_receipt_id,
        result_code=code,
        facts_seen=0 if parsed is None else parsed.facts_seen,
        facts_withheld=0 if parsed is None else parsed.facts_withheld,
        disclosures_seen=0 if parsed is None else parsed.disclosures_seen,
        recorded_at=recorded_at,
        normalizer_revision=NORMALIZER_REVISION,
    )


def _log_outcome(
    outcome: NormalizationOutcome, receive_count: int | None, replay_id: str | None
) -> None:
    context: dict[str, object] = {
        "work_log_id": outcome.work_log_id,
        "origin": outcome.origin.value,
        "duration_ms": outcome.duration_ms,
    }
    if outcome.company is not None:
        context["company"] = outcome.company
    if outcome.dataset is not None:
        context["dataset"] = outcome.dataset
    if receive_count is not None:
        context["receive_count"] = receive_count
    # Hash the caller-controlled identifier before logging, even when it looks like a UUID.
    if replay_id is not None and replay_id.isascii():
        context["replay_log_id"] = run_log_id(replay_id)
    if outcome.code is ResultCode.RETRYABLE_FAILURE:
        logger.error(
            "sec_normalization_retryable_failure",
            extra=safe_error_context(outcome.reason or "processing_failed", **context),
        )
        return
    counts = {
        "facts_seen": outcome.facts_seen,
        "facts_committed": outcome.facts_written,
        "facts_withheld": outcome.facts_withheld,
        "disclosures_seen": outcome.disclosures_seen,
    }
    if outcome.code is ResultCode.REJECTED:
        logger.warning(
            "sec_normalization_rejected",
            extra=safe_error_context(outcome.reason or "processing_failed", **context, **counts),
        )
    elif outcome.code is ResultCode.WITHHELD:
        logger.info(
            "sec_normalization_withheld",
            extra=safe_error_context("withheld_observations", **context, **counts),
        )
    else:
        logger.info("sec_normalization_completed", extra={**context, **counts})


def _work_identity(
    work: WorkReference,
) -> tuple[tuple[str, str, str] | None, Company | None, Dataset | None]:
    if work.outcome_key is None or work.outcome_version_id is None:
        return None, None, None
    match = _OUTCOME_KEY.fullmatch(work.outcome_key)
    if match is None:
        return None, None, None
    item_id = match.group("item")
    try:
        company, dataset = parse_item_id(item_id)
    except ValueError:
        return None, None, None
    return (match.group("run"), item_id, match.group("attempt")), company, dataset


def _persist(writer: NormalizationWriter, batch: NormalizationBatch) -> WriteResult:
    try:
        return writer.write(batch)
    except (WriteUnavailableError, WriteFailureError) as exc:
        raise _Retry("dependency_unavailable") from exc


def normalize_work(
    work: WorkReference,
    *,
    s3: S3Store,
    bucket_name: str,
    writer: NormalizationWriter,
    clock: Callable[[], datetime],
    receive_count: int | None = None,
) -> NormalizationOutcome:
    """
    Normalize one outcome reference and classify the result for SQS acknowledgment.

    param: work: The exact outcome key and version to normalize.
    param: s3: Read access to the approved evidence bucket; nothing is written to it.
    param: bucket_name: The approved evidence bucket name.
    param: writer: Atomic per-receipt persistence for facts, disclosures and the attempt.
    param: clock: Source of the aware UTC recording time (operational metadata only).
    param: receive_count: SQS receive count, included in outcome diagnostics.
    return: A completed, withheld, rejected or retryable outcome. Unexpected exceptions are
        not caught here so the caller fails the message instead of pretending success.
    """
    started = time.perf_counter()
    recorded_at = clock()
    if recorded_at.tzinfo is None or recorded_at.utcoffset() is None:
        raise ValueError("clock must return a timezone-aware datetime")
    recorded_at = recorded_at.astimezone(UTC)

    key_parts, company, dataset = _work_identity(work)

    def finish(outcome: NormalizationOutcome) -> NormalizationOutcome:
        _log_outcome(outcome, receive_count, work.replay_correlation_id)
        return outcome

    def elapsed_ms() -> int:
        return int((time.perf_counter() - started) * 1000)

    def retryable(reason: str) -> NormalizationOutcome:
        return finish(
            NormalizationOutcome(
                code=ResultCode.RETRYABLE_FAILURE,
                reason=reason,
                work_log_id=work.reference_fingerprint,
                company=company,
                dataset=dataset,
                origin=work.origin,
                duration_ms=elapsed_ms(),
            )
        )

    def reject(reason: str) -> NormalizationOutcome:
        # Only a canonical, shape-validated reference may be stored verbatim; anything else is
        # recorded by fingerprint so untrusted text never reaches the database.
        recordable = (
            work
            if key_parts is not None and not _is_missing_probe(work)
            else replace(work, outcome_key=None, outcome_version_id=None)
        )
        # Durable rejection is operational evidence, never a fact; if it cannot be recorded
        # the message is retried rather than acknowledged without a trace.
        try:
            _persist(
                writer,
                NormalizationBatch(
                    receipt=None,
                    facts=(),
                    disclosures=(),
                    attempt=_attempt(recordable, ResultCode.REJECTED, recorded_at),
                ),
            )
        except _Retry as retry:
            return retryable(retry.reason)
        return finish(
            NormalizationOutcome(
                code=ResultCode.REJECTED,
                reason=reason,
                work_log_id=work.reference_fingerprint,
                company=company,
                dataset=dataset,
                origin=work.origin,
                duration_ms=elapsed_ms(),
            )
        )

    if key_parts is None or company is None or dataset is None:
        return reject("invalid_reference")

    try:
        prepared = _prepare(
            work,
            key_parts,
            company,
            dataset,
            s3=s3,
            bucket_name=bucket_name,
        )
    except _Rejected as rejection:
        return reject(rejection.reason)
    except _Retry as retry:
        return retryable(retry.reason)

    parsed = prepared.parsed
    code = ResultCode.WITHHELD if parsed.facts_withheld else ResultCode.COMPLETED
    # Sorted identities give concurrent deliveries one lock order, so overlapping inserts wait
    # for each other instead of deadlocking.
    batch = NormalizationBatch(
        receipt=prepared.receipt,
        facts=tuple(sorted(parsed.facts, key=lambda fact: fact.fact_version_id)),
        disclosures=tuple(sorted(parsed.disclosures, key=lambda d: d.disclosure_assertion_id)),
        attempt=_attempt(work, code, recorded_at, receipt=prepared.receipt, parsed=parsed),
    )
    try:
        result = _persist(writer, batch)
    except _Retry as retry:
        return retryable(retry.reason)
    return finish(
        NormalizationOutcome(
            code=code,
            reason="withheld_observations" if code is ResultCode.WITHHELD else None,
            work_log_id=work.reference_fingerprint,
            company=company,
            dataset=dataset,
            origin=work.origin,
            facts_seen=parsed.facts_seen,
            facts_written=result.facts_written,
            facts_withheld=parsed.facts_withheld,
            disclosures_seen=parsed.disclosures_seen,
            duration_ms=elapsed_ms(),
        )
    )
