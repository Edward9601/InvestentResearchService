import re
from pathlib import Path


def test_conditional_create_policies_use_supported_s3_condition_key() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "s3.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert content.count('variable = "s3:if-none-match"') == 2
    assert 'variable = "s3:x-amz-if-none-match"' not in content
    assert content.count('test     = "StringNotEquals"') == 2
    assert content.count('values   = ["*"]') == 2


def test_rate_state_updates_require_if_match_for_runtime_roles() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "s3.tf"
    content = policy_source.read_text(encoding="utf-8")

    statement = content.split('sid       = "RequireConditionalRateStateUpdate"', 1)[1]
    statement = statement.split("statement {", 1)[0]
    assert 'resources = ["${aws_s3_bucket.state.arn}/rate-state/*"]' in statement
    assert 'variable = "s3:if-match"' in statement
    assert 'test     = "Null"' in statement
    assert 'values   = ["true"]' in statement
    # Only the runtime roles are constrained so the state can be initialized out of band.
    assert "aws_iam_role.fetch.arn" in statement


def test_fetch_and_processing_roles_list_only_required_evidence_prefixes() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "iam.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert 'sid       = "ListOutcomeAndSuccessEvidence"' in content
    assert 'actions   = ["s3:ListBucket"]' in content
    assert "resources = [aws_s3_bucket.evidence.arn]" in content
    assert 'variable = "s3:prefix"' in content
    assert 'values   = ["outcomes/*", "item-success/*"]' in content
    # Operator policies have independent listing needs. Check only the collector roles here.
    for role in ("fetch", "processing"):
        assert _policy_document(content, role).count('actions   = ["s3:ListBucket"]') == 1
    assert 'sid       = "ListItemSuccessMarkers"' in content
    assert 'values   = ["item-success/*"]' in content


def test_reconciliation_role_is_limited_to_run_evidence_and_processing_queue() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "iam.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert 'resource "aws_iam_role" "reconciliation"' in content
    assert 'resources = ["${aws_s3_bucket.state.arn}/run-scope/*"]' in content
    assert 'values   = ["receipts/*", "outcomes/*", "item-success/*"]' in content
    assert "resources = [aws_sqs_queue.processing.arn]" in content
    assert 'variable = "cloudwatch:namespace"' in content
    assert 'values   = ["ResearchEngine/SEC"]' in content


def test_missing_receipt_outcome_alarm_uses_reconciliation_metric() -> None:
    alarm_source = Path(__file__).parents[2] / "infra" / "alarms.tf"
    content = alarm_source.read_text(encoding="utf-8")

    assert 'resource "aws_cloudwatch_metric_alarm" "missing_receipt_outcomes"' in content
    assert 'metric_name         = "MissingReceiptOutcomes"' in content
    assert 'namespace           = "ResearchEngine/SEC"' in content
    assert "Environment = var.environment" in content
    assert "alarm_actions       = [aws_sns_topic.alarms.arn]" in content


def test_scheduled_success_evidence_remains_create_only_and_non_deletable() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "s3.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert content.count('scheduled-run-success/*"') == 2
    assert 'sid     = "RequireConditionalCreate"' in content
    assert 'sid     = "DenyRuntimeEvidenceDeletion"' in content


def test_processing_role_can_create_and_read_scheduled_run_success_marker() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "iam.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert 'sid       = "CreateScheduledRunSuccessMarker"' in content
    assert 'actions   = ["s3:PutObject"]' in content
    assert 'resources = ["${aws_s3_bucket.evidence.arn}/scheduled-run-success/*"]' in content
    assert 'sid       = "ReadScheduledRunSuccessMarker"' in content
    assert 'actions   = ["s3:GetObject"]' in content


def test_processing_role_reads_only_immutable_run_origin_bindings() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "iam.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert 'sid       = "ReadImmutableRunOriginBinding"' in content
    assert 'resources = ["${aws_s3_bucket.state.arn}/run-scope/*"]' in content
    assert 'sid     = "ReadImmutableRunScopeBindings"' in content


def test_scheduler_marks_events_as_scheduled_origin() -> None:
    scheduler_source = Path(__file__).parents[2] / "infra" / "scheduler.tf"
    content = scheduler_source.read_text(encoding="utf-8")

    assert 'origin          = "scheduled"' in content


def _policy_document(content: str, name: str) -> str:
    """Return the text of one named IAM policy document block from iam.tf."""
    block = content.split(f'data "aws_iam_policy_document" "{name}" {{', 1)[1]
    return block.split('\nresource "', 1)[0]


def test_normalization_role_reads_archive_evidence_and_never_writes_it() -> None:
    root = Path(__file__).parents[2] / "infra"
    iam = (root / "iam.tf").read_text(encoding="utf-8")
    policy = _policy_document(iam, "normalization")

    assert 'actions = ["s3:GetObject", "s3:GetObjectVersion"]' in policy
    for prefix in ("outcomes", "receipts", "raw"):
        assert f'"${{aws_s3_bucket.evidence.arn}}/{prefix}/*"' in policy
    # Normalization never writes to, deletes from or enumerates versions of the archive, and
    # needs neither X-Ray nor any secret other than the exact worker credential.
    for forbidden in ("s3:PutObject", "s3:Delete", "s3:ListBucketVersions", "xray"):
        assert forbidden not in policy
    # ListBucket is what turns a missing key into a 404 instead of a 403. A GetObject request
    # carries no s3:prefix, so a prefix condition on it would never match.
    listing = policy.split('sid       = "DistinguishMissingEvidenceFromDeniedAccess"', 1)[1]
    listing = listing.split("statement {", 1)[0]
    assert 'actions   = ["s3:ListBucket"]' in listing
    assert "condition" not in listing
    assert "aws_sqs_queue.normalization.arn" in policy
    assert "var.facts_worker_credential_parameter_arn" in policy
    assert "user-agent" not in policy
    assert "aws_iam_role_policy_attachment" not in policy
    assert "xray" not in iam.split('resource "aws_iam_role" "normalization" {', 1)[1].lower()


def test_replay_role_can_only_read_outcomes_and_enqueue_to_the_normalization_queue() -> None:
    root = Path(__file__).parents[2] / "infra"
    policy = _policy_document((root / "iam.tf").read_text(encoding="utf-8"), "normalization_replay")

    # Run selection needs keys, while only the validation outcome is read or version-listed.
    statements = policy.split("statement {")[1:]
    assert len(statements) == 4
    receipts = next(s for s in statements if 'sid       = "ListReceiptsByRun"' in s)
    assert 'actions   = ["s3:ListBucket"]' in receipts
    assert "resources = [aws_s3_bucket.evidence.arn]" in receipts
    assert 'test     = "StringLike"' in receipts
    assert 'variable = "s3:prefix"' in receipts
    assert 'values   = ["receipts/?*/"]' in receipts
    assert policy.count("receipts/") == 1
    assert "raw/" not in policy
    assert 'actions = ["s3:GetObject", "s3:GetObjectVersion"]' in policy
    assert '"${aws_s3_bucket.evidence.arn}/outcomes/*"' in policy
    assert 'values   = ["outcomes/*"]' in policy
    assert policy.count("s3:ListBucketVersions") == 1
    assert 'actions   = ["sqs:SendMessage"]' in policy
    assert "resources = [aws_sqs_queue.normalization.arn]" in policy
    assert "aws_sqs_queue.processing.arn" not in policy
    assert "s3:Put" not in policy
    assert "ssm:" not in policy


def test_outcome_notifications_route_to_the_normalization_queue_with_a_dead_letter_queue() -> None:
    sqs = (Path(__file__).parents[2] / "infra" / "sqs.tf").read_text(encoding="utf-8")

    # One notification resource owns both routes, because a bucket has a single configuration.
    assert sqs.count('resource "aws_s3_bucket_notification"') == 1
    assert 'filter_prefix = "receipts/"' in sqs
    assert 'filter_prefix = "outcomes/"' in sqs
    assert 'filter_suffix = ".json"' in sqs
    assert "deadLetterTargetArn = aws_sqs_queue.normalization_dlq.arn" in sqs
    assert "sqs_managed_sse_enabled" in sqs.split('resource "aws_sqs_queue" "normalization" {')[1]


def test_normalization_consumer_reports_partial_failures_and_is_alarmed() -> None:
    root = Path(__file__).parents[2] / "infra"
    lambda_source = (root / "lambda.tf").read_text(encoding="utf-8")
    alarms = (root / "alarms.tf").read_text(encoding="utf-8")
    mapping = lambda_source.split('resource "aws_lambda_event_source_mapping" "normalization"')[1]

    assert 'function_response_types            = ["ReportBatchItemFailures"]' in mapping
    function = lambda_source.split('resource "aws_lambda_function" "normalization"')[1]
    function = function.split('resource "aws_lambda_event_source_mapping"')[0]
    assert 'mode = "PassThrough"' in function
    # The visibility timeout must exceed six function timeouts plus the batching window.
    assert "timeout          = 180" in function
    assert "visibility_timeout_seconds = 1100" in (root / "sqs.tf").read_text(encoding="utf-8")
    for alarm in ("normalization_dlq", "normalization_queue_age", "normalization_queue_depth"):
        assert f'resource "aws_cloudwatch_metric_alarm" "{alarm}"' in alarms


def test_normalization_verifier_can_only_inspect_the_approved_dev_resources() -> None:
    iam = (Path(__file__).parents[2] / "infra" / "iam.tf").read_text(encoding="utf-8")
    policy = _policy_document(iam, "normalization_verifier")

    # Exact allowlist prevents a read-only operator from acquiring archive, queue or secret access.

    assert set(re.findall(r'"([a-z0-9]+:[A-Za-z]+)"', policy)) == {
        "aws:RequestedRegion",
        "cloudwatch:DescribeAlarms",
        "cloudwatch:GetMetricStatistics",
        "lambda:GetEventSourceMapping",
        "lambda:GetFunctionConfiguration",
        "logs:FilterLogEvents",
        "s3:GetBucketNotification",
        "sqs:GetQueueAttributes",
    }
    assert "resources = [aws_sqs_queue.normalization.arn, aws_sqs_queue.normalization_dlq.arn]" in (
        policy
    )
    assert "resources = [aws_lambda_event_source_mapping.normalization.arn]" in policy
    assert "resources = [aws_lambda_function.normalization.arn]" in policy
    assert 'resources = ["${aws_cloudwatch_log_group.normalization.arn}:*"]' in policy
    assert "resources = [aws_s3_bucket.evidence.arn]" in policy
    assert policy.count('resources = ["*"]') == 1
    assert (
        "assume_role_policy = data.aws_iam_policy_document.evidence_assume.json"
        in iam.split('resource "aws_iam_role" "normalization_verifier" {', 1)[1]
    )
