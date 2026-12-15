from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import boto3
import pytest
from moto import mock_aws

from research_engine.core.archive import RetrievalReceipt, capture_raw_object, create_receipt
from research_engine.core.config import EnvironmentVariable, Settings
from research_engine.core.sec_client import HttpResponse
from research_engine.core.sec_ingestion import (
    ConfigurationError,
    RunScopeConflict,
    bind_run_scope,
    load_ingestion_config,
    load_raw_bucket_name,
    parse_fetch_event,
    sha256_hex,
    validate_complete_body,
    validate_response_identity,
)
from research_engine.handlers.sec_fetch import fetch_handler
from research_engine.handlers.sec_process import process_sqs_handler

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "sec"
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
VALID_EVENT = {
    "run_id": "slot-2026-11-27",
    "company": "AMD",
    "canonical_scope": ["AMD", "RDDT"],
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
    ) -> HttpResponse:
        del url, timeout_seconds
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


def test_fetch_handler_archives_response_and_defers_next_item() -> None:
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
        transport = FakeTransport(HttpResponse(status=200, headers={}, body=body))
        scheduler = FakeScheduler()

        result = fetch_handler(
            VALID_EVENT,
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
        assert scheduled_event["run_id"] == VALID_EVENT["run_id"]
        receipts = s3.list_objects_v2(
            Bucket="research-raw",
            Prefix=f"receipts/{VALID_EVENT['run_id']}/amd-companyfacts/",
        )
        assert len(receipts["Contents"]) == 1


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
        assert transport.calls == 0


def test_process_handler_reads_s3_receipt_and_commits_outcome() -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        _enable_versioning(s3, "research-raw")
        body = b'{"cik":"0000002488"}'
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
            {"Records": [{"messageId": "message-1", "body": json.dumps(notification)}]},
            None,
            s3=s3,
            settings=_settings(),
        )

        assert result == {"batchItemFailures": []}
        assert s3.get_object(
            Bucket="research-raw",
            Key="item-success/run-1/amd-companyfacts.json",
        )
        assert s3.get_object(
            Bucket="research-raw",
            Key="outcomes/run-1/amd-companyfacts/attempt-1.json",
        )


def test_scheduled_full_success_emits_one_heartbeat(capsys: pytest.CaptureFixture[str]) -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        _enable_versioning(s3, "research-raw")
        run_id = "scheduled-2026-12-09T12:00:00Z"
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
        result = process_sqs_handler(
            event,
            None,
            s3=s3,
            environment="dev",
            settings=_settings(),
        )
        assert result == {"batchItemFailures": []}
        emitted = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert len(emitted) == 1
        assert emitted[0]["ScheduledRunHeartbeat"] == 1
        assert emitted[0]["environment"] == "dev"
        assert s3.get_object(
            Bucket="research-raw",
            Key=f"scheduled-run-success/{run_id}.json",
        )

        repeated = process_sqs_handler(
            event,
            None,
            s3=s3,
            environment="dev",
            settings=_settings(),
        )
        assert repeated == {"batchItemFailures": []}
        replayed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert len(replayed) == 1
        assert replayed[0]["_aws"]["Timestamp"] == emitted[0]["_aws"]["Timestamp"]


def test_stale_scheduled_run_replay_does_not_emit_heartbeat(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        s3 = boto3.client("s3", region_name="us-east-1")
        _put_parameters(ssm)
        s3.create_bucket(Bucket="research-raw")
        _enable_versioning(s3, "research-raw")
        run_id = "scheduled-old"
        item_ids = (
            "amd-companyfacts",
            "amd-submissions",
            "rddt-companyfacts",
            "rddt-submissions",
        )
        for item_id in item_ids:
            s3.put_object(
                Bucket="research-raw",
                Key=f"item-success/{run_id}/{item_id}.json",
                Body=b"{}",
            )
        completed_at = datetime.now(UTC) - timedelta(hours=27)
        s3.put_object(
            Bucket="research-raw",
            Key=f"scheduled-run-success/{run_id}.json",
            Body=json.dumps(
                {
                    "run_id": run_id,
                    "status": "success",
                    "completed_at": completed_at.isoformat(),
                    "item_ids": list(item_ids),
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
                retrieved_at=completed_at,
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
            {"Records": [{"messageId": "old-run", "body": json.dumps(notification)}]},
            None,
            s3=s3,
            settings=_settings(),
        )

        assert result == {"batchItemFailures": []}
        assert capsys.readouterr().out == ""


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
