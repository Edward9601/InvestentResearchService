# SEC Ingestion Runbook

This runbook applies only after the explicit deployment and live-access approval gate.
It does not authorize provisioning or SEC collection.

## Preconditions

- Confirm the approved AWS account and region.
- Confirm AMD CIK `0000002488` and RDDT CIK `0001713445`.
- Review the SEC's current official fair-access, `User-Agent` and collection guidance.
- Provision `/research-engine/sec/user-agent` out of band as a Standard `SecureString` encrypted with the
  AWS-managed `aws/ssm` key; do not put the contact in Terraform or command history.
- Approve the response-size limit, request-rate limit, cost envelope and notification route.
- Terraform creates a dedicated SNS topic for alarms and budget notices. Its approved no-KMS exception
  is limited to operational and budget metadata; only scoped CloudWatch alarm and Budgets publishers are allowed.
- After provisioning, create and confirm the approved email subscription through the SNS console. Do not put
  the address in Terraform variables, state or command history. Do not reuse the existing billing topic unless
  its subscriber and intended use are separately confirmed.
- Confirm Terraform remote-state protection and teardown ownership.

## Validate before deployment

```bash
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate
terraform -chdir=infra/bootstrap fmt -check
terraform -chdir=infra/bootstrap validate
```

Provision only in the approved isolated account. Keep `schedule_enabled=false` for the smoke and do not commit
`terraform.tfvars` or live contact values.

## Initialize collector rate state

The fetch Lambda fails closed unless `rate-state/current.json` exists. This mutable operational object is
intentionally not Terraform-managed. Initialize it once before the first fetch; never overwrite it to reset
rate limits or clear an unresolved attempt.

First inspect the complete version history for the exact key. If any version or delete marker exists, stop and
reconcile that state instead of initializing over it. Only when the key has no versions or delete markers, create
the initial record with the current UTC time and no unresolved attempt:

```bash
aws s3api list-object-versions \
  --bucket <state-bucket> \
  --prefix rate-state/current.json \
  --expected-bucket-owner <account-id> \
  --region <region> \
  --query '{Versions:Versions[?Key==`rate-state/current.json`].{VersionId:VersionId,IsLatest:IsLatest,LastModified:LastModified},DeleteMarkers:DeleteMarkers[?Key==`rate-state/current.json`].{VersionId:VersionId,IsLatest:IsLatest,LastModified:LastModified}}' \
  --output json

state_file="$(mktemp)"
python3 - "$state_file" <<'PY'
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

Path(sys.argv[1]).write_text(
    json.dumps(
        {
            "not_before": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "unresolved_attempt_id": None,
        },
        separators=(",", ":"),
    ),
    encoding="utf-8",
)
PY
aws s3api put-object \
  --bucket <state-bucket> \
  --key rate-state/current.json \
  --body "$state_file" \
  --if-none-match '*' \
  --content-type application/json \
  --expected-bucket-owner <account-id> \
  --region <region>
rm -f -- "$state_file"
```

The conditional create prevents a race from overwriting state. If it fails because the key already exists, do not
retry with overwrite; inspect the exact key's versions and resolve it using the rate-control procedure.

## Verify access and evidence controls

Verify:

- The fetch role can read only the exact SEC User-Agent Parameter Store ARN and decrypt that
  parameter through Systems Manager. Non-secret bucket names, Scheduler ARNs and limits arrive
  as Lambda environment variables from Terraform.
- The fetch role lists only `receipts/*`, `outcomes/*` and `item-success/*` in the evidence bucket; it
  conditionally creates run-scope bindings before reading an existing binding.
- The evidence role can list and download evidence but cannot write or delete.
- The evidence role can read only immutable run-scope bindings needed to derive run status.
- Runtime roles cannot overwrite immutable evidence or delete object versions.
- The processing role cannot read or mutate collector rate state.
- The receipt notification source is the evidence bucket and approved account.
- S3 sends only receipt-prefix notifications to the processing queue.
- SQS managed encryption is active and the three DLQs are alarmed.
- The SNS topic policy limits publishing to approved CloudWatch alarm names and AWS Budgets in this account;
  verify the out-of-band email subscription is confirmed.
- The SNS topic intentionally has no KMS key. Its messages must contain only operational/budget metadata,
  never raw SEC data, contact values or credentials.
- CloudWatch logs contain no contact address, payload or SEC response text.

Use controlled test objects rather than live data for overwrite and deletion checks.

## Manual smoke

After provisioning, invoke only the approved fetch Lambda manually. Inspect:

- Run-scope binding before any SEC request.
- Two companies and two datasets for a four-item full run.
- Complete raw objects and distinct receipt identities.
- Exact SHA-256 and byte count against the downloaded object version.
- Success outcomes for each valid item.
- S3 test-event handling and partial SQS batch behavior.
- Scheduler, fetch and processing DLQ alarms and redrive behavior.

Download evidence with the authorized read-only command:

```bash
AWS_PROFILE=<approved-profile> python3 scripts/sec_evidence.py \
  --bucket <evidence-bucket> \
  --state-bucket <state-bucket> \
  --run-id <run-id> \
  --destination .evidence/<run-id>
```

The command first prints run and per-item status from the immutable run-scope binding, receipts, outcomes and
success markers. Without `--destination`, it then prints one JSON line per receipt with company, dataset, item
and attempt status, attempt count, a mapped failure reason when present, retrieval time, HTTP status, SHA-256,
byte count, object key, exact object version and receipt identity. Malformed or incomplete receipt data fails
the listing rather than returning a partial set. A receipt without an outcome is reported as `pending`; a receipt
alone is not proof of success.
The immutable receipt and verified processing outcome are separate evidence.

## Rate-control failures

If a `429` or `Retry-After` is received:

1. Confirm the durable collector state recorded the validated cooldown. A `403`, `429` or `503`
   with a missing, malformed or past `Retry-After` records a default 600-second cooldown. The
   fetch result lists such items under `failed_items`, not `completed_items`, and a response whose
   body lacks the dataset payload (`facts` or `filings`) fails validation as `shape_mismatch`.
2. Do not issue another SEC request before `not_before`.
3. Use the deterministic one-time Scheduler retry if scheduling succeeded.
4. If scheduling or state is uncertain, stop sends and escalate for operator reconciliation.
5. Do not clear unresolved state without understanding whether an attempt was sent.

## DLQs and recovery

Alarm checks:

- **Scheduler DLQ:** exhausted Scheduler delivery.
- **Fetch DLQ:** exhausted asynchronous fetch invocation.
- **Processing DLQ:** receipt processing exhausted SQS redrive.

Investigate source logs and receipt evidence before redrive. Requeue only the exact pending receipt and preserve
the same run/item/attempt identity. Restricted redrive must not create a new SEC request or bypass rate state.

Missing processing outcomes may be reconciled from existing receipts without fetching again.

Run the bounded-age reconciliation command under the restricted reconciliation role. It reads the
run-scope binding plus receipts, outcomes and success markers, reports each scoped item's durable
status, and publishes `MissingReceiptOutcomes` for the CloudWatch alarm. By default it only reports;
`--requeue` is the explicit action that sends existing receipt notifications back to the processing
queue. It never calls the SEC. Duplicate queue messages are safe because receipt processing and
outcome writes are idempotent.
Obtain the role ARN with `terraform -chdir=infra output -raw reconciliation_role_arn`; the normal
evidence-reader role remains read-only.

```bash
AWS_PROFILE=<reconciliation-profile> python3 scripts/sec_reconcile.py \
  --state-bucket <state-bucket> \
  --evidence-bucket <evidence-bucket> \
  --run-id <run-id> \
  --environment dev \
  --minimum-age-minutes 15

# After reviewing the status and missing count, requeue only aged receipts with no outcome:
AWS_PROFILE=<reconciliation-profile> python3 scripts/sec_reconcile.py \
  --state-bucket <state-bucket> \
  --evidence-bucket <evidence-bucket> \
  --run-id <run-id> \
  --environment dev \
  --minimum-age-minutes 15 \
  --queue-url <processing-queue-url> \
  --requeue
```

The minimum age must be between 1 minute and 14 days; the default is 15 minutes. Schedule this
operator check at an appropriate cadence if ongoing detection is required. The alarm reflects the
most recent check, so a missing metric alone is not evidence that the run completed or that no
receipts are pending. The evidence-reader role remains read-only; the separate reconciliation role
can read run evidence, publish only the SEC namespace metric, and send messages only to the
processing queue.

## Schedule activation

Activation requires a successful smoke and separate approval. Before enabling:

```bash
terraform -chdir=infra plan \
  -var-file=terraform.tfvars \
  -var="schedule_enabled=true"
```

Apply only the approved schedule change. Verify:

- Both AMD and RDDT Scheduler targets share the slot-derived run identity.
- Scheduler events carry `origin=scheduled`; manual events bind `origin=manual`. Origin is immutable in the run-scope binding and the processing role checks that binding before creating a scheduled-success marker. Legacy bindings without origin remain readable but cannot create that marker.
- The schedule emits without overlap.
- One reserved fetch concurrency prevents concurrent sends.
- Scheduler `TargetErrorCount` and all three DLQ alarms have SNS actions; empty queues are non-breaching when AWS emits no metric.
- Weekday success creates all four item markers and one `scheduled-run-success/<run-id>.json` marker.
- A manual run whose ID starts with `scheduled-` does not create a scheduled-run marker.
- Duplicate delivery does not rewrite an existing scheduled-run marker.

There is no stale-run alarm. The previous 26-hour alarm fired every weekend because the schedule
runs on weekdays only, so it was removed. To confirm that a weekday run completed, look for its
`scheduled-run-success/<run-id>.json` marker.

## Cost and teardown

Review the AWS monthly cost budget, S3 storage/tiering, Lambda/X-Ray, SQS, CloudWatch retention and Scheduler
charges. The default Terraform budget threshold is $10/month and sends notifications; it is not a spending cap.
The `environment` cost-allocation tag must be active before interpreting the tag-filtered budget or Cost Explorer
results. Newly activated tags and billing data can take time to appear, and activation does not retroactively
attribute prior usage.
Stop collection before teardown by disabling the schedule. Terraform teardown must not delete evidence or
historical state unintentionally: use explicit reviewed destruction scope and retained evidence policy.
Verify state-lock and access-log protection before deleting the bootstrap remote-state bucket.
