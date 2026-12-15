"""Offline/authorized read-only SEC evidence inspection command."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import cast

import boto3  # type: ignore[import-untyped]

from research_engine.core.archive import S3Store
from research_engine.core.recovery import (
    EvidenceStore,
    download_verified_evidence,
    list_run_receipts,
)


def main() -> None:
    """List and optionally download exact archived SEC evidence versions."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--destination")
    args = parser.parse_args()

    s3 = boto3.client("s3")
    evidence_s3 = cast(EvidenceStore, s3)
    archive_s3 = cast(S3Store, s3)
    receipts = list_run_receipts(evidence_s3, bucket_name=args.bucket, run_id=args.run_id)
    # Printing command-line summary of retrieved receipts
    print(
        "\n".join(
            f"{item.receipt_key}\t{item.item_id}\t{item.sha256}\t{item.size}" for item in receipts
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
