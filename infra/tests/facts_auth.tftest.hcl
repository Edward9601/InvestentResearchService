# Exercise the authorization path offline with Terraform 1.7+ and a mocked AWS provider.
mock_provider "aws" {
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::000000000000:role/test-reader" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "000000000000" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = jsonencode({ Version = "2012-10-17", Statement = [] }) }
  }
}

variables {
  aws_region                            = "us-east-1"
  environment                           = "dev"
  lambda_package_path                   = "api.tf"
  facts_database_runtime_host           = "pooler.example.test"
  facts_database_name                   = "test"
  facts_reader_username                 = "test_reader"
  facts_worker_username                 = "test_worker"
  facts_reader_credential_parameter_arn = "arn:aws:ssm:us-east-1:000000000000:parameter/test/reader"
  facts_worker_credential_parameter_arn = "arn:aws:ssm:us-east-1:000000000000:parameter/test/worker"
}

run "database_functions_use_the_runtime_ca_and_their_own_parameter" {
  command = plan

  plan_options {
    target = [aws_lambda_function.facts_reader, aws_lambda_function.normalization]
  }

  assert {
    condition = (
      aws_lambda_function.facts_reader.environment[0].variables.PGSSLROOTCERT == "/etc/pki/tls/cert.pem" &&
      aws_lambda_function.normalization.environment[0].variables.PGSSLROOTCERT == "/etc/pki/tls/cert.pem" &&
      aws_lambda_function.facts_reader.environment[0].variables.SEC_FACTS_READER_CREDENTIAL_PARAMETER == var.facts_reader_credential_parameter_arn &&
      aws_lambda_function.normalization.environment[0].variables.SEC_FACTS_WORKER_CREDENTIAL_PARAMETER == var.facts_worker_credential_parameter_arn
    )
    error_message = "Both database functions need the Lambda CA bundle and their own credential reference."
  }
}

run "dev_uses_invited_users_and_a_public_code_client" {
  # A mock apply generates IDs so both consumers can be checked against the created client.
  command = apply

  plan_options {
    target = [aws_cognito_user_pool_domain.facts, aws_apigatewayv2_authorizer.facts, aws_lambda_function.facts_reader]
  }

  assert {
    condition = (
      aws_cognito_user_pool_client.facts[0].user_pool_id == aws_cognito_user_pool.facts[0].id &&
      aws_cognito_resource_server.facts[0].user_pool_id == aws_cognito_user_pool.facts[0].id &&
      aws_cognito_user_pool_domain.facts[0].user_pool_id == aws_cognito_user_pool.facts[0].id &&
      aws_apigatewayv2_authorizer.facts.jwt_configuration[0].issuer == "https://${aws_cognito_user_pool.facts[0].endpoint}" &&
      one(aws_apigatewayv2_authorizer.facts.jwt_configuration[0].audience) == aws_cognito_user_pool_client.facts[0].id &&
      aws_lambda_function.facts_reader.environment[0].variables.SEC_FACTS_USER_POOL_ISSUER == "https://${aws_cognito_user_pool.facts[0].endpoint}" &&
      aws_lambda_function.facts_reader.environment[0].variables.SEC_FACTS_APP_CLIENT_ID == aws_cognito_user_pool_client.facts[0].id
    )
    error_message = "Dev sign-in, gateway and reader must use the dedicated pool and client."
  }

  assert {
    condition = (
      aws_cognito_user_pool.facts[0].admin_create_user_config[0].allow_admin_create_user_only &&
      aws_cognito_user_pool.facts[0].mfa_configuration == "ON" &&
      aws_cognito_user_pool.facts[0].software_token_mfa_configuration[0].enabled &&
      aws_cognito_user_pool_client.facts[0].supported_identity_providers == toset(["COGNITO"])
    )
    error_message = "Dev requires admin enrollment, TOTP and native Cognito sign-in only."
  }

  # The mock provider accepts unsupported tier combinations that Cognito rejects on create.
  assert {
    condition = (
      aws_cognito_user_pool.facts[0].user_pool_tier == "LITE" &&
      length(aws_cognito_user_pool_client.facts[0].refresh_token_rotation) == 0 &&
      aws_cognito_user_pool_client.facts[0].enable_token_revocation &&
      aws_cognito_user_pool_client.facts[0].refresh_token_validity == 1 &&
      aws_cognito_user_pool_client.facts[0].token_validity_units[0].refresh_token == "days"
    )
    error_message = "Dev must stay on Lite with revocation and a one-day refresh token lifetime. Omit the rotation block."
  }

  assert {
    condition = (
      !aws_cognito_user_pool_client.facts[0].generate_secret &&
      aws_cognito_user_pool_client.facts[0].allowed_oauth_flows_user_pool_client &&
      aws_cognito_user_pool_client.facts[0].allowed_oauth_flows == toset(["code"]) &&
      aws_cognito_user_pool_client.facts[0].callback_urls == toset(["http://localhost:4200/auth/callback"]) &&
      aws_cognito_user_pool_client.facts[0].allowed_oauth_scopes == toset(["openid", "facts/read"]) &&
      !contains(aws_cognito_user_pool_client.facts[0].explicit_auth_flows, "ALLOW_REFRESH_TOKEN_AUTH")
    )
    error_message = "The Angular client must use the approved callback, code flow and minimum scopes."
  }
}

run "dev_rejects_shared_directory_inputs" {
  command = plan
  variables {
    facts_app_client_id    = "otherclient"
    facts_user_pool_issuer = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_other"
  }
  plan_options {
    target = [aws_apigatewayv2_authorizer.facts]
  }
  expect_failures = [aws_apigatewayv2_authorizer.facts]
}

run "staging_keeps_the_external_directory_and_client" {
  command = plan
  variables {
    environment            = "staging"
    facts_app_client_id    = "stagingclient"
    facts_user_pool_issuer = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_staging"
  }
  plan_options {
    target = [aws_cognito_user_pool_domain.facts, aws_apigatewayv2_authorizer.facts, aws_lambda_function.facts_reader]
  }
  assert {
    condition = (
      length(aws_cognito_user_pool.facts) == 0 &&
      length(aws_cognito_user_pool_client.facts) == 0 &&
      aws_apigatewayv2_authorizer.facts.jwt_configuration[0].issuer == var.facts_user_pool_issuer &&
      one(aws_apigatewayv2_authorizer.facts.jwt_configuration[0].audience) == var.facts_app_client_id &&
      aws_lambda_function.facts_reader.environment[0].variables.SEC_FACTS_USER_POOL_ISSUER == var.facts_user_pool_issuer &&
      aws_lambda_function.facts_reader.environment[0].variables.SEC_FACTS_APP_CLIENT_ID == var.facts_app_client_id
    )
    error_message = "The local Angular redirect and dev tokens must stay isolated from staging."
  }
}

run "prod_requires_an_explicit_trust_configuration" {
  command = plan
  variables {
    environment = "prod"
  }
  plan_options {
    target = [aws_apigatewayv2_authorizer.facts]
  }
  expect_failures = [aws_apigatewayv2_authorizer.facts]
}
