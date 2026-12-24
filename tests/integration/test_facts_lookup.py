from __future__ import annotations

import hashlib
import json
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege
from psycopg.rows import DictRow, dict_row

from research_engine.api.facts_api import FactsReader, handle_lookup
from research_engine.normalization.facts import FactPage, FactQuery, ReadFailureError
from research_engine.normalization.postgres_fact_reader import PostgresFactReader
from tests.conftest import IntegrationDatabase

pytestmark = pytest.mark.integration

_CIK = "0000002488"
_ISSUER = "https://cognito.example.test/pool"
_CLIENT_ID = "test-client"
_REQUEST_ID = "facts-integration-request"
_RETRIEVED = datetime(2026, 3, 7, 20, tzinfo=UTC)


class _RollbackFixtureData(Exception):
    """Signal that the test should roll back its temporary append-only fixture rows."""


class _ReaderConnectionFactory:
    """Run the read adapter as the reader role in a rollback-only fixture transaction."""

    def __init__(self, connection: psycopg.Connection[DictRow]) -> None:
        self._connection = connection
        self._role_active = False

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[DictRow]]:
        if not self._role_active:
            self._connection.execute("SET LOCAL ROLE research_reader")
            self._role_active = True
        yield self._connection


class _FailedReader:
    def read(self, query: FactQuery) -> FactPage:
        del query
        raise ReadFailureError("injected safe test failure")


def _id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _insert_receipt[RowT](
    connection: psycopg.Connection[RowT],
    *,
    label: str,
    dataset: str,
    retrieved_at: datetime,
) -> str:
    receipt_id = _id(f"receipt:{label}")
    connection.execute(
        """
        INSERT INTO sec_facts.verified_receipts (
            verified_receipt_id, provider, dataset, cik, run_id, item_id,
            attempt_id, receipt_key, receipt_version_id, outcome_key,
            outcome_version_id, raw_key, raw_version_id, raw_sha256,
            raw_size_bytes, http_status, retrieved_at
        ) VALUES (
            %s, 'sec_edgar', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, 128, 200, %s
        )
        """,
        (
            receipt_id,
            dataset,
            _CIK,
            f"run-{label}",
            f"item-{label}",
            f"attempt-{label}",
            f"receipts/{label}.json",
            f"receipt-version-{label}",
            f"outcomes/{label}.json",
            f"outcome-version-{label}",
            f"raw/{label}.json",
            f"raw-version-{label}",
            _id(f"raw:{label}"),
            retrieved_at,
        ),
    )
    return receipt_id


def _insert_fact[RowT](
    connection: psycopg.Connection[RowT],
    *,
    label: str,
    concept: str,
    accession: str,
    amount: Decimal,
) -> None:
    value_receipt = _insert_receipt(
        connection,
        label=f"value-{label}",
        dataset="companyfacts",
        retrieved_at=_RETRIEVED,
    )
    disclosure_receipt = _insert_receipt(
        connection,
        label=f"disclosure-{label}",
        dataset="submissions",
        retrieved_at=_RETRIEVED.replace(hour=21),
    )
    fact_id = _id(f"fact:{label}")
    connection.execute(
        """
        INSERT INTO sec_facts.reported_fact_versions (
            fact_version_id, provider, cik, taxonomy, concept, reported_unit,
            amount, accession, valid_kind, valid_start, valid_end
        ) VALUES (%s, 'sec_edgar', %s, 'us-gaap', %s, 'USD', %s, %s,
                  'instant', NULL, DATE '2025-12-31')
        """,
        (fact_id, _CIK, concept, amount, accession),
    )
    connection.execute(
        """
        INSERT INTO sec_facts.value_evidence_links (
            fact_version_id, verified_receipt_id, provider, cik, accession, dataset
        ) VALUES (%s, %s, 'sec_edgar', %s, %s, 'companyfacts')
        """,
        (fact_id, value_receipt, _CIK, accession),
    )
    assertion_id = _id(f"disclosure:{label}")
    connection.execute(
        """
        INSERT INTO sec_facts.disclosure_assertions (
            disclosure_assertion_id, provider, cik, accession, public_date_et,
            public_at_utc, source_field
        ) VALUES (%s, 'sec_edgar', %s, %s, DATE '2026-03-07', NULL,
                  'submissions.filings.filed')
        """,
        (assertion_id, _CIK, accession),
    )
    connection.execute(
        """
        INSERT INTO sec_facts.disclosure_evidence_links (
            disclosure_assertion_id, verified_receipt_id, provider, cik, accession, dataset
        ) VALUES (%s, %s, 'sec_edgar', %s, %s, 'submissions')
        """,
        (assertion_id, disclosure_receipt, _CIK, accession),
    )


def _event(query: str) -> Mapping[str, object]:
    return {
        "version": "2.0",
        "rawQueryString": query,
        "pathParameters": {"company": "AMD"},
        "requestContext": {
            "requestId": _REQUEST_ID,
            "authorizer": {
                "jwt": {
                    "claims": {
                        "iss": _ISSUER,
                        "client_id": _CLIENT_ID,
                        "token_use": "access",
                        "scope": "facts/read",
                    },
                    "scopes": ["facts/read"],
                }
            },
        },
    }


def _handle(reader: FactsReader, event: Mapping[str, object]) -> dict[str, object]:
    return handle_lookup(
        event,
        reader=reader,
        clock=lambda: datetime(2026, 3, 8, 12, tzinfo=UTC),
        issuer=_ISSUER,
        client_id=_CLIENT_ID,
        request_id=_REQUEST_ID,
    )


def test_facts_api_reads_lineage_conflicts_and_pages_using_reader_role(
    integration_database: IntegrationDatabase,
) -> None:
    connection: psycopg.Connection[DictRow] = psycopg.Connection[DictRow].connect(
        integration_database.admin_dsn,
        row_factory=dict_row,
    )
    try:
        with pytest.raises(_RollbackFixtureData):
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                _insert_fact(
                    connection,
                    label="assets-original",
                    concept="Assets",
                    accession="0000002488-26-000001",
                    amount=Decimal("100"),
                )
                _insert_fact(
                    connection,
                    label="assets-rival",
                    concept="Assets",
                    accession="0000002488-26-000002",
                    amount=Decimal("125"),
                )
                _insert_fact(
                    connection,
                    label="revenue",
                    concept="Revenue",
                    accession="0000002488-26-000003",
                    amount=Decimal("0"),
                )

                reader_factory = _ReaderConnectionFactory(connection)
                reader = PostgresFactReader(reader_factory)
                first = _handle(reader, _event("as_of=2026-03-07&limit=1"))
                assert first["statusCode"] == 200
                first_body = json.loads(str(first["body"]))
                assert first_body["status"] == "conflict"
                assert first_body["items"][0]["code"] == "unresolved_version_order"
                cursor = first_body["next_cursor"]
                assert isinstance(cursor, str)

                second = _handle(
                    reader,
                    _event(f"as_of=2026-03-07&limit=1&cursor={cursor}"),
                )
                assert second["statusCode"] == 200
                second_body = json.loads(str(second["body"]))
                assert second_body["status"] == "ok"
                fact = second_body["items"][0]
                assert fact["kind"] == "fact"
                assert fact["amount"] == "0"
                assert fact["value_evidence"]["receipt_key"] == "receipts/value-revenue.json"
                assert fact["value_evidence"]["raw_version_id"] == "raw-version-value-revenue"
                assert (
                    fact["disclosure_evidence"]["receipt_key"] == "receipts/disclosure-revenue.json"
                )
                assert fact["disclosure_evidence"]["dataset"] == "submissions"
                assert second_body["next_cursor"] is None

                empty = _handle(reader, _event("as_of=2020-01-01"))
                assert empty["statusCode"] == 404
                failed = _handle(_FailedReader(), _event("as_of=2026-03-07"))
                assert failed["statusCode"] == 500
                assert json.loads(str(failed["body"]))["error"]["code"] == "read_failure"

                with pytest.raises(InsufficientPrivilege):
                    with connection.transaction():
                        with reader_factory.connection() as read_only:
                            read_only.execute(
                                """
                                INSERT INTO sec_facts.reported_fact_versions (
                                    fact_version_id, provider, cik, taxonomy, concept,
                                    reported_unit, amount, accession, valid_kind, valid_end
                                ) VALUES (%s, 'sec_edgar', %s, 'us-gaap', 'Forbidden', 'USD',
                                          1, '0000002488-26-000099', 'instant',
                                          DATE '2025-12-31')
                                """,
                                (_id("forbidden"), _CIK),
                            )
                raise _RollbackFixtureData
    finally:
        connection.rollback()
        connection.close()
