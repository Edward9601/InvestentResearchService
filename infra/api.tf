resource "aws_cloudwatch_log_group" "facts_api" {
  #checkov:skip=CKV_AWS_338: Dev uses 30 days per docs/aws-best-practices.md. Revisit before production.
  #checkov:skip=CKV_AWS_158: Project policy uses CloudWatch service-managed encryption.
  name              = "/aws/apigateway/${var.name_prefix}-${var.environment}-facts"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_apigatewayv2_api" "facts" {
  name          = "${var.name_prefix}-${var.environment}-facts"
  protocol_type = "HTTP"
  tags          = local.common_tags
}

resource "aws_apigatewayv2_authorizer" "facts" {
  api_id           = aws_apigatewayv2_api.facts.id
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]
  name             = "${var.name_prefix}-${var.environment}-facts-jwt"

  jwt_configuration {
    audience = [local.facts_app_client_id]
    issuer   = local.facts_user_pool_issuer
  }

  lifecycle {
    # Reject stale dev inputs so an operator cannot accidentally select a shared directory.
    precondition {
      condition = local.dev_facts_auth ? (
        var.facts_user_pool_issuer == null && var.facts_app_client_id == null
        ) : (
        try(trimspace(var.facts_user_pool_issuer), "") != "" && try(trimspace(var.facts_app_client_id), "") != ""
      )
      error_message = "Omit external Cognito settings for dev. Supply both issuer and client ID for staging/prod."
    }
  }
}

resource "aws_apigatewayv2_integration" "facts_reader" {
  api_id                 = aws_apigatewayv2_api.facts.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.facts_reader.invoke_arn
  integration_method     = "POST"
  payload_format_version = "2.0"
  timeout_milliseconds   = 29000
}

resource "aws_apigatewayv2_route" "facts_lookup" {
  api_id             = aws_apigatewayv2_api.facts.id
  route_key          = "GET /v1/facts/{company}"
  target             = "integrations/${aws_apigatewayv2_integration.facts_reader.id}"
  authorization_type = "JWT"
  authorizer_id      = aws_apigatewayv2_authorizer.facts.id
  authorization_scopes = [
    "facts/read"
  ]
}

resource "aws_apigatewayv2_stage" "facts" {
  api_id      = aws_apigatewayv2_api.facts.id
  name        = var.environment
  auto_deploy = true
  tags        = local.common_tags

  default_route_settings {
    detailed_metrics_enabled = false
    throttling_burst_limit   = 4
    throttling_rate_limit    = 2
  }

  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.facts_api.arn
    # Avoid logging authorization headers, claims, query strings, and response bodies.
    format = jsonencode({
      requestId    = "$context.requestId"
      routeKey     = "$context.routeKey"
      status       = "$context.status"
      responseSize = "$context.responseLength"
    })
  }
}

resource "aws_lambda_permission" "facts_api" {
  statement_id  = "AllowFactsApiRouteInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.facts_reader.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.facts.execution_arn}/${aws_apigatewayv2_stage.facts.name}/GET/v1/facts/*"
}
