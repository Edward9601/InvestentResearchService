"""PostgreSQL adapter that commits one verified receipt's evidence atomically."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from itertools import batched
from typing import LiteralString

import psycopg
from psycopg.rows import DictRow

from research_engine.core.database import ConnectionFactory, is_transient_connection_error
from research_engine.normalization.sec_normalization import (
    NormalizationBatch,
    WriteFailureError,
    WriteResult,
    WriteUnavailableError,
)

_CHUNK_SIZE = 2_000

# The worker has INSERT but no SELECT, so row counts, not RETURNING, report new rows. A
# conflict target (``ON CONFLICT (pk)``) makes PostgreSQL read the key column and needs SELECT,
# so these statements are targetless. That is safe only where every unique constraint on the
# table is derived from the same deterministic identity as the primary key (facts, disclosures,
# links and attempts): any conflict is then an exact replay. The receipt table also has an
# independent (run, item, attempt) key, so it is inserted separately and only a primary key
# replay is tolerated.
_INSERT_RECEIPT: LiteralString = """
    INSERT INTO sec_facts.verified_receipts (
        verified_receipt_id, provider, dataset, cik, run_id, item_id, attempt_id,
        receipt_key, receipt_version_id, outcome_key, outcome_version_id,
        raw_key, raw_version_id, raw_sha256, raw_size_bytes, http_status, retrieved_at
    ) VALUES (
        %s, 'sec_edgar', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
    )
"""
_RECEIPT_PRIMARY_KEY = "verified_receipts_pkey"
_INSERT_FACT: LiteralString = """
    INSERT INTO sec_facts.reported_fact_versions (
        fact_version_id, provider, cik, taxonomy, concept, reported_unit, amount,
        accession, valid_kind, valid_start, valid_end
    ) VALUES (%s, 'sec_edgar', %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
"""
_INSERT_VALUE_LINK: LiteralString = """
    INSERT INTO sec_facts.value_evidence_links (
        fact_version_id, verified_receipt_id, provider, cik, accession, dataset
    ) VALUES (%s, %s, 'sec_edgar', %s, %s, 'companyfacts')
    ON CONFLICT DO NOTHING
"""
_INSERT_DISCLOSURE: LiteralString = """
    INSERT INTO sec_facts.disclosure_assertions (
        disclosure_assertion_id, provider, cik, accession, public_date_et,
        public_at_utc, source_field
    ) VALUES (%s, 'sec_edgar', %s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
"""
_INSERT_DISCLOSURE_LINK: LiteralString = """
    INSERT INTO sec_facts.disclosure_evidence_links (
        disclosure_assertion_id, verified_receipt_id, provider, cik, accession, dataset
    ) VALUES (%s, %s, 'sec_edgar', %s, %s, %s)
    ON CONFLICT DO NOTHING
"""
_INSERT_ATTEMPT: LiteralString = """
    INSERT INTO sec_facts.normalization_attempts (
        normalization_attempt_id, origin, outcome_key, outcome_version_id,
        reference_fingerprint, verified_receipt_id, result_code, facts_seen,
        facts_written, facts_withheld, disclosures_seen, recorded_at, normalizer_revision
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
"""


class PostgresFactWriter:
    """Persist normalization batches through an injected, role-bound connection factory.

    Each ``write`` opens one connection and one transaction, so a receipt's facts, evidence
    links and attempt record commit together or not at all. The factory owns TLS, credentials
    and closing the connection; this class owns SQL and translates driver errors into
    service-level write errors.
    """

    def __init__(self, connection_factory: ConnectionFactory) -> None:
        self._connection_factory = connection_factory

    def write(self, batch: NormalizationBatch) -> WriteResult:
        """
        Atomically insert a batch, treating replayed identities as no-ops.

        param: batch: The verified receipt, fact versions, disclosures and attempt record.
        return: Counts of rows newly committed by this call.
        raises WriteUnavailableError: On a transient database failure (safe to redeliver).
        raises WriteFailureError: On any other database failure; nothing was committed.
        """
        try:
            with self._connection_factory.connection() as connection:
                # The transaction pooler may hand each statement a different backend, so
                # server-side prepared statements must not be created.
                connection.prepare_threshold = None
                with connection.cursor() as cursor:
                    receipt = batch.receipt
                    if receipt is not None:
                        _insert_receipt(
                            connection,
                            cursor,
                            (
                                receipt.verified_receipt_id,
                                receipt.dataset,
                                receipt.cik,
                                receipt.run_id,
                                receipt.item_id,
                                receipt.attempt_id,
                                receipt.receipt_key,
                                receipt.receipt_version_id,
                                receipt.outcome_key,
                                receipt.outcome_version_id,
                                receipt.raw_key,
                                receipt.raw_version_id,
                                receipt.raw_sha256,
                                receipt.raw_size_bytes,
                                receipt.http_status,
                                receipt.retrieved_at,
                            ),
                        )
                    facts_written = _insert_many(
                        cursor,
                        _INSERT_FACT,
                        [
                            (
                                fact.fact_version_id,
                                fact.cik,
                                fact.taxonomy,
                                fact.concept,
                                fact.reported_unit,
                                fact.amount,
                                fact.accession,
                                fact.valid_kind,
                                fact.valid_start,
                                fact.valid_end,
                            )
                            for fact in batch.facts
                        ],
                    )
                    disclosures_written = _insert_many(
                        cursor,
                        _INSERT_DISCLOSURE,
                        [
                            (
                                item.disclosure_assertion_id,
                                item.cik,
                                item.accession,
                                item.public_date_et,
                                item.public_at_utc,
                                item.source_field,
                            )
                            for item in batch.disclosures
                        ],
                    )
                    if receipt is not None:
                        # Each distinct receipt keeps its own link, even for identical values,
                        # so lineage survives duplicate and overlapping deliveries.
                        if receipt.dataset == "companyfacts":
                            _insert_many(
                                cursor,
                                _INSERT_VALUE_LINK,
                                [
                                    (
                                        fact.fact_version_id,
                                        receipt.verified_receipt_id,
                                        fact.cik,
                                        fact.accession,
                                    )
                                    for fact in batch.facts
                                ],
                            )
                        _insert_many(
                            cursor,
                            _INSERT_DISCLOSURE_LINK,
                            [
                                (
                                    item.disclosure_assertion_id,
                                    receipt.verified_receipt_id,
                                    item.cik,
                                    item.accession,
                                    receipt.dataset,
                                )
                                for item in batch.disclosures
                            ],
                        )
                    attempt = batch.attempt
                    cursor.execute(
                        _INSERT_ATTEMPT,
                        (
                            attempt.normalization_attempt_id,
                            attempt.origin.value,
                            attempt.outcome_key,
                            attempt.outcome_version_id,
                            attempt.reference_fingerprint,
                            attempt.verified_receipt_id,
                            attempt.result_code.value,
                            attempt.facts_seen,
                            facts_written,
                            attempt.facts_withheld,
                            attempt.disclosures_seen,
                            attempt.recorded_at,
                            attempt.normalizer_revision,
                        ),
                    )
                    attempt_recorded = cursor.rowcount == 1
        except psycopg.Error as error:
            # Keep driver types out of the service layer; either way nothing was committed.
            if is_transient_connection_error(error) or isinstance(error, psycopg.OperationalError):
                raise WriteUnavailableError("database write unavailable") from error
            raise WriteFailureError("database write failed") from error
        return WriteResult(
            facts_written=facts_written,
            disclosures_written=disclosures_written,
            attempt_recorded=attempt_recorded,
        )


def _insert_receipt(
    connection: psycopg.Connection[DictRow],
    cursor: psycopg.Cursor[DictRow],
    parameters: tuple[object, ...],
) -> None:
    """Insert a receipt, treating only an exact primary-key replay as a no-op."""
    try:
        # A savepoint lets the outer transaction survive the expected duplicate-key error.
        with connection.transaction():
            cursor.execute(_INSERT_RECEIPT, parameters)
    except psycopg.errors.UniqueViolation as error:
        # A clash on (run, item, attempt) or on any other key with a different receipt
        # identity is inconsistent input and must stay loud.
        if error.diag.constraint_name != _RECEIPT_PRIMARY_KEY:
            raise


def _insert_many(
    cursor: psycopg.Cursor[DictRow],
    statement: LiteralString,
    rows: Sequence[tuple[object, ...]],
) -> int:
    """Insert rows in bounded chunks and return how many were newly created."""
    inserted = 0
    for chunk in _chunks(rows):
        cursor.executemany(statement, chunk)
        # With DO NOTHING, rowcount is the number of rows that did not already exist.
        inserted += max(cursor.rowcount, 0)
    return inserted


def _chunks(rows: Sequence[tuple[object, ...]]) -> Iterator[tuple[tuple[object, ...], ...]]:
    # The last chunk is allowed to be short, so strict length checking is off.
    return batched(rows, _CHUNK_SIZE, strict=False)
