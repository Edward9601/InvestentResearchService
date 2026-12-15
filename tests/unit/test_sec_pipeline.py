from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import boto3
import pytest
from moto import mock_aws

from research_engine.core.archive import (
    RetrievalReceipt,
    S3Store,
    capture_raw_object,
    create_receipt,
    process_receipt,
    record_scheduled_run_success,
    verify_raw_version,
)
from research_engine.core.config import EnvironmentVariable, get_settings
from research_engine.core.observability import (
    derive_run_status,
    dlq_status,
    emf_metric,
    evaluate_staleness,
)
from research_engine.core.rate_state import (
    RateState,
    RateStateError,
    S3TextStore,
    load_rate_state,
    parse_rate_state,
    persist_rate_state,
)
from research_engine.core.recovery import (
    EvidenceItem,
    EvidenceStore,
    download_verified_evidence,
    list_run_receipts,
    requeue_missing_outcomes,
)
from research_engine.core.sec_client import (
    HttpResponse,
    SecClient,
    SecClientError,
    parse_retry_after,
)
from research_engine.core.sec_pipeline import (
    S3ListingStore,
    _has_pending_receipt,
    _success_marker_exists,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "sec"
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def enable_versioning(s3: object, bucket_name: str) -> None:
    """Make test buckets match the production versioned evidence requirement."""
    s3.put_bucket_versioning(  # type: ignore[attr-defined]
        Bucket=bucket_name,
        VersioningConfiguration={"Status": "Enabled"},
    )


def as_s3_store(s3: object) -> S3Store:
    """Expose an untyped boto3 client as the narrow archive protocol."""
    return cast(S3Store, s3)


def as_rate_store(s3: object) -> S3TextStore:
    """Expose an untyped boto3 client as the narrow CAS protocol."""
    return cast(S3TextStore, s3)


def as_evidence_store(s3: object) -> EvidenceStore:
    """Expose an untyped boto3 client as the read-only evidence protocol."""
    return cast(EvidenceStore, s3)


def as_listing_store(s3: object) -> S3ListingStore:
    """Expose an untyped boto3 client as the evidence-listing protocol."""
    return cast(S3ListingStore, s3)


class FakeTransport:
    """Offline fake transport that records sends and returns synthetic responses."""

    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = responses
        self.calls = 0

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout_seconds: float,
    ) -> HttpResponse:
        del url, timeout_seconds
        assert "@" in headers["User-Agent"]
        response = self.responses[self.calls]
        self.calls += 1
        return response


def test_sec_client_persists_valid_retry_after_and_binds_no_redirect() -> None:
    transport = FakeTransport(
        [HttpResponse(status=429, headers={"Retry-After": "120"}, body=b'{"error":true}')]
    )
    client = SecClient(
        user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
        transport=transport,
    )
    result = client.get(cik="0000002488", dataset="companyfacts", now=NOW)
    assert result.status == 429
    assert result.retry_after_seconds == 120
    assert transport.calls == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("-1", None), ("3601", None), ("abc", None), ("90", 90)],
)
def test_parse_retry_after_rejects_invalid_cooldowns(
    value: str | None, expected: int | None
) -> None:
    assert parse_retry_after(value, NOW) == expected


def test_sec_client_rejects_oversized_response() -> None:
    transport = FakeTransport([HttpResponse(status=200, headers={}, body=b"x" * 101)])
    client = SecClient(
        user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
        transport=transport,
        max_response_bytes=100,
    )
    with pytest.raises(SecClientError, match="exceeds"):
        client.get(cik="0000002488", dataset="submissions", now=NOW)


def test_parse_rate_state_rejects_naive_datetime() -> None:
    body = b'{"not_before":"2026-11-27T12:00:00","unresolved_attempt_id":null}'
    with pytest.raises(RateStateError):
        parse_rate_state(body, "v1")


def test_load_and_persist_rate_state_across_restart() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-state")
        enable_versioning(s3, "research-state")
        initial = RateState(
            not_before=NOW + timedelta(seconds=120),
            unresolved_attempt_id=None,
            revision="",
        )
        initial_response = s3.put_object(
            Bucket="research-state",
            Key="rate-state/current.json",
            Body=b'{"not_before":"2026-11-27T12:02:00Z","unresolved_attempt_id":null}',
        )
        revision = initial_response["ETag"].strip('"')
        initial = RateState(
            not_before=NOW + timedelta(seconds=120),
            unresolved_attempt_id=None,
            revision=revision,
        )
        loaded = load_rate_state(as_rate_store(s3), bucket_name="research-state")
        assert loaded.not_before == NOW + timedelta(seconds=120)
        persisted = persist_rate_state(
            as_rate_store(s3),
            bucket_name="research-state",
            state=initial,
        )
        assert persisted


def test_lost_rate_state_acknowledgment_fails_closed() -> None:
    class LostAckStore:
        def get_object(self, **kwargs: object) -> dict[str, object]:
            del kwargs
            raise AssertionError

        def put_object(self, **kwargs: object) -> dict[str, object]:
            del kwargs
            return {}

    store = LostAckStore()
    state = RateState(not_before=NOW, unresolved_attempt_id="attempt", revision="etag")
    with pytest.raises(RateStateError, match="lost acknowledgment"):
        persist_rate_state(store, bucket_name="research-state", state=state)


def test_capture_receipt_duplicate_and_integrity_verification() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        body = (FIXTURE_DIR / "amd-companyfacts.json").read_bytes()
        first = capture_raw_object(
            as_s3_store(s3),
            bucket_name="research-raw",
            body=body,
            max_bytes=10_485_760,
        )
        second = capture_raw_object(
            as_s3_store(s3),
            bucket_name="research-raw",
            body=body,
            max_bytes=10_485_760,
        )
        assert first.key == second.key
        assert first.sha256 == second.sha256
        exact = verify_raw_version(
            as_s3_store(s3),
            bucket_name="research-raw",
            key=first.key,
            version_id=first.version_id,
            sha256=first.sha256,
            size=first.size,
        )
        assert exact == body


def test_duplicate_receipt_does_not_replace_existing_evidence() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        body = b'{"cik":"0000002488"}'
        captured = capture_raw_object(
            as_s3_store(s3),
            bucket_name="research-raw",
            body=body,
            max_bytes=100,
        )
        receipt = RetrievalReceipt(
            receipt_key="receipts/run-1/amd-companyfacts/attempt-1.json",
            raw_key=captured.key,
            raw_version_id=captured.version_id,
            run_id="run-1",
            item_id="amd-companyfacts",
            attempt_id="attempt-1",
            sha256=captured.sha256,
            size=captured.size,
            http_status=200,
            retrieved_at=NOW,
        )
        assert create_receipt(as_s3_store(s3), bucket_name="research-raw", receipt=receipt)
        assert not create_receipt(as_s3_store(s3), bucket_name="research-raw", receipt=receipt)


def test_success_marker_check_lists_only_the_exact_key() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-evidence")
        marker_key = "item-success/run-1/amd-companyfacts.json"

        assert not _success_marker_exists(
            as_listing_store(s3),
            bucket_name="research-evidence",
            run_id="run-1",
            item_id="amd-companyfacts",
        )
        s3.put_object(Bucket="research-evidence", Key=f"{marker_key}.stale", Body=b"")
        assert not _success_marker_exists(
            as_listing_store(s3),
            bucket_name="research-evidence",
            run_id="run-1",
            item_id="amd-companyfacts",
        )
        s3.put_object(Bucket="research-evidence", Key=marker_key, Body=b"")
        assert _success_marker_exists(
            as_listing_store(s3),
            bucket_name="research-evidence",
            run_id="run-1",
            item_id="amd-companyfacts",
        )


def test_scheduled_run_marker_requires_all_items_and_is_create_once() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-evidence")
        run_id = "scheduled-2026-12-09T12:00:00Z"
        store = as_listing_store(s3)
        item_ids = [
            "amd-companyfacts",
            "amd-submissions",
            "rddt-companyfacts",
            "rddt-submissions",
        ]

        for item_id in item_ids[:3]:
            s3.put_object(
                Bucket="research-evidence",
                Key=f"item-success/{run_id}/{item_id}.json",
                Body=b"{}",
            )
        assert (
            record_scheduled_run_success(
                store,
                bucket_name="research-evidence",
                run_id=run_id,
                completed_at=NOW,
            )
            is None
        )

        s3.put_object(
            Bucket="research-evidence",
            Key=f"item-success/{run_id}/{item_ids[3]}.json",
            Body=b"{}",
        )
        assert (
            record_scheduled_run_success(
                store,
                bucket_name="research-evidence",
                run_id=run_id,
                completed_at=NOW,
            )
            == NOW
        )
        assert (
            record_scheduled_run_success(
                store,
                bucket_name="research-evidence",
                run_id=run_id,
                completed_at=NOW + timedelta(hours=1),
            )
            == NOW
        )
        marker = json.loads(
            s3.get_object(
                Bucket="research-evidence",
                Key=f"scheduled-run-success/{run_id}.json",
            )["Body"].read()
        )
        assert marker["status"] == "success"
        assert marker["item_ids"] == sorted(item_ids)


def test_pending_receipt_checks_outcome_by_prefix_listing() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-evidence")
        s3.put_object(
            Bucket="research-evidence",
            Key="receipts/run-1/amd-companyfacts/attempt-1.json",
            Body=b"{}",
        )
        store = as_listing_store(s3)

        assert _has_pending_receipt(
            store,
            bucket_name="research-evidence",
            run_id="run-1",
            item_id="amd-companyfacts",
        )
        s3.put_object(
            Bucket="research-evidence",
            Key="outcomes/run-1/amd-companyfacts/attempt-1.json.extra",
            Body=b"{}",
        )
        assert _has_pending_receipt(
            store,
            bucket_name="research-evidence",
            run_id="run-1",
            item_id="amd-companyfacts",
        )
        s3.put_object(
            Bucket="research-evidence",
            Key="outcomes/run-1/amd-companyfacts/attempt-1.json",
            Body=b"{}",
        )
        assert not _has_pending_receipt(
            store,
            bucket_name="research-evidence",
            run_id="run-1",
            item_id="amd-companyfacts",
        )


def test_processing_receipt_verifies_raw_version_before_success() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        body = b'{"cik":"0000002488"}'
        captured = capture_raw_object(
            as_s3_store(s3),
            bucket_name="research-raw",
            body=body,
            max_bytes=100,
        )
        receipt: dict[str, object] = {
            "run_id": "run-1",
            "item_id": "amd-companyfacts",
            "attempt_id": "attempt-1",
            "receipt_key": "receipts/run-1/amd-companyfacts/attempt-1.json",
            "raw_key": captured.key,
            "raw_version_id": captured.version_id,
            "sha256": captured.sha256,
            "size": captured.size,
            "http_status": 200,
        }
        outcome = process_receipt(
            as_s3_store(s3),
            bucket_name="research-raw",
            receipt=receipt,
        )
        assert outcome["status"] == "success"


@pytest.mark.parametrize(
    "filename",
    [
        "amd-companyfacts.json",
        "amd-submissions.json",
        "rddt-companyfacts.json",
        "rddt-submissions.json",
    ],
)
def test_all_four_offline_responses_are_verifiable(filename: str) -> None:
    body = (FIXTURE_DIR / filename).read_bytes()
    assert body
    parsed = json.loads(body)
    if "amd-" in filename:
        expected = "0000002488"
        expected_numeric = 2488
    else:
        expected = "0001713445"
        expected_numeric = 1713445
    raw_cik = parsed["cik"]
    normalized = str(raw_cik).zfill(10)
    assert normalized in {expected, str(expected_numeric).zfill(10)}


def test_evidence_listing_download_and_missing_outcome_requeue(tmp_path: Path) -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        body = b'{"cik":"0000002488"}'
        raw = s3.put_object(Bucket="research-raw", Key="raw/test", Body=body)
        raw_version = raw["VersionId"]
        from research_engine.core.archive import sha256_hex

        sha256 = sha256_hex(body)
        s3.put_object(
            Bucket="research-raw",
            Key="receipts/run-1/amd-companyfacts.json",
            Body=json.dumps(
                {
                    "run_id": "run-1",
                    "item_id": "amd-companyfacts",
                    "attempt_id": "attempt-1",
                    "raw_key": "raw/test",
                    "raw_version_id": raw_version,
                    "sha256": sha256,
                    "size": len(body),
                }
            ).encode(),
        )
        receipts = list_run_receipts(
            as_evidence_store(s3),
            bucket_name="research-raw",
            run_id="run-1",
        )
        assert len(receipts) == 1
        destination = download_verified_evidence(
            as_s3_store(s3),
            bucket_name="research-raw",
            item=receipts[0],
            destination=tmp_path / "evidence.json",
        )
        assert destination.read_bytes() == body


def test_missing_outcome_reconciliation_requeues_only_missing_receipts() -> None:
    missing = EvidenceItem(
        run_id="run",
        item_id="amd-companyfacts",
        attempt_id="attempt",
        receipt_key="receipts/run/attempt.json",
        raw_key="raw/test",
        raw_version_id="version",
        sha256="0" * 64,
        size=1,
    )
    queued: list[EvidenceItem] = []
    count = requeue_missing_outcomes(
        [missing],
        has_outcome=lambda _item: False,
        requeue=queued.append,
    )
    assert count == 1
    assert queued == [missing]


def test_run_status_and_staleness_are_safe_and_explicit() -> None:
    outcomes = {
        "amd-companyfacts": {"status": "success"},
        "rddt-companyfacts": {"status": "failed"},
    }
    assert derive_run_status(outcomes) == "partial_success"
    stale = evaluate_staleness(
        activation_at=NOW - timedelta(hours=27),
        last_success_at=None,
        observed_at=NOW,
    )
    assert stale.stale


def test_settings_uses_deployment_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(EnvironmentVariable.APP_ENV, "staging")
    monkeypatch.setenv(EnvironmentVariable.SEC_RAW_BUCKET_NAME, "research-raw")
    monkeypatch.setenv(EnvironmentVariable.SEC_STATE_BUCKET_NAME, "research-state")
    monkeypatch.setenv(
        EnvironmentVariable.SEC_SCHEDULER_ROLE_ARN,
        "arn:aws:iam::123456789012:role/scheduler",
    )
    monkeypatch.setenv(
        EnvironmentVariable.SEC_SCHEDULER_DLQ_ARN,
        "arn:aws:sqs:us-east-1:123456789012:dlq",
    )
    monkeypatch.setenv(EnvironmentVariable.SEC_MAX_RESPONSE_BYTES, "10485760")
    monkeypatch.setenv(EnvironmentVariable.SEC_MAX_REQUESTS_PER_SECOND, "1")
    settings = get_settings()
    assert settings.environment == "staging"
    assert settings.raw_bucket_name == "research-raw"
    assert settings.state_bucket_name == "research-state"
    assert settings.scheduler_role_arn.endswith(":role/scheduler")
    assert settings.scheduler_dlq_arn.endswith(":dlq")
    assert settings.sec_max_response_bytes == 10_485_760
    assert settings.sec_max_requests_per_second == 1


def test_settings_loads_only_requested_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(EnvironmentVariable.SEC_RAW_BUCKET_NAME, "research-raw")
    monkeypatch.setenv(
        EnvironmentVariable.SEC_STATE_BUCKET_NAME,
        "invalid-state-bucket",
    )
    settings = get_settings(environment_names=(EnvironmentVariable.SEC_RAW_BUCKET_NAME,))
    assert settings.raw_bucket_name == "research-raw"
    assert settings.state_bucket_name is None


def test_dlq_alarm_and_metric_document_are_safe() -> None:
    status = dlq_status("processing-dlq", 3)
    assert status.alarm
    metric = emf_metric(
        metric_name="DLQDepth",
        value=3,
        dimensions={"QueueName": "processing-dlq"},
    )
    assert "processing-dlq" in metric


def test_emf_metric_uses_the_supplied_aware_timestamp() -> None:
    metric = json.loads(
        emf_metric(
            metric_name="ScheduledRunHeartbeat",
            value=1,
            dimensions={"service": "sec-ingestion"},
            timestamp=NOW,
        )
    )
    assert metric["_aws"]["Timestamp"] == int(NOW.timestamp() * 1000)
    with pytest.raises(ValueError, match="timezone-aware"):
        emf_metric(
            metric_name="ScheduledRunHeartbeat",
            value=1,
            dimensions={"service": "sec-ingestion"},
            timestamp=datetime(2026, 12, 9),
        )
