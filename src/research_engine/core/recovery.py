"""Restricted, idempotent receipt reconciliation and evidence inspection."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from research_engine.core.archive import S3Store, verify_raw_version


@dataclass(frozen=True)
class EvidenceItem:
    """Safe evidence metadata returned to an authorized read-only operator."""

    run_id: str
    item_id: str
    attempt_id: str
    receipt_key: str
    raw_key: str
    raw_version_id: str
    sha256: str
    size: int


class EvidenceStore(Protocol):
    """Read-only evidence listing operations."""

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]: ...

    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...


class BodyStream(Protocol):
    """Readable bytes stream returned by S3 get-object."""

    def read(self) -> bytes: ...


def list_run_receipts(
    s3: EvidenceStore,
    *,
    bucket_name: str,
    run_id: str,
) -> list[EvidenceItem]:
    """
    List receipts for one run without opening raw payloads or source access.
    param: s3: The EvidenceStore instance used for listing receipts.
    param: bucket_name: The name of the S3 bucket where the receipts are stored.
    param: run_id: The unique identifier of the run whose receipts are being listed.
    return: A list of EvidenceItem instances representing the receipts.
    """
    prefix = f"receipts/{run_id}/"
    response = s3.list_objects_v2(Bucket=bucket_name, Prefix=prefix)
    contents = response.get("Contents", [])
    if not isinstance(contents, list):
        return []
    receipts: list[EvidenceItem] = []
    for entry in contents:
        if not isinstance(entry, Mapping):
            continue
        key = entry.get("Key")
        if not isinstance(key, str):
            continue
        raw = s3.get_object(Bucket=bucket_name, Key=key)
        body_stream = raw.get("Body")
        body = cast(BodyStream, body_stream).read() if body_stream is not None else None
        if not isinstance(body, bytes):
            continue
        try:
            value = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(value, dict):
            continue
        if not all(
            isinstance(value.get(field), str)
            for field in (
                "run_id",
                "item_id",
                "attempt_id",
                "raw_key",
                "raw_version_id",
                "sha256",
            )
        ):
            continue
        if not isinstance(value.get("size"), int):
            continue
        receipts.append(
            EvidenceItem(
                run_id=str(value["run_id"]),
                item_id=str(value["item_id"]),
                attempt_id=str(value["attempt_id"]),
                receipt_key=key,
                raw_key=str(value["raw_key"]),
                raw_version_id=str(value["raw_version_id"]),
                sha256=str(value["sha256"]),
                size=int(value["size"]),
            )
        )
    return receipts


def download_verified_evidence(
    s3: S3Store,
    *,
    bucket_name: str,
    item: EvidenceItem,
    destination: Path,
) -> Path:
    """
    Download one exact raw version and verify checksum and size locally.
    param: s3: The S3 store instance used for downloading the raw version.
    param: bucket_name: The name of the S3 bucket where the raw version is stored.
    param: item: The EvidenceItem instance representing the raw version to be downloaded.
    param: destination: The local file path where the downloaded raw version will be saved.
    return: The local file path of the downloaded raw version.
    """
    body = verify_raw_version(
        s3,
        bucket_name=bucket_name,
        key=item.raw_key,
        version_id=item.raw_version_id,
        sha256=item.sha256,
        size=item.size,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(body)
    return destination


def requeue_missing_outcomes(
    receipts: Iterable[EvidenceItem],
    *,
    has_outcome: Callable[[EvidenceItem], bool],
    requeue: Callable[[EvidenceItem], None],
) -> int:
    """
    Requeue only receipts missing outcomes; successful duplicate requeues are harmless.
    param: receipts: An iterable of EvidenceItem instances representing the receipts to be checked.
    param: has_outcome: A callable that takes an EvidenceItem and returns True if it has an outcome, False otherwise.
    param: requeue: A callable that takes an EvidenceItem and requeues it for processing.
    return: The number of receipts that were requeued.
    """
    count = 0
    for receipt in receipts:
        if not has_outcome(receipt):
            requeue(receipt)
            count += 1
    return count
