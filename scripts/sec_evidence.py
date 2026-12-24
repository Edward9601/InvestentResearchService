"""Offline/authorized read-only SEC evidence inspection command."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import boto3  # type: ignore[import-untyped]

from research_engine.ingestion.archive import S3Store
from research_engine.ingestion.recovery import (
    EvidenceStore,
    ReconciliationStore,
    download_verified_evidence,
    inspect_run_reconciliation,
    list_run_receipts,
)
from research_engine.ingestion.sec_ingestion import parse_item_id


def main() -> None:
    """List and optionally download exact archived SEC evidence versions."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--state-bucket", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--destination")
    args = parser.parse_args()

    s3 = boto3.client("s3")
    evidence_s3 = cast(EvidenceStore, s3)
    archive_s3 = cast(S3Store, s3)
    receipts = list_run_receipts(evidence_s3, bucket_name=args.bucket, run_id=args.run_id)
    report = inspect_run_reconciliation(
        cast(ReconciliationStore, s3),
        state_bucket_name=args.state_bucket,
        evidence_bucket_name=args.bucket,
        run_id=args.run_id,
        now=datetime.now(UTC),
        minimum_age=timedelta(minutes=1),
    )
    attempts_by_item: dict[str, int] = {}
    failures_by_item: dict[str, str] = {}
    for item in receipts:
        attempts_by_item[item.item_id] = item.attempt_count
        if item.status == "failed" and item.failure_reason is not None:
            failures_by_item[item.item_id] = item.failure_reason

    item_summaries = []
    for item_id, status in sorted(report.item_statuses.items()):
        company, dataset = parse_item_id(item_id)
        item_summaries.append(
            {
                "company": company,
                "dataset": dataset,
                "status": status,
                "attempt_count": attempts_by_item.get(item_id, 0),
                "failure_reason": failures_by_item.get(item_id),
            }
        )
    print(
        json.dumps(
            {
                "type": "run",
                "run_id": args.run_id,
                "status": report.status,
                "items": item_summaries,
            },
            sort_keys=True,
        )
    )
    if not receipts:
        print(json.dumps({"type": "receipts", "run_id": args.run_id, "count": 0}, sort_keys=True))
    for item in receipts:
        print(
            json.dumps(
                {
                    "run_id": item.run_id,
                    "company": item.company,
                    "dataset": item.dataset,
                    "status": item.status,
                    "attempt_status": item.attempt_status,
                    "attempt_count": item.attempt_count,
                    "failure_reason": item.failure_reason,
                    "retrieved_at": (
                        item.retrieved_at.isoformat() if item.retrieved_at is not None else None
                    ),
                    "http_status": item.http_status,
                    "sha256": item.sha256,
                    "size": item.size,
                    "object_key": item.raw_key,
                    "object_version": item.raw_version_id,
                    "receipt_key": item.receipt_key,
                    "attempt_id": item.attempt_id,
                },
                sort_keys=True,
            )
        )
    if args.destination:
        destination = Path(args.destination)
        for item in receipts:
            download_verified_evidence(
                archive_s3,
                bucket_name=args.bucket,
                item=item,
                destination=destination / f"{item.attempt_id}.json",
            )


if __name__ == "__main__":
    main()
