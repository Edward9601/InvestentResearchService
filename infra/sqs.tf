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

resource "aws_s3_bucket_notification" "receipts" {
  bucket = aws_s3_bucket.evidence.id

  queue {
    queue_arn     = aws_sqs_queue.processing.arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "receipts/"
  }

  depends_on = [aws_sqs_queue_policy.processing]
}
