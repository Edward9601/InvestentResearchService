"""Verify the deployed SEC normalization path using approved dev archive evidence."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from functools import cache
from http.client import HTTPException, HTTPSConnection
from typing import Any, Literal, Never, Protocol, cast
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-untyped]
from scripts.sec_normalize_replay import (
    EvidenceReader,
    QueueSender,
    ReplayError,
    ReplayItem,
    plan_replay,
    send_work,
)

from research_engine.core.logging import run_log_id
from research_engine.ingestion.archive import ArchiveError, S3ObjectReader, verify_raw_version
from research_engine.normalization.sec_normalization import (
    MISSING_OUTCOME_KEY,
    MISSING_OUTCOME_VERSION,
    NormalizationOrigin,
    make_reference,
)

TOKEN_ENV = "SEC_FACTS_LIVE_CHECK_ACCESS_TOKEN"
COMPANIES = ("AMD", "RDDT")
RECEIPT_PATTERN = r"receipts/[A-Za-z0-9][A-Za-z0-9._:-]{0,127}/%s-companyfacts/"
ATTEMPT_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\.json"
CHECKS = (
    "preflight",
    "queue_and_worker",
    "alarms",
    "notification_routes",
    "notification_delivery",
    "archive_selection",
    "missing_evidence",
    "archived_replay",
    "lookup_amd",
    "lookup_rddt",
    "repeat_replay",
)
INFO_CHECK = "notification_delivery"
QUEUE_DEPTH_FIELDS = (
    "ApproximateNumberOfMessages",
    "ApproximateNumberOfMessagesNotVisible",
    "ApproximateNumberOfMessagesDelayed",
)
MAX_LOG_PAGES = 25
MAX_LOOKUP_PAGES = 20
WORK_DEADLINE = timedelta(minutes=4)
POLL_SECONDS = 5
SQS_SETTLE_SECONDS = 65  # Approximate queue counts can lag for at least one minute.


class CheckFailed(RuntimeError):
    """A blocking condition was not satisfied. Its details are kept out of the report."""


class Parser(argparse.ArgumentParser):
    """Keep invalid arguments out of CLI diagnostics."""

    def error(self, message: str) -> Never:
        """Report invalid arguments through the sanitized result."""
        raise CheckFailed from None


class Lookup(Protocol):
    """Authenticated facts API page request."""

    def __call__(
        self, endpoint: str, token: str, company: str, *, as_of: str, cursor: str | None
    ) -> Mapping[str, Any]: ...


# boto3 clients are untyped in this project; verify the response fields at the I/O boundary.
type ClientFactory = Callable[..., Any]
type Clock = Callable[[], datetime]


@dataclass(frozen=True)
class Target:
    """Approved dev resource addresses derived from the Terraform naming convention."""

    account: str
    region: str
    prefix: str
    mapping_id: str
    endpoint: str
    as_of: str
    receipts: tuple[str, str]

    @property
    def worker_name(self) -> str:
        """Return the deployed normalization function name."""
        return f"{self.prefix}-normalization"

    @property
    def worker_arn(self) -> str:
        """Return the unqualified function ARN used by the Terraform mapping."""
        return f"arn:aws:lambda:{self.region}:{self.account}:function:{self.worker_name}"

    @property
    def bucket(self) -> str:
        """Return the versioned dev evidence bucket name."""
        return f"{self.prefix}-evidence-{self.account}"

    def queue_arn(self, name: str) -> str:
        """Return the ARN for a named queue in this dev deployment."""
        return f"arn:aws:sqs:{self.region}:{self.account}:{self.prefix}-{name}"

    def queue_url(self, name: str) -> str:
        """Return the URL for a named queue in this dev deployment."""
        return f"https://sqs.{self.region}.amazonaws.com/{self.account}/{self.prefix}-{name}"


@dataclass(frozen=True)
class Result:
    """A report entry containing only predefined statuses and reasons."""

    status: Literal["pass", "fail", "not-run"]
    reason: str | None = None
    observed_queues: tuple[str, ...] | None = None


def _require(condition: object) -> None:
    if not condition:
        raise CheckFailed


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _client_factory() -> ClientFactory:
    @cache
    def session(profile: str, region: str) -> Any:
        return boto3.Session(profile_name=profile, region_name=region)

    def client(profile: str, service: str, *, region_name: str) -> Any:
        # Use the same assumed-role session for its identity check and all service clients.
        return session(profile, region_name).client(
            service,
            config=Config(
                connect_timeout=5,
                read_timeout=15,
                ignore_configured_endpoint_urls=True,
                retries={"mode": "standard", "total_max_attempts": 2},
            ),
        )

    return client


def _lookup(
    endpoint: str, token: str, company: str, *, as_of: str, cursor: str | None
) -> Mapping[str, Any]:
    address = urlsplit(endpoint)
    query = {"as_of": as_of, "limit": "200"}
    if cursor is not None:
        query["cursor"] = cursor
    # Direct HTTPS to the validated API Gateway host avoids forwarding a token on redirects.
    connection = HTTPSConnection(address.netloc, timeout=35)
    try:
        connection.request(
            "GET",
            f"{address.path}/v1/facts/{company}?{urlencode(query)}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        response = connection.getresponse()
        _require(response.status == 200)
        max_bytes = 4 * 1024 * 1024
        body = response.read(max_bytes + 1)
        _require(len(body) <= max_bytes)
    finally:
        connection.close()
    result = json.loads(body)
    _require(isinstance(result, dict))
    return cast(dict[str, Any], result)


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--target")
    parser.add_argument("--account-id")
    parser.add_argument("--region")
    parser.add_argument("--name-prefix", default="research-engine-sec")
    parser.add_argument("--mapping-id")
    parser.add_argument("--facts-endpoint")
    parser.add_argument("--replay-profile")
    parser.add_argument("--verifier-profile")
    parser.add_argument("--evidence-profile")
    parser.add_argument("--amd-receipt")
    parser.add_argument("--rddt-receipt")
    parser.add_argument("--as-of")
    parser.add_argument("--delivery-start")
    parser.add_argument("--delivery-end")
    return parser.parse_args(argv)


def _target(args: argparse.Namespace, token: str) -> Target:
    _require(args.target == "dev")
    _require(re.fullmatch(r"[0-9]{12}", args.account_id or ""))
    _require(
        re.fullmatch(
            r"(?:af|ap|ca|eu|il|me|mx|sa|us)-(?!gov-)[a-z]+-[1-9][0-9]*", args.region or ""
        )
    )
    _require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,35}", args.name_prefix))
    endpoint = (args.facts_endpoint or "").rstrip("/")
    _require(
        re.fullmatch(
            rf"https://[a-z0-9]+\.execute-api\.{re.escape(args.region)}\.amazonaws\.com/dev",
            endpoint,
        )
    )
    _require(re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", token))
    profiles = (args.replay_profile, args.verifier_profile, args.evidence_profile)
    _require(all(profiles) and len(set(profiles)) == 3)
    receipts = (args.amd_receipt or "", args.rddt_receipt or "")
    for company, receipt in zip(COMPANIES, receipts, strict=True):
        _require(re.fullmatch(RECEIPT_PATTERN % company.lower() + ATTEMPT_PATTERN, receipt))
    return Target(
        args.account_id,
        args.region,
        f"{args.name_prefix}-dev",
        str(UUID(args.mapping_id or "")),
        endpoint,
        date.fromisoformat(args.as_of or "").isoformat(),
        receipts,
    )


def _verify_profile(factory: ClientFactory, target: Target, profile: str, role_suffix: str) -> None:
    identity = factory(profile, "sts", region_name=target.region).get_caller_identity()
    role = f"arn:aws:sts::{target.account}:assumed-role/{target.prefix}-{role_suffix}/"
    _require(identity["Account"] == target.account and identity["Arn"].startswith(role))


def _queue_attributes(client: Any, target: Target, queue: str) -> Mapping[str, str]:
    attributes = client.get_queue_attributes(
        QueueUrl=target.queue_url(queue),
        AttributeNames=["All"],
    )["Attributes"]
    _require(attributes["QueueArn"] == target.queue_arn(queue))
    return cast(Mapping[str, str], attributes)


def _queue_and_worker(sqs: Any, worker: Any, target: Target) -> int:
    queue = _queue_attributes(sqs, target, "normalization")
    dlq = _queue_attributes(sqs, target, "normalization-dlq")
    redrive = json.loads(queue["RedrivePolicy"])
    _require(redrive["deadLetterTargetArn"] == dlq["QueueArn"])
    _require(int(redrive["maxReceiveCount"]) == 5)
    _require(int(dlq["MessageRetentionPeriod"]) > int(queue["MessageRetentionPeriod"]))
    _require(dlq["SqsManagedSseEnabled"] == queue["SqsManagedSseEnabled"] == "true")
    _require(all(int(dlq[field]) == 0 for field in QUEUE_DEPTH_FIELDS))

    mapping = worker.get_event_source_mapping(UUID=target.mapping_id)
    _require(mapping["State"] == "Enabled" and mapping["EventSourceArn"] == queue["QueueArn"])
    _require(mapping["FunctionArn"] == target.worker_arn)
    _require(mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"])
    _require(mapping["ScalingConfig"]["MaximumConcurrency"] == 2)

    function = worker.get_function_configuration(FunctionName=mapping["FunctionArn"])
    _require(function["State"] == "Active" and function["LastUpdateStatus"] == "Successful")
    _require(function["TracingConfig"]["Mode"] == "PassThrough")
    _require(function["LoggingConfig"]["LogFormat"] == "JSON")
    visibility = int(queue["VisibilityTimeout"])
    _require(6 * function["Timeout"] + mapping["MaximumBatchingWindowInSeconds"] <= visibility)
    return visibility


def _alarms(cloudwatch: Any, target: Target) -> None:
    # Read only the five declared alarms and require active actions and a healthy state.
    source = ("AWS/SQS", "QueueName", target.worker_name)
    dead_letter = ("AWS/SQS", "QueueName", f"{target.worker_name}-dlq")
    worker = ("AWS/Lambda", "FunctionName", target.worker_name)
    expected = {
        f"{target.worker_name}-dlq": (*dead_letter, "ApproximateNumberOfMessagesVisible"),
        f"{target.worker_name}-queue-age": (*source, "ApproximateAgeOfOldestMessage"),
        f"{target.worker_name}-queue-depth": (*source, "ApproximateNumberOfMessagesVisible"),
        f"{target.worker_name}-errors": (*worker, "Errors"),
        f"{target.worker_name}-throttles": (*worker, "Throttles"),
    }
    reply = cloudwatch.describe_alarms(AlarmNames=sorted(expected), AlarmTypes=["MetricAlarm"])
    _require(not reply.get("NextToken"))
    alarms = reply["MetricAlarms"]
    _require(len(alarms) == len(expected))
    for alarm in alarms:
        namespace, dimension, resource, metric = expected.pop(alarm["AlarmName"])
        _require(alarm["StateValue"] == "OK" and alarm["ActionsEnabled"] is True)
        _require(alarm["AlarmActions"] and alarm["Namespace"] == namespace)
        _require(alarm["MetricName"] == metric)
        _require(alarm["Dimensions"] == [{"Name": dimension, "Value": resource}])
        if resource.endswith("-dlq"):
            _require(
                alarm["Threshold"] == 0 and alarm["ComparisonOperator"] == "GreaterThanThreshold"
            )


def _notification_routes(s3: Any, target: Target) -> None:
    config = s3.get_bucket_notification_configuration(Bucket=target.bucket)
    queues = config["QueueConfigurations"]
    expected = {
        target.queue_arn("processing"): {("prefix", "receipts/")},
        target.queue_arn("normalization"): {("prefix", "outcomes/"), ("suffix", ".json")},
    }
    _require(len(queues) == len(expected))
    _require(
        not any(
            config.get(channel)
            for channel in (
                "TopicConfigurations",
                "LambdaFunctionConfigurations",
            )
        )
    )
    # An enabled EventBridge export is represented by an empty object.
    _require("EventBridgeConfiguration" not in config)
    for queue in queues:
        rules = queue["Filter"]["Key"]["FilterRules"]
        filters = expected.pop(queue["QueueArn"])
        _require(len(rules) == len(filters))
        _require({(rule["Name"], rule["Value"]) for rule in rules} == filters)
        events = queue["Events"]
        _require(
            events == ["s3:ObjectCreated:*"]
            or (
                queue["QueueArn"] == target.queue_arn("normalization")
                and events == ["s3:ObjectCreated:Put"]
            )
        )


def _delivery(cloudwatch: Any, target: Target, args: argparse.Namespace, now: datetime) -> Result:
    if args.delivery_start is None and args.delivery_end is None:
        return Result("not-run", "no_approved_collection_window")
    start = datetime.fromisoformat(args.delivery_start or "")
    end = datetime.fromisoformat(args.delivery_end or "")
    # Count an earlier, operator-attested collection window, so our sends cannot satisfy it.
    _require(now - timedelta(days=14) <= start < end <= now - timedelta(minutes=5))
    _require(end - start <= timedelta(days=1))
    observed = []
    for queue in ("processing", "normalization"):
        response = cloudwatch.get_metric_statistics(
            Namespace="AWS/SQS",
            MetricName="NumberOfMessagesSent",
            Dimensions=[{"Name": "QueueName", "Value": f"{target.prefix}-{queue}"}],
            StartTime=start,
            EndTime=end,
            Period=60,
            Statistics=["Sum"],
        )
        if any(point["Sum"] > 0 for point in response["Datapoints"]):
            observed.append(queue)
    if len(observed) == 2:
        return Result("pass", "sent_metric_observed_on_both_queues", tuple(observed))
    return Result("not-run", "sent_metric_not_yet_observed_on_both_queues", tuple(observed))


def _selection(s3: EvidenceReader, target: Target) -> tuple[ReplayItem, ...]:
    plan = plan_replay(
        s3,
        bucket_name=target.bucket,
        run_ids=(),
        manifest_keys=target.receipts,
        max_items=2,
    )
    expected = tuple(f"outcomes/{key.removeprefix('receipts/')}" for key in target.receipts)
    # The planner never infers success from a receipt and refuses ambiguous outcome versions.
    _require(
        plan.invalid_items == 0 and tuple(item.outcome_key for item in plan.eligible) == expected
    )
    return plan.eligible


def _correlated_logs(
    logs: Any, target: Target, started: datetime, replay_id: str, fingerprints: Sequence[str]
) -> dict[str, list[Mapping[str, Any]]]:
    observations: dict[str, list[Mapping[str, Any]]] = {key: [] for key in fingerprints}
    replay_log_id = run_log_id(replay_id)
    request: dict[str, Any] = {
        "logGroupName": f"/aws/lambda/{target.worker_name}",
        "startTime": int(started.timestamp() * 1000),
        "filterPattern": f'{{ $.replay_log_id = "{replay_log_id}" }}',
    }
    seen_tokens: set[str] = set()
    seen_events: set[str] = set()
    for _ in range(MAX_LOG_PAGES):
        page = logs.filter_log_events(**request)
        for event in page["events"]:
            if (event_id := event.get("eventId")) is not None:
                if event_id in seen_events:
                    continue
                seen_events.add(event_id)
            row = json.loads(event["message"])
            if row.get("replay_log_id") == replay_log_id and row.get("origin") == "replay":
                if (fingerprint := row.get("work_log_id")) in observations:
                    observations[fingerprint].append(row)
        continuation = page.get("nextToken")
        if continuation is None:
            return observations
        # Empty CloudWatch pages can still have a continuation. Fail on an incomplete read.
        _require(continuation not in seen_tokens)
        seen_tokens.add(continuation)
        request["nextToken"] = continuation
    raise CheckFailed


def _wait_for_results(
    logs: Any,
    target: Target,
    items: Sequence[ReplayItem],
    *,
    started: datetime,
    replay_id: str,
    clock: Clock,
    sleep: Callable[[float], None],
    repeat: bool = False,
    probe: bool = False,
    final_read: bool = False,
) -> None:
    fingerprints = [
        make_reference(
            NormalizationOrigin.REPLAY, item.outcome_key, item.outcome_version_id
        ).reference_fingerprint
        for item in items
    ]
    while True:
        observations = _correlated_logs(logs, target, started, replay_id, fingerprints)
        for rows in observations.values():
            if probe:
                _require(len(rows) <= 1)
            for row in rows:
                _require(row["receive_count"] == 1)
                if probe:
                    _require(
                        row["message"] == "sec_normalization_rejected"
                        and row["reason"] == "evidence_missing"
                    )
                else:
                    _require(row["message"] == "sec_normalization_completed")
                    _require(type(row["facts_seen"]) is int and row["facts_seen"] > 0)
                    if repeat:
                        _require(
                            type(row["facts_committed"]) is int and row["facts_committed"] == 0
                        )
        if all(observations.values()):
            return
        if final_read or clock() >= started + WORK_DEADLINE:
            raise CheckFailed
        sleep(POLL_SECONDS)


def _submit(
    sender: QueueSender, target: Target, items: Sequence[ReplayItem], replay_id: str
) -> None:
    counts = send_work(
        sender,
        queue_url=target.queue_url("normalization"),
        items=items,
        correlation_id=replay_id,
    )
    _require(counts == (len(items), 0))


def _probe(
    sender: QueueSender,
    sqs: Any,
    logs: Any,
    target: Target,
    visibility: int,
    clock: Clock,
    sleep: Callable[[float], None],
) -> None:
    # Run the probe alone and start from idle queues so depth checks are interpretable.
    for name in ("normalization", "normalization-dlq"):
        attrs = _queue_attributes(sqs, target, name)
        _require(all(int(attrs[field]) == 0 for field in QUEUE_DEPTH_FIELDS))
    item = ReplayItem(MISSING_OUTCOME_KEY, MISSING_OUTCOME_VERSION)
    replay_id = uuid4().hex
    started = clock()
    _submit(sender, target, (item,), replay_id)
    _wait_for_results(
        logs,
        target,
        (item,),
        started=started,
        replay_id=replay_id,
        clock=clock,
        sleep=sleep,
        probe=True,
    )

    # Allow a visibility timeout after the first receipt plus propagation time. A message
    # that wasn't acknowledged can be seen again or leave the queues nonempty.
    deadline = clock() + timedelta(seconds=visibility + SQS_SETTLE_SECONDS)
    while clock() < deadline:
        sleep(min(60, (deadline - clock()).total_seconds()))
    _wait_for_results(
        logs,
        target,
        (item,),
        started=started,
        replay_id=replay_id,
        clock=clock,
        sleep=sleep,
        probe=True,
        final_read=True,
    )
    for name in ("normalization", "normalization-dlq"):
        attrs = _queue_attributes(sqs, target, name)
        _require(all(int(attrs[field]) == 0 for field in QUEUE_DEPTH_FIELDS))


def _verify_evidence(s3: S3ObjectReader, target: Target, company: str, evidence: Any) -> None:
    receipt = evidence["receipt_key"]
    _require(evidence["provider"] == "sec_edgar")
    dataset = evidence["dataset"]
    _require(dataset in {"companyfacts", "submissions"})
    _require(
        re.fullmatch(
            RECEIPT_PATTERN.replace("-companyfacts/", f"-{dataset}/") % company.lower()
            + ATTEMPT_PATTERN,
            receipt,
        )
    )
    digest = evidence["sha256"]
    _require(re.fullmatch(r"[0-9a-f]{64}", digest) and evidence["raw_key"] == f"raw/{digest}")
    size = evidence["size_bytes"]
    _require(type(size) is int and size > 0)
    response = s3.get_object(
        Bucket=target.bucket, Key=receipt, VersionId=evidence["receipt_version_id"]
    )
    with cast(Any, response["Body"]) as stream:
        archived = json.load(stream)
    _require(response["VersionId"] == evidence["receipt_version_id"])
    _, run, item, attempt = receipt.removesuffix(".json").split("/")
    _require(
        archived["run_id"] == run
        and archived["item_id"] == item
        and archived["attempt_id"] == attempt
    )
    _require(
        archived["http_status"] == 200 and archived["sha256"] == digest and archived["size"] == size
    )
    _require(
        datetime.fromisoformat(archived["retrieved_at"])
        == datetime.fromisoformat(evidence["retrieved_at"])
    )
    _require(
        archived["raw_key"] == evidence["raw_key"]
        and archived["raw_version_id"] == evidence["raw_version_id"]
    )
    verify_raw_version(
        s3,
        bucket_name=target.bucket,
        key=archived["raw_key"],
        version_id=archived["raw_version_id"],
        sha256=digest,
        size=size,
    )


def _verify_lineage(
    s3: S3ObjectReader, lookup: Lookup, target: Target, token: str, company: str, receipt: str
) -> None:
    cursor: str | None = None
    seen: set[str] = set()
    for _ in range(MAX_LOOKUP_PAGES):
        page = lookup(target.endpoint, token, company, as_of=target.as_of, cursor=cursor)
        _require(page["company"] == company and page["as_of"] == target.as_of)
        for fact in page["items"]:
            if fact["kind"] != "fact" or fact["value_evidence"]["receipt_key"] != receipt:
                continue
            value = fact["value_evidence"]
            disclosure = fact["disclosure_evidence"]
            _require(value["accession"] == disclosure["accession"] == fact["accession"])
            _verify_evidence(s3, target, company, value)
            if disclosure != value:
                _verify_evidence(s3, target, company, disclosure)
            exact_time = fact.get("exact_time_evidence")
            if exact_time is not None and exact_time not in (value, disclosure):
                _require(exact_time["accession"] == fact["accession"])
                _verify_evidence(s3, target, company, exact_time)
            return
        cursor = page["next_cursor"]
        if cursor is None:
            break
        _require(isinstance(cursor, str) and cursor not in seen)
        seen.add(cursor)
    raise CheckFailed


def _run(
    args: argparse.Namespace,
    results: dict[str, Result],
    factory: ClientFactory,
    lookup: Lookup,
    token: str,
    clock: Clock,
    sleep: Callable[[float], None],
) -> None:
    check = "preflight"
    try:
        target = _target(args, token)
        _verify_profile(factory, target, args.replay_profile, "normalization-replay")
        _verify_profile(factory, target, args.verifier_profile, "normalization-verifier")
        _verify_profile(factory, target, args.evidence_profile, "evidence")
        replay_s3 = factory(args.replay_profile, "s3", region_name=target.region)
        sender = factory(args.replay_profile, "sqs", region_name=target.region)
        evidence = factory(args.evidence_profile, "s3", region_name=target.region)
        verifier = {
            service: factory(args.verifier_profile, service, region_name=target.region)
            for service in ("s3", "sqs", "lambda", "logs", "cloudwatch")
        }
        results[check] = Result("pass")

        check = "queue_and_worker"
        visibility = _queue_and_worker(verifier["sqs"], verifier["lambda"], target)
        results[check] = Result("pass")
        check = "alarms"
        _alarms(verifier["cloudwatch"], target)
        results[check] = Result("pass")
        check = "notification_routes"
        _notification_routes(verifier["s3"], target)
        results[check] = Result("pass")
        try:
            results[INFO_CHECK] = _delivery(verifier["cloudwatch"], target, args, clock())
        except (BotoCoreError, ClientError, CheckFailed, ValueError, TypeError, KeyError):
            results[INFO_CHECK] = Result("fail", "delivery_observation_unavailable")

        check = "archive_selection"
        items = _selection(replay_s3, target)
        results[check] = Result("pass")
        check = "missing_evidence"
        _probe(sender, verifier["sqs"], verifier["logs"], target, visibility, clock, sleep)
        results[check] = Result("pass")
        check = "archived_replay"
        replay_id = uuid4().hex
        started = clock()
        _submit(sender, target, items, replay_id)
        _wait_for_results(
            verifier["logs"],
            target,
            items,
            started=started,
            replay_id=replay_id,
            clock=clock,
            sleep=sleep,
        )
        results[check] = Result("pass")

        for company, receipt in zip(COMPANIES, target.receipts, strict=True):
            check = f"lookup_{company.lower()}"
            _verify_lineage(evidence, lookup, target, token, company, receipt)
            results[check] = Result("pass")

        check = "repeat_replay"
        replay_id = uuid4().hex
        started = clock()
        _submit(sender, target, items, replay_id)
        _wait_for_results(
            verifier["logs"],
            target,
            items,
            started=started,
            replay_id=replay_id,
            clock=clock,
            sleep=sleep,
            repeat=True,
        )
        results[check] = Result("pass")
    except KeyboardInterrupt:
        results[check] = Result("fail", "interrupted")
    except CheckFailed:
        results[check] = Result("fail", "expected_evidence_not_confirmed")
    except (
        ArchiveError,
        BotoCoreError,
        ClientError,
        ReplayError,
        AttributeError,
        HTTPException,
        KeyError,
        TypeError,
        ValueError,
        OSError,
    ):
        # AWS/HTTP error payloads can contain identifiers and credentials. Report only a safe code.
        results[check] = Result("fail", "request_or_response_failed")


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: ClientFactory | None = None,
    lookup: Lookup = _lookup,
    environ: Mapping[str, str] = os.environ,
    clock: Clock = _utc_now,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Preview without contacting AWS, or emit a sanitized per-check dev verification record."""
    results = dict.fromkeys(CHECKS, Result("not-run"))
    mode = "preview"
    try:
        args = _arguments(argv)
        if args.execute:
            mode = "execute"
            factory = client_factory if client_factory is not None else _client_factory()
            _run(args, results, factory, lookup, environ.get(TOKEN_ENV, ""), clock, sleep)
    except CheckFailed:
        results["preflight"] = Result("fail", "invalid_arguments")
    succeeded = all(value.status == "pass" for name, value in results.items() if name != INFO_CHECK)
    print(
        json.dumps(
            {
                "mode": mode,
                "succeeded": succeeded,
                "checks": {name: asdict(value) for name, value in results.items()},
            },
            sort_keys=True,
        )
    )
    return 0 if succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
