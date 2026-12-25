variable "aws_region" {
  description = "AWS region for the isolated SEC collection environment."
  type        = string
}

variable "environment" {
  description = "Deployment environment name."
  type        = string
  default     = "dev"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be dev, staging, or prod."
  }
}

variable "name_prefix" {
  description = "Stable resource-name prefix."
  type        = string
  default     = "research-engine-sec"
}

variable "lambda_package_path" {
  description = "Path to the arm64 Lambda deployment zip."
  type        = string
  default     = "../build/market-data.zip"
}

variable "schedule_enabled" {
  description = "Whether recurring collection is active; remains false unless separately approved."
  type        = bool
  default     = false
}

variable "schedule_expression" {
  description = "EventBridge Scheduler recurrence expression."
  type        = string
  default     = "cron(0 12 ? * MON-FRI *)"
}

variable "max_response_bytes" {
  description = "Maximum complete SEC response body size."
  type        = number
  default     = 26214400
}

variable "max_requests_per_second" {
  description = "Configured collector-wide SEC request rate ceiling."
  type        = number
  default     = 1
}

variable "cost_budget_usd" {
  description = "Monthly cost alert threshold for this environment; it does not cap spending."
  type        = number
  default     = 10
}

variable "facts_database_runtime_host" {
  description = "Transaction-pooled PostgreSQL hostname used by the facts reader."
  type        = string
}

variable "facts_database_name" {
  description = "PostgreSQL database name used by the facts reader."
  type        = string
}

variable "facts_reader_username" {
  description = "Database username for the read-only facts Lambda role."
  type        = string
}

variable "facts_reader_credential_parameter_arn" {
  description = "Exact SSM SecureString parameter ARN for the facts reader credential."
  type        = string
}

variable "facts_user_pool_issuer" {
  description = "Approved external Cognito issuer for staging/prod. Omit in dev."
  type        = string
  default     = null
}

variable "facts_app_client_id" {
  description = "Approved external app client for staging/prod. Omit in dev."
  type        = string
  default     = null
}

variable "facts_worker_username" {
  description = "Database username for the insert-only normalization worker Lambda role."
  type        = string
}

variable "facts_worker_credential_parameter_arn" {
  description = "Exact SSM SecureString parameter ARN for the facts worker credential."
  type        = string
}
