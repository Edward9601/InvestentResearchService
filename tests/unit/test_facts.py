from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from importlib import import_module
from types import ModuleType

import pytest


@pytest.fixture(scope="module")
def facts() -> ModuleType:
    """Load the T008 module at test setup so the rest of the suite can still collect."""
    return import_module("research_engine.normalization.facts")


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _observation(
    facts: ModuleType,
    *,
    amount: str = "100",
    accession: str = "0000002488-26-000001",
    public_date: date = date(2026, 3, 7),
    public_at: datetime | None = None,
    value_retrieved: str = "2026-03-07T20:00:00Z",
    disclosure_retrieved: str = "2026-03-07T21:00:00Z",
    disclosure_version: str = "receipt-disclosure",
    valid_end: date = date(2025, 12, 31),
) -> tuple[object, object]:
    key = facts.FactKey(
        provider="sec_edgar",
        cik="0000002488",
        taxonomy="us-gaap",
        concept="Assets",
        unit="USD",
        valid_kind="instant",
        valid_start=None,
        valid_end=valid_end,
    )

    def evidence(label: str, dataset: str, retrieved_at: str) -> object:
        return facts.EvidenceReference(
            provider="sec_edgar",
            dataset=dataset,
            accession=accession,
            retrieved_at=_utc(retrieved_at),
            receipt_key=f"receipts/{label}/{accession}.json",
            receipt_version_id=disclosure_version if label == "disclosure" else "receipt-value",
            raw_key=f"raw/{label}/{accession}.json",
            raw_version_id=f"raw-{label}",
            sha256="a" * 64,
            size_bytes=1024,
        )

    value = facts.ReportedFactVersion(
        key=key,
        accession=accession,
        amount=Decimal(amount),
        evidence=evidence("value", "companyfacts", value_retrieved),
    )
    disclosure = facts.DisclosureAssertion(
        provider="sec_edgar",
        cik="0000002488",
        accession=accession,
        public_date=public_date,
        public_at=public_at,
        evidence=evidence("disclosure", "submissions", disclosure_retrieved),
    )
    return value, disclosure


@pytest.mark.parametrize(
    ("as_of", "expected_cutoff", "hours"),
    [
        (date(2026, 3, 8), "2026-03-09T04:00:00Z", 23),
        (date(2026, 11, 1), "2026-11-02T05:00:00Z", 25),
    ],
)
def test_cutoff_is_next_eastern_midnight_across_dst(
    facts: ModuleType, as_of: date, expected_cutoff: str, hours: int
) -> None:
    cutoff = facts.as_of_cutoff(as_of)
    assert cutoff == _utc(expected_cutoff)
    assert cutoff.utcoffset() == timedelta(0)
    assert cutoff - facts.as_of_cutoff(as_of - timedelta(days=1)) == timedelta(hours=hours)


@pytest.mark.parametrize("late_source", ["value", "disclosure", "public"])
def test_evidence_at_next_midnight_cannot_supersede_an_eligible_original(
    facts: ModuleType, late_source: str
) -> None:
    at_cutoff = "2026-03-09T04:00:00Z"
    before_cutoff = "2026-03-09T03:59:59.999999Z"
    original, original_proof = _observation(facts)
    revised, revised_proof = _observation(
        facts,
        amount="125",
        accession="0000002488-26-000002",
        public_date=date(2026, 3, 9 if late_source == "public" else 8),
        public_at=_utc(at_cutoff) if late_source == "public" else None,
        value_retrieved=at_cutoff if late_source == "value" else before_cutoff,
        disclosure_retrieved=at_cutoff if late_source == "disclosure" else before_cutoff,
    )

    versions = (revised, original)
    proofs = (revised_proof, original_proof)
    (early,) = facts.resolve_facts(versions, proofs, as_of=date(2026, 3, 8))
    (late,) = facts.resolve_facts(versions, proofs, as_of=date(2026, 3, 9))
    assert isinstance(early, facts.ResolvedFact)
    assert isinstance(late, facts.ResolvedFact)
    assert (early.amount, late.amount) == (Decimal("100"), Decimal("125"))
    assert late.known_at == _utc(before_cutoff if late_source == "public" else at_cutoff)


def test_date_only_disclosure_and_archive_on_same_eastern_day_are_eligible(
    facts: ModuleType,
) -> None:
    timestamp = "2026-11-02T04:59:59.999999Z"
    value, disclosure = _observation(
        facts,
        amount="9007199254740993.1234567890123456789",
        public_date=date(2026, 11, 1),
        value_retrieved=timestamp,
        disclosure_retrieved=timestamp,
    )
    (item,) = facts.resolve_facts((value,), (disclosure,), as_of=date(2026, 11, 1))
    assert isinstance(item, facts.ResolvedFact)
    assert isinstance(item.amount, Decimal)
    assert facts.format_amount(item.amount) == "9007199254740993.1234567890123456789"
    assert item.public_at is None
    assert item.known_at == _utc(timestamp)


def test_late_contradictory_proof_does_not_change_an_earlier_snapshot(facts: ModuleType) -> None:
    value, original = _observation(facts)
    _, contradiction = _observation(
        facts,
        public_date=date(2026, 3, 6),
        disclosure_retrieved="2026-03-09T04:00:00Z",
        disclosure_version="receipt-disclosure-late",
    )
    proofs = (contradiction, original)

    (early,) = facts.resolve_facts((value,), proofs, as_of=date(2026, 3, 8))
    assert isinstance(early, facts.ResolvedFact)
    assert early.amount == Decimal("100")
    (late,) = facts.resolve_facts((value,), proofs, as_of=date(2026, 3, 9))
    assert isinstance(late, facts.FactConflict)
    assert late.code == "contradictory_disclosure"


def test_unordered_same_day_filings_stay_conflicted_inside_inclusive_period_range(
    facts: ModuleType,
) -> None:
    start, end = date(2025, 12, 30), date(2025, 12, 31)
    original, proof = _observation(facts)
    rival, rival_proof = _observation(
        facts,
        amount="125",
        accession="0000002488-26-000002",
        public_at=_utc("2026-03-07T18:00:00Z"),
        value_retrieved="2026-03-07T22:00:00Z",
    )
    zero, lower_proof = _observation(facts, amount="0", valid_end=start)
    outside, outside_proof = _observation(facts, valid_end=date(2025, 12, 29))
    kwargs = {"as_of": date(2026, 3, 7), "period_from": start, "period_to": end}
    resolved = facts.resolve_facts(
        (original, rival, zero, outside), (proof, rival_proof, lower_proof, outside_proof), **kwargs
    )

    by_end = {item.key.valid_end: item for item in resolved}
    assert set(by_end) == {start, end}
    assert isinstance(by_end[start], facts.ResolvedFact)
    assert facts.format_amount(by_end[start].amount) == "0"
    assert isinstance(by_end[end], facts.FactConflict)
    assert by_end[end].code == "unresolved_version_order"
