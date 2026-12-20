"""Operator command to inspect run status and reconcile aged receipt outcomes."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import quote_plus

import boto3  # type: ignore[import-untyped]

from research_engine.core.recovery import (
    EvidenceItem,
    ReconciliationStore,
    inspect_run_reconciliation,
)


def _arguments() -> argparse.Namespace:
    """Parse bounded, explicit reconciliation options."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-bucket", required=True)
    parser.add_argument("--evidence-bucket", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--environment", choices=("dev", "staging", "prod"), required=True)
    parser.add_argument("--region")
    parser.add_argument("--minimum-age-minutes", type=int, default=15)
    parser.add_argument("--queue-url")
    parser.add_argument("--requeue", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.minimum_age_minutes <= 20_160:
        parser.error("--minimum-age-minutes must be between 1 and 20160")
    if args.requeue and not args.queue_url:
        parser.error("--queue-url is required with --requeue")
    return args


def _notification_body(bucket_name: str, receipt: EvidenceItem) -> str:
    """
    Build the receipt-only S3 notification shape consumed by the processing handler.
    :param bucket_name: The name of the S3 bucket containing the receipt.
    :param receipt: The EvidenceItem representing the receipt.
    """
    return json.dumps(
        {
            "Records": [
                {
                    "eventSource": "aws:s3",
                    "eventName": "ObjectCreated:Put",
                    "s3": {
                        "bucket": {"name": bucket_name},
                        "object": {"key": quote_plus(receipt.receipt_key)},
                    },
                }
            ]
        },
        separators=(",", ":"),
    )


def main() -> None:
    """Report durable status and optionally requeue aged, outcome-less receipts."""
    args = _arguments()
    s3 = cast(ReconciliationStore, boto3.client("s3", region_name=args.region))
    report = inspect_run_reconciliation(
        s3,
        state_bucket_name=args.state_bucket,
        evidence_bucket_name=args.evidence_bucket,
        run_id=args.run_id,
        now=datetime.now(UTC),
        minimum_age=timedelta(minutes=args.minimum_age_minutes),
    )
    cloudwatch = boto3.client("cloudwatch", region_name=args.region)
    cloudwatch.put_metric_data(
        Namespace="ResearchEngine/SEC",
        MetricData=[
            {
                "MetricName": "MissingReceiptOutcomes",
                "Dimensions": [{"Name": "Environment", "Value": args.environment}],
                "Timestamp": datetime.now(UTC),
                "Value": float(len(report.missing_outcomes)),
                "Unit": "Count",
            }
        ],
    )

    requeued = 0
    if args.requeue:
        sqs = boto3.client("sqs", region_name=args.region)
        for receipt in report.missing_outcomes:
            sqs.send_message(
                QueueUrl=args.queue_url,
                MessageBody=_notification_body(args.evidence_bucket, receipt),
            )
            requeued += 1

    print(
        json.dumps(
            {
                "run_id": report.run_id,
                "status": report.status,
                "items": report.item_statuses,
                "missing_outcomes": len(report.missing_outcomes),
                "requeued": requeued,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
