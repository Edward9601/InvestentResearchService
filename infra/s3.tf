resource "aws_s3_bucket" "access_logs" {
  #checkov:skip=CKV_AWS_144: Owner deferred cross-region copies for personal use. Review before production.
  #checkov:skip=CKV2_AWS_62: This bucket receives server access logs and has no downstream consumer.
  #checkov:skip=CKV_AWS_145: Project policy requires SSE-S3 (AES256) for this bucket.
  bucket = "${var.name_prefix}-${var.environment}-access-logs-${local.account_id}"

  tags = merge(local.common_tags, { purpose = "access-logs" })
}

resource "aws_s3_bucket_versioning" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  rule {
    id     = "bounded-access-log-retention"
    status = "Enabled"

    filter {}

    expiration {
      days = 365
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_policy" "access_logs" {
  bucket = aws_s3_bucket.access_logs.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AllowS3ServerAccessLogs"
      Effect    = "Allow"
      Principal = { Service = "logging.s3.amazonaws.com" }
      Action    = ["s3:PutObject"]
      Resource  = "${aws_s3_bucket.access_logs.arn}/*"
      Condition = {
        ArnLike = {
          "aws:SourceArn" = [
            aws_s3_bucket.evidence.arn,
            aws_s3_bucket.state.arn
          ]
        }
        StringEquals = {
          "aws:SourceAccount" = local.account_id
        }
      }
    }]
  })
}

resource "aws_s3_bucket" "evidence" {
  #checkov:skip=CKV_AWS_144: The owner deferred cross-region evidence copies for personal use. Review before production.
  #checkov:skip=CKV_AWS_145: Project policy requires SSE-S3 (AES256) for this bucket.
  bucket = "${var.name_prefix}-${var.environment}-evidence-${local.account_id}"

  tags = merge(local.common_tags, { purpose = "immutable-evidence" })
}

resource "aws_s3_bucket_public_access_block" "evidence" {
  bucket = aws_s3_bucket.evidence.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "evidence" {
  bucket = aws_s3_bucket.evidence.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "evidence" {
  bucket = aws_s3_bucket.evidence.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_logging" "evidence" {
  bucket        = aws_s3_bucket.evidence.id
  target_bucket = aws_s3_bucket.access_logs.id
  target_prefix = "evidence/"
}

resource "aws_s3_bucket_lifecycle_configuration" "evidence" {
  bucket = aws_s3_bucket.evidence.id

  rule {
    id     = "archive-raw-evidence"
    status = "Enabled"

    filter {
      prefix = "raw/"
    }

    transition {
      days          = 30
      storage_class = "GLACIER_IR"
    }
  }

  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

data "aws_iam_policy_document" "evidence_bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.evidence.arn, "${aws_s3_bucket.evidence.arn}/*"]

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

  statement {
    sid     = "RequireConditionalCreate"
    effect  = "Deny"
    actions = ["s3:PutObject"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/raw/*",
      "${aws_s3_bucket.evidence.arn}/receipts/*",
      "${aws_s3_bucket.evidence.arn}/run-scope/*",
      "${aws_s3_bucket.evidence.arn}/outcomes/*",
      "${aws_s3_bucket.evidence.arn}/item-success/*",
      "${aws_s3_bucket.evidence.arn}/scheduled-run-success/*"
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "StringNotEquals"
      variable = "s3:if-none-match"
      values   = ["*"]
    }
  }

  statement {
    sid     = "DenyRuntimeEvidenceDeletion"
    effect  = "Deny"
    actions = ["s3:DeleteObject", "s3:DeleteObjectVersion"]
    resources = [
      "${aws_s3_bucket.evidence.arn}/raw/*",
      "${aws_s3_bucket.evidence.arn}/receipts/*",
      "${aws_s3_bucket.evidence.arn}/run-scope/*",
      "${aws_s3_bucket.evidence.arn}/outcomes/*",
      "${aws_s3_bucket.evidence.arn}/item-success/*",
      "${aws_s3_bucket.evidence.arn}/scheduled-run-success/*"
    ]

    principals {
      type = "AWS"
      identifiers = [
        aws_iam_role.fetch.arn,
        aws_iam_role.processing.arn,
        aws_iam_role.evidence.arn,
        aws_iam_role.normalization.arn,
        aws_iam_role.normalization_replay.arn
      ]
    }
  }
}

resource "aws_s3_bucket_policy" "evidence" {
  bucket = aws_s3_bucket.evidence.id
  policy = data.aws_iam_policy_document.evidence_bucket.json
}

resource "aws_s3_bucket" "state" {
  #checkov:skip=CKV_AWS_144: Owner deferred cross-region copies for personal use. Review before production.
  #checkov:skip=CKV2_AWS_62: This bucket holds mutable application state with no event consumer.
  #checkov:skip=CKV_AWS_145: Project policy requires SSE-S3 (AES256) for this bucket.
  bucket = "${var.name_prefix}-${var.environment}-state-${local.account_id}"

  tags = merge(local.common_tags, { purpose = "mutable-operational-state" })
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket = aws_s3_bucket.state.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_logging" "state" {
  bucket        = aws_s3_bucket.state.id
  target_bucket = aws_s3_bucket.access_logs.id
  target_prefix = "state/"
}

resource "aws_s3_bucket_lifecycle_configuration" "state" {
  bucket = aws_s3_bucket.state.id

  rule {
    id     = "bounded-multipart-cleanup"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 30
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

data "aws_iam_policy_document" "state_bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.state.arn, "${aws_s3_bucket.state.arn}/*"]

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

  statement {
    sid     = "RequireConditionalRunScopeCreate"
    effect  = "Deny"
    actions = ["s3:PutObject"]
    resources = [
      "${aws_s3_bucket.state.arn}/run-scope/*"
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "StringNotEquals"
      variable = "s3:if-none-match"
      values   = ["*"]
    }
  }

  # Runtime roles may only update the shared rate gate through compare-and-swap, so a client
  # that omits If-Match cannot blindly overwrite the cooldown or the unresolved-attempt marker.
  statement {
    sid       = "RequireConditionalRateStateUpdate"
    effect    = "Deny"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.state.arn}/rate-state/*"]

    principals {
      type = "AWS"
      identifiers = [
        aws_iam_role.fetch.arn,
        aws_iam_role.processing.arn,
        aws_iam_role.evidence.arn,
        aws_iam_role.normalization.arn,
        aws_iam_role.normalization_replay.arn
      ]
    }

    condition {
      test     = "Null"
      variable = "s3:if-match"
      values   = ["true"]
    }
  }

  statement {
    sid     = "DenyRuntimeStateDeletion"
    effect  = "Deny"
    actions = ["s3:DeleteObject", "s3:DeleteObjectVersion"]
    resources = [
      "${aws_s3_bucket.state.arn}/rate-state/*",
      "${aws_s3_bucket.state.arn}/run-scope/*"
    ]

    principals {
      type = "AWS"
      identifiers = [
        aws_iam_role.fetch.arn,
        aws_iam_role.processing.arn,
        aws_iam_role.evidence.arn,
        aws_iam_role.normalization.arn,
        aws_iam_role.normalization_replay.arn
      ]
    }
  }
}

resource "aws_s3_bucket_policy" "state" {
  bucket = aws_s3_bucket.state.id
  policy = data.aws_iam_policy_document.state_bucket.json
}
