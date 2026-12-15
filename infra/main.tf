locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  common_tags = {
    project     = "investment-research-engine"
    environment = var.environment
    owner       = "maintainer"
    cost-center = "phase-1"
  }
  parameter_names = {
    user_agent = "/research-engine/sec/user-agent"
  }
}
