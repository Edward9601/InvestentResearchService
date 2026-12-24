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
    assert content.count('actions   = ["s3:ListBucket"]') == 3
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
