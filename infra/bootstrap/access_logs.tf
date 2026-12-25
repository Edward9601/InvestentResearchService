# Remote state must be auditable before the application stack exists and after its teardown.
resource "aws_s3_bucket" "state_logs" {
  #checkov:skip=CKV_AWS_145: Project policy requires SSE-S3 (AES256) for this bucket.
  #checkov:skip=CKV_AWS_144: Regional replication of dev access logs is deferred for this personal project.
  #checkov:skip=CKV2_AWS_62: This log destination has no event consumer. Review before production.
  bucket = "${aws_s3_bucket.terraform_state.bucket}-logs"

  tags = {
    purpose = "terraform-state-access-logs"
  }
}

resource "aws_s3_bucket_public_access_block" "state_logs" {
  bucket = aws_s3_bucket.state_logs.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "state_logs" {
  bucket = aws_s3_bucket.state_logs.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state_logs" {
  bucket = aws_s3_bucket.state_logs.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "state_logs" {
  bucket = aws_s3_bucket.state_logs.id

  rule {
    id     = "expire-state-access-logs"
    status = "Enabled"

    filter {}

    expiration {
      days = 365
    }

    # Expiring the current version alone leaves the underlying log data in a versioned bucket.
    noncurrent_version_expiration {
      noncurrent_days = 7
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.state_logs]
}

resource "aws_s3_bucket_policy" "state_logs" {
  bucket = aws_s3_bucket.state_logs.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.state_logs.arn, "${aws_s3_bucket.state_logs.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "AllowStateLogDelivery"
        Effect    = "Allow"
        Principal = { Service = "logging.s3.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.state_logs.arn}/terraform-state/*"
        Condition = {
          ArnEquals    = { "aws:SourceArn" = aws_s3_bucket.terraform_state.arn }
          StringEquals = { "aws:SourceAccount" = var.account_id }
        }
      }
    ]
  })
}

resource "aws_s3_bucket_logging" "terraform_state" {
  bucket        = aws_s3_bucket.terraform_state.id
  target_bucket = aws_s3_bucket.state_logs.id
  target_prefix = "terraform-state/"

  # S3 needs permission to write the target prefix before log delivery starts.
  depends_on = [aws_s3_bucket_policy.state_logs]
}
