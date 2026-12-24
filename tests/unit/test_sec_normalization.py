from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote_plus

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from research_engine.core.config import Settings
from research_engine.core.logging import run_log_id
from research_engine.handlers.sec_normalize import process_sqs_handler
from research_engine.normalization.sec_normalization import (
    MISSING_OUTCOME_KEY,
    MISSING_OUTCOME_VERSION,
    NORMALIZER_REVISION,
    NormalizationOrigin,
    NormalizationOutcome,
    ResultCode,
    WorkReference,
    WriteFailureError,
    WriteUnavailableError,
    canonical_amount,
    make_reference,
    normalize_work,
    references_from_message_body,
    replay_message_body,
)
from tests.sec_archive import (
    AMD_ACCESSION,
    AMD_CIK_TEXT,
    AMD_RESTATEMENT,
    BUCKET,
    DEFAULT_RETRIEVED_AT,
    RDDT_ACCESSION,
    ReadOnlyS3,
    RecordingWriter,
    archive_attempt,
    companyfacts_body,
    create_evidence_bucket,
    fact_entry,
    submissions_body,
)

NOW = datetime(2026, 3, 2, 9, tzinfo=UTC)


@pytest.fixture
def s3() -> Any:
    return create_evidence_bucket()


def _run(
    reference: WorkReference,
    archive: Any,
    writer: RecordingWriter,
    *,
    receive_count: int | None = None,
) -> NormalizationOutcome:
    return normalize_work(
        reference,
        s3=archive if isinstance(archive, ReadOnlyS3) else ReadOnlyS3(archive),
        bucket_name=BUCKET,
        writer=writer,
        clock=lambda: NOW,
        receive_count=receive_count,
    )


def _standard_body() -> bytes:
    return companyfacts_body(
        [
            fact_entry(val="1234567.89", start="2025-01-01", end="2025-12-31"),
            fact_entry(val="0", end="2025-12-31"),
            fact_entry(val="-5", end="2024-12-31"),
        ]
    )


def test_successful_outcome_persists_exact_facts_dates_and_pinned_lineage(s3: Any) -> None:
    reference = archive_attempt(s3, body=_standard_body())
    writer = RecordingWriter()

    outcome = _run(reference, s3, writer)

    assert outcome.code is ResultCode.COMPLETED
    assert (outcome.company, outcome.dataset) == ("AMD", "companyfacts")
    assert (outcome.facts_seen, outcome.facts_written, outcome.facts_withheld) == (3, 3, 0)
    batch = writer.batches[0]
    receipt = batch.receipt
    assert receipt is not None
    assert receipt.cik == AMD_CIK_TEXT
    assert receipt.receipt_key == "receipts/run-1/amd-companyfacts/attempt-1.json"
    assert receipt.receipt_version_id
    assert receipt.raw_version_id
    assert receipt.outcome_version_id
    assert receipt.outcome_key == reference.outcome_key
    assert receipt.raw_key == f"raw/{receipt.raw_sha256}"
    assert receipt.retrieved_at == DEFAULT_RETRIEVED_AT

    by_end = {(f.valid_kind, f.valid_end): f for f in batch.facts}
    duration = by_end[("duration", date(2025, 12, 31))]
    assert duration.amount == Decimal("1234567.89")
    assert duration.valid_start == date(2025, 1, 1)
    instant = by_end[("instant", date(2025, 12, 31))]
    assert instant.amount == Decimal(0)  # zero is a valid reported value
    assert instant.valid_start is None
    assert by_end[("instant", date(2024, 12, 31))].amount == Decimal(-5)

    # Filing dates are date-only evidence; no time of day may be invented.
    (disclosure,) = batch.disclosures
    assert disclosure.accession == AMD_ACCESSION
    assert disclosure.public_date_et == date(2026, 2, 5)
    assert disclosure.public_at_utc is None
    attempt = batch.attempt
    assert attempt.result_code is ResultCode.COMPLETED
    assert attempt.verified_receipt_id == receipt.verified_receipt_id
    assert attempt.recorded_at == NOW
    assert attempt.normalizer_revision == NORMALIZER_REVISION
    assert (attempt.outcome_key, attempt.reference_fingerprint) == (reference.outcome_key, None)


def test_equal_decimals_share_one_version_identity_and_keep_their_exact_scale(s3: Any) -> None:
    ids: set[str] = set()
    amounts: set[Decimal] = set()
    for index, text in enumerate(["0.1", "0.10", "1E-1", "1e-1"]):
        reference = archive_attempt(
            s3,
            body=companyfacts_body([fact_entry(val=text)]),
            attempt_id=f"attempt-{index}",
        )
        writer = RecordingWriter()
        _run(reference, s3, writer)
        (fact,) = writer.batches[0].facts
        ids.add(fact.fact_version_id)
        amounts.add(fact.amount)
    assert len(ids) == 1
    assert amounts == {Decimal("0.1")}  # numerically equal, never a binary float


@pytest.mark.parametrize("text", ["0", "0.0", "-0", "-0.0", "0E+5"])
def test_zero_in_any_spelling_is_one_valid_value(text: str) -> None:
    assert canonical_amount(Decimal(text)) == "0"


def test_canonical_amount_does_not_round_to_context_precision() -> None:
    digits = "1234567890123456789012345678901234.5"
    assert canonical_amount(Decimal(digits)) == digits


def test_units_and_period_boundaries_stay_distinct_fact_versions(s3: Any) -> None:
    ids: set[str] = set()
    variants = [
        companyfacts_body([fact_entry(val="5", start="2025-01-01")]),
        companyfacts_body([fact_entry(val="5", start="2025-01-02")]),
        companyfacts_body([fact_entry(val="5")]),
        companyfacts_body([fact_entry(val="5", start="2025-01-01")], unit="shares"),
        companyfacts_body([fact_entry(val="5", start="2025-01-01")], concept="Assets"),
        companyfacts_body([fact_entry(val="5", start="2025-01-01", accn=AMD_RESTATEMENT)]),
    ]
    for index, body in enumerate(variants):
        writer = RecordingWriter()
        _run(archive_attempt(s3, body=body, attempt_id=f"attempt-{index}"), s3, writer)
        ids.add(writer.batches[0].facts[0].fact_version_id)
    assert len(ids) == len(variants)


@pytest.mark.parametrize(
    "bad_value",
    [
        '"12"',
        "true",
        "null",
        "NaN",
        "Infinity",
        "-Infinity",
        "1" + "0" * 40,
        "1e99",
        "0." + "0" * 40 + "1",
    ],
)
def test_malformed_numeric_facts_are_withheld_and_never_persisted(s3: Any, bad_value: str) -> None:
    body = companyfacts_body(
        [fact_entry(val=bad_value, end="2024-12-31"), fact_entry(val="7", end="2025-12-31")]
    )
    writer = RecordingWriter()

    outcome = _run(archive_attempt(s3, body=body), s3, writer)

    assert outcome.code is ResultCode.WITHHELD
    assert outcome.reason == "withheld_observations"
    assert (outcome.facts_seen, outcome.facts_withheld, outcome.facts_written) == (2, 1, 1)
    (fact,) = writer.batches[0].facts
    assert fact.amount == Decimal(7)
    assert writer.batches[0].attempt.result_code is ResultCode.WITHHELD
    assert writer.batches[0].attempt.facts_withheld == 1


@pytest.mark.parametrize(
    "entry",
    [
        fact_entry(start="2025-12-31", end="2025-01-01"),
        fact_entry(start="2025-13-01"),
        fact_entry(end="2025-02-30"),
        fact_entry(end="12/31/2025"),
        fact_entry(accn="not-an-accession"),
        fact_entry(accn="\u0660" + AMD_ACCESSION[1:]),
        fact_entry(accn=None),
    ],
)
def test_invalid_periods_and_accessions_are_withheld_not_guessed(s3: Any, entry: str) -> None:
    writer = RecordingWriter()
    outcome = _run(archive_attempt(s3, body=companyfacts_body([entry])), s3, writer)
    assert outcome.code is ResultCode.WITHHELD
    assert writer.batches[0].facts == ()
    assert outcome.facts_withheld == 1


def test_fact_without_proven_filing_date_is_kept_but_withheld(s3: Any) -> None:
    body = companyfacts_body([fact_entry(val="9", filed=None)])
    writer = RecordingWriter()

    outcome = _run(archive_attempt(s3, body=body), s3, writer)

    # The verified value stays recorded so a later verified filing link can make it usable.
    assert outcome.code is ResultCode.WITHHELD
    assert (outcome.facts_written, outcome.facts_withheld) == (1, 1)
    assert writer.batches[0].disclosures == ()


@pytest.mark.parametrize("filed", ["2026-02-30", "02/05/2026", "2026-02-05T10:00:00Z"])
def test_unverifiable_filing_dates_do_not_prove_disclosure(s3: Any, filed: str) -> None:
    writer = RecordingWriter()
    body = companyfacts_body([fact_entry(filed=filed)])
    outcome = _run(archive_attempt(s3, body=body), s3, writer)
    assert outcome.code is ResultCode.WITHHELD
    assert writer.batches[0].disclosures == ()


def test_filing_date_on_any_entry_proves_the_whole_accession(s3: Any) -> None:
    body = companyfacts_body([fact_entry(end="2024-12-31", filed=None), fact_entry()])
    writer = RecordingWriter()
    outcome = _run(archive_attempt(s3, body=body), s3, writer)
    assert outcome.code is ResultCode.COMPLETED
    assert len(writer.batches[0].facts) == 2
    assert len(writer.batches[0].disclosures) == 1


def test_submissions_supply_date_only_disclosure_and_ignore_acceptance_time(s3: Any) -> None:
    body = submissions_body(
        [AMD_ACCESSION, AMD_RESTATEMENT],
        ["2026-02-05", "2026-03-01"],
        acceptance=["2026-02-05T21:59:59.000Z", "2026-03-01T22:30:00.000Z"],
    )
    writer = RecordingWriter()

    outcome = _run(archive_attempt(s3, body=body, item_id="amd-submissions"), s3, writer)

    assert outcome.code is ResultCode.COMPLETED
    assert outcome.dataset == "submissions"
    batch = writer.batches[0]
    assert batch.facts == ()
    assert {d.accession: d.public_date_et for d in batch.disclosures} == {
        AMD_ACCESSION: date(2026, 2, 5),
        AMD_RESTATEMENT: date(2026, 3, 1),
    }
    # acceptanceDateTime is acceptance metadata, not proof of public availability.
    assert all(d.public_at_utc is None for d in batch.disclosures)
    assert batch.receipt is not None
    assert batch.receipt.dataset == "submissions"


def test_submissions_entries_without_a_valid_accession_and_date_are_withheld(s3: Any) -> None:
    body = submissions_body([AMD_ACCESSION, "bad", AMD_RESTATEMENT], ["2026-02-05", "x", "no"])
    writer = RecordingWriter()
    outcome = _run(archive_attempt(s3, body=body, item_id="amd-submissions"), s3, writer)
    assert outcome.code is ResultCode.WITHHELD
    assert (outcome.facts_withheld, len(writer.batches[0].disclosures)) == (2, 1)


def test_submissions_with_mismatched_parallel_arrays_are_rejected(s3: Any) -> None:
    body = submissions_body([AMD_ACCESSION, AMD_RESTATEMENT], ["2026-02-05"])
    writer = RecordingWriter()
    outcome = _run(archive_attempt(s3, body=body, item_id="amd-submissions"), s3, writer)
    assert (outcome.code, outcome.reason) == (ResultCode.REJECTED, "invalid_payload")


def test_empty_archived_documents_complete_with_zero_counts(s3: Any) -> None:
    writer = RecordingWriter()
    body = json.dumps({"cik": 2488, "facts": {"us-gaap": {}}}).encode()
    outcome = _run(archive_attempt(s3, body=body), s3, writer)
    assert outcome.code is ResultCode.COMPLETED
    assert (outcome.facts_seen, outcome.facts_written) == (0, 0)


@pytest.mark.parametrize(
    ("body", "item_id", "reason"),
    [
        (companyfacts_body([fact_entry()], cik="1713445"), "amd-companyfacts", "wrong_filer"),
        (companyfacts_body([fact_entry()], cik='"garbage"'), "amd-companyfacts", "wrong_filer"),
        (submissions_body([], [], cik="0001713445"), "amd-submissions", "wrong_filer"),
        (json.dumps({"facts": {}}).encode(), "amd-companyfacts", "wrong_filer"),
        (json.dumps({"cik": 2488}).encode(), "amd-companyfacts", "invalid_payload"),
        (json.dumps({"cik": 2488, "facts": {}}).encode(), "amd-submissions", "invalid_payload"),
        (b"{not json", "amd-companyfacts", "invalid_payload"),
        (b"[1, 2]", "amd-companyfacts", "invalid_payload"),
    ],
)
def test_wrong_filer_dataset_or_payload_is_rejected_without_evidence(
    s3: Any, body: bytes, item_id: str, reason: str
) -> None:
    writer = RecordingWriter()
    outcome = _run(archive_attempt(s3, body=body, item_id=item_id), s3, writer)

    assert (outcome.code, outcome.reason) == (ResultCode.REJECTED, reason)
    batch = writer.batches[0]
    assert (batch.receipt, batch.facts, batch.disclosures) == (None, (), ())
    assert batch.attempt.result_code is ResultCode.REJECTED
    assert batch.attempt.verified_receipt_id is None


def test_rddt_items_validate_against_the_rddt_filer(s3: Any) -> None:
    body = companyfacts_body([fact_entry(accn=RDDT_ACCESSION)], cik="1713445")
    writer = RecordingWriter()
    outcome = _run(archive_attempt(s3, body=body, item_id="rddt-companyfacts"), s3, writer)
    assert (outcome.code, outcome.company) == (ResultCode.COMPLETED, "RDDT")
    assert writer.batches[0].facts[0].cik == "0001713445"


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"outcome_overrides": {"status": "failed", "reason": "http_error"}}, "source_failure"),
        ({"outcome_overrides": {"sha256": "a" * 64}}, "receipt_mismatch"),
        ({"outcome_overrides": {"size": 1}}, "receipt_mismatch"),
        ({"outcome_overrides": {"http_status": 201}}, "receipt_mismatch"),
        ({"outcome_overrides": {"sha256": "not-hex"}}, "invalid_reference"),
        ({"outcome_overrides": {"size": True}}, "invalid_reference"),
        ({"receipt_overrides": {"run_id": "other-run"}}, "receipt_mismatch"),
        ({"receipt_overrides": {"item_id": "amd-submissions"}}, "receipt_mismatch"),
        ({"receipt_overrides": {"attempt_id": "attempt-9"}}, "receipt_mismatch"),
        ({"receipt_overrides": {"raw_key": "raw/" + "b" * 64}}, "receipt_mismatch"),
        ({"receipt_overrides": {"raw_version_id": ""}}, "receipt_mismatch"),
        ({"receipt_overrides": {"retrieved_at": "2026-03-01T12:00:00"}}, "receipt_mismatch"),
        ({"receipt_overrides": {"retrieved_at": "yesterday"}}, "receipt_mismatch"),
        (
            {
                "receipt_overrides": {"http_status": 404},
                "outcome_overrides": {"http_status": 404},
            },
            "receipt_mismatch",
        ),
        ({"tamper_raw": True}, "integrity_mismatch"),
        ({"write_receipt": False}, "evidence_missing"),
    ],
)
def test_outcome_and_receipt_identity_failures_are_rejected_with_safe_reasons(
    s3: Any, options: dict[str, Any], reason: str
) -> None:
    writer = RecordingWriter()
    reference = archive_attempt(s3, body=_standard_body(), **options)

    outcome = _run(reference, s3, writer)

    assert (outcome.code, outcome.reason) == (ResultCode.REJECTED, reason)
    batch = writer.batches[0]
    # A rejection is operational evidence about the reference; it is never a fact.
    assert (batch.receipt, batch.facts, batch.disclosures) == (None, (), ())
    assert batch.attempt.outcome_key == reference.outcome_key
    assert batch.attempt.reference_fingerprint is None


def test_a_receipt_pointing_at_a_missing_raw_version_is_rejected(s3: Any) -> None:
    reference = archive_attempt(
        s3, body=_standard_body(), receipt_overrides={"raw_version_id": "no-such-version"}
    )
    writer = RecordingWriter()
    outcome = _run(reference, s3, writer)
    assert outcome.code is ResultCode.REJECTED
    assert outcome.reason in {"evidence_missing", "invalid_reference"}


@pytest.mark.parametrize(
    "key",
    [
        "outcomes/run-1/msft-companyfacts/attempt-1.json",  # not an admitted company item
        "outcomes/run-1/amd-companyfacts/attempt-1.json.extra",
        "outcomes/run-1/amd-companyfacts/nested/attempt-1.json",
        "receipts/run-1/amd-companyfacts/attempt-1.json",  # wrong prefix: not an outcome
        "outcomes/../amd-companyfacts/attempt-1.json",
        "raw/" + "a" * 64,
    ],
)
def test_references_that_are_not_canonical_outcome_paths_are_recorded_as_rejected(
    s3: Any, key: str
) -> None:
    writer = RecordingWriter()
    archive = ReadOnlyS3(s3)

    outcome = _run(make_reference(NormalizationOrigin.LIVE, key, "v1"), archive, writer)

    assert (outcome.code, outcome.reason) == (ResultCode.REJECTED, "invalid_reference")
    assert archive.reads == []  # nothing is fetched for a reference that cannot be trusted
    attempt = writer.batches[0].attempt
    assert (attempt.outcome_key, attempt.outcome_version_id) == (None, None)
    assert (
        attempt.reference_fingerprint
        == make_reference(NormalizationOrigin.LIVE, key, "v1").reference_fingerprint
    )


def test_a_reference_without_an_object_version_is_rejected_by_fingerprint(s3: Any) -> None:
    writer = RecordingWriter()
    reference = make_reference(
        NormalizationOrigin.LIVE, "outcomes/run-1/amd-companyfacts/attempt-1.json", None
    )
    outcome = _run(reference, s3, writer)
    assert (outcome.code, outcome.reason) == (ResultCode.REJECTED, "invalid_reference")
    assert writer.batches[0].attempt.reference_fingerprint == reference.reference_fingerprint


def test_duplicate_delivery_is_a_no_op_with_identical_identities(s3: Any) -> None:
    reference = archive_attempt(s3, body=_standard_body())
    writer = RecordingWriter()

    first = _run(reference, s3, writer)
    second = _run(reference, s3, writer)

    assert (first.facts_written, second.facts_written) == (3, 0)
    assert second.code is ResultCode.COMPLETED
    one, two = writer.batches
    assert one.facts == two.facts
    assert one.disclosures == two.disclosures
    assert one.attempt.normalization_attempt_id == two.attempt.normalization_attempt_id
    assert one.receipt == two.receipt


def test_distinct_receipts_of_identical_facts_share_versions_but_keep_their_own_lineage(
    s3: Any,
) -> None:
    body = _standard_body()
    first = archive_attempt(s3, body=body, attempt_id="attempt-1")
    later = archive_attempt(
        s3,
        body=body,
        attempt_id="attempt-2",
        retrieved_at=datetime(2026, 3, 5, tzinfo=UTC),
    )
    writer = RecordingWriter()

    _run(first, s3, writer)
    outcome = _run(later, s3, writer)

    one, two = writer.batches
    assert {f.fact_version_id for f in one.facts} == {f.fact_version_id for f in two.facts}
    assert one.receipt is not None
    assert two.receipt is not None
    assert one.receipt.verified_receipt_id != two.receipt.verified_receipt_id
    assert one.receipt.retrieved_at < two.receipt.retrieved_at
    assert outcome.facts_written == 0  # no new version, but a distinct receipt link follows


def _lineage(writer: RecordingWriter) -> tuple[set[str], set[str], set[tuple[str, str]]]:
    versions: set[str] = set()
    receipts: set[str] = set()
    links: set[tuple[str, str]] = set()
    for batch in writer.batches:
        if batch.receipt is None:
            continue
        receipts.add(batch.receipt.verified_receipt_id)
        for fact in batch.facts:
            versions.add(fact.fact_version_id)
            links.add((fact.fact_version_id, batch.receipt.verified_receipt_id))
    return versions, receipts, links


def test_forward_and_reversed_receipt_order_produce_identical_evidence(s3: Any) -> None:
    original = archive_attempt(
        s3,
        body=companyfacts_body([fact_entry(val="100")]),
        attempt_id="attempt-1",
    )
    restated = archive_attempt(
        s3,
        body=companyfacts_body(
            [fact_entry(val="100"), fact_entry(val="105", accn=AMD_RESTATEMENT, filed="2026-03-01")]
        ),
        attempt_id="attempt-2",
        retrieved_at=datetime(2026, 3, 6, tzinfo=UTC),
    )
    forward, backward = RecordingWriter(), RecordingWriter()

    for reference in (original, restated):
        _run(reference, s3, forward)
    for reference in (restated, original):
        _run(reference, s3, backward)

    assert _lineage(forward) == _lineage(backward)


def test_clock_must_be_timezone_aware(s3: Any) -> None:
    reference = archive_attempt(s3, body=_standard_body())
    with pytest.raises(ValueError, match="timezone-aware"):
        normalize_work(
            reference,
            s3=ReadOnlyS3(s3),
            bucket_name=BUCKET,
            writer=RecordingWriter(),
            clock=lambda: datetime(2026, 3, 2),
        )


def _client_error(code: str, message: str = "provider detail") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "GetObject")


@pytest.mark.parametrize("prefix", ["outcomes/", "receipts/", "raw/"])
@pytest.mark.parametrize(
    "fault",
    [
        _client_error("SlowDown"),
        _client_error("InternalError"),
        _client_error("AccessDenied"),  # S3 also answers 403 for some missing keys
        EndpointConnectionError(endpoint_url="https://s3.example.test"),
    ],
    ids=["throttled", "server-error", "access-denied", "connection"],
)
def test_transient_archive_failures_are_retryable_and_record_nothing(
    s3: Any, prefix: str, fault: Exception
) -> None:
    reference = archive_attempt(s3, body=_standard_body())
    writer = RecordingWriter()

    outcome = _run(reference, ReadOnlyS3(s3, {prefix: fault}), writer, receive_count=2)

    assert outcome.code is ResultCode.RETRYABLE_FAILURE
    assert outcome.reason == "dependency_unavailable"
    # A retry must stay re-recordable, so no attempt (which is unique per outcome) is stored.
    assert writer.batches == []


@pytest.mark.parametrize("error", [WriteUnavailableError("down"), WriteFailureError("bad")])
def test_writer_failures_are_retryable(s3: Any, error: Exception) -> None:
    writer = RecordingWriter()
    writer.error = error
    outcome = _run(archive_attempt(s3, body=_standard_body()), s3, writer)
    assert (outcome.code, outcome.reason) == (
        ResultCode.RETRYABLE_FAILURE,
        "dependency_unavailable",
    )


def test_a_rejection_that_cannot_be_recorded_is_retried_not_acknowledged(s3: Any) -> None:
    writer = RecordingWriter()
    writer.error = WriteUnavailableError("down")
    reference = archive_attempt(s3, body=_standard_body(), outcome_overrides={"status": "failed"})
    assert _run(reference, s3, writer).code is ResultCode.RETRYABLE_FAILURE


def test_unexpected_exceptions_propagate_instead_of_being_classified(s3: Any) -> None:
    writer = RecordingWriter()
    writer.error = RuntimeError("unexpected")
    with pytest.raises(RuntimeError, match="unexpected"):
        _run(archive_attempt(s3, body=_standard_body()), s3, writer)


def _notification(key: str, version: str | None, bucket: str = BUCKET) -> dict[str, Any]:
    object_ref: dict[str, str] = {"key": quote_plus(key)}
    if version is not None:
        object_ref["versionId"] = version
    return {
        "eventSource": "aws:s3",
        "eventName": "ObjectCreated:Put",
        "s3": {"bucket": {"name": bucket}, "object": object_ref},
    }


def test_s3_notifications_are_decoded_once_and_keep_their_object_version() -> None:
    key = "outcomes/slot-2026-12-11T12:00:00Z/amd-companyfacts/a+b.json"
    body = json.dumps({"Records": [_notification(key, "v-123")]})

    (reference,) = references_from_message_body(body, expected_bucket=BUCKET)

    assert reference.outcome_key == key
    assert reference.outcome_version_id == "v-123"
    assert reference.origin is NormalizationOrigin.LIVE


def test_s3_test_events_produce_no_work() -> None:
    body = json.dumps({"Service": "Amazon S3", "Event": "s3:TestEvent"})
    assert references_from_message_body(body, expected_bucket=BUCKET) == []


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "[]",
        json.dumps({"Records": []}),
        json.dumps({"Records": ["x"]}),
        json.dumps(
            {"Records": [_notification("outcomes/r/amd-companyfacts/a.json", "v", "other")]}
        ),
        json.dumps({"Records": [{"s3": {"bucket": {"name": BUCKET}}}]}),
        json.dumps({"schema_version": 2, "outcome_key": "k", "outcome_version_id": "v"}),
        json.dumps({"schema_version": 1, "outcome_key": "", "outcome_version_id": "v"}),
        None,
    ],
)
def test_unusable_messages_become_a_single_key_less_reference(body: object) -> None:
    (reference,) = references_from_message_body(body, expected_bucket=BUCKET)
    assert reference.outcome_key is None
    assert len(reference.reference_fingerprint) == 64


def test_replay_messages_carry_only_a_versioned_reference() -> None:
    body = replay_message_body("outcomes/r/amd-companyfacts/a.json", "v9", "replay-1")
    assert set(json.loads(body)) == {
        "schema_version",
        "outcome_key",
        "outcome_version_id",
        "replay_correlation_id",
    }

    (reference,) = references_from_message_body(body, expected_bucket=BUCKET)

    assert reference.origin is NormalizationOrigin.REPLAY
    assert reference.replay_correlation_id == "replay-1"
    assert (reference.outcome_key, reference.outcome_version_id) == (
        "outcomes/r/amd-companyfacts/a.json",
        "v9",
    )


def _sqs_record(message_id: str, notifications: list[dict[str, Any]] | str) -> dict[str, Any]:
    body = (
        notifications if isinstance(notifications, str) else json.dumps({"Records": notifications})
    )
    return {
        "messageId": message_id,
        "body": body,
        "attributes": {"ApproximateReceiveCount": "1"},
    }


def _handle(
    records: list[Any],
    archive: Any,
    writer: RecordingWriter,
    settings: Settings | None = None,
) -> Mapping[str, list[dict[str, str]]]:
    return process_sqs_handler(
        {"Records": records},
        None,
        s3=archive if isinstance(archive, ReadOnlyS3) else ReadOnlyS3(archive),
        writer=writer,
        settings=settings or Settings(raw_bucket_name=BUCKET),
        clock=lambda: NOW,
    )


def _live(reference: WorkReference) -> dict[str, Any]:
    assert reference.outcome_key is not None
    return _notification(reference.outcome_key, reference.outcome_version_id)


def test_mixed_batches_fail_only_the_messages_that_need_a_retry(s3: Any) -> None:
    good = archive_attempt(s3, body=_standard_body(), run_id="run-good")
    wrong_filer = archive_attempt(
        s3, body=companyfacts_body([fact_entry()], cik="1713445"), run_id="run-wrong"
    )
    transient = archive_attempt(s3, body=_standard_body(), run_id="run-transient")
    withheld = archive_attempt(
        s3, body=companyfacts_body([fact_entry(val='"x"')]), run_id="run-withheld"
    )
    archive = ReadOnlyS3(s3, {"receipts/run-transient/": _client_error("SlowDown")})
    writer = RecordingWriter()

    response = _handle(
        [
            _sqs_record("m-good", [_live(good)]),
            _sqs_record("m-wrong", [_live(wrong_filer)]),
            _sqs_record("m-transient", [_live(transient)]),
            _sqs_record("m-test", json.dumps({"Event": "s3:TestEvent"})),
            _sqs_record("m-withheld", [_live(withheld)]),
            _sqs_record("m-garbage", "{{"),
        ],
        archive,
        writer,
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "m-transient"}]}
    codes = [batch.attempt.result_code for batch in writer.batches]
    assert codes == [
        ResultCode.COMPLETED,
        ResultCode.REJECTED,
        ResultCode.WITHHELD,
        ResultCode.REJECTED,  # the unparsable message is recorded by fingerprint, then acked
    ]


def test_one_message_with_several_records_retries_only_when_any_record_needs_it(s3: Any) -> None:
    good = archive_attempt(s3, body=_standard_body(), run_id="run-good")
    transient = archive_attempt(s3, body=_standard_body(), run_id="run-transient")
    archive = ReadOnlyS3(s3, {"receipts/run-transient/": _client_error("SlowDown")})
    writer = RecordingWriter()

    response = _handle(
        [_sqs_record("m-1", [_live(transient), _live(good)]), _sqs_record("m-2", [_live(good)])],
        archive,
        writer,
    )

    assert response == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    # The independent sibling record still committed, and redelivery of it is a no-op.
    assert any(b.receipt and b.receipt.run_id == "run-good" for b in writer.batches)


def test_unexpected_faults_and_bad_records_fail_their_message(s3: Any) -> None:
    good = archive_attempt(s3, body=_standard_body())
    writer = RecordingWriter()
    writer.error = RuntimeError("boom")

    response = _handle(
        ["not-a-mapping", _sqs_record("m-1", [_live(good)])],
        s3,
        writer,
    )

    assert response == {
        "batchItemFailures": [{"itemIdentifier": "unknown"}, {"itemIdentifier": "m-1"}]
    }


def test_missing_configuration_fails_every_message_instead_of_acknowledging_it(
    s3: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SEC_RAW_BUCKET_NAME", raising=False)
    good = archive_attempt(s3, body=_standard_body())
    response = process_sqs_handler(
        {"Records": [_sqs_record("m-1", [_live(good)])]},
        None,
        s3=ReadOnlyS3(s3),
        writer=RecordingWriter(),
        settings=Settings(),
        clock=lambda: NOW,
    )
    assert response == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_handler_rejects_events_that_are_not_sqs_batches(s3: Any) -> None:
    with pytest.raises(ValueError, match="Records"):
        process_sqs_handler({}, None, s3=ReadOnlyS3(s3), writer=RecordingWriter())


def test_handler_emits_one_low_cardinality_metric_per_result(
    s3: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    good = archive_attempt(s3, body=_standard_body())
    _handle([_sqs_record("m-1", [_live(good)])], s3, RecordingWriter())
    metric = json.loads(capsys.readouterr().out.strip())
    assert metric["NormalizationResults"] == 1.0
    assert metric["Result"] == "completed"
    assert "outcomes/" not in json.dumps(metric)


def test_logs_exclude_secrets_contacts_raw_keys_payloads_and_exception_text(
    s3: Any, caplog: pytest.LogCaptureFixture
) -> None:
    run_canary = "CANARY-RUN-ID-7f3a"
    payload_canary = "CANARY-PAYLOAD-NAME"
    contact_canary = "canary.contact@example.com"
    secret_canary = "CANARY-DB-PASSWORD-hunter2"
    detail_canary = "CANARY-S3-PROVIDER-DETAIL"

    def body(**kwargs: str) -> bytes:
        return companyfacts_body(
            [fact_entry(**kwargs)], entity_name=f"{payload_canary} {contact_canary}"
        )

    good = archive_attempt(s3, body=body(), run_id=f"{run_canary}-good")
    withheld = archive_attempt(s3, body=body(val='"x"'), run_id=f"{run_canary}-withheld")
    rejected = archive_attempt(
        s3,
        body=body(),
        run_id=f"{run_canary}-rejected",
        outcome_overrides={"status": "failed", "reason": f"http_error {contact_canary}"},
    )
    transient = archive_attempt(s3, body=body(), run_id=f"{run_canary}-transient")
    unexpected = archive_attempt(s3, body=body(), run_id=f"{run_canary}-unexpected")
    archive = ReadOnlyS3(
        s3,
        {
            f"receipts/{run_canary}-transient/": _client_error(
                "SlowDown", f"{detail_canary} raw/{'a' * 64}"
            )
        },
    )
    writer = RecordingWriter()

    with caplog.at_level(logging.DEBUG):
        _handle(
            [
                _sqs_record("m-1", [_live(good)]),
                _sqs_record("m-2", [_live(withheld)]),
                _sqs_record("m-3", [_live(rejected)]),
                _sqs_record("m-4", [_live(transient)]),
                _sqs_record("m-5", "{" + secret_canary),
            ],
            archive,
            writer,
        )
        writer.error = RuntimeError(f"password={secret_canary} host=db.internal.example")
        _handle([_sqs_record("m-6", [_live(unexpected)])], s3, writer)

    events = {record.getMessage() for record in caplog.records}
    assert {
        "sec_normalization_completed",
        "sec_normalization_withheld",
        "sec_normalization_rejected",
        "sec_normalization_retryable_failure",
    } <= events
    emitted = "\n".join(
        f"{record.getMessage()} {sorted(record.__dict__.items(), key=str)}"
        for record in caplog.records
        if record.name.startswith("research_engine")
    )
    assert emitted
    for canary in (
        run_canary,
        payload_canary,
        contact_canary,
        secret_canary,
        detail_canary,
        "outcomes/",
        "receipts/",
        "raw/",
        "db.internal.example",
        "password=",
    ):
        assert canary not in emitted
    for record in caplog.records:
        if record.getMessage() == "sec_normalization_completed":
            assert len(str(record.__dict__["work_log_id"])) == 64
            assert record.__dict__["company"] == "AMD"


def test_missing_probe_acknowledges_and_records_only_a_stable_fingerprint(
    s3: Any, caplog: pytest.LogCaptureFixture
) -> None:
    canary = "caller-secret-like-correlation"
    writer = RecordingWriter()
    archive = ReadOnlyS3(
        s3,
        {"outcomes/": ClientError({"Error": {"Code": "NoSuchVersion"}}, "GetObject")},
    )
    settings = Settings(_env_file=None, raw_bucket_name=BUCKET)
    for replay_id in (canary, "different-correlation"):
        body = replay_message_body(MISSING_OUTCOME_KEY, MISSING_OUTCOME_VERSION, replay_id)
        result = process_sqs_handler(
            {
                "Records": [
                    {
                        "body": body,
                        "messageId": "probe",
                        "attributes": {"ApproximateReceiveCount": "1"},
                    }
                ]
            },
            None,
            s3=archive,
            writer=writer,
            settings=settings,
            clock=lambda: NOW,
        )
        assert result == {"batchItemFailures": []}

    first, second = (batch.attempt for batch in writer.batches)
    assert first.normalization_attempt_id == second.normalization_attempt_id
    assert first.reference_fingerprint == second.reference_fingerprint
    assert first.reference_fingerprint is not None
    assert first.outcome_key is first.outcome_version_id is first.verified_receipt_id is None
    assert not any(batch.facts or batch.disclosures for batch in writer.batches)
    rejected = [event for event in caplog.records if event.msg == "sec_normalization_rejected"]
    assert [event.__dict__["reason"] for event in rejected] == ["evidence_missing"] * 2
    assert rejected[0].__dict__["replay_log_id"] == run_log_id(canary)
    assert rejected[0].__dict__["receive_count"] == 1
    assert canary not in repr(rejected[0].__dict__)
