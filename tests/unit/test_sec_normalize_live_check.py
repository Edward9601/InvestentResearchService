"""Offline tests for the bounded dev normalization check."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Any

import pytest
from botocore.exceptions import ClientError
from scripts import sec_normalize_live_check as live

from research_engine.core.logging import run_log_id
from research_engine.normalization.sec_normalization import references_from_message_body

NOW = datetime(2026, 12, 22, 19, tzinfo=UTC)
CANARY = "sensitive-contact-token-or-payload"
VERSION = "version-do-not-print"
TOKEN = f"eyJhbGciOiJSUzI1NiJ9.{CANARY}.signature"
ACCOUNT = "111122223333"
REGION = "us-east-1"
PREFIX = "research-engine-sec-dev"
RECEIPTS = {
    company: f"receipts/{CANARY}/{company.lower()}-companyfacts/attempt.json"
    for company in ("AMD", "RDDT")
}
ARGS = [
    "--execute",
    "--target",
    "dev",
    "--account-id",
    ACCOUNT,
    "--region",
    REGION,
    "--mapping-id",
    "11111111-1111-4111-8111-111111111111",
    "--facts-endpoint",
    f"https://abcd123456.execute-api.{REGION}.amazonaws.com/dev",
    "--replay-profile",
    "replay",
    "--verifier-profile",
    "verifier",
    "--evidence-profile",
    "evidence",
    "--amd-receipt",
    RECEIPTS["AMD"],
    "--rddt-receipt",
    RECEIPTS["RDDT"],
    "--as-of",
    "2026-12-22",
]


class FakeAws:
    """Track all operations and make only the expected IAM operations available."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.rounds: list[list[dict[str, Any]]] = []
        self.logs: list[dict[str, Any]] = []
        self.now = NOW
        self.fault = ""
        self.body = CANARY.encode()
        self.sha = hashlib.sha256(self.body).hexdigest()

    def client(self, profile: str, service: str, **kwargs: Any) -> Any:
        assert kwargs["region_name"] == REGION
        return FakeClient(self, profile, service)

    def clock(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def lookup(self, endpoint: str, token: str, company: str, **query: Any) -> dict[str, Any]:
        assert endpoint.endswith("/dev")
        assert token == TOKEN
        assert query["as_of"] == "2026-12-22"
        proof = {
            "provider": "sec_edgar",
            "dataset": "companyfacts",
            "accession": "1",
            "receipt_key": RECEIPTS[company],
            "receipt_version_id": VERSION,
            "raw_key": f"raw/{self.sha}",
            "raw_version_id": VERSION,
            "sha256": self.sha,
            "size_bytes": len(self.body),
            "retrieved_at": NOW.isoformat(),
        }
        if self.fault == "lineage":
            proof["raw_version_id"] = "wrong"
        return {
            "company": company,
            "as_of": query["as_of"],
            "items": [
                {
                    "kind": "fact",
                    "accession": "1",
                    "value_evidence": proof,
                    "disclosure_evidence": proof,
                }
            ],
            "next_cursor": None,
        }


class FakeClient:
    """Use the profile to enforce permission separation and catch any object writes."""

    def __init__(self, aws: FakeAws, profile: str, service: str) -> None:
        self.aws, self.profile, self.service = aws, profile, service

    def __getattr__(self, operation: str) -> Any:
        allowed = {
            "replay": {
                "get_caller_identity",
                "list_object_versions",
                "get_object",
                "send_message_batch",
            },
            "verifier": {
                "get_caller_identity",
                "get_queue_attributes",
                "get_event_source_mapping",
                "get_function_configuration",
                "describe_alarms",
                "get_metric_statistics",
                "get_bucket_notification_configuration",
                "filter_log_events",
            },
            "evidence": {"get_caller_identity", "get_object"},
        }
        assert operation in allowed[self.profile]

        def call(**kwargs: Any) -> dict[str, Any]:
            self.aws.calls.append((self.profile, self.service, operation))
            return getattr(self, f"_{operation}")(**kwargs)

        return call

    def _get_caller_identity(self) -> dict[str, str]:
        suffix = "evidence" if self.profile == "evidence" else f"normalization-{self.profile}"
        return {
            "Account": ACCOUNT,
            "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/{PREFIX}-{suffix}/s",
        }

    def _list_object_versions(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "Versions": [
                {"Key": receipt.replace("receipts/", "outcomes/"), "VersionId": VERSION}
                for receipt in RECEIPTS.values()
            ],
            "IsTruncated": False,
        }

    def _get_object(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["VersionId"] == VERSION
        key = kwargs["Key"]
        if self.profile == "replay":
            assert key.startswith("outcomes/")
            data = b'{"status":"success"}'
        elif key.startswith("receipts/"):
            _, run, item, attempt = key.removesuffix(".json").split("/")
            data = json.dumps(
                {
                    "run_id": run,
                    "item_id": item,
                    "attempt_id": attempt,
                    "http_status": 200,
                    "raw_key": f"raw/{self.aws.sha}",
                    "raw_version_id": VERSION,
                    "sha256": self.aws.sha,
                    "size": len(self.aws.body),
                    "retrieved_at": NOW.isoformat(),
                }
            ).encode()
        else:
            assert key == f"raw/{self.aws.sha}"
            data = b"wrong" if self.aws.fault == "checksum" else self.aws.body
        return {"Body": BytesIO(data), "VersionId": VERSION}

    def _get_queue_attributes(self, **kwargs: Any) -> dict[str, Any]:
        queue = kwargs["QueueUrl"].split("/")[-1]
        dlq = queue.endswith("-dlq")
        arn = f"arn:aws:sqs:{REGION}:{ACCOUNT}:{PREFIX}-normalization"
        attrs = {
            "QueueArn": f"{arn}-dlq" if dlq else arn,
            "SqsManagedSseEnabled": "true",
            "MessageRetentionPeriod": "1209600" if dlq else "345600",
            "ApproximateNumberOfMessages": "0",
            "ApproximateNumberOfMessagesNotVisible": "0",
            "ApproximateNumberOfMessagesDelayed": "0",
            "VisibilityTimeout": "1100",
        }
        if not dlq:
            attrs["RedrivePolicy"] = json.dumps(
                {"deadLetterTargetArn": f"{arn}-dlq", "maxReceiveCount": 5}
            )
        return {"Attributes": attrs}

    def _get_event_source_mapping(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "FunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{PREFIX}-normalization",
            "EventSourceArn": f"arn:aws:sqs:{REGION}:{ACCOUNT}:{PREFIX}-normalization",
            "State": "Enabled",
            "FunctionResponseTypes": ["ReportBatchItemFailures"],
            "ScalingConfig": {"MaximumConcurrency": 2},
            "MaximumBatchingWindowInSeconds": 5,
        }

    def _get_function_configuration(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "Timeout": 180,
            "TracingConfig": {"Mode": "PassThrough"},
            "LoggingConfig": {"LogFormat": "JSON"},
            "State": "Active",
            "LastUpdateStatus": "Successful",
        }

    def _get_bucket_notification_configuration(self, **kwargs: Any) -> dict[str, Any]:
        root = f"arn:aws:sqs:{REGION}:{ACCOUNT}:{PREFIX}"
        return {
            "QueueConfigurations": [
                {
                    "QueueArn": f"{root}-processing",
                    "Events": ["s3:ObjectCreated:*"],
                    "Filter": {"Key": {"FilterRules": [{"Name": "prefix", "Value": "receipts/"}]}},
                },
                {
                    "QueueArn": f"{root}-normalization",
                    "Events": ["s3:ObjectCreated:*"],
                    "Filter": {
                        "Key": {
                            "FilterRules": [
                                {"Name": "prefix", "Value": "outcomes/"},
                                {"Name": "suffix", "Value": ".json"},
                            ]
                        }
                    },
                },
            ]
        }

    def _describe_alarms(self, **kwargs: Any) -> dict[str, Any]:
        queue = f"{PREFIX}-normalization"
        definitions = [
            ("dlq", "AWS/SQS", "QueueName", f"{queue}-dlq", "ApproximateNumberOfMessagesVisible"),
            ("queue-age", "AWS/SQS", "QueueName", queue, "ApproximateAgeOfOldestMessage"),
            ("queue-depth", "AWS/SQS", "QueueName", queue, "ApproximateNumberOfMessagesVisible"),
            ("errors", "AWS/Lambda", "FunctionName", queue, "Errors"),
            ("throttles", "AWS/Lambda", "FunctionName", queue, "Throttles"),
        ]
        return {
            "MetricAlarms": [
                {
                    "AlarmName": f"{queue}-{suffix}",
                    "StateValue": "OK",
                    "ActionsEnabled": True,
                    "AlarmActions": ["notification"],
                    "Namespace": namespace,
                    "MetricName": metric,
                    "Dimensions": [{"Name": dimension, "Value": resource}],
                    "Threshold": 0,
                    "ComparisonOperator": "GreaterThanThreshold",
                }
                for suffix, namespace, dimension, resource, metric in definitions
            ]
        }

    def _get_metric_statistics(self, **kwargs: Any) -> dict[str, Any]:
        if self.aws.fault == "metrics":
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": CANARY}}, "metrics")
        if self.aws.fault == "one_metric" and kwargs["Dimensions"][0]["Value"].endswith(
            "-normalization"
        ):
            return {"Datapoints": []}
        return {"Datapoints": [{"Sum": 1.0}]}

    def _send_message_batch(self, **kwargs: Any) -> dict[str, Any]:
        entries = kwargs["Entries"]
        self.aws.rounds.append([json.loads(entry["MessageBody"]) for entry in entries])
        for body in self.aws.rounds[-1]:
            (work,) = references_from_message_body(json.dumps(body), expected_bucket="unused")
            probe = body["outcome_key"] == live.MISSING_OUTCOME_KEY
            if self.aws.fault == "timeout" and probe:
                continue
            self.aws.logs.append(
                {
                    "message": "sec_normalization_rejected"
                    if probe
                    else "sec_normalization_completed",
                    "reason": "evidence_missing" if probe else None,
                    "company": "AMD" if "/amd-" in body["outcome_key"] else "RDDT",
                    "work_log_id": work.reference_fingerprint,
                    "origin": "replay",
                    "receive_count": 1,
                    "replay_log_id": run_log_id(body["replay_correlation_id"]),
                    "facts_seen": 0 if probe else 1,
                    "facts_committed": int(
                        self.aws.fault == "repeat" and len(self.aws.rounds) == 3
                    ),
                    "untrusted_field": CANARY,
                }
            )
        return {"Successful": [{"Id": entry["Id"]} for entry in entries]}

    def _filter_log_events(self, **kwargs: Any) -> dict[str, Any]:
        return {"events": [{"message": json.dumps(event)} for event in self.aws.logs]}


def _invoke(aws: FakeAws, arguments: list[str]) -> int:
    return live.main(
        arguments,
        client_factory=aws.client,
        lookup=aws.lookup,
        environ={live.TOKEN_ENV: TOKEN},
        clock=aws.clock,
        sleep=aws.sleep,
    )


@pytest.mark.parametrize(
    "args", [[], ["--target", "dev"], ["--execute"], ["--execute", "--target", "prod"]]
)
def test_preview_and_invalid_target_make_no_aws_calls(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    aws = FakeAws()
    assert _invoke(aws, args) != 0
    assert not aws.calls
    record = json.loads(capsys.readouterr().out)
    assert not record["succeeded"]
    assert record["checks"]["repeat_replay"]["status"] == "not-run"


def test_dev_check_bounds_work_keeps_sessions_separate_and_output_safe(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    aws = FakeAws()
    assert _invoke(aws, ARGS) == 0
    assert [len(batch) for batch in aws.rounds] == [1, 2, 2]
    assert aws.rounds[0][0]["outcome_key"] == live.MISSING_OUTCOME_KEY
    assert {entry["outcome_key"] for entry in aws.rounds[1]} == {
        receipt.replace("receipts/", "outcomes/") for receipt in RECEIPTS.values()
    }
    assert [x["outcome_key"] for x in aws.rounds[1]] == [x["outcome_key"] for x in aws.rounds[2]]
    assert aws.rounds[1][0]["replay_correlation_id"] != aws.rounds[2][0]["replay_correlation_id"]
    assert {profile for profile, _, _ in aws.calls} == {"replay", "verifier", "evidence"}
    captured = capsys.readouterr()
    assert not captured.err
    record = json.loads(captured.out)
    assert record["succeeded"]
    assert record["checks"]["notification_delivery"]["status"] == "not-run"
    assert all(
        check["status"] == "pass"
        for name, check in record["checks"].items()
        if name != "notification_delivery"
    )
    for sensitive in (CANARY, VERSION, "raw/", "receipts/", "outcomes/"):
        assert sensitive not in captured.out + caplog.text


@pytest.mark.parametrize(
    ("fault", "failed"),
    [
        ("checksum", "lookup_amd"),
        ("lineage", "lookup_amd"),
        ("repeat", "repeat_replay"),
        ("timeout", "missing_evidence"),
    ],
)
def test_blocking_failure_cannot_report_success(
    fault: str, failed: str, capsys: pytest.CaptureFixture[str]
) -> None:
    aws = FakeAws()
    aws.fault = fault
    assert _invoke(aws, ARGS) != 0
    record = json.loads(capsys.readouterr().out)
    assert record["checks"][failed]["status"] == "fail"
    assert not record["succeeded"]


def test_failed_delivery_observation_is_informational(capsys: pytest.CaptureFixture[str]) -> None:
    aws = FakeAws()
    aws.fault = "metrics"
    assert (
        _invoke(
            aws,
            [
                *ARGS,
                "--delivery-start",
                "2026-12-22T17:00:00Z",
                "--delivery-end",
                "2026-12-22T18:00:00Z",
            ],
        )
        == 0
    )
    output = capsys.readouterr().out
    assert CANARY not in output
    assert json.loads(output)["checks"]["notification_delivery"]["status"] == "fail"


def test_delivery_record_identifies_each_observed_queue(capsys: pytest.CaptureFixture[str]) -> None:
    aws = FakeAws()
    aws.fault = "one_metric"
    assert (
        _invoke(
            aws,
            [
                *ARGS,
                "--delivery-start",
                "2026-12-22T17:00:00Z",
                "--delivery-end",
                "2026-12-22T18:00:00Z",
            ],
        )
        == 0
    )
    delivery = json.loads(capsys.readouterr().out)["checks"]["notification_delivery"]
    assert delivery["status"] == "not-run"
    assert delivery["observed_queues"] == ["processing"]
