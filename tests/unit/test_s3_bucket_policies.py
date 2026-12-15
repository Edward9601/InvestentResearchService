from pathlib import Path


def test_conditional_create_policies_use_supported_s3_condition_key() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "s3.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert content.count('variable = "s3:if-none-match"') == 2
    assert 'variable = "s3:x-amz-if-none-match"' not in content
    assert content.count('test     = "StringNotEquals"') == 2
    assert content.count('values   = ["*"]') == 2


def test_fetch_and_processing_roles_list_only_required_evidence_prefixes() -> None:
    policy_source = Path(__file__).parents[2] / "infra" / "iam.tf"
    content = policy_source.read_text(encoding="utf-8")

    assert 'sid       = "ListOutcomeAndSuccessEvidence"' in content
    assert 'actions   = ["s3:ListBucket"]' in content
    assert "resources = [aws_s3_bucket.evidence.arn]" in content
    assert 'variable = "s3:prefix"' in content
    assert 'values   = ["outcomes/*", "item-success/*"]' in content
    assert content.count('actions   = ["s3:ListBucket"]') == 2
    assert 'sid       = "ListItemSuccessMarkers"' in content
    assert 'values   = ["item-success/*"]' in content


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
