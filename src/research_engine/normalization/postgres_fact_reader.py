"""PostgreSQL adapter for consistent, proof-filtered SEC fact lookups."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal

import psycopg

from research_engine.core.database import ConnectionFactory, is_transient_connection_error
from research_engine.normalization.facts import (
    DisclosureAssertion,
    EvidenceReference,
    FactKey,
    FactPage,
    FactQuery,
    ReadFailureError,
    ReadUnavailableError,
    ReportedFactVersion,
    as_of_cutoff,
    canonical_key,
    resolve_facts,
)

_ELIGIBLE_PROOFS_SQL = """
    SELECT
        f.fact_version_id,
        f.provider,
        f.cik,
        f.taxonomy,
        f.concept,
        f.reported_unit,
        f.amount,
        f.accession,
        f.valid_kind,
        f.valid_start,
        f.valid_end,
        value_receipt.verified_receipt_id AS value_verified_receipt_id,
        value_receipt.dataset AS value_dataset,
        value_receipt.retrieved_at AS value_retrieved_at,
        value_receipt.receipt_key AS value_receipt_key,
        value_receipt.receipt_version_id AS value_receipt_version_id,
        value_receipt.raw_key AS value_raw_key,
        value_receipt.raw_version_id AS value_raw_version_id,
        value_receipt.raw_sha256 AS value_raw_sha256,
        value_receipt.raw_size_bytes AS value_raw_size_bytes,
        disclosure.disclosure_assertion_id,
        disclosure.public_date_et,
        disclosure.public_at_utc,
        disclosure_receipt.verified_receipt_id AS disclosure_verified_receipt_id,
        disclosure_receipt.dataset AS disclosure_dataset,
        disclosure_receipt.retrieved_at AS disclosure_retrieved_at,
        disclosure_receipt.receipt_key AS disclosure_receipt_key,
        disclosure_receipt.receipt_version_id AS disclosure_receipt_version_id,
        disclosure_receipt.raw_key AS disclosure_raw_key,
        disclosure_receipt.raw_version_id AS disclosure_raw_version_id,
        disclosure_receipt.raw_sha256 AS disclosure_raw_sha256,
        disclosure_receipt.raw_size_bytes AS disclosure_raw_size_bytes
    FROM sec_facts.reported_fact_versions AS f
    JOIN sec_facts.value_evidence_links AS value_link
      ON value_link.fact_version_id = f.fact_version_id
    JOIN sec_facts.verified_receipts AS value_receipt
      ON value_receipt.verified_receipt_id = value_link.verified_receipt_id
    JOIN sec_facts.disclosure_assertions AS disclosure
      ON disclosure.provider = f.provider
     AND disclosure.cik = f.cik
     AND disclosure.accession = f.accession
    JOIN sec_facts.disclosure_evidence_links AS disclosure_link
      ON disclosure_link.disclosure_assertion_id = disclosure.disclosure_assertion_id
    JOIN sec_facts.verified_receipts AS disclosure_receipt
      ON disclosure_receipt.verified_receipt_id = disclosure_link.verified_receipt_id
    WHERE f.provider = %s
      AND f.cik = %s
      AND value_receipt.retrieved_at < %s
      AND disclosure_receipt.retrieved_at < %s
      AND (
          (disclosure.public_at_utc IS NOT NULL AND disclosure.public_at_utc < %s)
          OR
          (disclosure.public_at_utc IS NULL AND disclosure.public_date_et <= %s)
      )
    ORDER BY
        f.taxonomy,
        f.concept,
        f.reported_unit,
        f.valid_kind,
        f.valid_start NULLS FIRST,
        f.valid_end,
        f.accession,
        f.fact_version_id,
        value_receipt.retrieved_at,
        value_receipt.verified_receipt_id,
        disclosure_receipt.retrieved_at,
        disclosure_receipt.verified_receipt_id
"""


def _row_value(row: Mapping[str, object], name: str) -> object:
    try:
        return row[name]
    except KeyError as error:
        raise ReadFailureError("database result is missing a required field") from error


def _text(row: Mapping[str, object], name: str) -> str:
    value = _row_value(row, name)
    if not isinstance(value, str):
        raise ReadFailureError("database result contains an invalid text field")
    return value


def _date(row: Mapping[str, object], name: str, *, optional: bool = False) -> date | None:
    value = _row_value(row, name)
    if optional and value is None:
        return None
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ReadFailureError("database result contains an invalid date field")
    return value


def _timestamp(row: Mapping[str, object], name: str) -> datetime:
    value = _row_value(row, name)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ReadFailureError("database result contains an invalid timestamp field")
    return value


def _evidence(row: Mapping[str, object], prefix: str, accession: str) -> EvidenceReference:
    size = _row_value(row, f"{prefix}_raw_size_bytes")
    if not isinstance(size, int):
        raise ReadFailureError("database result contains an invalid evidence size")
    return EvidenceReference(
        provider=_text(row, "provider"),
        dataset=_text(row, f"{prefix}_dataset"),
        accession=accession,
        retrieved_at=_timestamp(row, f"{prefix}_retrieved_at"),
        receipt_key=_text(row, f"{prefix}_receipt_key"),
        receipt_version_id=_text(row, f"{prefix}_receipt_version_id"),
        raw_key=_text(row, f"{prefix}_raw_key"),
        raw_version_id=_text(row, f"{prefix}_raw_version_id"),
        sha256=_text(row, f"{prefix}_raw_sha256"),
        size_bytes=size,
        verified_receipt_id=_text(row, f"{prefix}_verified_receipt_id"),
    )


def _fact_version(
    row: Mapping[str, object], provider: str, cik: str, accession: str
) -> tuple[tuple[str, str], ReportedFactVersion]:
    """Map a proof row's value half, keyed by fact version and its value receipt."""
    valid_kind = _text(row, "valid_kind")
    amount = _row_value(row, "amount")
    valid_end = _date(row, "valid_end")
    valid_start = _date(row, "valid_start", optional=True)
    # Exact Decimal amounts and a start for duration periods are required by the fact model.
    if (
        not isinstance(amount, Decimal)
        or valid_end is None
        or (valid_kind == "duration" and valid_start is None)
    ):
        raise ReadFailureError("database result violates the fact model")
    value_evidence = _evidence(row, "value", accession)
    fact_id = _text(row, "fact_version_id")
    version = ReportedFactVersion(
        key=FactKey(
            provider=provider,
            cik=cik,
            taxonomy=_text(row, "taxonomy"),
            concept=_text(row, "concept"),
            unit=_text(row, "reported_unit"),
            valid_kind=valid_kind,
            valid_start=valid_start,
            valid_end=valid_end,
        ),
        accession=accession,
        amount=amount,
        evidence=value_evidence,
    )
    return (fact_id, value_evidence.verified_receipt_id), version


def _disclosure_assertion(
    row: Mapping[str, object], provider: str, cik: str, accession: str
) -> tuple[tuple[str, str], DisclosureAssertion]:
    """Map a proof row's disclosure half, keyed by assertion and its disclosure receipt."""
    disclosure_evidence = _evidence(row, "disclosure", accession)
    assertion_id = _text(row, "disclosure_assertion_id")
    public_date = _date(row, "public_date_et")
    public_at_value = _row_value(row, "public_at_utc")
    if public_date is None or (
        public_at_value is not None and not isinstance(public_at_value, datetime)
    ):
        raise ReadFailureError("database result violates the disclosure model")
    assertion = DisclosureAssertion(
        provider=provider,
        cik=cik,
        accession=accession,
        public_date=public_date,
        public_at=public_at_value,
        evidence=disclosure_evidence,
    )
    return (assertion_id, disclosure_evidence.verified_receipt_id), assertion


class PostgresFactReader:
    """Read proof-eligible facts through one injected read-only snapshot connection."""

    def __init__(self, connection_factory: ConnectionFactory) -> None:
        self._connection_factory = connection_factory

    def read(self, query: FactQuery) -> FactPage:
        """Return a resolved page, filtering evidence before domain conflict resolution."""
        cutoff = as_of_cutoff(query.as_of)
        try:
            with self._connection_factory.connection() as connection:
                # The reader connection factory begins a repeatable-read, read-only transaction.
                rows = connection.execute(
                    _ELIGIBLE_PROOFS_SQL,
                    ("sec_edgar", query.cik, cutoff, cutoff, cutoff, query.as_of),
                ).fetchall()
        except psycopg.Error as error:
            if is_transient_connection_error(error):
                raise ReadUnavailableError("database read is temporarily unavailable") from error
            raise ReadFailureError("database read failed") from error
        except (ReadUnavailableError, ReadFailureError):
            raise
        except Exception as error:
            # Do not echo driver or connection details into the API error path.
            raise ReadFailureError("database read failed") from error

        versions: dict[tuple[str, str], ReportedFactVersion] = {}
        assertions: dict[tuple[str, str], DisclosureAssertion] = {}
        for row in rows:
            # Each row joins one value proof with one disclosure proof for the same filing;
            # keying by receipt collapses the join's cross-product back to distinct proofs.
            provider = _text(row, "provider")
            cik = _text(row, "cik")
            accession = _text(row, "accession")
            version_id, version = _fact_version(row, provider, cik, accession)
            versions[version_id] = version
            assertion_id, assertion = _disclosure_assertion(row, provider, cik, accession)
            assertions[assertion_id] = assertion

        resolved = resolve_facts(
            tuple(versions.values()),
            tuple(assertions.values()),
            as_of=query.as_of,
            period_from=query.period_from,
            period_to=query.period_to,
        )
        if query.after_key is not None:
            cursor_order = canonical_key(query.after_key)
            resolved = tuple(item for item in resolved if canonical_key(item.key) > cursor_order)
        if len(resolved) <= query.limit:
            return FactPage(items=resolved, next_key=None)
        items = resolved[: query.limit]
        return FactPage(items=items, next_key=items[-1].key)
