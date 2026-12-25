output "evidence_bucket_name" {
  value = aws_s3_bucket.evidence.id
}

output "state_bucket_name" {
  value = aws_s3_bucket.state.id
}

output "fetch_lambda_name" {
  value = aws_lambda_function.fetch.function_name
}

output "processing_lambda_name" {
  value = aws_lambda_function.processing.function_name
}

output "facts_api_endpoint" {
  value = "${aws_apigatewayv2_api.facts.api_endpoint}/${aws_apigatewayv2_stage.facts.name}"
}

output "facts_auth" {
  description = "Public Cognito settings for user sign-in and token validation."
  value = {
    issuer                 = local.facts_user_pool_issuer
    client_id              = local.facts_app_client_id
    user_pool_id           = local.dev_facts_auth ? aws_cognito_user_pool.facts[0].id : null
    authorization_endpoint = local.dev_facts_auth ? "https://${aws_cognito_user_pool_domain.facts[0].domain}.auth.${var.aws_region}.amazoncognito.com/oauth2/authorize" : null
  }
}

output "processing_queue_url" {
  value = aws_sqs_queue.processing.id
}

output "normalization_queue_url" {
  value = aws_sqs_queue.normalization.id
}

output "normalization_dlq_url" {
  value = aws_sqs_queue.normalization_dlq.id
}

output "normalization_replay_role_arn" {
  value = aws_iam_role.normalization_replay.arn
}

output "fetch_dlq_url" {
  value = aws_sqs_queue.fetch_dlq.id
}

output "processing_dlq_url" {
  value = aws_sqs_queue.processing_dlq.id
}

output "scheduler_dlq_url" {
  value = aws_sqs_queue.scheduler_dlq.id
}

output "alarms_topic_arn" {
  value = aws_sns_topic.alarms.arn
}

output "evidence_role_arn" {
  value = aws_iam_role.evidence.arn
}

output "reconciliation_role_arn" {
  value = aws_iam_role.reconciliation.arn
}

output "normalization_verifier_role_arn" {
  value = aws_iam_role.normalization_verifier.arn
}

output "normalization_event_source_mapping_id" {
  value = aws_lambda_event_source_mapping.normalization.uuid
}
