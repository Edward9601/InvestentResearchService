from __future__ import annotations

import json
import threading
from collections.abc import Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, LiteralString

import psycopg
import pytest
from botocore.exceptions import ClientError
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from psycopg.rows import DictRow, dict_row

from research_engine.core.config import Settings
from research_engine.handlers.sec_normalize import process_sqs_handler
from research_engine.normalization.facts import FactConflict, FactQuery, ResolvedFact
from research_engine.normalization.postgres_fact_reader import PostgresFactReader
from research_engine.normalization.postgres_fact_writer import PostgresFactWriter
from research_engine.normalization.sec_normalization import (
    NormalizationBatch,
    NormalizationOutcome,
    NormalizationWriter,
    ResultCode,
    WorkReference,
    WriteFailureError,
    WriteUnavailableError,
    make_reference,
    normalize_work,
)
from tests.conftest import IntegrationDatabase
from tests.sec_archive import (
    AMD_ACCESSION,
    AMD_CIK_TEXT,
    AMD_RESTATEMENT,
    BUCKET,
    ReadOnlyS3,
    RecordingWriter,
    archive_attempt,
    companyfacts_body,
    create_evidence_bucket,
    fact_entry,
    submissions_body,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 3, 20, 9, tzinfo=UTC)
_HISTORY_TABLES = (
    "normalization_attempts",
    "disclosure_evidence_links",
    "value_evidence_links",
    "disclosure_assertions",
    "reported_fact_versions",
    "verified_receipts",
)


class RoleConnectionFactory:
    """The adapter's connection factory, bound to one disposable local role login.

    It mirrors the hosted factory's contract (one transaction per use, always closed) without
    contacting SSM or Neon, which is exactly the local substitution the design promises.
    """

    def __init__(self, dsn: str, *, read_only: bool = False) -> None:
        self._dsn = dsn
        self._read_only = read_only
        self.opened = 0
        self.closed = 0

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[DictRow]]:
        connection = psycopg.Connection[DictRow].connect(
            self._dsn, row_factory=dict_row, autocommit=False
        )
        self.opened += 1
        try:
            with connection.transaction():
                if self._read_only:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                yield connection
        finally:
            connection.close()
            self.closed += 1


def _reset_history(admin_dsn: str) -> None:
    """Privileged test-only reset; runtime roles and even the owner cannot truncate history."""
    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        # Replica mode skips the append-only triggers, which exist to stop exactly this.
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            sql.SQL("TRUNCATE {}").format(
                sql.SQL(", ").join(sql.SQL(f"sec_facts.{name}") for name in _HISTORY_TABLES)
            )
        )


@pytest.fixture(autouse=True)
def clean_history(integration_database: IntegrationDatabase) -> Iterator[None]:
    _reset_history(integration_database.admin_dsn)
    yield
    _reset_history(integration_database.admin_dsn)


@pytest.fixture
def s3() -> Any:
    return create_evidence_bucket()


@pytest.fixture
def worker_factory(integration_database: IntegrationDatabase) -> RoleConnectionFactory:
    return RoleConnectionFactory(integration_database.role_dsns["worker"])


@pytest.fixture
def writer(worker_factory: RoleConnectionFactory) -> PostgresFactWriter:
    return PostgresFactWriter(worker_factory)


def _normalize(
    reference: WorkReference, archive: Any, target: NormalizationWriter
) -> NormalizationOutcome:
    return normalize_work(
        reference,
        s3=archive if isinstance(archive, ReadOnlyS3) else ReadOnlyS3(archive),
        bucket_name=BUCKET,
        writer=target,
        clock=lambda: NOW,
    )


def _count(admin_dsn: str, table: str) -> int:
    with psycopg.connect(admin_dsn) as connection:
        row = connection.execute(
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("sec_facts", table))
        ).fetchone()
    assert row is not None
    return int(row[0])


def _counts(admin_dsn: str) -> dict[str, int]:
    return {table: _count(admin_dsn, table) for table in _HISTORY_TABLES}


def _snapshot(admin_dsn: str) -> dict[str, list[tuple[object, ...]]]:
    """Order-independent image of the evidence tables (attempt counters excluded)."""
    queries: dict[str, LiteralString] = {
        "verified_receipts": "SELECT * FROM sec_facts.verified_receipts ORDER BY 1",
        "facts": "SELECT * FROM sec_facts.reported_fact_versions ORDER BY 1",
        "value_links": "SELECT * FROM sec_facts.value_evidence_links ORDER BY 1, 2",
        "disclosures": "SELECT * FROM sec_facts.disclosure_assertions ORDER BY 1",
        "disclosure_links": "SELECT * FROM sec_facts.disclosure_evidence_links ORDER BY 1, 2",
        "attempts": (
            "SELECT normalization_attempt_id, origin, outcome_key, result_code, facts_seen,"
            " facts_withheld, disclosures_seen FROM sec_facts.normalization_attempts ORDER BY 1"
        ),
    }
    with psycopg.connect(admin_dsn) as connection:
        return {
            name: [tuple(row) for row in connection.execute(query).fetchall()]
            for name, query in queries.items()
        }


def _standard_body() -> bytes:
    return companyfacts_body(
        [
            fact_entry(val="1234567.89", start="2025-01-01", end="2025-12-31"),
            fact_entry(val="0", end="2025-12-31"),
            fact_entry(val="-5", end="2024-12-31"),
        ]
    )


def test_a_verified_receipt_commits_all_evidence_through_the_insert_only_worker_login(
    s3: Any,
    writer: PostgresFactWriter,
    worker_factory: RoleConnectionFactory,
    integration_database: IntegrationDatabase,
) -> None:
    reference = archive_attempt(s3, body=_standard_body())

    outcome = _normalize(reference, s3, writer)

    assert (outcome.code, outcome.facts_seen, outcome.facts_written) == (
        ResultCode.COMPLETED,
        3,
        3,
    )
    admin = integration_database.admin_dsn
    assert _counts(admin) == {
        "verified_receipts": 1,
        "reported_fact_versions": 3,
        "value_evidence_links": 3,
        "disclosure_assertions": 1,
        "disclosure_evidence_links": 1,
        "normalization_attempts": 1,
    }
    with psycopg.connect(admin) as connection:
        amounts = {
            row[0]
            for row in connection.execute("SELECT amount FROM sec_facts.reported_fact_versions")
        }
        receipt = connection.execute(
            "SELECT receipt_key, receipt_version_id, outcome_key, outcome_version_id,"
            " raw_version_id, raw_sha256, retrieved_at FROM sec_facts.verified_receipts"
        ).fetchone()
        attempt = connection.execute(
            "SELECT origin, result_code, facts_written, recorded_at"
            " FROM sec_facts.normalization_attempts"
        ).fetchone()
        disclosure = connection.execute(
            "SELECT public_date_et, public_at_utc, source_field"
            " FROM sec_facts.disclosure_assertions"
        ).fetchone()
    assert amounts == {Decimal("1234567.89"), Decimal(0), Decimal(-5)}
    assert receipt is not None
    assert all(receipt[:6])
    assert receipt[6] == datetime(2026, 3, 1, 12, tzinfo=UTC)
    assert receipt[0] == "receipts/run-1/amd-companyfacts/attempt-1.json"
    assert attempt == ("live", "completed", 3, NOW)
    assert disclosure == (date(2026, 2, 5), None, "companyfacts.facts.filed")
    assert worker_factory.opened == worker_factory.closed == 1


def test_duplicate_delivery_adds_nothing_and_distinct_receipts_keep_their_own_links(
    s3: Any, writer: PostgresFactWriter, integration_database: IntegrationDatabase
) -> None:
    body = _standard_body()
    first = archive_attempt(s3, body=body, attempt_id="attempt-1")
    later = archive_attempt(
        s3, body=body, attempt_id="attempt-2", retrieved_at=datetime(2026, 3, 5, tzinfo=UTC)
    )
    admin = integration_database.admin_dsn

    _normalize(first, s3, writer)
    after_first = _snapshot(admin)
    duplicate = _normalize(first, s3, writer)
    assert duplicate.code is ResultCode.COMPLETED
    assert duplicate.facts_written == 0
    assert _snapshot(admin) == after_first

    second = _normalize(later, s3, writer)
    assert second.facts_written == 0  # same versions; only lineage and the attempt are new
    assert _counts(admin) == {
        "verified_receipts": 2,
        "reported_fact_versions": 3,
        "value_evidence_links": 6,
        "disclosure_assertions": 1,
        "disclosure_evidence_links": 2,
        "normalization_attempts": 2,
    }


def _timeline(s3: Any) -> list[WorkReference]:
    """An original filing, a later restatement, and a still-later submissions index."""
    original = archive_attempt(
        s3,
        body=companyfacts_body([fact_entry(val="100", start="2025-01-01")]),
        attempt_id="attempt-1",
        retrieved_at=datetime(2026, 2, 6, 12, tzinfo=UTC),
    )
    restated = archive_attempt(
        s3,
        body=companyfacts_body(
            [
                fact_entry(val="100", start="2025-01-01"),
                fact_entry(val="105", start="2025-01-01", accn=AMD_RESTATEMENT, filed="2026-03-01"),
            ]
        ),
        attempt_id="attempt-2",
        retrieved_at=datetime(2026, 3, 2, 12, tzinfo=UTC),
    )
    index = archive_attempt(
        s3,
        body=submissions_body([AMD_ACCESSION, AMD_RESTATEMENT], ["2026-02-05", "2026-03-01"]),
        item_id="amd-submissions",
        attempt_id="attempt-3",
        retrieved_at=datetime(2026, 3, 3, 12, tzinfo=UTC),
    )
    return [original, restated, index]


def _as_of_answers(reader_dsn: str) -> dict[str, list[tuple[str, Decimal | str]]]:
    reader = PostgresFactReader(RoleConnectionFactory(reader_dsn, read_only=True))
    answers: dict[str, list[tuple[str, Decimal | str]]] = {}
    for as_of in ("2026-02-05", "2026-02-06", "2026-03-01", "2026-03-02", "2026-03-10"):
        page = reader.read(
            FactQuery(
                company="AMD",
                cik=AMD_CIK_TEXT,
                as_of=date.fromisoformat(as_of),
                period_from=None,
                period_to=None,
                limit=100,
            )
        )
        answers[as_of] = [
            (
                ("fact", item.amount)
                if isinstance(item, ResolvedFact)
                else ("conflict", item.code if isinstance(item, FactConflict) else "?")
            )
            for item in page.items
        ]
    return answers


def test_forward_reverse_and_duplicate_runs_yield_identical_rows_and_as_of_answers(
    s3: Any, writer: PostgresFactWriter, integration_database: IntegrationDatabase
) -> None:
    references = _timeline(s3)
    admin = integration_database.admin_dsn
    reader_dsn = integration_database.role_dsns["reader"]

    for reference in references:
        assert _normalize(reference, s3, writer).code is ResultCode.COMPLETED
    forward = (_snapshot(admin), _as_of_answers(reader_dsn))

    _reset_history(admin)
    for reference in reversed(references):
        assert _normalize(reference, s3, writer).code is ResultCode.COMPLETED
    reverse = (_snapshot(admin), _as_of_answers(reader_dsn))

    _reset_history(admin)
    for reference in [*references, *references, *reversed(references)]:
        _normalize(reference, s3, writer)
    duplicated = (_snapshot(admin), _as_of_answers(reader_dsn))

    # Late retrieval of the restatement (and of the submissions index) must not leak into
    # earlier cutoffs, in any processing order.
    assert forward[1] == {
        "2026-02-05": [],
        "2026-02-06": [("fact", Decimal(100))],
        "2026-03-01": [("fact", Decimal(100))],
        "2026-03-02": [("fact", Decimal(105))],
        "2026-03-10": [("fact", Decimal(105))],
    }
    assert reverse == forward
    assert duplicated == forward


def test_withheld_and_rejected_results_persist_only_what_is_safe(
    s3: Any, writer: PostgresFactWriter, integration_database: IntegrationDatabase
) -> None:
    withheld = archive_attempt(
        s3,
        body=companyfacts_body([fact_entry(val='"x"', end="2024-12-31"), fact_entry(val="7")]),
        run_id="run-withheld",
    )
    wrong_filer = archive_attempt(
        s3, body=companyfacts_body([fact_entry()], cik="1713445"), run_id="run-wrong"
    )
    failed_source = archive_attempt(
        s3, body=b"{}", run_id="run-failed", outcome_overrides={"status": "failed"}
    )
    invalid = make_reference(withheld.origin, "outcomes/run-1/not-an-item/attempt-1.json", "v-1")

    outcomes = [_normalize(r, s3, writer) for r in (withheld, wrong_filer, failed_source, invalid)]
    _normalize(invalid, s3, writer)  # redelivery of an unusable reference stays one record

    assert [o.code for o in outcomes] == [
        ResultCode.WITHHELD,
        ResultCode.REJECTED,
        ResultCode.REJECTED,
        ResultCode.REJECTED,
    ]
    admin = integration_database.admin_dsn
    counts = _counts(admin)
    assert counts["verified_receipts"] == 1  # rejected references never become evidence
    assert counts["reported_fact_versions"] == 1
    assert counts["normalization_attempts"] == 4
    with psycopg.connect(admin) as connection:
        rows = connection.execute(
            "SELECT result_code, outcome_key IS NULL, reference_fingerprint IS NOT NULL,"
            " verified_receipt_id IS NOT NULL, facts_seen, facts_written, facts_withheld"
            " FROM sec_facts.normalization_attempts ORDER BY result_code, outcome_key"
        ).fetchall()
    assert sorted(rows) == sorted(
        [
            ("withheld", False, False, True, 2, 1, 1),
            ("rejected", False, False, False, 0, 0, 0),
            ("rejected", False, False, False, 0, 0, 0),
            ("rejected", True, True, False, 0, 0, 0),
        ]
    )


def _throttle() -> ClientError:
    return ClientError({"Error": {"Code": "SlowDown", "Message": "slow"}}, "GetObject")


def _captured_batch(s3: Any, reference: WorkReference) -> NormalizationBatch:
    recorder = RecordingWriter()
    outcome = _normalize(reference, s3, recorder)
    assert outcome.code is ResultCode.COMPLETED
    return recorder.batches[0]


def test_a_failing_final_statement_rolls_back_the_whole_receipt(
    s3: Any,
    writer: PostgresFactWriter,
    worker_factory: RoleConnectionFactory,
    integration_database: IntegrationDatabase,
) -> None:
    batch = _captured_batch(s3, archive_attempt(s3, body=_standard_body()))
    # An outcome key without its version violates the attempt table's reference constraint,
    # which is the last statement of the transaction.
    broken = replace(batch, attempt=replace(batch.attempt, outcome_version_id=None))

    with pytest.raises(WriteFailureError):
        writer.write(broken)

    assert set(_counts(integration_database.admin_dsn).values()) == {0}
    assert worker_factory.opened == worker_factory.closed == 1


def test_an_unavailable_database_is_retryable_and_the_message_is_not_acknowledged(
    s3: Any, integration_database: IntegrationDatabase
) -> None:
    class UnavailableFactory:
        opened = 0

        @contextmanager
        def connection(self) -> Generator[psycopg.Connection[DictRow]]:
            type(self).opened += 1
            raise psycopg.OperationalError("connection to server was lost")
            yield  # pragma: no cover - makes this a generator for @contextmanager

    reference = archive_attempt(s3, body=_standard_body())
    down = PostgresFactWriter(UnavailableFactory())

    outcome = _normalize(reference, s3, down)

    assert (outcome.code, outcome.reason) == (
        ResultCode.RETRYABLE_FAILURE,
        "dependency_unavailable",
    )
    assert set(_counts(integration_database.admin_dsn).values()) == {0}
    with pytest.raises(WriteUnavailableError):
        down.write(_captured_batch(s3, reference))


def test_partial_batch_failures_are_isolated_and_redelivery_converges(
    s3: Any, writer: PostgresFactWriter, integration_database: IntegrationDatabase
) -> None:
    good = archive_attempt(s3, body=_standard_body(), run_id="run-good")
    s3_down = archive_attempt(s3, body=_standard_body(), run_id="run-s3-down")
    db_down = archive_attempt(s3, body=_standard_body(), run_id="run-db-down")

    class SelectivelyUnavailableWriter:
        failing = True

        def write(self, batch: NormalizationBatch) -> Any:
            receipt = batch.receipt
            if self.failing and receipt is not None and receipt.run_id == "run-db-down":
                raise WriteUnavailableError("down")
            return writer.write(batch)

    flaky = SelectivelyUnavailableWriter()
    archive = ReadOnlyS3(s3, {"receipts/run-s3-down/": _throttle()})

    def record(message_id: str, reference: WorkReference) -> dict[str, Any]:
        notification = {
            "Records": [
                {
                    "s3": {
                        "bucket": {"name": BUCKET},
                        "object": {
                            "key": reference.outcome_key,
                            "versionId": reference.outcome_version_id,
                        },
                    }
                }
            ]
        }
        return {"messageId": message_id, "body": json.dumps(notification)}

    def handle(target_s3: Any) -> Mapping[str, list[dict[str, str]]]:
        return process_sqs_handler(
            {
                "Records": [
                    record("m-good", good),
                    record("m-s3-down", s3_down),
                    record("m-db-down", db_down),
                ]
            },
            None,
            s3=target_s3,
            writer=flaky,
            settings=Settings(raw_bucket_name=BUCKET),
            clock=lambda: NOW,
        )

    admin = integration_database.admin_dsn
    first = handle(archive)
    assert first == {
        "batchItemFailures": [{"itemIdentifier": "m-s3-down"}, {"itemIdentifier": "m-db-down"}]
    }
    assert _count(admin, "verified_receipts") == 1  # only the independent good message committed

    flaky.failing = False
    second = handle(ReadOnlyS3(s3))  # SQS redelivers; the committed message is a harmless no-op
    assert second == {"batchItemFailures": []}
    assert _count(admin, "verified_receipts") == 3
    assert _count(admin, "reported_fact_versions") == 3  # identical values collapse to one version
    assert _count(admin, "value_evidence_links") == 9  # ...while each receipt keeps its own links
    assert _count(admin, "normalization_attempts") == 3


def test_concurrent_deliveries_of_one_receipt_commit_it_exactly_once(
    s3: Any, integration_database: IntegrationDatabase
) -> None:
    batch = _captured_batch(s3, archive_attempt(s3, body=_standard_body()))
    barrier = threading.Barrier(4)
    results: list[int] = []
    errors: list[BaseException] = []

    def deliver() -> None:
        target = PostgresFactWriter(RoleConnectionFactory(integration_database.role_dsns["worker"]))
        barrier.wait(timeout=10)
        try:
            results.append(target.write(batch).facts_written)
        except BaseException as error:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(error)

    threads = [threading.Thread(target=deliver) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    # Sorted insertion order serializes overlapping writers instead of deadlocking them.
    assert sum(results) == 3
    assert _counts(integration_database.admin_dsn) == {
        "verified_receipts": 1,
        "reported_fact_versions": 3,
        "value_evidence_links": 3,
        "disclosure_assertions": 1,
        "disclosure_evidence_links": 1,
        "normalization_attempts": 1,
    }


@pytest.mark.parametrize("table", _HISTORY_TABLES)
def test_the_worker_login_can_write_but_not_read_change_or_remove_history(
    s3: Any,
    writer: PostgresFactWriter,
    integration_database: IntegrationDatabase,
    table: str,
) -> None:
    _normalize(archive_attempt(s3, body=_standard_body()), s3, writer)

    for statement in (
        "SELECT 1 FROM {}",
        "DELETE FROM {}",
        "TRUNCATE {}",
    ):
        with (
            psycopg.connect(integration_database.role_dsns["worker"]) as connection,
            pytest.raises(InsufficientPrivilege),
        ):
            connection.execute(sql.SQL(statement).format(sql.Identifier("sec_facts", table)))
    assert _count(integration_database.admin_dsn, table) >= 1


def test_the_reader_login_cannot_persist_normalization_results(
    s3: Any, integration_database: IntegrationDatabase
) -> None:
    batch = _captured_batch(s3, archive_attempt(s3, body=_standard_body()))
    reader_factory = RoleConnectionFactory(integration_database.role_dsns["reader"])

    with pytest.raises(WriteFailureError):  # a privilege error is a definite failure, not an outage
        PostgresFactWriter(reader_factory).write(batch)

    assert set(_counts(integration_database.admin_dsn).values()) == {0}
    assert reader_factory.opened == reader_factory.closed == 1


def test_a_second_receipt_version_for_one_attempt_is_an_error_not_a_silent_replay(
    s3: Any, writer: PostgresFactWriter, integration_database: IntegrationDatabase
) -> None:
    first = _captured_batch(s3, archive_attempt(s3, body=_standard_body()))
    # Re-archiving the same attempt creates a new receipt object version: a different identity
    # for the same (run, item, attempt), which is inconsistent input and must not be absorbed.
    second = _captured_batch(s3, archive_attempt(s3, body=_standard_body()))
    assert first.receipt is not None
    assert second.receipt is not None
    assert first.receipt.verified_receipt_id != second.receipt.verified_receipt_id
    writer.write(first)
    before = _counts(integration_database.admin_dsn)

    with pytest.raises(WriteFailureError):
        writer.write(second)

    assert _counts(integration_database.admin_dsn) == before
