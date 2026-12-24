"""Offline helpers that build verified SEC archive evidence in a moto S3 bucket.

The helpers reuse the real Spec 001 archive writers, so normalization tests run against the
same receipt, outcome and raw-object shapes the collector produces.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import boto3

from research_engine.ingestion.archive import capture_raw_object, record_outcome, sha256_hex
from research_engine.normalization.sec_normalization import (
    NormalizationBatch,
    NormalizationOrigin,
    WorkReference,
    WriteResult,
    make_reference,
)

BUCKET = "research-evidence"
AMD_CIK_TEXT = "0000002488"
RDDT_CIK_TEXT = "0001713445"
AMD_ACCESSION = "0000002488-26-000010"
AMD_RESTATEMENT = "0000002488-26-000020"
RDDT_ACCESSION = "0001713445-26-000005"
DEFAULT_RETRIEVED_AT = datetime(2026, 3, 1, 12, tzinfo=UTC)


def create_evidence_bucket() -> Any:
    """Create a versioned evidence bucket, as the real archive requires version IDs."""
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    return s3


def fact_entry(
    *,
    val: str = "100",
    end: str = "2025-12-31",
    start: str | None = None,
    accn: str | None = AMD_ACCESSION,
    filed: str | None = "2026-02-05",
) -> str:
    """Return one companyfacts observation as JSON text, keeping ``val`` as raw JSON."""
    parts = [f'"end":{json.dumps(end)}', f'"val":{val}']
    if start is not None:
        parts.append(f'"start":{json.dumps(start)}')
    if accn is not None:
        parts.append(f'"accn":{json.dumps(accn)}')
    if filed is not None:
        parts.append(f'"filed":{json.dumps(filed)}')
    return "{" + ",".join(parts) + "}"


def companyfacts_body(
    entries: Sequence[str],
    *,
    cik: str = "2488",
    concept: str = "Revenues",
    unit: str = "USD",
    taxonomy: str = "us-gaap",
    entity_name: str = "ADVANCED MICRO DEVICES INC",
) -> bytes:
    """Build a companyfacts-shaped payload around raw JSON observations."""
    document = (
        f'{{"cik":{cik},"entityName":{json.dumps(entity_name)},"facts":{{'
        f'{json.dumps(taxonomy)}:{{{json.dumps(concept)}:{{"units":{{'
        f"{json.dumps(unit)}:[{','.join(entries)}]}}}}}}}}}}"
    )
    return document.encode("utf-8")


def submissions_body(
    accessions: Sequence[object],
    filing_dates: Sequence[object],
    *,
    cik: str = AMD_CIK_TEXT,
    acceptance: Sequence[object] | None = None,
) -> bytes:
    """Build a submissions-shaped payload with parallel filing arrays."""
    recent: dict[str, object] = {
        "accessionNumber": list(accessions),
        "filingDate": list(filing_dates),
    }
    if acceptance is not None:
        recent["acceptanceDateTime"] = list(acceptance)
    return json.dumps({"cik": cik, "name": "AMD", "filings": {"recent": recent}}).encode("utf-8")


def archive_attempt(
    s3: Any,
    *,
    body: bytes,
    run_id: str = "run-1",
    item_id: str = "amd-companyfacts",
    attempt_id: str = "attempt-1",
    retrieved_at: datetime = DEFAULT_RETRIEVED_AT,
    origin: NormalizationOrigin = NormalizationOrigin.LIVE,
    outcome_overrides: Mapping[str, object] | None = None,
    receipt_overrides: Mapping[str, object] | None = None,
    tamper_raw: bool = False,
    write_receipt: bool = True,
    write_outcome: bool = True,
) -> WorkReference:
    """
    Archive raw bytes, a receipt and an outcome, and return the work reference for them.

    param: s3: A client for the versioned evidence bucket.
    param: body: The exact provider bytes to archive.
    param: outcome_overrides: Fields that replace the successful outcome's defaults.
    param: receipt_overrides: Fields that replace the receipt's defaults (tamper tests).
    param: tamper_raw: Store different bytes under the digest key, as a corrupted archive would.
    param: write_receipt: Skip writing the receipt to model a missing receipt object.
    param: write_outcome: Skip the outcome to model a receipt Spec 001 never processed.
    """
    digest = sha256_hex(body)
    if tamper_raw:
        raw_version = s3.put_object(Bucket=BUCKET, Key=f"raw/{digest}", Body=b"tampered")[
            "VersionId"
        ]
    else:
        raw_version = capture_raw_object(
            s3, bucket_name=BUCKET, body=body, max_bytes=10_000_000
        ).version_id
    receipt: dict[str, object] = {
        "run_id": run_id,
        "item_id": item_id,
        "attempt_id": attempt_id,
        "raw_key": f"raw/{digest}",
        "raw_version_id": raw_version,
        "sha256": digest,
        "size": len(body),
        "http_status": 200,
        "retrieved_at": retrieved_at.isoformat(),
    }
    receipt.update(receipt_overrides or {})
    if write_receipt:
        # Written directly so tests can store deliberately inconsistent receipts.
        s3.put_object(
            Bucket=BUCKET,
            Key=f"receipts/{run_id}/{item_id}/{attempt_id}.json",
            Body=json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        )
    outcome_key = f"outcomes/{run_id}/{item_id}/{attempt_id}.json"
    if not write_outcome:
        return make_reference(origin, outcome_key, None)
    outcome: dict[str, object] = {
        "status": "success",
        "reason": "validated",
        "http_status": 200,
        "sha256": digest,
        "size": len(body),
    }
    outcome.update(outcome_overrides or {})
    record_outcome(
        s3,
        bucket_name=BUCKET,
        run_id=run_id,
        item_id=item_id,
        attempt_id=attempt_id,
        outcome=outcome,
    )
    version = s3.head_object(Bucket=BUCKET, Key=outcome_key)["VersionId"]
    return make_reference(origin, outcome_key, version)


class ReadOnlyS3:
    """Archive double that fails the test if normalization ever writes, and can inject faults."""

    def __init__(self, inner: Any, failures: Mapping[str, Exception] | None = None) -> None:
        self._inner = inner
        self._failures = failures or {}
        self.reads: list[str] = []

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        key = str(kwargs["Key"])
        self.reads.append(key)
        for prefix, error in self._failures.items():
            if key.startswith(prefix):
                raise error
        result: Mapping[str, object] = self._inner.get_object(**kwargs)
        return result

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        raise AssertionError("normalization must never write to the Spec 001 archive")


class RecordingWriter:
    """In-memory writer with the same replay-identity semantics as the PostgreSQL adapter."""

    def __init__(self) -> None:
        self.batches: list[NormalizationBatch] = []
        self.error: Exception | None = None
        self._facts: set[str] = set()
        self._disclosures: set[str] = set()
        self._attempts: set[str] = set()

    def write(self, batch: NormalizationBatch) -> WriteResult:
        if self.error is not None:
            raise self.error
        self.batches.append(batch)
        new_facts = {fact.fact_version_id for fact in batch.facts} - self._facts
        new_disclosures = {d.disclosure_assertion_id for d in batch.disclosures} - self._disclosures
        attempt_id = batch.attempt.normalization_attempt_id
        recorded = attempt_id not in self._attempts
        self._facts |= new_facts
        self._disclosures |= new_disclosures
        self._attempts.add(attempt_id)
        return WriteResult(len(new_facts), len(new_disclosures), recorded)
