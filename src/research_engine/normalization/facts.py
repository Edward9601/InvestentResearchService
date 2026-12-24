"""Resolve immutable SEC fact and disclosure evidence at a point-in-time cutoff."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

_EASTERN = ZoneInfo("America/New_York")


class ReadUnavailableError(RuntimeError):
    """Raised when a bounded transient database read failure prevents a lookup."""


class ReadFailureError(RuntimeError):
    """Raised when an unexpected database read failure prevents a lookup."""


@dataclass(frozen=True)
class FactKey:
    """Natural key for one reported fact concept, unit, and valid-time period."""

    provider: str
    cik: str
    taxonomy: str
    concept: str
    unit: str
    valid_kind: str
    valid_start: date | None
    valid_end: date


@dataclass(frozen=True)
class EvidenceReference:
    """Immutable pointer to the receipt and exact raw object version supporting evidence."""

    provider: str
    dataset: str
    accession: str
    retrieved_at: datetime
    receipt_key: str
    receipt_version_id: str
    raw_key: str
    raw_version_id: str
    sha256: str
    size_bytes: int
    verified_receipt_id: str = ""

    def __post_init__(self) -> None:
        if self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
            raise ValueError("evidence retrieval time must be timezone-aware")
        if self.size_bytes < 0:
            raise ValueError("evidence size cannot be negative")


@dataclass(frozen=True)
class ReportedFactVersion:
    """One exact SEC-reported numeric value with its immutable value receipt."""

    key: FactKey
    accession: str
    amount: Decimal
    evidence: EvidenceReference

    def __post_init__(self) -> None:
        if not isinstance(self.amount, Decimal) or not self.amount.is_finite():
            raise ValueError("reported amount must be a finite Decimal")


@dataclass(frozen=True)
class DisclosureAssertion:
    """Retained SEC evidence for a filing's public date and optional exact timestamp."""

    provider: str
    cik: str
    accession: str
    public_date: date
    public_at: datetime | None
    evidence: EvidenceReference

    def __post_init__(self) -> None:
        if self.public_at is not None:
            if self.public_at.tzinfo is None or self.public_at.utcoffset() is None:
                raise ValueError("public availability timestamp must be timezone-aware")
            if self.public_at.astimezone(_EASTERN).date() != self.public_date:
                raise ValueError("public timestamp must fall on its asserted Eastern date")


@dataclass(frozen=True)
class ResolvedFact:
    """A fact version selected with its earliest sufficient eligible evidence pair."""

    key: FactKey
    accession: str
    amount: Decimal
    known_at: datetime
    public_date: date
    public_at: datetime | None
    value_evidence: EvidenceReference
    disclosure_evidence: EvidenceReference
    exact_time_evidence: EvidenceReference | None = None


@dataclass(frozen=True)
class FactConflict:
    """A natural fact key whose eligible filings cannot be reliably ordered."""

    key: FactKey
    code: str


type FactResult = ResolvedFact | FactConflict


@dataclass(frozen=True)
class FactPage:
    """One canonical page of fully resolved facts and conflicts."""

    items: tuple[FactResult, ...]
    next_key: FactKey | None


@dataclass(frozen=True)
class FactQuery:
    """Validated request inputs for the read adapter."""

    company: str
    cik: str
    as_of: date
    period_from: date | None
    period_to: date | None
    limit: int
    after_key: FactKey | None = None


@dataclass(frozen=True)
class _Candidate:
    fact: ReportedFactVersion
    disclosure: DisclosureAssertion
    known_at: datetime
    exact_time_evidence: EvidenceReference | None


def as_of_cutoff(as_of: date) -> datetime:
    """Return the exclusive UTC instant at the next midnight in New York."""
    next_day = as_of + timedelta(days=1)
    return datetime.combine(next_day, time.min, tzinfo=_EASTERN).astimezone(UTC)


def format_amount(amount: Decimal) -> str:
    """Format an exact decimal without converting it to binary floating point."""
    return format(amount, "f")


def canonical_key(key: FactKey) -> tuple[str, ...]:
    """Return a stable lexical ordering for natural keys, including nullable starts."""
    return (
        key.provider,
        key.cik,
        key.taxonomy,
        key.concept,
        key.unit,
        key.valid_kind,
        "" if key.valid_start is None else key.valid_start.isoformat(),
        key.valid_end.isoformat(),
    )


def _evidence_identity(reference: EvidenceReference) -> tuple[str, str, str]:
    return (
        reference.verified_receipt_id,
        reference.receipt_key,
        reference.receipt_version_id,
    )


def _receipt_order(reference: EvidenceReference) -> tuple[datetime, tuple[str, str, str]]:
    return reference.retrieved_at.astimezone(UTC), _evidence_identity(reference)


def _eligible_disclosures(
    disclosures: tuple[DisclosureAssertion, ...],
    *,
    as_of: date,
    cutoff: datetime,
) -> dict[tuple[str, str, str], tuple[DisclosureAssertion, ...]]:
    eligible: dict[tuple[str, str, str], list[DisclosureAssertion]] = defaultdict(list)
    for assertion in disclosures:
        # Public availability and archive knowledge are independent required cutoffs.
        if assertion.evidence.retrieved_at.astimezone(UTC) >= cutoff:
            continue
        if assertion.public_at is None:
            if assertion.public_date > as_of:
                continue
        elif assertion.public_at.astimezone(UTC) >= cutoff:
            continue
        eligible[(assertion.provider, assertion.cik, assertion.accession)].append(assertion)
    return {
        key: tuple(sorted(assertions, key=lambda item: _receipt_order(item.evidence)))
        for key, assertions in eligible.items()
    }


def _contradictory(assertions: tuple[DisclosureAssertion, ...]) -> bool:
    public_dates = {assertion.public_date for assertion in assertions}
    exact_times = {
        assertion.public_at.astimezone(UTC)
        for assertion in assertions
        if assertion.public_at is not None
    }
    return len(public_dates) > 1 or len(exact_times) > 1


def _strictly_precedes(left: _Candidate, right: _Candidate) -> bool:
    """Return whether right has reliably later public evidence than left."""
    if right.disclosure.public_date != left.disclosure.public_date:
        return right.disclosure.public_date > left.disclosure.public_date
    left_at = left.disclosure.public_at
    right_at = right.disclosure.public_at
    return (
        left_at is not None
        and right_at is not None
        and right_at.astimezone(UTC) > left_at.astimezone(UTC)
    )


def _candidate_order(candidate: _Candidate) -> tuple[object, ...]:
    return (
        candidate.known_at,
        candidate.fact.evidence.retrieved_at.astimezone(UTC),
        candidate.disclosure.evidence.retrieved_at.astimezone(UTC),
        _evidence_identity(candidate.fact.evidence),
        _evidence_identity(candidate.disclosure.evidence),
        candidate.fact.accession,
        format_amount(candidate.fact.amount),
    )


def _version_candidates(
    version: ReportedFactVersion,
    proof_set: tuple[DisclosureAssertion, ...],
) -> list[_Candidate]:
    """Pair one knowable fact version with each eligible disclosure proof for its filing."""
    value_evidence = version.evidence
    exact_assertions = tuple(assertion for assertion in proof_set if assertion.public_at)
    exact_time_evidence = exact_assertions[0].evidence if exact_assertions else None
    candidates: list[_Candidate] = []
    for assertion in proof_set:
        # A fact is known only once both its value and its disclosure receipts exist.
        known_at = max(
            value_evidence.retrieved_at.astimezone(UTC),
            assertion.evidence.retrieved_at.astimezone(UTC),
        )
        # Cite the exact-time receipt separately only when it is not this disclosure proof.
        extra_exact = (
            exact_time_evidence
            if exact_time_evidence is not None
            and _evidence_identity(exact_time_evidence) != _evidence_identity(assertion.evidence)
            else None
        )
        candidates.append(_Candidate(version, assertion, known_at, extra_exact))
    return candidates


def _collect_candidates(
    versions: tuple[ReportedFactVersion, ...] | list[ReportedFactVersion],
    eligible: dict[tuple[str, str, str], tuple[DisclosureAssertion, ...]],
    cutoff: datetime,
) -> tuple[dict[FactKey, list[_Candidate]], set[FactKey]]:
    """Group knowable fact versions by key and separate keys with contradictory proofs."""
    grouped: dict[FactKey, list[_Candidate]] = defaultdict(list)
    contradictory_keys: set[FactKey] = set()
    for version in versions:
        # A value receipt retrieved at or after the cutoff was not knowable as of the request.
        if version.evidence.retrieved_at.astimezone(UTC) >= cutoff:
            continue
        proof_set = eligible.get((version.key.provider, version.key.cik, version.accession), ())
        if not proof_set:
            continue
        if _contradictory(proof_set):
            contradictory_keys.add(version.key)
            continue
        grouped[version.key].extend(_version_candidates(version, proof_set))
    return grouped, contradictory_keys


def _resolve_candidates(
    key: FactKey,
    candidates: list[_Candidate],
    eligible: dict[tuple[str, str, str], tuple[DisclosureAssertion, ...]],
) -> FactResult:
    """Resolve one key to its latest reliably ordered value, or a conflict if those disagree."""
    maximal = [
        candidate
        for candidate in candidates
        if not any(
            _strictly_precedes(candidate, other) for other in candidates if other is not candidate
        )
    ]
    maximal.sort(key=_candidate_order)
    if len({candidate.fact.amount for candidate in maximal}) > 1:
        return FactConflict(key=key, code="unresolved_version_order")

    # Equivalent maximal reports use a reproducible representative, not a time claim.
    selected = min(
        maximal,
        key=lambda candidate: (
            candidate.fact.accession,
            _candidate_order(candidate),
        ),
    )
    return ResolvedFact(
        key=key,
        accession=selected.fact.accession,
        amount=selected.fact.amount,
        known_at=selected.known_at,
        public_date=selected.disclosure.public_date,
        public_at=(
            next(
                (
                    item.public_at
                    for item in eligible[
                        (
                            selected.disclosure.provider,
                            selected.disclosure.cik,
                            selected.disclosure.accession,
                        )
                    ]
                    if item.public_at is not None
                ),
                None,
            )
        ),
        value_evidence=selected.fact.evidence,
        disclosure_evidence=selected.disclosure.evidence,
        exact_time_evidence=selected.exact_time_evidence,
    )


def resolve_facts(
    versions: tuple[ReportedFactVersion, ...] | list[ReportedFactVersion],
    disclosures: tuple[DisclosureAssertion, ...] | list[DisclosureAssertion],
    *,
    as_of: date,
    period_from: date | None = None,
    period_to: date | None = None,
) -> tuple[FactResult, ...]:
    """
    Resolve eligible fact versions and conflicts, then apply inclusive period bounds.
    param: versions: The reported fact versions to resolve.
    param: disclosures: The disclosure assertions to consider.
    param: as_of: The cutoff date for eligibility.
    param: period_from: The start of the inclusive period range.
    param: period_to: The end of the inclusive period range.
    returns: A tuple of resolved fact results, including conflicts and eligible facts
        within the specified period.
    """
    if period_from is not None and period_to is not None and period_from > period_to:
        raise ValueError("period_from cannot be after period_to")

    cutoff = as_of_cutoff(as_of)
    eligible = _eligible_disclosures(tuple(disclosures), as_of=as_of, cutoff=cutoff)
    grouped, contradictory_keys = _collect_candidates(versions, eligible, cutoff)

    results: list[FactResult] = []
    for key in set(grouped) | contradictory_keys:
        candidates = grouped.get(key, [])
        if key in contradictory_keys:
            results.append(FactConflict(key=key, code="contradictory_disclosure"))
            continue
        if not candidates:
            continue
        results.append(_resolve_candidates(key, candidates, eligible))

    # Range selection follows conflict resolution so it cannot hide version disagreements.
    results = [
        item
        for item in results
        if (period_from is None or item.key.valid_end >= period_from)
        and (period_to is None or item.key.valid_end <= period_to)
    ]
    return tuple(sorted(results, key=lambda item: canonical_key(item.key)))
