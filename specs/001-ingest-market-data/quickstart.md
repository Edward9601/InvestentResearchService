# Quickstart: SEC Raw Archive

These are verification steps for the future implementation, not commands that work today. No AWS resources or SEC responses have been created by this plan.

## Offline first

1. With fake AWS and SEC clients, run a manual event for AMD and RDDT. Assert both company facts and primary submissions for each: four successful items, exact stored entity bytes, matching SHA-256 and separate retrieval receipts.
2. Redeliver the same event and duplicate receipt/SQS notifications: no additional successful item marker or replacement. Run a new event with identical bodies: four new retrieval receipts and processing events, with content-addressed objects reused. Reuse a run ID with another scope and assert zero SEC sends for the conflict.
3. Simulate invalid JSON, wrong CIK, S3 failure, lost receipt write, partial transfer and oversized payload. Persist a 429 retry delay, restart the fetch worker and assert no sends before it expires; test deterministic deferred retry and interrupted unknown attempts that fail closed. Confirm failures are visible, completed error responses are preserved, successful sibling items remain intact and no incomplete response is reported as successful.
4. With the SEC unavailable, use the authorized read-only evidence command to list all four receipts, download the referenced object versions, and verify exact fixture bytes, checksum and size. Check generated policy assertions for unconditional overwrite and deletion/version deletion denials; effective IAM enforcement needs the cloud smoke below. Test missing outcomes and idempotent receipt requeue. Check no contact address, payload or secrets appear in logs, traces or failure events. Mock Parameter Store and verify missing, denied or invalid configuration fails closed.
5. Run the Python and infrastructure checks listed in [tasks](./tasks.md). All unit tests are network-free; do not point tests at a real AWS account.

## Approved cloud smoke

Only after explicit provisioning and live-access approval, use the approved runbook and account to deploy with the schedule disabled. Provision the contact value out of band; verify scoped Parameter Store access and denials, SSE-S3/SSE-SQS, and absence of customer-managed KMS keys and secret/contact values in Terraform state. Verify the supplied contact User-Agent, CIK mappings, current SEC guidance, cost and notification route. Invoke manually, download at least one live SEC object and compare its independently computed checksum and length with its receipt; inspect results for all four items. Use controlled objects to verify runtime overwrite and deletion denials, and verify all three DLQ routes, receipt reconciliation and alarms. Enable and verify the schedule only after a successful smoke and separate activation approval.

Raw snapshots do not establish knowledge of their contents before retrieval. PostgreSQL, normalized queries, complete historical filings and market prices are deferred.
