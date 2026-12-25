data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scheduler_execution" {
  name               = "${var.name_prefix}-${var.environment}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
  tags               = merge(local.common_tags, { purpose = "scheduler-execution" })
}

data "aws_iam_policy_document" "scheduler_execution" {
  statement {
    sid       = "InvokeFetchLambda"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.fetch.arn]
  }

  statement {
    sid       = "SchedulerDeliveryFailure"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.scheduler_dlq.arn]
  }
}

resource "aws_iam_role_policy" "scheduler_execution" {
  name   = "invoke-sec-fetch"
  role   = aws_iam_role.scheduler_execution.id
  policy = data.aws_iam_policy_document.scheduler_execution.json
}

resource "aws_scheduler_schedule" "fetch" {
  #checkov:skip=CKV_AWS_297: SEC fetch schedules use Scheduler service-default encryption.
  for_each = toset(["AMD", "RDDT"])

  name       = "${var.name_prefix}-${var.environment}-fetch-${lower(each.key)}"
  state      = var.schedule_enabled ? "ENABLED" : "DISABLED"
  group_name = "default"

  schedule_expression          = var.schedule_expression
  schedule_expression_timezone = "UTC"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.fetch.arn
    role_arn = aws_iam_role.scheduler_execution.arn

    # Scheduler substitutes this variable only when the JSON target input keeps the
    # angle brackets literal instead of Terraform's escaped \u003c and \u003e.
    input = replace(
      replace(
        jsonencode({
          run_id          = "scheduled-<aws.scheduler.scheduled-time>"
          company         = each.key
          canonical_scope = ["AMD", "RDDT"]
          datasets        = ["companyfacts", "submissions"]
          origin          = "scheduled"
        }),
        "\\u003c",
        "<"
      ),
      "\\u003e",
      ">"
    )

    retry_policy {
      maximum_event_age_in_seconds = 3600
      maximum_retry_attempts       = 1
    }

    dead_letter_config {
      arn = aws_sqs_queue.scheduler_dlq.arn
    }
  }

  # Create monitoring before enabling delivery so activation cannot outrun its alarms.
  depends_on = [
    aws_lambda_function.processing,
    aws_cloudwatch_metric_alarm.scheduler_dlq,
    aws_cloudwatch_metric_alarm.fetch_dlq,
    aws_cloudwatch_metric_alarm.processing_dlq,
    aws_cloudwatch_metric_alarm.scheduler_target_errors
  ]
}
