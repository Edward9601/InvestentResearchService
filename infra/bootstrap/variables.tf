variable "aws_region" {
  description = "Region containing the remote Terraform state bucket."
  type        = string
}

variable "environment" {
  description = "Environment name."
  type        = string
  default     = "dev"
}

variable "account_id" {
  description = "Approved AWS account ID."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "account_id must be a 12-digit AWS account ID."
  }
}

variable "name_prefix" {
  description = "Remote-state bucket name prefix."
  type        = string
  default     = "research-engine-tfstate"
}
