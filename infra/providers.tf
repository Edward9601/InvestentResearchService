provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      project     = "investment-research-engine"
      environment = var.environment
      owner       = "maintainer"
      cost-center = "phase-1"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
