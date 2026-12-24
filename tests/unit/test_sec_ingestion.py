from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import boto3
import pytest
from moto import mock_aws

from research_engine.core.config import EnvironmentVariable, Settings
from research_engine.handlers.sec_fetch import fetch_handler
from research_engine.handlers.sec_process import process_sqs_handler
from research_engine.ingestion.archive import RetrievalReceipt, capture_raw_object, create_receipt
from research_engine.ingestion.sec_client import HttpResponse
from research_engine.ingestion.sec_ingestion import (
    ConfigurationError,
    RunScopeConflict,
    bind_run_scope,
    load_ingestion_config,
    load_raw_bucket_name,
    parse_fetch_event,
    read_run_scope_origin,
    sha256_hex,
    validate_complete_body,
    validate_response_identity,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "sec"
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
VALID_EVENT = {
    "run_id": "slot-2026-11-27",
    "company": "AMD",
    "canonical_scope": ["AMD", "RDDT"],
    "origin": "manual",
}


def _put_parameters(ssm: Any) -> None:
    ssm.put_parameter(
        Name="/research-engine/sec/user-agent",
        Value="PersonalResearch/1.0 (contact: maintainer@example.com)",
        Type="SecureString",
    )


def _settings() -> Settings:
    return Settings(
        raw_bucket_name="research-raw",
        state_bucket_name="research-state",
        scheduler_role_arn="arn:aws:iam::123456789012:role/research-engine-scheduler",
        scheduler_dlq_arn="arn:aws:sqs:us-east-1:123456789012:research-scheduler-dlq",
        sec_max_response_bytes=10_485_760,
        sec_max_requests_per_second=5,
    )


class FakeTransport:
    """Offline SEC transport for Lambda orchestration tests."""

    def __init__(self, response: HttpResponse) -> None:
        self.response = response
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
        self.calls += 1
        return self.response


class FakeScheduler:
    """In-memory one-time Scheduler target."""

    def __init__(self) -> None:
        self.schedules: list[dict[str, object]] = []

    def create_schedule(self, **kwargs: object) -> Mapping[str, object]:
        self.schedules.append(kwargs)
        return {}


def _enable_versioning(s3: Any, bucket: str) -> None:
    s3.put_bucket_versioning(
        Bucket=bucket,
        VersioningConfiguration={"Status": "Enabled"},
    )


def test_parse_fetch_event_accepts_four_valid_company_dataset_items() -> None:
    event = parse_fetch_event(VALID_EVENT)
    assert event.company == "AMD"
    assert event.canonical_scope == ("AMD", "RDDT")
    assert event.datasets == ("companyfacts", "submissions")


@pytest.mark.parametrize("company", ["MSFT", "", None])
def test_parse_fetch_event_rejects_unknown_company(company: object) -> None:
    event = dict(VALID_EVENT)
    event["company"] = company
    with pytest.raises(ConfigurationError):
        parse_fetch_event(event)


def test_load_ingestion_config_accepts_exact_parameters() -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_parameters(ssm)
        config = load_ingestion_config(ssm, settings=_settings())
        assert config.raw_bucket_name == "research-raw"
        assert config.sec_user_agent.endswith("maintainer@example.com)")


def test_load_ingestion_config_fails_closed_when_parameter_missing() -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        with pytest.raises(ConfigurationError, match="missing Parameter Store"):
            load_ingestion_config(ssm, settings=_settings())


def test_load_ingestion_config_fails_closed_when_environment_missing() -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_parameters(ssm)
        with pytest.raises(ConfigurationError, match="missing environment"):
            load_ingestion_config(ssm, settings=Settings())


def test_load_ingestion_config_fails_closed_when_environment_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_parameters(ssm)
        monkeypatch.setenv(
            EnvironmentVariable.SEC_MAX_RESPONSE_BYTES,
            "secret-invalid-value",
        )
        with pytest.raises(ConfigurationError, match="invalid environment"):
            load_ingestion_config(ssm)


def test_load_raw_bucket_name_ignores_unrequested_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(EnvironmentVariable.SEC_RAW_BUCKET_NAME, "research-raw")
    monkeypatch.setenv(EnvironmentVariable.SEC_MAX_RESPONSE_BYTES, "invalid-value")
    assert load_raw_bucket_name() == "research-raw"


def test_load_ingestion_config_does_not_include_value_in_error() -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_parameters(ssm)
        ssm.put_parameter(
            Name="/research-engine/sec/user-agent",
            Value="secret-invalid-value",
            Type="SecureString",
            Overwrite=True,
        )
        with pytest.raises(ConfigurationError) as exc:
            load_ingestion_config(ssm, settings=_settings())
        assert "secret-invalid-value" not in str(exc.value)


def test_bind_run_scope_resumes_matching_delivery() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-state")
        event = parse_fetch_event(VALID_EVENT)
        first = bind_run_scope(s3, "research-state", event)
        second = bind_run_scope(s3, "research-state", event)
        assert first.run_id == second.run_id
        assert first.origin == second.origin == "manual"


def test_bind_run_scope_rejects_origin_conflict_and_reads_legacy_binding() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-state")
        manual = parse_fetch_event({**VALID_EVENT, "run_id": "scheduled-manual-test"})
        bind_run_scope(s3, "research-state", manual)
        scheduled = parse_fetch_event(
            {**VALID_EVENT, "run_id": manual.run_id, "origin": "scheduled"}
        )
        with pytest.raises(RunScopeConflict):
            bind_run_scope(s3, "research-state", scheduled)

        legacy_run_id = "legacy-scheduled-run"
        scope = scheduled.canonical_scope_key()
        s3.put_object(
            Bucket="research-state",
            Key=f"run-scope/{legacy_run_id}.json",
            Body=json.dumps({"run_id": legacy_run_id, "canonical_scope": scope}).encode(),
        )
        legacy_event = parse_fetch_event(
            {**VALID_EVENT, "run_id": legacy_run_id, "origin": "scheduled"}
        )
        assert bind_run_scope(s3, "research-state", legacy_event).origin is None
        assert read_run_scope_origin(s3, "research-state", legacy_run_id) is None


def test_bind_run_scope_rejects_reuse_with_a_different_dataset_selection() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-state")
        full = parse_fetch_event(VALID_EVENT)
        bind_run_scope(s3, "research-state", full)
        partial = parse_fetch_event({**VALID_EVENT, "datasets": ["companyfacts"]})
        with pytest.raises(RunScopeConflict):
            bind_run_scope(s3, "research-state", partial)
        # Order is not part of the scope, so a reordered full selection still matches.
        reordered = parse_fetch_event({**VALID_EVENT, "datasets": ["submissions", "companyfacts"]})
        assert reordered.canonical_scope_key() == full.canonical_scope_key()
        assert bind_run_scope(s3, "research-state", reordered).run_id == full.run_id


def test_fetch_event_rejects_empty_or_partial_scheduled_datasets() -> None:
    with pytest.raises(ConfigurationError):
        parse_fetch_event({**VALID_EVENT, "datasets": []})
    with pytest.raises(ConfigurationError):
        parse_fetch_event({**VALID_EVENT, "origin": "scheduled", "datasets": ["companyfacts"]})
    # A manual run may target a single dataset.
    assert parse_fetch_event({**VALID_EVENT, "datasets": ["submissions"]}).datasets == (
        "submissions",
    )


def test_bind_run_scope_conditionally_creates_before_reading_missing_key() -> None:
    class ConditionalCreateStore:
        def __init__(self) -> None:
            self.put_calls: list[dict[str, object]] = []

        def put_object(self, **kwargs: object) -> dict[str, object]:
            self.put_calls.append(kwargs)
            return {}

        def get_object(self, **kwargs: object) -> dict[str, object]:
            del kwargs
            raise AssertionError("a missing run-scope key must not be read first")

    store = ConditionalCreateStore()
    event = parse_fetch_event(VALID_EVENT)

    binding = bind_run_scope(store, "research-state", event)

    assert binding.run_id == event.run_id
    assert store.put_calls[0]["IfNoneMatch"] == "*"
    assert store.put_calls[0]["Key"] == f"run-scope/{event.run_id}.json"


def test_bind_run_scope_rejects_conflict_before_source_call() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-state")
        event = parse_fetch_event(VALID_EVENT)
        bind_run_scope(s3, "research-state", event)
        conflicting = parse_fetch_event(
            {"run_id": "slot-2026-11-27", "company": "AMD", "canonical_scope": ["AMD"]}
        )
        with pytest.raises(RunScopeConflict):
            bind_run_scope(s3, "research-state", conflicting)


def test_fetch_handler_calls_injected_processor_after_scope_binding() -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-state")
        result = fetch_handler(
            VALID_EVENT,
            None,
            ssm=ssm,
            s3=s3,
            processor=lambda bound: {"status": "processed", "run_id": bound["event"]["run_id"]},
            settings=_settings(),
        )
        assert result == {"status": "processed", "run_id": VALID_EVENT["run_id"]}


def test_fetch_handler_archives_response_and_defers_next_item(
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = "test-only-sensitive-run-id"
    contact = "maintainer@example.com"
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        s3.create_bucket(Bucket="research-state")
        _enable_versioning(s3, "research-raw")
        _enable_versioning(s3, "research-state")
        s3.put_object(
            Bucket="research-state",
            Key="rate-state/current.json",
            Body=json.dumps(
                {
                    "not_before": (NOW - timedelta(seconds=2)).isoformat(),
                    "unresolved_attempt_id": None,
                }
            ).encode(),
        )
        body = json.dumps({"cik": 2488, "facts": {}, "untrusted_text": contact}).encode()
        transport = FakeTransport(HttpResponse(status=200, headers={}, body=body))
        scheduler = FakeScheduler()

        result = fetch_handler(
            {**VALID_EVENT, "run_id": run_id},
            SimpleNamespace(
                invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:fetch"
            ),
            ssm=ssm,
            s3=s3,
            scheduler=scheduler,
            transport=transport,
            now=NOW,
            settings=_settings(),
        )

        assert result["status"] == "deferred"
        assert result["completed_items"] == ["amd-companyfacts"]
        assert transport.calls == 1
        assert len(scheduler.schedules) == 1
        scheduled_event = json.loads(str(scheduler.schedules[0]["Target"]["Input"]))
        assert scheduled_event["run_id"] == run_id
        receipts = s3.list_objects_v2(
            Bucket="research-raw",
            Prefix=f"receipts/{run_id}/amd-companyfacts/",
        )
        assert len(receipts["Contents"]) == 1
        events = {
            record.message: record.__dict__
            for record in caplog.records
            if record.name.startswith("research_engine.")
        }
        assert events["sec_fetch_run_started"]["company"] == "AMD"
        assert events["sec_fetch_receipt_created"]["dataset"] == "companyfacts"
        deferral = events["sec_fetch_rate_state_deferred"]
        assert deferral["dataset"] == "submissions"
        assert deferral["not_before"] == (NOW + timedelta(seconds=0.2)).isoformat()
        for record in events.values():
            assert record["run_log_id"] == sha256_hex(run_id.encode())
            assert run_id not in repr(record)
            assert contact not in repr(record)


def test_fetch_handler_does_not_refetch_while_receipt_is_pending() -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        s3.create_bucket(Bucket="research-state")
        _enable_versioning(s3, "research-raw")
        _enable_versioning(s3, "research-state")
        s3.put_object(
            Bucket="research-state",
            Key="rate-state/current.json",
            Body=json.dumps(
                {
                    "not_before": (NOW - timedelta(seconds=2)).isoformat(),
                    "unresolved_attempt_id": None,
                }
            ).encode(),
        )
        body = (FIXTURE_DIR / "amd-companyfacts.json").read_bytes()
        captured = capture_raw_object(
            s3,
            bucket_name="research-raw",
            body=body,
            max_bytes=10_485_760,
        )
        receipt_key = "receipts/slot-2026-11-27/amd-companyfacts/attempt-1.json"
        create_receipt(
            s3,
            bucket_name="research-raw",
            receipt=RetrievalReceipt(
                receipt_key=receipt_key,
                raw_key=captured.key,
                raw_version_id=captured.version_id,
                run_id="slot-2026-11-27",
                item_id="amd-companyfacts",
                attempt_id="attempt-1",
                sha256=captured.sha256,
                size=captured.size,
                http_status=200,
                retrieved_at=NOW,
            ),
        )
        transport = FakeTransport(HttpResponse(status=200, headers={}, body=body))

        result = fetch_handler(
            VALID_EVENT,
            SimpleNamespace(
                invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:fetch"
            ),
            ssm=ssm,
            s3=s3,
            scheduler=FakeScheduler(),
            transport=transport,
            now=NOW,
            settings=_settings(),
        )

        assert result["status"] == "pending_receipt"
        assert result["pending_items"] == ["amd-companyfacts"]
        # The pending item is not refetched, but the other dataset still proceeds.
        assert result["completed_items"] == ["amd-submissions"]
        assert transport.calls == 1


@pytest.mark.parametrize(
    ("http_status", "log_event", "reason"),
    [
        (200, "sec_receipt_validated", "validated"),
        (503, "sec_receipt_validation_failed", "http_error"),
    ],
)
def test_process_handler_reads_s3_receipt_and_commits_outcome(
    http_status: int, log_event: str, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        s3.create_bucket(Bucket="research-state")
        _enable_versioning(s3, "research-raw")
        bind_run_scope(
            s3,
            "research-state",
            parse_fetch_event(
                {
                    "run_id": "run-1",
                    "company": "AMD",
                    "canonical_scope": ["AMD"],
                    "origin": "manual",
                }
            ),
        )
        body = b'{"cik":"0000002488","facts":{}}'
        captured = capture_raw_object(
            s3,
            bucket_name="research-raw",
            body=body,
            max_bytes=100,
        )
        receipt_key = "receipts/run-1/amd-companyfacts/attempt-1.json"
        create_receipt(
            s3,
            bucket_name="research-raw",
            receipt=RetrievalReceipt(
                receipt_key=receipt_key,
                raw_key=captured.key,
                raw_version_id=captured.version_id,
                run_id="run-1",
                item_id="amd-companyfacts",
                attempt_id="attempt-1",
                sha256=captured.sha256,
                size=captured.size,
                http_status=http_status,
                retrieved_at=NOW,
            ),
        )
        notification = {
            "Records": [
                {
                    "s3": {
                        "bucket": {"name": "research-raw"},
                        "object": {"key": quote(receipt_key, safe="/")},
                    }
                }
            ]
        }

        result = process_sqs_handler(
            {"Records": [{"messageId": "message-1", "body": json.dumps(notification)}]},
            None,
            s3=s3,
            settings=_settings(),
        )

        assert result == {"batchItemFailures": []}
        markers = s3.list_objects_v2(
            Bucket="research-raw",
            Prefix="item-success/run-1/amd-companyfacts.json",
        )
        assert bool(markers.get("Contents")) == (http_status == 200)
        assert s3.get_object(
            Bucket="research-raw",
            Key="outcomes/run-1/amd-companyfacts/attempt-1.json",
        )
        [logged] = [record.__dict__ for record in caplog.records if record.message == log_event]
        [started] = [
            record.__dict__
            for record in caplog.records
            if record.message == "sec_receipt_processing_started"
        ]
        assert (logged["company"], logged["dataset"], logged["reason"]) == (
            "AMD",
            "companyfacts",
            reason,
        )
        assert started["run_log_id"] == logged["run_log_id"] == sha256_hex(b"run-1")


def test_scheduled_full_success_records_marker_once_without_metrics(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        s3.create_bucket(Bucket="research-state")
        _enable_versioning(s3, "research-raw")
        run_id = "scheduled-2026-12-09T12:00:00Z"
        scheduled_event = parse_fetch_event(
            {
                "run_id": run_id,
                "company": "AMD",
                "canonical_scope": ["AMD", "RDDT"],
                "origin": "scheduled",
            }
        )
        bind_run_scope(s3, "research-state", scheduled_event)
        sqs_records: list[dict[str, str]] = []

        for filename in (
            "amd-companyfacts.json",
            "amd-submissions.json",
            "rddt-companyfacts.json",
            "rddt-submissions.json",
        ):
            company, dataset = filename.removesuffix(".json").split("-", maxsplit=1)
            item_id = f"{company}-{dataset}"
            body = (FIXTURE_DIR / filename).read_bytes()
            captured = capture_raw_object(
                s3,
                bucket_name="research-raw",
                body=body,
                max_bytes=10_485_760,
            )
            receipt_key = f"receipts/{run_id}/{item_id}/attempt-1.json"
            create_receipt(
                s3,
                bucket_name="research-raw",
                receipt=RetrievalReceipt(
                    receipt_key=receipt_key,
                    raw_key=captured.key,
                    raw_version_id=captured.version_id,
                    run_id=run_id,
                    item_id=item_id,
                    attempt_id="attempt-1",
                    sha256=captured.sha256,
                    size=captured.size,
                    http_status=200,
                    retrieved_at=NOW,
                ),
            )
            notification = {
                "Records": [
                    {
                        "s3": {
                            "bucket": {"name": "research-raw"},
                            "object": {"key": quote(receipt_key, safe="/")},
                        }
                    }
                ]
            }
            sqs_records.append({"messageId": item_id, "body": json.dumps(notification)})

        event = {"Records": sqs_records}
        result = process_sqs_handler(event, None, s3=s3, settings=_settings())
        assert result == {"batchItemFailures": []}
        marker_key = f"scheduled-run-success/{run_id}.json"
        first_marker = s3.get_object(Bucket="research-raw", Key=marker_key)["Body"].read()
        assert json.loads(first_marker)["status"] == "success"

        repeated = process_sqs_handler(event, None, s3=s3, settings=_settings())
        assert repeated == {"batchItemFailures": []}
        # Replays must not rewrite the immutable completion evidence.
        assert s3.get_object(Bucket="research-raw", Key=marker_key)["Body"].read() == first_marker
        assert capsys.readouterr().out == ""


def test_manual_prefixed_run_never_creates_scheduled_success_marker() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        s3.create_bucket(Bucket="research-state")
        _enable_versioning(s3, "research-raw")
        run_id = "scheduled-manual-run"
        event = parse_fetch_event(
            {
                "run_id": run_id,
                "company": "AMD",
                "canonical_scope": ["AMD"],
                "origin": "manual",
            }
        )
        bind_run_scope(s3, "research-state", event)
        for item_id in (
            "amd-companyfacts",
            "amd-submissions",
            "rddt-companyfacts",
            "rddt-submissions",
        ):
            s3.put_object(
                Bucket="research-raw",
                Key=f"item-success/{run_id}/{item_id}.json",
                Body=b"{}",
            )

        body = (FIXTURE_DIR / "amd-companyfacts.json").read_bytes()
        captured = capture_raw_object(
            s3,
            bucket_name="research-raw",
            body=body,
            max_bytes=10_485_760,
        )
        receipt_key = f"receipts/{run_id}/amd-companyfacts/attempt-1.json"
        create_receipt(
            s3,
            bucket_name="research-raw",
            receipt=RetrievalReceipt(
                receipt_key=receipt_key,
                raw_key=captured.key,
                raw_version_id=captured.version_id,
                run_id=run_id,
                item_id="amd-companyfacts",
                attempt_id="attempt-1",
                sha256=captured.sha256,
                size=captured.size,
                http_status=200,
                retrieved_at=NOW,
            ),
        )
        notification = {
            "Records": [
                {
                    "s3": {
                        "bucket": {"name": "research-raw"},
                        "object": {"key": quote(receipt_key, safe="/")},
                    }
                }
            ]
        }

        result = process_sqs_handler(
            {"Records": [{"messageId": "manual-prefixed", "body": json.dumps(notification)}]},
            None,
            s3=s3,
            settings=_settings(),
        )

        assert result == {"batchItemFailures": []}
        assert not s3.list_objects_v2(
            Bucket="research-raw",
            Prefix=f"scheduled-run-success/{run_id}.json",
        ).get("Contents")


def test_process_handler_does_not_log_secrets_contacts_or_untrusted_record_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "test-only-secret-value"
    contact = "test-contact@example.com"
    key = "raw/test-private-key"

    def fail_receipt(_notification: Mapping[str, object]) -> None:
        raise RuntimeError(f"{secret} {contact} {key}")

    with caplog.at_level(logging.WARNING, logger="research_engine.handlers.sec_process"):
        result = process_sqs_handler(
            {"Records": [{"messageId": secret, "body": json.dumps({"Records": [key, contact]})}]},
            None,
            processor=fail_receipt,
            settings=_settings(),
        )

    assert result == {"batchItemFailures": [{"itemIdentifier": secret}]}
    [record] = [r for r in caplog.records if r.getMessage() == "sec_receipt_processing_failed"]
    assert record.__dict__["reason"] == "processing_failed"
    assert record.exc_info is None
    # Lambda JSON includes `extra`, so inspect the entire emitted record, not just caplog.text.
    for value in (secret, contact, key):
        assert value not in repr(record.__dict__)


def test_process_handler_logs_receipt_scoped_failure_without_raw_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    raw_key = "raw/test-private-raw-key"
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        s3.create_bucket(Bucket="research-state")
        _enable_versioning(s3, "research-raw")
        receipt_key = "receipts/run-2/amd-companyfacts/attempt-1.json"
        # The referenced raw version does not exist, so process_receipt raises mid-way.
        s3.put_object(
            Bucket="research-raw",
            Key=receipt_key,
            Body=json.dumps(
                {
                    "run_id": "run-2",
                    "item_id": "amd-companyfacts",
                    "attempt_id": "attempt-1",
                    "raw_key": raw_key,
                    "raw_version_id": "missing-version",
                    "sha256": "0" * 64,
                    "size": 10,
                    "http_status": 200,
                }
            ).encode(),
        )
        notification = {
            "Records": [
                {
                    "s3": {
                        "bucket": {"name": "research-raw"},
                        "object": {"key": quote(receipt_key, safe="/")},
                    }
                }
            ]
        }

        with caplog.at_level(logging.INFO):
            result = process_sqs_handler(
                {"Records": [{"messageId": "message-2", "body": json.dumps(notification)}]},
                None,
                s3=s3,
                settings=_settings(),
            )

    assert result == {"batchItemFailures": [{"itemIdentifier": "message-2"}]}
    [failed] = [r for r in caplog.records if r.getMessage() == "sec_receipt_processing_failed"]
    assert failed.__dict__["reason"] == "processing_failed"
    assert failed.__dict__["run_log_id"] == sha256_hex(b"run-2")
    assert (failed.__dict__["company"], failed.__dict__["dataset"]) == ("AMD", "companyfacts")
    assert failed.exc_info is None
    for record in caplog.records:
        assert raw_key not in repr(record.__dict__)
        assert receipt_key not in repr(record.__dict__)


def test_process_handler_fails_message_for_non_receipt_key() -> None:
    notification = {
        "Records": [{"s3": {"bucket": {"name": "research-raw"}, "object": {"key": "raw/abc"}}}]
    }
    result = process_sqs_handler(
        {"Records": [{"messageId": "m-1", "body": json.dumps(notification)}]},
        None,
        settings=_settings(),
    )
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


@pytest.mark.parametrize(
    "notification",
    [
        {},
        {"Records": ["bad"]},
        {"Records": [{"s3": "bad"}]},
        {"Records": [{"s3": {"bucket": {"name": "other"}, "object": {"key": "receipts/x"}}}]},
    ],
)
def test_process_handler_rejects_malformed_notifications(
    notification: Mapping[str, object],
) -> None:
    result = process_sqs_handler(
        {"Records": ["not-a-record", {"messageId": "m-1", "body": json.dumps(notification)}]},
        None,
        settings=_settings(),
    )
    assert result == {
        "batchItemFailures": [{"itemIdentifier": "unknown"}, {"itemIdentifier": "m-1"}]
    }


def test_s3_test_event_is_ignored_by_processing_handler() -> None:
    result = process_sqs_handler(
        {
            "Records": [
                {
                    "messageId": "test",
                    "body": json.dumps({"Service": "Amazon S3", "Event": "s3:TestEvent"}),
                }
            ]
        },
        None,
        settings=_settings(),
    )
    assert result == {"batchItemFailures": []}


@pytest.mark.parametrize(
    "filename",
    [
        "amd-companyfacts.json",
        "amd-submissions.json",
        "rddt-companyfacts.json",
        "rddt-submissions.json",
    ],
)
def test_offline_fixtures_contain_distinct_expected_cik(filename: str) -> None:
    body = json.loads((FIXTURE_DIR / filename).read_text())
    expected = 2488 if filename.startswith("amd") else 1713445
    cik = body["cik"]
    normalized = str(cik).zfill(10) if isinstance(cik, int) else cik
    assert normalized == str(expected).zfill(10)


def test_process_sqs_handler_reports_only_failed_message() -> None:
    def fail_receipt(_notification: Mapping[str, object]) -> None:
        raise RuntimeError("processing failed")

    notification = {"Records": []}
    result = process_sqs_handler(
        {
            "Records": [
                {"messageId": "bad", "body": "not-json"},
                {"messageId": "also-bad", "body": json.dumps(notification)},
            ]
        },
        None,
        processor=fail_receipt,
        settings=_settings(),
    )
    assert result == {
        "batchItemFailures": [{"itemIdentifier": "bad"}, {"itemIdentifier": "also-bad"}]
    }


@pytest.mark.parametrize("filename", ["amd-companyfacts.json", "amd-submissions.json"])
def test_byte_exact_archive_and_checksum_match_fixture(filename: str) -> None:
    body = (FIXTURE_DIR / filename).read_bytes()
    digest = validate_complete_body(body, max_bytes=10_485_760)
    assert sha256_hex(body) == digest
    assert len(body) > 0


def test_checksum_mismatch_is_visible() -> None:
    body = b'{"cik":"0000002488"}'
    digest = validate_complete_body(body, max_bytes=100)
    assert digest != sha256_hex(b'{"cik":"0000002489"}')


@pytest.mark.parametrize(
    ("body", "http_status", "reason"),
    [
        (b'{"cik":"0000002488"}', 500, "http_error"),
        (b'{"cik":"0000002489"}', 200, "cik_mismatch"),
        (b"not-json", 200, "invalid_json"),
    ],
)
def test_completed_error_invalid_json_and_cik_never_succeed(
    body: bytes,
    http_status: int,
    reason: str,
) -> None:
    if reason == "invalid_json":
        with pytest.raises(ValueError, match="invalid SEC JSON"):
            validate_response_identity(
                body,
                http_status=http_status,
                company="AMD",
                dataset="companyfacts",
            )
        return
    result = validate_response_identity(
        body,
        http_status=http_status,
        company="AMD",
        dataset="companyfacts",
    )
    assert result["reason"] == reason


def test_oversized_and_interrupted_bodies_fail_closed() -> None:
    with pytest.raises(ValueError, match="size limit"):
        validate_complete_body(b"x" * 101, max_bytes=100)
    with pytest.raises(ValueError, match="empty"):
        validate_complete_body(b"", max_bytes=100)


def test_fetch_handler_reports_run_scope_conflict_without_fetching(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-state")
        bind_run_scope(
            s3,
            "research-state",
            parse_fetch_event(
                {"run_id": VALID_EVENT["run_id"], "company": "AMD", "canonical_scope": ["AMD"]}
            ),
        )
        transport = FakeTransport(HttpResponse(status=200, headers={}, body=b"{}"))
        result = fetch_handler(
            VALID_EVENT, None, ssm=ssm, s3=s3, transport=transport, settings=_settings()
        )
        assert result == {"run_id": VALID_EVENT["run_id"], "status": "run_scope_conflict"}
        assert transport.calls == 0
        [conflict] = [
            record.__dict__
            for record in caplog.records
            if record.message == "sec_fetch_run_scope_conflict"
        ]
        assert conflict["company"] == "AMD"
        assert conflict["origin"] == "manual"


def test_lambda_entry_points_delegate(monkeypatch: pytest.MonkeyPatch) -> None:
    from research_engine.handlers import sec_fetch, sec_process

    monkeypatch.setattr(sec_fetch, "fetch_handler", lambda event, context: {"status": "ok"})
    assert sec_fetch.lambda_handler({}, None) == {"status": "ok"}
    assert sec_process.lambda_handler({"Records": []}, None) == {"batchItemFailures": []}
    with pytest.raises(ValueError, match="Records"):
        sec_process.lambda_handler({}, None)


@pytest.mark.parametrize("record", [{"messageId": "m-1"}, {"messageId": "m-1", "body": "[]"}])
def test_process_handler_fails_messages_without_notification_body(
    record: dict[str, object],
) -> None:
    result = process_sqs_handler({"Records": [record]}, None, settings=_settings())
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_process_handler_fails_message_for_non_object_receipt() -> None:
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="research-raw")
        s3.put_object(Bucket="research-raw", Key="receipts/r/a.json", Body=b"[]")
        notification = {
            "Records": [
                {"s3": {"bucket": {"name": "research-raw"}, "object": {"key": "receipts/r/a.json"}}}
            ]
        }
        result = process_sqs_handler(
            {"Records": [{"messageId": "m-1", "body": json.dumps(notification)}]},
            None,
            s3=s3,
            settings=_settings(),
        )
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
