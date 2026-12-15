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
