locals {
  # Dev owns its directory. Other environments retain their approved external issuer and client.
  dev_facts_auth         = var.environment == "dev"
  facts_user_pool_issuer = local.dev_facts_auth ? "https://${aws_cognito_user_pool.facts[0].endpoint}" : var.facts_user_pool_issuer
  facts_app_client_id    = local.dev_facts_auth ? aws_cognito_user_pool_client.facts[0].id : var.facts_app_client_id
}

resource "aws_cognito_user_pool" "facts" {
  count = local.dev_facts_auth ? 1 : 0

  name                = "${var.name_prefix}-dev-facts"
  user_pool_tier      = "LITE"
  deletion_protection = "ACTIVE"
  username_attributes = ["email"]
  mfa_configuration   = "ON"
  tags                = local.common_tags

  # The facts API admits all signed-in users on this client, so enrollment is an admin action.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  software_token_mfa_configuration {
    enabled = true
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "admin_only"
      priority = 1
    }
  }

  password_policy {
    minimum_length                   = 14
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 3
  }
}

resource "aws_cognito_user_pool_domain" "facts" {
  count = local.dev_facts_auth ? 1 : 0

  # Prefix domains share a regional namespace. Derive a stable suffix from this pool.
  domain       = "${var.name_prefix}-dev-facts-${substr(sha256(aws_cognito_user_pool.facts[0].id), 0, 12)}"
  user_pool_id = aws_cognito_user_pool.facts[0].id
  # The classic hosted UI works on Lite without a separate managed-login branding resource.
  managed_login_version = 1
}

resource "aws_cognito_resource_server" "facts" {
  count = local.dev_facts_auth ? 1 : 0

  name         = "${var.name_prefix}-dev-facts"
  identifier   = "facts"
  user_pool_id = aws_cognito_user_pool.facts[0].id

  scope {
    scope_name        = "read"
    scope_description = "Read reported SEC facts and their evidence references"
  }
}

resource "aws_cognito_user_pool_client" "facts" {
  count = local.dev_facts_auth ? 1 : 0

  name         = "${var.name_prefix}-dev-facts-angular"
  user_pool_id = aws_cognito_user_pool.facts[0].id

  # Angular uses authorization code with S256 PKCE. A browser cannot protect a client secret.
  generate_secret                      = false
  supported_identity_providers         = ["COGNITO"]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "${aws_cognito_resource_server.facts[0].identifier}/read"]
  callback_urls                        = ["http://localhost:4200/auth/callback"]
  prevent_user_existence_errors        = "ENABLED"
  enable_token_revocation              = true

  # Lite omits rotation. The browser refreshes through the OAuth token endpoint.
  explicit_auth_flows    = ["ALLOW_USER_SRP_AUTH"]
  access_token_validity  = 60
  id_token_validity      = 15
  refresh_token_validity = 1

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}
