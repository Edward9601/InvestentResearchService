from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from research_engine.core.config import EnvironmentVariable, get_settings
from research_engine.core.observability import (
    derive_run_status,
    dlq_status,
    emf_metric,
    redact_safe_text,
)
from research_engine.ingestion.archive import (
    ArchiveError,
    RetrievalReceipt,
    S3Store,
    capture_raw_object,
    create_receipt,
    process_receipt,
    record_outcome,
    record_scheduled_run_success,
    verify_raw_version,
)
from research_engine.ingestion.rate_state import (
    RateState,
    RateStateError,
    S3TextStore,
    load_rate_state,
    parse_rate_state,
    persist_rate_state,
)
from research_engine.ingestion.recovery import (
    EvidenceItem,
    EvidenceStore,
    ReconciliationError,
    ReconciliationStore,
    download_verified_evidence,
    inspect_run_reconciliation,
    list_run_receipts,
    requeue_missing_outcomes,
)
from research_engine.ingestion.sec_client import (
    HttpResponse,
    SecClient,
    SecClientError,
    SecResponseTooLarge,
    parse_retry_after,
)
from research_engine.ingestion.sec_ingestion import (
    ConfigurationError,
    IngestionConfig,
    bind_run_scope,
    item_id_for,
    parse_fetch_event,
    parse_item_id,
)
from research_engine.ingestion.sec_pipeline import (
    S3ListingStore,
    _has_pending_receipt,
    _schedule_deferred_retry,
    _success_marker_exists,
    fetch_company,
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
        max_response_bytes: int,
    ) -> HttpResponse:
        del url, timeout_seconds, max_response_bytes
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
    result = client.get(cik="0000002488", dataset="companyfacts")
    assert result.status == 429
    assert result.retry_after_seconds == 120
    assert transport.calls == 1


def test_sec_client_uses_response_completion_time_for_receipt_and_retry_after() -> None:
    completion_time = NOW + timedelta(seconds=20)
    clock_time = [NOW]

    class DelayedTransport:
        def get(
            self,
            url: str,
            headers: Mapping[str, str],
            timeout_seconds: float,
            max_response_bytes: int,
        ) -> HttpResponse:
            del url, headers, timeout_seconds, max_response_bytes
            clock_time[0] = completion_time
            return HttpResponse(
                status=429,
                headers={"Retry-After": "Fri, 27 Nov 2026 12:00:35 GMT"},
                body=b'{"error":true}',
            )

    def clock() -> datetime:
        return clock_time[0]

    client = SecClient(
        user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
        transport=DelayedTransport(),
        clock=clock,
    )

    result = client.get(cik="0000002488", dataset="companyfacts")

    assert result.retrieved_at == completion_time
    assert result.retry_after_seconds == 15


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("-1", None),
        ("abc", None),
        ("90", 90),
        ("3601", 3601),
        ("999999", 86_400),
        ("Fri, 27 Nov 2026 12:02:00 GMT", 120),
        ("Fri, 27 Nov 2026 11:59:00 GMT", None),
        ("2026-11-27T12:01:00Z", 60),
        ("2026-11-27T12:01:00", None),
        # int() would accept these; RFC 9110 delta-seconds is plain ASCII digits only.
        ("1_000", None),
        ("+5", None),
        ("\uff19\uff10", None),
        ("", None),
        (" 90 ", 90),
    ],
)
def test_parse_retry_after_bounds_cooldowns(value: str | None, expected: int | None) -> None:
    assert parse_retry_after(value, NOW) == expected


def test_sec_client_rejects_oversized_response() -> None:
    transport = FakeTransport([HttpResponse(status=200, headers={}, body=b"x" * 101)])
    client = SecClient(
        user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
        transport=transport,
        max_response_bytes=100,
    )
    with pytest.raises(SecClientError, match="exceeds"):
        client.get(cik="0000002488", dataset="submissions")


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
        s3.create_bucket(Bucket="research-state")
        bind_run_scope(
            s3,
            "research-state",
            parse_fetch_event(
                {
                    "run_id": "run",
                    "company": "AMD",
                    "canonical_scope": ["AMD"],
                    "origin": "manual",
                }
            ),
        )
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
        body = b'{"cik":"0000002488","facts":{}}'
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
        from research_engine.ingestion.archive import sha256_hex

        sha256 = sha256_hex(body)
        s3.put_object(
            Bucket="research-raw",
            Key="receipts/run-1/amd-companyfacts/attempt-1.json",
            Body=json.dumps(
                {
                    "run_id": "run-1",
                    "item_id": "amd-companyfacts",
                    "attempt_id": "attempt-1",
                    "raw_key": "raw/test",
                    "raw_version_id": raw_version,
                    "sha256": sha256,
                    "size": len(body),
                    "http_status": 200,
                    "retrieved_at": NOW.isoformat(),
                }
            ).encode(),
        )
        receipts = list_run_receipts(
            as_evidence_store(s3),
            bucket_name="research-raw",
            run_id="run-1",
        )
        assert len(receipts) == 1
        assert receipts[0].company == "AMD"
        assert receipts[0].dataset == "companyfacts"
        assert receipts[0].status == "pending"
        assert receipts[0].attempt_count == 1
        assert receipts[0].retrieved_at == NOW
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


def test_reconciliation_notification_requeues_existing_receipt_only() -> None:
    from urllib.parse import unquote_plus

    from scripts.sec_reconcile import _notification_body

    receipt = EvidenceItem(
        run_id="run",
        item_id="amd-companyfacts",
        attempt_id="attempt",
        receipt_key="receipts/run/amd-companyfacts/attempt.json",
        raw_key="raw/object",
        raw_version_id="version",
        sha256="0" * 64,
        size=1,
    )
    notification = json.loads(_notification_body("evidence-bucket", receipt))

    record = notification["Records"][0]
    assert record["eventName"] == "ObjectCreated:Put"
    assert record["s3"]["bucket"]["name"] == "evidence-bucket"
    assert unquote_plus(record["s3"]["object"]["key"]) == receipt.receipt_key


def test_reconciliation_waits_for_bounded_age_and_reports_durable_status() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-state")
        s3.create_bucket(Bucket="research-evidence")
        run_id = "run-reconcile"
        scope = json.dumps(
            {"companies": ["AMD"], "datasets": ["companyfacts", "submissions"]},
            separators=(",", ":"),
        )
        s3.put_object(
            Bucket="research-state",
            Key=f"run-scope/{run_id}.json",
            Body=json.dumps({"run_id": run_id, "canonical_scope": scope}).encode(),
        )

        def put_receipt(item_id: str, attempt_id: str) -> None:
            s3.put_object(
                Bucket="research-evidence",
                Key=f"receipts/{run_id}/{item_id}/{attempt_id}.json",
                Body=json.dumps(
                    {
                        "run_id": run_id,
                        "item_id": item_id,
                        "attempt_id": attempt_id,
                        "raw_key": "raw/object",
                        "raw_version_id": "version",
                        "sha256": "0" * 64,
                        "size": 1,
                        "http_status": 200,
                        "retrieved_at": NOW.isoformat(),
                    }
                ).encode(),
            )

        put_receipt("amd-companyfacts", "attempt-pending")
        put_receipt("amd-submissions", "attempt-failed")
        s3.put_object(
            Bucket="research-evidence",
            Key=f"outcomes/{run_id}/amd-submissions/attempt-failed.json",
            Body=b'{"status":"failed","reason":"http_error"}',
        )

        now = datetime.now(UTC)
        store = cast(ReconciliationStore, s3)
        young = inspect_run_reconciliation(
            store,
            state_bucket_name="research-state",
            evidence_bucket_name="research-evidence",
            run_id=run_id,
            now=now,
            minimum_age=timedelta(minutes=15),
        )
        assert young.missing_outcomes == ()
        assert young.item_statuses == {
            "amd-companyfacts": "pending",
            "amd-submissions": "failed",
        }
        assert young.status == "in_progress"

        aged = inspect_run_reconciliation(
            store,
            state_bucket_name="research-state",
            evidence_bucket_name="research-evidence",
            run_id=run_id,
            now=now + timedelta(minutes=20),
            minimum_age=timedelta(minutes=15),
        )
        assert [item.attempt_id for item in aged.missing_outcomes] == ["attempt-pending"]

        s3.put_object(
            Bucket="research-evidence",
            Key=f"outcomes/{run_id}/amd-companyfacts/attempt-pending.json",
            Body=b'{"status":"failed","reason":"http_error"}',
        )
        recovered = inspect_run_reconciliation(
            store,
            state_bucket_name="research-state",
            evidence_bucket_name="research-evidence",
            run_id=run_id,
            now=now + timedelta(minutes=20),
            minimum_age=timedelta(minutes=15),
        )
        assert recovered.missing_outcomes == ()
        assert recovered.status == "failure"


def test_run_status_is_safe_and_explicit() -> None:
    outcomes = {
        "amd-companyfacts": {"status": "success"},
        "rddt-companyfacts": {"status": "failed"},
    }
    assert derive_run_status(outcomes) == "partial_success"


def test_redact_safe_text_removes_urls_and_contact_values() -> None:
    redacted = redact_safe_text(
        "GET https://data.sec.gov/api/xbrl/companyfacts/CIK0000002488.json as ops@example.com"
    )
    assert "sec.gov" not in redacted
    assert "ops@example.com" not in redacted
    assert "[REDACTED_URL]" in redacted


@pytest.mark.parametrize("header", ["Bearer \t test-token", "Authorization \t: \t test-token"])
def test_redact_safe_text_removes_auth_with_or_without_delimiter(header: str) -> None:
    assert redact_safe_text(f"prefix {header} suffix") == "prefix [REDACTED_AUTH] suffix"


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


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "synthetic"}}, "Operation")


def _process(
    s3: object, body: bytes, *, http_status: object = 200, item_id: str = "amd-companyfacts"
) -> Mapping[str, object]:
    captured = capture_raw_object(
        as_s3_store(s3), bucket_name="research-raw", body=body, max_bytes=1_000
    )
    return process_receipt(
        as_s3_store(s3),
        bucket_name="research-raw",
        receipt={
            "run_id": "run-1",
            "item_id": item_id,
            "attempt_id": "attempt-1",
            "receipt_key": f"receipts/run-1/{item_id}/attempt-1.json",
            "raw_key": captured.key,
            "raw_version_id": captured.version_id,
            "sha256": captured.sha256,
            "size": captured.size,
            "http_status": http_status,
        },
    )


@pytest.mark.parametrize(
    ("body", "http_status", "status", "reason"),
    [
        (b'{"cik":"0000002488","facts":{}}', 200, "success", "validated"),
        (b'{"cik":2488,"facts":{}}', 200, "success", "validated"),
        (b'{"error":"throttled"}', 429, "failed", "http_error"),
        (b"not-json", 200, "failed", "invalid_json"),
        (b"[1,2]", 200, "failed", "invalid_json"),
        (b'{"cik":"0001713445"}', 200, "failed", "cik_mismatch"),
        (b'{"cik":"0000002488"}', 200, "failed", "shape_mismatch"),
        (b'{"cik":"0000002488","facts":[]}', 200, "failed", "shape_mismatch"),
        (b'{"cik":"0000002488"}', True, "failed", "integrity_mismatch"),
    ],
)
def test_process_receipt_records_allowlisted_outcome(
    body: bytes, http_status: object, status: str, reason: str
) -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        outcome = _process(s3, body, http_status=http_status)
        assert (outcome["status"], outcome["reason"]) == (status, reason)
        success_markers = s3.list_objects_v2(Bucket="research-raw", Prefix="item-success/")
        assert ("Contents" in success_markers) == (status == "success")


def test_submissions_item_requires_filings_not_facts() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        wrong = _process(s3, b'{"cik":"0000002488","facts":{}}', item_id="amd-submissions")
        assert (wrong["status"], wrong["reason"]) == ("failed", "shape_mismatch")
        right = _process(s3, b'{"cik":"0000002488","filings":{}}', item_id="amd-submissions")
        assert right["status"] == "success"


def test_record_outcome_reports_whether_it_created_the_outcome() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        store = as_s3_store(s3)
        args = {"run_id": "run-1", "item_id": "amd-companyfacts", "attempt_id": "attempt-1"}
        outcome = {"status": "success", "reason": "validated"}
        marker = "receipts/run-1/amd-companyfacts/attempt-1.json"
        assert record_outcome(
            store, bucket_name="research-raw", outcome=outcome, success_receipt_key=marker, **args
        )
        # A duplicate delivery replays the write and must be reported as not newly created.
        assert not record_outcome(
            store, bucket_name="research-raw", outcome=outcome, success_receipt_key=marker, **args
        )


def test_failed_http_capture_is_reported_separately_from_completed_items() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        # The 5xx has no Retry-After on a non-throttle status, so no deferral is scheduled.
        transport = FakeTransport(
            [
                HttpResponse(status=500, headers={}, body=b"{}"),
                HttpResponse(status=200, headers={}, body=b"{}"),
            ]
        )
        times = iter([NOW, NOW + timedelta(seconds=2)])
        result = fetch_company(
            parse_fetch_event({"run_id": "run-1", "company": "AMD", "canonical_scope": ["AMD"]}),
            config=_config(),
            s3=as_listing_store(s3),
            sec_client=SecClient(
                user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
                transport=transport,
                max_response_bytes=100,
                clock=lambda: NOW,
            ),
            scheduler=RecordingScheduler(),
            fetch_lambda_arn="arn:aws:lambda:us-east-1:123456789012:function:fetch",
            scheduler_role_arn="arn:aws:iam::123456789012:role/scheduler",
            scheduler_dlq_arn="arn:aws:sqs:us-east-1:123456789012:dlq",
            now=NOW,
            clock=lambda: next(times),
        )
        assert result["status"] == "captured_with_errors"
        assert result["failed_items"] == ["amd-companyfacts"]
        assert result["completed_items"] == ["amd-submissions"]


def test_process_receipt_rejects_unknown_item_instead_of_guessing_company() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        enable_versioning(s3, "research-raw")
        with pytest.raises(ArchiveError, match="unknown SEC item"):
            _process(s3, b'{"cik":"0001713445"}', item_id="msft-companyfacts")


@pytest.mark.parametrize("size", [True, "1", None])
def test_process_receipt_rejects_non_integer_size(size: object) -> None:
    with pytest.raises(ArchiveError, match="size"):
        process_receipt(
            cast(S3Store, object()),
            bucket_name="research-raw",
            receipt={
                "run_id": "r",
                "item_id": "amd-companyfacts",
                "attempt_id": "a",
                "raw_key": "raw/x",
                "raw_version_id": "v",
                "sha256": "0" * 64,
                "size": size,
            },
        )


def test_item_ids_round_trip_and_reject_unknown_values() -> None:
    assert parse_item_id(item_id_for("RDDT", "submissions")) == ("RDDT", "submissions")
    for bad in ("amd", "msft-companyfacts", "amd-filings"):
        with pytest.raises(ValueError):
            parse_item_id(bad)


@pytest.mark.parametrize("run_id", ["a/b", "../x", "", " run", "run id"])
def test_fetch_event_rejects_run_ids_unsafe_for_s3_keys(run_id: str) -> None:
    with pytest.raises(ConfigurationError):
        parse_fetch_event({"run_id": run_id, "company": "AMD", "canonical_scope": ["AMD"]})


def test_sec_client_wraps_transport_failure_and_flags_oversize() -> None:
    class BrokenTransport:
        def get(
            self,
            url: str,
            headers: Mapping[str, str],
            timeout_seconds: float,
            max_response_bytes: int,
        ) -> HttpResponse:
            del url, headers, timeout_seconds, max_response_bytes
            raise TimeoutError("socket detail")

    client = SecClient(
        user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
        transport=BrokenTransport(),
    )
    with pytest.raises(SecClientError, match="transport attempt failed") as exc:
        client.get(cik="0000002488", dataset="submissions")
    assert not isinstance(exc.value, SecResponseTooLarge)
    with pytest.raises(SecClientError, match="contact identity"):
        SecClient(user_agent="no-contact", transport=BrokenTransport())


class RecordingScheduler:
    def __init__(self, error: ClientError | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, object]] = []

    def create_schedule(self, **kwargs: object) -> Mapping[str, object]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {}


def _schedule(scheduler: RecordingScheduler) -> str:
    return _schedule_deferred_retry(
        scheduler,
        event=parse_fetch_event({"run_id": "run-1", "company": "AMD", "canonical_scope": ["AMD"]}),
        not_before=NOW + timedelta(milliseconds=200),
        fetch_lambda_arn="arn:aws:lambda:us-east-1:123456789012:function:fetch",
        scheduler_role_arn="arn:aws:iam::123456789012:role/scheduler",
        scheduler_dlq_arn="arn:aws:sqs:us-east-1:123456789012:dlq",
    )


def test_deferred_retry_is_idempotent_on_schedule_name_conflict() -> None:
    first = RecordingScheduler()
    duplicate = RecordingScheduler(_client_error("ConflictException"))
    assert _schedule(first) == _schedule(duplicate)
    # Fractional cooldowns round up so the retry never fires before the gate opens.
    assert first.calls[0]["ScheduleExpression"] == "at(2026-11-27T12:00:01)"


def test_deferred_retry_propagates_other_scheduler_errors() -> None:
    with pytest.raises(ClientError):
        _schedule(RecordingScheduler(_client_error("AccessDeniedException")))


def _config() -> IngestionConfig:
    return IngestionConfig(
        sec_user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
        raw_bucket_name="research-raw",
        state_bucket_name="research-state",
        scheduler_role_arn="arn:aws:iam::123456789012:role/scheduler",
        scheduler_dlq_arn="arn:aws:sqs:us-east-1:123456789012:dlq",
        max_response_bytes=100,
        max_requests_per_second=1,
    )


def _seed_rate_state(s3: object, *, unresolved: str | None = None) -> None:
    s3.create_bucket(Bucket="research-raw")  # type: ignore[attr-defined]
    s3.create_bucket(Bucket="research-state")  # type: ignore[attr-defined]
    enable_versioning(s3, "research-raw")
    enable_versioning(s3, "research-state")
    s3.put_object(  # type: ignore[attr-defined]
        Bucket="research-state",
        Key="rate-state/current.json",
        Body=json.dumps(
            {
                "not_before": (NOW - timedelta(seconds=5)).isoformat(),
                "unresolved_attempt_id": unresolved,
            }
        ).encode(),
    )


def _fetch(
    s3: object, transport: FakeTransport, scheduler: RecordingScheduler
) -> Mapping[str, object]:
    return fetch_company(
        parse_fetch_event({"run_id": "run-1", "company": "AMD", "canonical_scope": ["AMD"]}),
        config=_config(),
        s3=as_listing_store(s3),
        sec_client=SecClient(
            user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
            transport=transport,
            max_response_bytes=100,
            clock=lambda: NOW,
        ),
        scheduler=scheduler,
        fetch_lambda_arn="arn:aws:lambda:us-east-1:123456789012:function:fetch",
        scheduler_role_arn="arn:aws:iam::123456789012:role/scheduler",
        scheduler_dlq_arn="arn:aws:sqs:us-east-1:123456789012:dlq",
        now=NOW,
    )


def test_oversized_response_resolves_rate_state_before_failing() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        transport = FakeTransport([HttpResponse(status=200, headers={}, body=b"x" * 101)])
        with pytest.raises(SecResponseTooLarge):
            _fetch(s3, transport, RecordingScheduler())
        state = load_rate_state(as_rate_store(s3), bucket_name="research-state")
        assert state.unresolved_attempt_id is None
        assert state.not_before == NOW + timedelta(seconds=1)


def test_transport_failure_leaves_attempt_unresolved_and_blocks_next_send() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        with pytest.raises(SecClientError):
            _fetch(s3, FakeTransport([]), RecordingScheduler())
        state = load_rate_state(as_rate_store(s3), bucket_name="research-state")
        assert state.unresolved_attempt_id is not None
        transport = FakeTransport([HttpResponse(status=200, headers={}, body=b"{}")])
        with pytest.raises(RateStateError, match="operator review"):
            _fetch(s3, transport, RecordingScheduler())
        assert transport.calls == 0


def test_retry_after_on_last_item_defers_follow_up() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        s3.put_object(
            Bucket="research-raw", Key="item-success/run-1/amd-companyfacts.json", Body=b"{}"
        )
        transport = FakeTransport(
            [HttpResponse(status=429, headers={"Retry-After": "120"}, body=b"{}")]
        )
        scheduler = RecordingScheduler()
        result = _fetch(s3, transport, scheduler)
        assert result["status"] == "deferred"
        # The throttled response is archived but is not a collected dataset.
        assert result["completed_items"] == ["amd-companyfacts"]
        assert result["failed_items"] == ["amd-submissions"]
        assert scheduler.calls[0]["ScheduleExpression"] == "at(2026-11-27T12:02:00)"


def test_second_dataset_is_fetched_inline_once_the_real_clock_passes_the_gate() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        transport = FakeTransport(
            [
                HttpResponse(status=200, headers={}, body=b"{}"),
                HttpResponse(status=200, headers={}, body=b"{}"),
            ]
        )
        scheduler = RecordingScheduler()
        # The first item reserves a 1s gate; the clock read for the second item is 2s later.
        times = iter([NOW, NOW + timedelta(seconds=2)])
        result = fetch_company(
            parse_fetch_event({"run_id": "run-1", "company": "AMD", "canonical_scope": ["AMD"]}),
            config=_config(),
            s3=as_listing_store(s3),
            sec_client=SecClient(
                user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
                transport=transport,
                max_response_bytes=100,
                clock=lambda: NOW,
            ),
            scheduler=scheduler,
            fetch_lambda_arn="arn:aws:lambda:us-east-1:123456789012:function:fetch",
            scheduler_role_arn="arn:aws:iam::123456789012:role/scheduler",
            scheduler_dlq_arn="arn:aws:sqs:us-east-1:123456789012:dlq",
            now=NOW,
            clock=lambda: next(times),
        )
        assert result["status"] == "captured"
        assert transport.calls == 2
        assert scheduler.calls == []


def test_second_dataset_still_defers_while_the_gate_is_closed() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        transport = FakeTransport([HttpResponse(status=200, headers={}, body=b"{}")])
        scheduler = RecordingScheduler()
        result = _fetch(s3, transport, scheduler)
        # With the clock frozen at the invocation start the 1s gate has not opened yet.
        assert result["status"] == "deferred"
        assert transport.calls == 1
        assert scheduler.calls[0]["ScheduleExpression"] == "at(2026-11-27T12:00:01)"


def test_throttle_response_without_retry_after_defers_follow_up_work() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        transport = FakeTransport([HttpResponse(status=429, headers={}, body=b"{}")])
        scheduler = RecordingScheduler()
        result = _fetch(s3, transport, scheduler)
        assert result["status"] == "deferred"
        # A default ten-minute cooldown stops the next dataset or a duplicate delivery.
        assert scheduler.calls[0]["ScheduleExpression"] == "at(2026-11-27T12:10:00)"
        state = load_rate_state(as_rate_store(s3), bucket_name="research-state")
        assert state.not_before == NOW + timedelta(seconds=600)
        assert transport.calls == 1


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        (429, {}, 600),
        (403, {}, 600),
        (503, {}, 600),
        (429, {"Retry-After": "abc"}, 600),
        (429, {"Retry-After": "Fri, 27 Nov 2026 11:00:00 GMT"}, 600),
        (429, {"Retry-After": "120"}, 120),
        # HTTP field names are case-insensitive, so a lower-cased header must still apply.
        (429, {"retry-after": "120"}, 120),
        (200, {"RETRY-AFTER": "30"}, 30),
        (200, {}, None),
        (404, {}, None),
    ],
)
def test_sec_client_cooldown_for_throttle_statuses_and_header_casing(
    status: int, headers: dict[str, str], expected: int | None
) -> None:
    client = SecClient(
        user_agent="PersonalResearch/1.0 (contact: maintainer@example.com)",
        transport=FakeTransport([HttpResponse(status=status, headers=headers, body=b"{}")]),
        clock=lambda: NOW,
    )
    assert client.get(cik="0000002488", dataset="companyfacts").retry_after_seconds == expected


def test_fetch_skips_items_with_success_markers_without_sending() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        _seed_rate_state(s3)
        for item in ("amd-companyfacts", "amd-submissions"):
            s3.put_object(Bucket="research-raw", Key=f"item-success/run-1/{item}.json", Body=b"{}")
        transport = FakeTransport([])
        result = _fetch(s3, transport, RecordingScheduler())
        assert result["status"] == "captured"
        assert transport.calls == 0


def test_fetch_rejects_naive_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        fetch_company(
            parse_fetch_event({"run_id": "run-1", "company": "AMD", "canonical_scope": ["AMD"]}),
            config=_config(),
            s3=cast(S3ListingStore, object()),
            sec_client=cast(SecClient, object()),
            scheduler=RecordingScheduler(),
            fetch_lambda_arn="",
            scheduler_role_arn="",
            scheduler_dlq_arn="",
            now=datetime(2026, 11, 27),
        )


class StubTextStore:
    def __init__(
        self, get_response: Mapping[str, object] | None = None, error: ClientError | None = None
    ) -> None:
        self.get_response = get_response or {}
        self.error = error

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        if self.error is not None:
            raise self.error
        return self.get_response

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        if self.error is not None:
            raise self.error
        return {"ETag": '"next"'}


class _Body:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self) -> bytes:
        return self.data


@pytest.mark.parametrize(
    "body",
    [
        b"not-json",
        b"[]",
        b'{"unresolved_attempt_id":null}',
        b'{"not_before":"not-a-date","unresolved_attempt_id":null}',
        b'{"not_before":"2026-11-27T12:00:00Z","unresolved_attempt_id":5}',
    ],
)
def test_parse_rate_state_fails_closed_for_corrupt_records(body: bytes) -> None:
    with pytest.raises(RateStateError):
        parse_rate_state(body, "v1")


def test_load_rate_state_fails_closed_without_etag_or_object() -> None:
    body = b'{"not_before":"2026-11-27T12:00:00Z","unresolved_attempt_id":null}'
    with pytest.raises(RateStateError, match="revision"):
        load_rate_state(StubTextStore({"Body": _Body(body)}), bucket_name="b")
    with pytest.raises(RateStateError, match="NoSuchKey"):
        load_rate_state(StubTextStore(error=_client_error("NoSuchKey")), bucket_name="b")


@pytest.mark.parametrize(
    ("code", "message"),
    [("PreconditionFailed", "conflicting"), ("412", "conflicting"), ("AccessDenied", "unable")],
)
def test_persist_rate_state_maps_conditional_write_errors(code: str, message: str) -> None:
    state = RateState(not_before=NOW, unresolved_attempt_id=None, revision="etag")
    with pytest.raises(RateStateError, match=message):
        persist_rate_state(StubTextStore(error=_client_error(code)), bucket_name="b", state=state)


def test_persist_rate_state_writes_to_the_requested_key() -> None:
    calls: list[dict[str, object]] = []

    class Store(StubTextStore):
        def put_object(self, **kwargs: object) -> Mapping[str, object]:
            calls.append(kwargs)
            return {"ETag": '"next"'}

    state = RateState(not_before=NOW, unresolved_attempt_id=None, revision="etag")
    assert persist_rate_state(Store(), bucket_name="b", state=state, key="custom.json") == "next"
    assert calls[0]["Key"] == "custom.json"
    assert calls[0]["IfMatch"] == "etag"


class ScriptedStore:
    """Fake S3 whose operations return or raise scripted values, for fail-closed paths."""

    def __init__(self, **ops: object) -> None:
        self.ops = ops
        self.calls: list[tuple[str, dict[str, object]]] = []

    def _run(self, name: str, kwargs: dict[str, object]) -> Mapping[str, object]:
        self.calls.append((name, kwargs))
        value = self.ops.get(name, {})
        if callable(value):
            value = value(**kwargs)
        if isinstance(value, Exception):
            raise value
        return cast(Mapping[str, object], value)

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        return self._run("put_object", kwargs)

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        return self._run("get_object", kwargs)

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]:
        return self._run("list_objects_v2", kwargs)


@pytest.mark.parametrize(
    ("ops", "body", "message"),
    [
        ({}, b"", "empty"),
        ({}, b"x" * 11, "exceeds"),
        ({"put_object": _client_error("AccessDenied")}, b"{}", "write failed"),
        ({"put_object": {}}, b"{}", "lost acknowledgment"),
        ({"put_object": {"VersionId": "v"}, "get_object": {}}, b"{}", "verification failed"),
        (
            {"put_object": {"VersionId": "v"}, "get_object": {"Body": _Body(b"[]")}},
            b"{}",
            "checksum mismatch",
        ),
    ],
)
def test_capture_raw_object_fails_closed(ops: dict[str, object], body: bytes, message: str) -> None:
    with pytest.raises(ArchiveError, match=message):
        capture_raw_object(
            cast(S3Store, ScriptedStore(**ops)), bucket_name="b", body=body, max_bytes=10
        )


def test_capture_raw_object_reuses_existing_content_addressed_version() -> None:
    store = ScriptedStore(
        put_object=_client_error("PreconditionFailed"),
        get_object=lambda **kw: {"VersionId": "v1", "Body": _Body(b"{}")},
    )
    captured = capture_raw_object(cast(S3Store, store), bucket_name="b", body=b"{}", max_bytes=10)
    assert captured.version_id == "v1"


def test_create_receipt_propagates_unexpected_write_errors() -> None:
    receipt = RetrievalReceipt(
        receipt_key="receipts/r/amd-companyfacts/a.json",
        raw_key="raw/x",
        raw_version_id="v",
        run_id="r",
        item_id="amd-companyfacts",
        attempt_id="a",
        sha256="0" * 64,
        size=1,
        http_status=200,
        retrieved_at=NOW,
    )
    store = ScriptedStore(put_object=_client_error("AccessDenied"))
    with pytest.raises(ArchiveError, match="receipt write failed"):
        create_receipt(cast(S3Store, store), bucket_name="b", receipt=receipt)


@pytest.mark.parametrize(
    ("get_object", "message"),
    [
        (_client_error("NoSuchVersion"), "unavailable"),
        ({}, "body unavailable"),
        ({"Body": _Body(b"different")}, "integrity"),
    ],
)
def test_verify_raw_version_fails_closed(get_object: object, message: str) -> None:
    with pytest.raises(ArchiveError, match=message):
        verify_raw_version(
            cast(S3Store, ScriptedStore(get_object=get_object)),
            bucket_name="b",
            key="raw/x",
            version_id="v",
            sha256="0" * 64,
            size=2,
        )


def test_process_receipt_surfaces_outcome_and_marker_write_failures() -> None:
    body = b'{"cik":"0000002488","facts":{}}'
    from research_engine.ingestion.archive import sha256_hex

    receipt: dict[str, object] = {
        "run_id": "r",
        "item_id": "amd-companyfacts",
        "attempt_id": "a",
        "raw_key": "raw/x",
        "raw_version_id": "v",
        "sha256": sha256_hex(body),
        "size": len(body),
        "http_status": 200,
        "receipt_key": "receipts/r/amd-companyfacts/a.json",
    }
    failing = ScriptedStore(
        get_object=lambda **kw: {"Body": _Body(body)}, put_object=_client_error("AccessDenied")
    )
    with pytest.raises(ArchiveError, match="outcome write failed"):
        process_receipt(cast(S3Store, failing), bucket_name="b", receipt=receipt)

    def marker_fails(**kwargs: object) -> object:
        if str(kwargs["Key"]).startswith("item-success/"):
            return _client_error("AccessDenied")
        return _client_error("PreconditionFailed")

    duplicate_outcome = ScriptedStore(
        get_object=lambda **kw: {"Body": _Body(body)}, put_object=marker_fails
    )
    with pytest.raises(ArchiveError, match="success marker write failed"):
        process_receipt(cast(S3Store, duplicate_outcome), bucket_name="b", receipt=receipt)
    with pytest.raises(ArchiveError, match="identity"):
        process_receipt(cast(S3Store, failing), bucket_name="b", receipt={"run_id": "r"})


SCHEDULED_RUN = "scheduled-2026-12-09T12:00:00Z"
ALL_ITEM_KEYS = {
    "Contents": [
        {"Key": f"item-success/{SCHEDULED_RUN}/{item}.json"}
        for item in ("amd-companyfacts", "amd-submissions", "rddt-companyfacts", "rddt-submissions")
    ]
}


@pytest.mark.parametrize(
    ("get_object", "message"),
    [
        (_client_error("AccessDenied"), "could not be read"),
        ({}, "body is unavailable"),
        ({"Body": _Body(b"not-json")}, "invalid"),
        ({"Body": _Body(b'{"run_id":"other","status":"success"}')}, "invalid"),
        (
            {"Body": _Body(json.dumps({"run_id": SCHEDULED_RUN, "status": "success"}).encode())},
            "no completion",
        ),
        (
            {
                "Body": _Body(
                    json.dumps(
                        {"run_id": SCHEDULED_RUN, "status": "success", "completed_at": "bad"}
                    ).encode()
                )
            },
            "time is invalid",
        ),
        (
            {
                "Body": _Body(
                    json.dumps(
                        {
                            "run_id": SCHEDULED_RUN,
                            "status": "success",
                            "completed_at": "2026-12-09T12:00:00",
                        }
                    ).encode()
                )
            },
            "timezone-aware",
        ),
    ],
)
def test_existing_scheduled_marker_must_be_valid(get_object: object, message: str) -> None:
    store = ScriptedStore(
        list_objects_v2=ALL_ITEM_KEYS,
        put_object=_client_error("PreconditionFailed"),
        get_object=get_object,
    )
    with pytest.raises(ArchiveError, match=message):
        record_scheduled_run_success(
            cast(S3ListingStore, store), bucket_name="b", run_id=SCHEDULED_RUN, completed_at=NOW
        )


@pytest.mark.parametrize(
    ("run_id", "completed_at", "ops", "error"),
    [
        (SCHEDULED_RUN, datetime(2026, 12, 9), {}, ValueError),
        (SCHEDULED_RUN, NOW, {"list_objects_v2": {"Contents": "bad"}}, ArchiveError),
        (
            SCHEDULED_RUN,
            NOW,
            {"list_objects_v2": ALL_ITEM_KEYS, "put_object": _client_error("AccessDenied")},
            ArchiveError,
        ),
    ],
)
def test_scheduled_marker_rejects_invalid_inputs_and_write_failures(
    run_id: str, completed_at: datetime, ops: dict[str, object], error: type[Exception]
) -> None:
    with pytest.raises(error):
        record_scheduled_run_success(
            cast(S3ListingStore, ScriptedStore(**ops)),
            bucket_name="b",
            run_id=run_id,
            completed_at=completed_at,
        )


def test_list_run_receipts_rejects_malformed_entries_instead_of_returning_partial_data() -> None:
    store = ScriptedStore(
        list_objects_v2={"Contents": ["invalid-entry", {"Key": 5}]},
    )
    with pytest.raises(ReconciliationError, match="invalid entry"):
        list_run_receipts(cast(EvidenceStore, store), bucket_name="b", run_id="r")

    incomplete = ScriptedStore(list_objects_v2={"Contents": "invalid-page"})
    with pytest.raises(ReconciliationError, match="invalid page"):
        list_run_receipts(cast(EvidenceStore, incomplete), bucket_name="b", run_id="r")

    missing_metadata = ScriptedStore(
        list_objects_v2={"Contents": [{"Key": "receipts/r/amd-companyfacts/a.json"}]},
        get_object=lambda **_kwargs: {"Body": _Body(b'{"run_id":"r"}')},
    )
    with pytest.raises(ReconciliationError, match="identity"):
        list_run_receipts(cast(EvidenceStore, missing_metadata), bucket_name="b", run_id="r")


def test_list_run_receipts_counts_attempts_and_maps_failure_reasons() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-evidence")
        for attempt_id in ("attempt-1", "attempt-2"):
            s3.put_object(
                Bucket="research-evidence",
                Key=f"receipts/run/amd-companyfacts/{attempt_id}.json",
                Body=json.dumps(
                    {
                        "run_id": "run",
                        "item_id": "amd-companyfacts",
                        "attempt_id": attempt_id,
                        "raw_key": "raw/object",
                        "raw_version_id": "version",
                        "sha256": "0" * 64,
                        "size": 1,
                        "http_status": 200,
                        "retrieved_at": NOW.isoformat(),
                    }
                ).encode(),
            )
        s3.put_object(
            Bucket="research-evidence",
            Key="outcomes/run/amd-companyfacts/attempt-1.json",
            Body=b'{"status":"failed","reason":"contact@example.com"}',
        )
        s3.put_object(
            Bucket="research-evidence",
            Key="outcomes/run/amd-companyfacts/attempt-2.json",
            Body=b'{"status":"failed","reason":"contact@example.com"}',
        )

        receipts = list_run_receipts(
            as_evidence_store(s3),
            bucket_name="research-evidence",
            run_id="run",
        )

        assert [receipt.status for receipt in receipts] == ["failed", "failed"]
        assert [receipt.attempt_status for receipt in receipts] == ["failed", "failed"]
        assert all(receipt.attempt_count == 2 for receipt in receipts)
        assert receipts[0].failure_reason == "processing_failed"
        assert all(receipt.retrieved_at == NOW for receipt in receipts)


def test_sec_evidence_command_prints_diagnostic_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import sec_evidence

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-evidence")
        s3.create_bucket(Bucket="research-state")
        bind_run_scope(
            s3,
            "research-state",
            parse_fetch_event(
                {
                    "run_id": "run",
                    "company": "AMD",
                    "canonical_scope": ["AMD"],
                    "origin": "manual",
                }
            ),
        )
        s3.put_object(
            Bucket="research-evidence",
            Key="receipts/run/amd-companyfacts/attempt-1.json",
            Body=json.dumps(
                {
                    "run_id": "run",
                    "item_id": "amd-companyfacts",
                    "attempt_id": "attempt-1",
                    "raw_key": "raw/object",
                    "raw_version_id": "version-1",
                    "sha256": "0" * 64,
                    "size": 1,
                    "http_status": 200,
                    "retrieved_at": NOW.isoformat(),
                }
            ).encode(),
        )
        monkeypatch.setattr(sec_evidence.boto3, "client", lambda _name: s3)
        monkeypatch.setattr(
            "sys.argv",
            [
                "sec_evidence",
                "--bucket",
                "research-evidence",
                "--state-bucket",
                "research-state",
                "--run-id",
                "run",
            ],
        )

        sec_evidence.main()

        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        summary, line = lines
        assert summary["type"] == "run"
        assert summary["status"] == "in_progress"
        assert summary["items"][0]["company"] == "AMD"
        assert summary["items"][0]["dataset"] == "companyfacts"
        assert summary["items"][0]["status"] == "pending"
        assert line["company"] == "AMD"
        assert line["dataset"] == "companyfacts"
        assert line["status"] == "pending"
        assert line["attempt_count"] == 1
        assert line["sha256"] == "0" * 64
        assert line["size"] == 1
        assert line["object_version"] == "version-1"


def test_requeue_skips_receipts_with_outcomes() -> None:
    item = EvidenceItem(
        run_id="r",
        item_id="amd-companyfacts",
        attempt_id="a",
        receipt_key="receipts/r/a.json",
        raw_key="raw/x",
        raw_version_id="v",
        sha256="0" * 64,
        size=1,
    )
    queued: list[EvidenceItem] = []
    assert requeue_missing_outcomes([item], has_outcome=lambda _i: True, requeue=queued.append) == 0
    assert queued == []


@pytest.mark.parametrize(
    ("outcomes", "expected"),
    [
        ({}, "in_progress"),
        ({"a": {"status": "pending"}}, "in_progress"),
        ({"a": {"status": "success"}}, "success"),
        ({"a": {"status": "failed"}}, "failure"),
    ],
)
def test_derive_run_status_covers_each_state(
    outcomes: Mapping[str, Mapping[str, object]], expected: str
) -> None:
    assert derive_run_status(outcomes) == expected


def test_dlq_status_rejects_negative_depth_and_reasons_are_allowlisted() -> None:
    from research_engine.core.observability import safe_reason

    with pytest.raises(ValueError):
        dlq_status("q", -1)
    assert safe_reason("cik_mismatch") == "cik_mismatch"
    assert safe_reason("Traceback: secret") == "processing_failed"


@pytest.mark.parametrize(
    "event",
    [
        {"run_id": "r", "company": "AMD", "canonical_scope": ["AMD", "AMD"]},
        {"run_id": "r", "company": "AMD", "canonical_scope": ["RDDT"]},
        {
            "run_id": "r",
            "company": "AMD",
            "canonical_scope": ["AMD"],
            "datasets": ["submissions", "submissions"],
        },
    ],
)
def test_fetch_event_rejects_inconsistent_scope(event: dict[str, object]) -> None:
    with pytest.raises(ConfigurationError):
        parse_fetch_event(event)


def test_run_scope_binding_fails_closed_on_storage_errors() -> None:
    from research_engine.ingestion.sec_ingestion import RunScopeConflict, bind_run_scope

    event = parse_fetch_event({"run_id": "r", "company": "AMD", "canonical_scope": ["AMD"]})
    with pytest.raises(ConfigurationError, match="unable to create"):
        bind_run_scope(ScriptedStore(put_object=_client_error("AccessDenied")), "b", event)
    exists = _client_error("PreconditionFailed")
    with pytest.raises(ConfigurationError, match="unable to verify"):
        bind_run_scope(
            ScriptedStore(put_object=exists, get_object=_client_error("AccessDenied")), "b", event
        )
    with pytest.raises(ConfigurationError, match="invalid"):
        bind_run_scope(
            ScriptedStore(put_object=exists, get_object={"Body": _Body(b"nope")}), "b", event
        )
    with pytest.raises(RunScopeConflict):
        bind_run_scope(
            ScriptedStore(put_object=exists, get_object={"Body": _Body(b"[]")}), "b", event
        )


class _FakeSsm:
    def __init__(self, result: object) -> None:
        self.result = result

    def get_parameter(self, **kwargs: object) -> object:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.mark.parametrize(
    ("result", "message"),
    [
        ({"Parameter": {"Value": "  "}}, "missing Parameter Store"),
        (_client_error("ThrottlingException"), "unavailable: ThrottlingException"),
        (RuntimeError("boom"), "unable to read"),
    ],
)
def test_load_ingestion_config_maps_parameter_store_failures(result: object, message: str) -> None:
    from research_engine.core.config import Settings
    from research_engine.ingestion.sec_ingestion import load_ingestion_config

    settings = Settings(
        raw_bucket_name="research-raw",
        state_bucket_name="research-state",
        scheduler_role_arn="arn:aws:iam::123456789012:role/scheduler",
        scheduler_dlq_arn="arn:aws:sqs:us-east-1:123456789012:dlq",
        sec_max_response_bytes=100,
        sec_max_requests_per_second=1,
    )
    with pytest.raises(ConfigurationError, match=message):
        load_ingestion_config(_FakeSsm(result), settings=settings)
    with pytest.raises(ConfigurationError, match="invalid ingestion"):
        load_ingestion_config(
            _FakeSsm({"Parameter": {"Value": "ok@example.com"}}),
            settings=settings.model_copy(update={"sec_max_requests_per_second": 50}),
        )


def test_load_raw_bucket_name_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from research_engine.core.config import Settings
    from research_engine.ingestion.sec_ingestion import load_raw_bucket_name

    with pytest.raises(ConfigurationError, match="raw_bucket"):
        load_raw_bucket_name(Settings(raw_bucket_name=" "))
    monkeypatch.setenv(EnvironmentVariable.SEC_RAW_BUCKET_NAME, "")
    with pytest.raises(ConfigurationError):
        load_raw_bucket_name()


def test_urllib_transport_disables_redirects_and_returns_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import urllib.error
    import urllib.request
    from email.message import Message

    from research_engine.ingestion.sec_client import NoRedirectHandler, UrllibTlsTransport

    handler = NoRedirectHandler()
    assert (
        handler.redirect_request(
            urllib.request.Request("https://example.test"), None, 302, "Found", Message(), "x"
        )
        is None
    )

    class Response:
        status = 200
        headers = Message()
        body = b"{}"
        requested_sizes: list[int] = []
        offset = 0

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int = -1) -> bytes:
            nonlocal_offset = self.offset
            self.requested_sizes.append(size)
            chunk = self.body[nonlocal_offset : nonlocal_offset + size]
            self.offset += len(chunk)
            return chunk

    class Opener:
        def __init__(self, outcome: object) -> None:
            self.outcome = outcome

        def open(self, request: urllib.request.Request, timeout: float) -> object:
            assert request.get_header("User-agent") == "ua@example.com"
            assert timeout == 5
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

    headers = Message()
    headers["Retry-After"] = "30"
    http_error = urllib.error.HTTPError("https://x", 429, "Too Many", headers, io.BytesIO(b"slow"))
    response = Response()
    for outcome, status, body in ((response, 200, b"{}"), (http_error, 429, b"slow")):
        monkeypatch.setattr(urllib.request, "build_opener", lambda *a, o=outcome: Opener(o))
        result = UrllibTlsTransport().get(
            "https://x",
            {"User-Agent": "ua@example.com"},
            5,
            max_response_bytes=4,
        )
        assert (result.status, result.body) == (status, body)
    assert result.headers["Retry-After"] == "30"
    assert response.requested_sizes == [5, 3]


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, b"abcde"), (429, b"abcde")],
)
def test_urllib_transport_rejects_oversized_success_and_error_bodies(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: bytes,
) -> None:
    import io
    import urllib.error
    import urllib.request
    from email.message import Message

    from research_engine.ingestion.sec_client import UrllibTlsTransport

    if status == 200:

        class Response:
            headers = Message()
            status = 200
            offset = 0
            offset = 0

            def __enter__(self) -> Response:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self, size: int = -1) -> bytes:
                assert size == 5
                return body[:size]

        outcome: object = Response()
    else:
        headers = Message()
        outcome = urllib.error.HTTPError(
            "https://x",
            status,
            "Too Many",
            headers,
            io.BytesIO(body),
        )

    class Opener:
        def open(self, request: urllib.request.Request, timeout: float) -> object:
            del request, timeout
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: Opener())
    with pytest.raises(SecResponseTooLarge):
        UrllibTlsTransport().get(
            "https://x",
            {"User-Agent": "ua@example.com"},
            5,
            max_response_bytes=4,
        )


@pytest.mark.parametrize(("status", "body"), [(200, b"abcd"), (429, b"abcd")])
def test_urllib_transport_accepts_exact_response_limit(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: bytes,
) -> None:
    import io
    import urllib.error
    import urllib.request
    from email.message import Message

    from research_engine.ingestion.sec_client import UrllibTlsTransport

    class Response:
        headers = Message()
        status = 200
        offset = 0

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int = -1) -> bytes:
            assert size > 0
            start = self.offset
            chunk = body[start : start + size]
            self.offset += len(chunk)
            return chunk

    if status == 200:
        outcome: object = Response()
    else:
        outcome = urllib.error.HTTPError(
            "https://x",
            status,
            "Too Many",
            Message(),
            io.BytesIO(body),
        )

    class Opener:
        def open(self, request: urllib.request.Request, timeout: float) -> object:
            del request, timeout
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: Opener())
    result = UrllibTlsTransport().get(
        "https://x",
        {"User-Agent": "ua@example.com"},
        5,
        max_response_bytes=len(body),
    )
    assert result.status == status
    assert result.body == body
