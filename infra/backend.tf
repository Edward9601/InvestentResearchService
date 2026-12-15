# Initialize with:
# terraform init \
#   -backend-config="bucket=<remote-state-bucket>" \
#   -backend-config="key=research-engine/sec/<environment>/terraform.tfstate" \
#   -backend-config="region=<account-region>" \
#   -backend-config="encrypt=true" \
#   -backend-config="use_lockfile=true"
terraform {
  backend "s3" {}
}
