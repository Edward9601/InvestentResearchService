from collections.abc import Iterator
from typing import LiteralString

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import InsufficientPrivilege, ObjectNotInPrerequisiteState, UniqueViolation

from tests.conftest import IntegrationDatabase

pytestmark = pytest.mark.integration

_INSERT_FACT = """
    INSERT INTO sec_facts.reported_fact_versions (
        fact_version_id, provider, cik, taxonomy, concept, reported_unit,
        amount, accession, valid_kind, valid_end
    ) VALUES (%s, 'sec_edgar', '0000002488', 'us-gaap', 'Assets', 'USD',
              0, '0000002488-26-000001', 'instant', '2026-01-01')
"""
_FACT_ID = "a" * 64


@pytest.fixture
def schema_owner(
    integration_database: IntegrationDatabase,
) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with psycopg.connect(integration_database.role_dsns["migrator"]) as connection:
        connection.execute("SET ROLE sec_facts_owner")
        try:
            yield connection
        finally:
            # DDL probes and seeded rows must not persist in the shared test cluster.
            connection.rollback()


def test_worker_insert_and_reader_select_use_the_migrated_projection(
    integration_database: IntegrationDatabase,
) -> None:
    with psycopg.connect(integration_database.role_dsns["worker"]) as worker:
        try:
            assert worker.execute(_INSERT_FACT, (_FACT_ID,)).rowcount == 1
            assert (
                worker.execute(_INSERT_FACT + " ON CONFLICT DO NOTHING", (_FACT_ID,)).rowcount == 0
            )
        finally:
            worker.rollback()

    with psycopg.connect(integration_database.role_dsns["reader"]) as reader:
        assert (
            reader.execute("SELECT amount FROM sec_facts.reported_fact_versions").fetchall() == []
        )
        with pytest.raises(InsufficientPrivilege):
            reader.execute("SELECT 1 FROM sec_facts.normalization_attempts")


@pytest.mark.parametrize(
    ("role", "query"),
    [
        ("worker", "SELECT 1 FROM sec_facts.reported_fact_versions"),
        ("worker", "UPDATE sec_facts.reported_fact_versions SET amount = 1"),
        ("worker", "DELETE FROM sec_facts.reported_fact_versions"),
        ("worker", "TRUNCATE sec_facts.reported_fact_versions"),
        ("worker", "CREATE TABLE sec_facts.forbidden (id int)"),
        ("worker", "SET ROLE sec_facts_owner"),
        ("reader", _INSERT_FACT),
        ("reader", "SET ROLE sec_facts_owner"),
    ],
)
def test_runtime_roles_cannot_exceed_their_grants(
    integration_database: IntegrationDatabase, role: str, query: LiteralString
) -> None:
    with (
        psycopg.connect(integration_database.role_dsns[role]) as connection,
        pytest.raises(InsufficientPrivilege),
    ):
        connection.execute(sql.SQL(query), (_FACT_ID,) if query == _INSERT_FACT else None)


def test_default_privileges_do_not_expose_objects_created_by_owner(
    schema_owner: psycopg.Connection[tuple[object, ...]],
) -> None:
    schema_owner.execute("CREATE TABLE sec_facts.grant_probe (id integer)")
    schema_owner.execute("CREATE SEQUENCE sec_facts.grant_probe_seq")
    schema_owner.execute(
        "CREATE FUNCTION sec_facts.grant_probe() RETURNS int LANGUAGE sql AS 'SELECT 1'"
    )

    for role in ("test_worker", "test_reader"):
        assert schema_owner.execute(
            """
            SELECT has_table_privilege(%s, 'sec_facts.grant_probe', 'SELECT,INSERT'),
                   has_sequence_privilege(%s, 'sec_facts.grant_probe_seq', 'USAGE,SELECT,UPDATE'),
                   has_function_privilege(%s, 'sec_facts.grant_probe()', 'EXECUTE')
            """,
            (role, role, role),
        ).fetchone() == (False, False, False)


def test_fact_identity_rejects_duplicates_even_with_different_ids(
    schema_owner: psycopg.Connection[tuple[object, ...]],
) -> None:
    schema_owner.execute(_INSERT_FACT, (_FACT_ID,))
    with pytest.raises(UniqueViolation) as duplicate, schema_owner.transaction():
        schema_owner.execute(_INSERT_FACT, ("b" * 64,))
    assert duplicate.value.diag.constraint_name == "reported_fact_instant_identity_uq"


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE sec_facts.reported_fact_versions SET amount = 1",
        "DELETE FROM sec_facts.reported_fact_versions",
        "TRUNCATE sec_facts.reported_fact_versions, sec_facts.value_evidence_links",
    ],
)
def test_history_triggers_reject_mutations_even_by_owner(
    schema_owner: psycopg.Connection[tuple[object, ...]], query: LiteralString
) -> None:
    schema_owner.execute(_INSERT_FACT, (_FACT_ID,))
    with pytest.raises(ObjectNotInPrerequisiteState, match="history is append-only"):
        schema_owner.execute(sql.SQL(query))
