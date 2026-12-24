resource "aws_sqs_queue" "scheduler_dlq" {
  name                      = "${var.name_prefix}-${var.environment}-scheduler-dlq"
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 1209600
  tags                      = merge(local.common_tags, { purpose = "scheduler-failure" })
}

resource "aws_sqs_queue" "fetch_dlq" {
  name                      = "${var.name_prefix}-${var.environment}-fetch-dlq"
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 1209600
  tags                      = merge(local.common_tags, { purpose = "fetch-failure" })
}

resource "aws_sqs_queue" "processing_dlq" {
  name                      = "${var.name_prefix}-${var.environment}-processing-dlq"
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 1209600
  tags                      = merge(local.common_tags, { purpose = "processing-failure" })
}

resource "aws_sqs_queue" "processing" {
  name                       = "${var.name_prefix}-${var.environment}-processing"
  sqs_managed_sse_enabled    = true
  visibility_timeout_seconds = 185
  message_retention_seconds  = 345600
  receive_wait_time_seconds  = 20
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.processing_dlq.arn
    maxReceiveCount     = 5
  })

  tags = merge(local.common_tags, { purpose = "receipt-processing" })
}

data "aws_iam_policy_document" "processing_queue" {
  statement {
    sid    = "AllowReceiptNotifications"
    effect = "Allow"

    principals {
      type        = "Service"
      identifiers = ["s3.amazonaws.com"]
    }

    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.processing.arn]

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_s3_bucket.evidence.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_sqs_queue_policy" "processing" {
  queue_url = aws_sqs_queue.processing.id
  policy    = data.aws_iam_policy_document.processing_queue.json
}

resource "aws_sqs_queue" "normalization_dlq" {
  name                      = "${var.name_prefix}-${var.environment}-normalization-dlq"
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 1209600
  tags                      = merge(local.common_tags, { purpose = "normalization-failure" })
}

resource "aws_sqs_queue" "normalization" {
  name                    = "${var.name_prefix}-${var.environment}-normalization"
  sqs_managed_sse_enabled = true
  # AWS guidance for Lambda consumers: at least six times the function timeout plus the
  # batching window, so a slow batch is not redelivered while it is still running.
  visibility_timeout_seconds = 1100
  message_retention_seconds  = 345600
  receive_wait_time_seconds  = 20
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.normalization_dlq.arn
    maxReceiveCount     = 5
  })

  tags = merge(local.common_tags, { purpose = "fact-normalization" })
}

data "aws_iam_policy_document" "normalization_queue" {
  statement {
    sid    = "AllowOutcomeNotifications"
    effect = "Allow"

    principals {
      type        = "Service"
      identifiers = ["s3.amazonaws.com"]
    }

    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.normalization.arn]

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_s3_bucket.evidence.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_sqs_queue_policy" "normalization" {
  queue_url = aws_sqs_queue.normalization.id
  policy    = data.aws_iam_policy_document.normalization_queue.json
}

# A bucket has exactly one notification configuration, so both routes live in this resource:
# receipts feed processing and the outcomes that processing writes feed normalization.
resource "aws_s3_bucket_notification" "receipts" {
  bucket = aws_s3_bucket.evidence.id

  queue {
    queue_arn     = aws_sqs_queue.processing.arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "receipts/"
  }

  queue {
    queue_arn     = aws_sqs_queue.normalization.arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "outcomes/"
    filter_suffix = ".json"
  }

  depends_on = [
    aws_sqs_queue_policy.processing,
    aws_sqs_queue_policy.normalization,
  ]
}
