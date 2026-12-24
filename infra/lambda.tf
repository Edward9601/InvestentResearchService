resource "aws_cloudwatch_log_group" "fetch" {
  name              = "/aws/lambda/${var.name_prefix}-${var.environment}-fetch"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_cloudwatch_log_group" "processing" {
  name              = "/aws/lambda/${var.name_prefix}-${var.environment}-processing"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_lambda_function" "fetch" {
  filename         = var.lambda_package_path
  source_code_hash = filebase64sha256(var.lambda_package_path)
  function_name    = "${var.name_prefix}-${var.environment}-fetch"
  role             = aws_iam_role.fetch.arn
  handler          = "research_engine.handlers.sec_fetch.fetch_handler"
  runtime          = "python3.13"
  architectures    = ["arm64"]
  timeout          = 60
  memory_size      = 512

  reserved_concurrent_executions = 1

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  tracing_config {
    mode = "PassThrough"
  }

  environment {
    variables = {
      SEC_RAW_BUCKET_NAME         = aws_s3_bucket.evidence.id
      SEC_STATE_BUCKET_NAME       = aws_s3_bucket.state.id
      SEC_SCHEDULER_ROLE_ARN      = aws_iam_role.scheduler_execution.arn
      SEC_SCHEDULER_DLQ_ARN       = aws_sqs_queue.scheduler_dlq.arn
      SEC_MAX_RESPONSE_BYTES      = tostring(var.max_response_bytes)
      SEC_MAX_REQUESTS_PER_SECOND = tostring(var.max_requests_per_second)
    }
  }

  depends_on = [aws_cloudwatch_log_group.fetch]

  tags = merge(local.common_tags, { purpose = "sec-fetch" })
}

resource "aws_lambda_function_event_invoke_config" "fetch" {
  function_name                = aws_lambda_function.fetch.function_name
  maximum_event_age_in_seconds = 3600
  maximum_retry_attempts       = 2

  destination_config {
    on_failure {
      destination = aws_sqs_queue.fetch_dlq.arn
    }
  }
}

resource "aws_lambda_function" "processing" {
  filename         = var.lambda_package_path
  source_code_hash = filebase64sha256(var.lambda_package_path)
  function_name    = "${var.name_prefix}-${var.environment}-processing"
  role             = aws_iam_role.processing.arn
  handler          = "research_engine.handlers.sec_process.process_sqs_handler"
  runtime          = "python3.13"
  architectures    = ["arm64"]
  timeout          = 30
  memory_size      = 512

  # SQS event source mappings need at least 2 concurrent executions to avoid throttling
  # messages toward the DLQ; processing is idempotent, so parallel batches are safe.
  reserved_concurrent_executions = 2

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  tracing_config {
    mode = "PassThrough"
  }

  environment {
    variables = {
      APP_ENV               = var.environment
      SEC_RAW_BUCKET_NAME   = aws_s3_bucket.evidence.id
      SEC_STATE_BUCKET_NAME = aws_s3_bucket.state.id
    }
  }

  depends_on = [aws_cloudwatch_log_group.processing]

  tags = merge(local.common_tags, { purpose = "sec-processing" })
}

resource "aws_cloudwatch_log_group" "facts_reader" {
  name              = "/aws/lambda/${var.name_prefix}-${var.environment}-facts-reader"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_lambda_function" "facts_reader" {
  filename                       = var.lambda_package_path
  source_code_hash               = filebase64sha256(var.lambda_package_path)
  function_name                  = "${var.name_prefix}-${var.environment}-facts-reader"
  role                           = aws_iam_role.facts_reader.arn
  handler                        = "research_engine.handlers.facts_lookup.lambda_handler"
  runtime                        = "python3.13"
  architectures                  = ["arm64"]
  timeout                        = 30
  memory_size                    = 512
  reserved_concurrent_executions = 2

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  tracing_config {
    mode = "PassThrough"
  }

  environment {
    variables = {
      APP_ENV                               = var.environment
      SEC_FACTS_RUNTIME_HOST                = var.facts_database_runtime_host
      SEC_FACTS_DATABASE_NAME               = var.facts_database_name
      SEC_FACTS_READER_USERNAME             = var.facts_reader_username
      SEC_FACTS_READER_CREDENTIAL_PARAMETER = var.facts_reader_credential_parameter_arn
      SEC_FACTS_USER_POOL_ISSUER            = var.facts_user_pool_issuer
      SEC_FACTS_APP_CLIENT_ID               = var.facts_app_client_id
      SEC_FACTS_CONNECT_TIMEOUT_SECONDS     = "15"
      SEC_FACTS_STATEMENT_TIMEOUT_MS        = "30000"
      SEC_FACTS_CONNECT_MAX_ATTEMPTS        = "3"
      SEC_FACTS_RETRY_BASE_DELAY_SECONDS    = "0.1"
      SEC_FACTS_RETRY_MAX_DELAY_SECONDS     = "1.0"
    }
  }

  depends_on = [aws_cloudwatch_log_group.facts_reader]
  tags       = merge(local.common_tags, { purpose = "sec-facts-reader" })
}

resource "aws_lambda_event_source_mapping" "processing" {
  event_source_arn                   = aws_sqs_queue.processing.arn
  function_name                      = aws_lambda_function.processing.arn
  batch_size                         = 10
  maximum_batching_window_in_seconds = 5
  function_response_types            = ["ReportBatchItemFailures"]

  # Cap pollers at the reserved concurrency so batches wait in the queue instead of throttling.
  scaling_config {
    maximum_concurrency = 2
  }
}

resource "aws_cloudwatch_log_group" "normalization" {
  name              = "/aws/lambda/${var.name_prefix}-${var.environment}-normalization"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_lambda_function" "normalization" {
  filename         = var.lambda_package_path
  source_code_hash = filebase64sha256(var.lambda_package_path)
  function_name    = "${var.name_prefix}-${var.environment}-normalization"
  role             = aws_iam_role.normalization.arn
  handler          = "research_engine.handlers.sec_normalize.lambda_handler"
  runtime          = "python3.13"
  architectures    = ["arm64"]
  timeout          = 180
  memory_size      = 1024

  # SQS event source mappings need at least 2 concurrent executions to avoid throttling
  # messages toward the DLQ; inserts are idempotent and ordered, so parallel batches are safe.
  reserved_concurrent_executions = 2

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  tracing_config {
    mode = "PassThrough"
  }

  environment {
    variables = {
      APP_ENV                               = var.environment
      SEC_RAW_BUCKET_NAME                   = aws_s3_bucket.evidence.id
      SEC_FACTS_RUNTIME_HOST                = var.facts_database_runtime_host
      SEC_FACTS_DATABASE_NAME               = var.facts_database_name
      SEC_FACTS_WORKER_USERNAME             = var.facts_worker_username
      SEC_FACTS_WORKER_CREDENTIAL_PARAMETER = var.facts_worker_credential_parameter_arn
      SEC_FACTS_CONNECT_TIMEOUT_SECONDS     = "15"
      SEC_FACTS_STATEMENT_TIMEOUT_MS        = "60000"
      SEC_FACTS_CONNECT_MAX_ATTEMPTS        = "3"
      SEC_FACTS_RETRY_BASE_DELAY_SECONDS    = "0.1"
      SEC_FACTS_RETRY_MAX_DELAY_SECONDS     = "1.0"
    }
  }

  depends_on = [aws_cloudwatch_log_group.normalization]
  tags       = merge(local.common_tags, { purpose = "sec-normalization" })
}

resource "aws_lambda_event_source_mapping" "normalization" {
  event_source_arn                   = aws_sqs_queue.normalization.arn
  function_name                      = aws_lambda_function.normalization.arn
  batch_size                         = 5
  maximum_batching_window_in_seconds = 5
  function_response_types            = ["ReportBatchItemFailures"]

  # Cap pollers at the reserved concurrency so batches wait in the queue instead of throttling.
  scaling_config {
    maximum_concurrency = 2
  }
}
