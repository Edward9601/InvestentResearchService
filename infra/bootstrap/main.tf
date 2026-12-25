provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      project     = "investment-research-engine"
      environment = var.environment
      owner       = "maintainer"
      cost-center = "phase-1"
    }
  }
}

resource "aws_s3_bucket" "terraform_state" {
  #checkov:skip=CKV_AWS_144: Owner deferred cross-region copies for personal use. Review before production.
  #checkov:skip=CKV2_AWS_62: Terraform manages state directly. No consumer requires state change events.
  #checkov:skip=CKV_AWS_145: Project policy requires SSE-S3 (AES256) for this bucket.
  bucket = "${var.name_prefix}-${var.environment}-${var.account_id}"

  tags = {
    purpose = "terraform-remote-state"
  }
}

resource "aws_s3_bucket_public_access_block" "terraform_state" {
  bucket = aws_s3_bucket.terraform_state.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "terraform_state" {
  bucket = aws_s3_bucket.terraform_state.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "terraform_state" {
  bucket = aws_s3_bucket.terraform_state.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "terraform_state" {
  bucket = aws_s3_bucket.terraform_state.id

  rule {
    id     = "retain-noncurrent-state"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 90
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

data "aws_iam_policy_document" "terraform_state" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.terraform_state.arn, "${aws_s3_bucket.terraform_state.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "terraform_state" {
  bucket = aws_s3_bucket.terraform_state.id
  policy = data.aws_iam_policy_document.terraform_state.json
}

output "terraform_state_bucket" {
  value = aws_s3_bucket.terraform_state.id
}
