# Quickstart: SEC Raw Archive

These are verification steps for the future implementation, not commands that work today. No AWS resources or SEC responses have been created by this plan.

## Offline first

1. With fake AWS and SEC clients, run a manual event for AMD and RDDT. Assert both company facts and primary submissions for each: four successful items, exact stored entity bytes, matching SHA-256 and separate retrieval receipts.
2. Redeliver the same event and duplicate receipt/SQS notifications: no additional successful item marker or replacement. Run a new event with identical bodies: four new retrieval receipts and processing events, with content-addressed objects reused. Reuse a run ID with another scope and assert zero SEC sends for the conflict.
3. Simulate invalid JSON, wrong CIK, S3 failure, lost receipt write, partial transfer and oversized payload. Persist a 429 retry delay, restart the fetch worker and assert no sends before it expires; test deterministic deferred retry and interrupted unknown attempts that fail closed. Confirm failures are visible, completed error responses are preserved, successful sibling items remain intact and no incomplete response is reported as successful.
4. With the SEC unavailable, use the authorized read-only evidence command to list all four receipts, download the referenced object versions, and verify exact fixture bytes, checksum and size. Check generated policy assertions for unconditional overwrite and deletion/version deletion denials; effective IAM enforcement needs the cloud smoke below. Test missing outcomes and idempotent receipt requeue. Check no contact address, payload or secrets appear in logs, traces or failure events. Mock the exact User-Agent Parameter Store read and verify missing, denied or invalid configuration fails closed; separately test missing or malformed Lambda environment configuration.
5. Run the Python and infrastructure checks listed in [tasks](./tasks.md). All unit tests are network-free; do not point tests at a real AWS account.

## Approved cloud smoke

Only after explicit provisioning and live-access approval, use the approved runbook and account to deploy with the schedule disabled. Provision the contact value out of band; verify scoped Parameter Store access and denials, SSE-S3/SSE-SQS, and absence of customer-managed KMS keys and secret/contact values in Terraform state. The dedicated notification SNS topic is a documented no-KMS exception because CloudWatch and AWS Budgets cannot publish to `alias/aws/sns`; restrict its policy to the approved services/account and keep messages to operational and budget metadata. Subscribe an approved email out of band and confirm it before the smoke; the recipient must not enter Terraform state. Verify the supplied contact User-Agent, CIK mappings, current SEC guidance, cost and notification route. Invoke manually, download at least one live SEC object and compare its independently computed checksum and length with its receipt; inspect results for all four items. Use controlled objects to verify runtime overwrite and deletion denials, and verify all three DLQ routes, receipt reconciliation and alarms. Enable and verify the schedule only after a successful smoke and separate activation approval.

### Offline validation commands

```bash
source .venv/bin/activate
pytest
ruff check .
ruff format --check .
mypy --strict
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra validate
```

The Python commands require Python 3.13; restore the macOS arm64 environment from the repository lockfile if needed:

```bash
uv python install 3.13
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python \
  -r requirements-dev-macos-arm64.lock
```

Static infrastructure scanning requires an approved local scanner such as Checkov or tfsec. Record the actual
scanner, version and results; do not infer success from an uninstalled tool.

### Approved deployment commands

These commands are read/plan-oriented by default and include no live invocation:

```bash
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate

# Run bootstrap and the main apply only after explicit T013 approval.
terraform -chdir=infra/bootstrap init
terraform -chdir=infra/bootstrap plan

terraform -chdir=infra init \
  -backend-config="bucket=<approved-state-bucket>" \
  -backend-config="key=research-engine/sec/<environment>/terraform.tfstate" \
  -backend-config="region=<approved-region>" \
  -backend-config="encrypt=true" \
  -backend-config="use_lockfile=true"
cp infra/terraform.tfvars.example infra/terraform.tfvars
terraform -chdir=infra plan -var-file=terraform.tfvars
terraform -chdir=infra apply -var-file=terraform.tfvars
```

After apply, read the topic ARN with `terraform -chdir=infra output -raw alarms_topic_arn`.
Create and confirm an email subscription through the SNS console in `us-east-1`; do not put the
recipient address in `terraform.tfvars`, Terraform state or command history.

The schedule remains disabled when `schedule_enabled=false`, including after provisioning. Schedule activation is
a separate approval and state change. The configured recurrence runs at 12:00 UTC Monday through Friday.

Raw snapshots do not establish knowledge of their contents before retrieval. PostgreSQL, normalized queries, complete historical filings and market prices are deferred.
