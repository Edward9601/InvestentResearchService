# Run with Terraform 1.7+ using a mocked provider and disposable state.
mock_provider "aws" {
  mock_data "aws_iam_policy_document" {
    defaults = { json = jsonencode({ Version = "2012-10-17", Statement = [] }) }
  }
}

variables {
  aws_region = "us-east-1"
  account_id = "000000000000"
}

run "state_logs_go_to_a_private_bucket_with_scoped_delivery" {
  command = apply

  assert {
    condition = (
      aws_s3_bucket_logging.terraform_state.bucket == aws_s3_bucket.terraform_state.id &&
      aws_s3_bucket_logging.terraform_state.target_bucket == aws_s3_bucket.state_logs.id &&
      aws_s3_bucket_logging.terraform_state.target_bucket != aws_s3_bucket.terraform_state.id &&
      aws_s3_bucket_logging.terraform_state.target_prefix == "terraform-state/"
    )
    error_message = "State access logs must go to a separate bootstrap bucket under terraform-state/."
  }

  assert {
    condition = (
      aws_s3_bucket_public_access_block.state_logs.block_public_acls &&
      aws_s3_bucket_public_access_block.state_logs.block_public_policy &&
      aws_s3_bucket_public_access_block.state_logs.ignore_public_acls &&
      aws_s3_bucket_public_access_block.state_logs.restrict_public_buckets &&
      aws_s3_bucket_versioning.state_logs.versioning_configuration[0].status == "Enabled"
    )
    error_message = "The log destination must block public access and preserve object versions."
  }

  assert {
    condition = one([
      for grant in jsondecode(aws_s3_bucket_policy.state_logs.policy).Statement : (
        grant.Principal.Service == "logging.s3.amazonaws.com" &&
        grant.Action == "s3:PutObject" &&
        grant.Resource == "${aws_s3_bucket.state_logs.arn}/${aws_s3_bucket_logging.terraform_state.target_prefix}*" &&
        grant.Condition.ArnEquals["aws:SourceArn"] == aws_s3_bucket.terraform_state.arn &&
        grant.Condition.StringEquals["aws:SourceAccount"] == var.account_id
      ) if grant.Effect == "Allow"
    ])
    error_message = "Only S3 logging for this state bucket and account may write to the log prefix."
  }
}
