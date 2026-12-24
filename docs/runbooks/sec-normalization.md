# SEC Normalization Development Release

This is an optional, manually approved `dev` release procedure. It does not authorize
provisioning, deployment, SEC collection, or live verification by itself. Local validation is
the feature acceptance gate; a deployed release is a separate operator action.

## Approval and access

Before any state-changing action, obtain maintainer approval for the exact source revision,
Lambda package SHA-256, `dev` target, migration revision, and reviewed Terraform plan. If any of
these changes, stop and obtain approval again. Do not deploy to another environment.

Use approved short-lived human access with least privilege for the isolated `dev` state and
resources, including only the required `iam:PassRole` grants. Do not use long-lived access keys,
put secret values in Terraform variables/state, shell history, command arguments, logs, or the
release record, or print a database connection string. Resolve the exact migrator credential
out of band through the approved secure process.

## Prepare and review

1. Run the full local validation in the feature [quickstart](../../specs/002-normalize-sec-facts/quickstart.md#local-validation), including the locked dependency audit, Terraform checks and Checkov.
2. Build the Lambda package once with the pinned Linux ARM64 Python 3.13 AL2023 builder. Record its SHA-256 and use that same artifact for the approved release.
3. Confirm `infra/lambda.tf` sets every project-managed Lambda to `PassThrough` and `infra/iam.tf` grants no X-Ray trace-write policy. Confirm the runtime package excludes the X-Ray SDK.
4. Reconcile the actual invoked Lambda versions/configuration, event source mappings, S3 notification routes, alarm state, and both Scheduler settings. Record the baseline. Do not assume repository configuration proves deployed state.
5. Create a saved Terraform plan for the approved `dev` target and have the maintainer review that exact plan. Reject unrelated changes, IAM escalation, evidence archive replacement/mutation, or changes to schedule state, target, or expression. Do not proceed when the baseline, plan, approval, or artifact identity is missing.

## Apply in order

1. Using the locked Yoyo migration environment and the direct TLS database endpoint, apply only reviewed forward migrations with the exact migrator credential. Complete and record the migration revision before applying infrastructure. Never use a runtime worker or reader credential for migrations.
2. Apply only the saved and approved Terraform plan, using the same package digest that was reviewed. Do not regenerate or modify the plan between review and apply. If the plan is stale or no longer matches the approved revision or artifact, stop and repeat review and approval.
3. Confirm that normalization and lookup use their intended roles, queue/DLQ wiring and alarms are present, all project-managed Lambdas remain on `PassThrough`, and no trace-write permissions remain. Do not enable or change the SEC collection schedules as part of this release.

## Archive-only smoke and record

Follow the [live check](#run-the-live-check) only after approval for the deployed `dev` release.
Use already archived successful AMD and RDDT companyfacts receipts whose facts can be returned by
the API at the chosen cutoff. Run during a quiet interval with the normalization source queue
and DLQ empty. Allow one queue visibility timeout plus 65 seconds for the probe, currently about
20 minutes, in addition to time for the other checks. Use sessions and a token that will remain
valid for the duration.

### Run the live check

From the repository root, preview the check list. Preview opens no AWS sessions and returns
exit code 1 because the blocking checks are `not-run`.

```bash
python -m scripts.sec_normalize_live_check --target dev
```

Use short-lived profiles for the deployed `normalization_replay_role_arn`,
`normalization_verifier_role_arn`, and `evidence_role_arn`. Supply an approved Cognito access
token with `facts/read` in `SEC_FACTS_LIVE_CHECK_ACCESS_TOKEN` through your secure shell or
credential workflow. Use the approved Terraform outputs for `normalization_event_source_mapping_id`
and `facts_api_endpoint`. Supply the reviewed dev account, region, and, if customized,
`--name-prefix`. Keep receipt keys in local variables and avoid shell tracing.

```bash
python -m scripts.sec_normalize_live_check --execute --target dev \
  --account-id "$APPROVED_DEV_ACCOUNT" --region "$APPROVED_DEV_REGION" \
  --mapping-id "$NORMALIZATION_MAPPING_ID" --facts-endpoint "$FACTS_API_ENDPOINT" \
  --replay-profile "$REPLAY_PROFILE" --verifier-profile "$VERIFIER_PROFILE" \
  --evidence-profile "$EVIDENCE_PROFILE" \
  --amd-receipt "$AMD_RECEIPT_KEY" --rddt-receipt "$RDDT_RECEIPT_KEY" --as-of "$AS_OF"
```

The check verifies the queue, the DLQ and its five-receive redrive limit, the enabled worker
mapping with partial batch responses and a concurrency cap of two, the five healthy alarms,
and the two bucket notification routes. If a separately approved collection or reconciliation
recently delivered to the queues, add `--delivery-start` and `--delivery-end` with the prior
UTC window. The sent-message metric is aggregate evidence of activity in that window. An absent
window, no data, or a metric read failure is informational.

The probe should log one first-receive `evidence_missing` rejection with a matching work
fingerprint and replay log ID. Check completion includes a second log read after the visibility
window and empty source and dead-letter queues. The probe leaves at most one fingerprint-only
rejection record for the normalizer revision. Each real replay must log completion, return a fact
linked to the selected receipt, and pass exact version and checksum verification of its value
and disclosure evidence. The repeat must report zero committed fact versions for both companies.
The tool reads the archive and does not create, update, or delete objects.

The tool emits one JSON record and exits non-zero if a blocking check fails or is `not-run`.
Check the named failing stage before rerunning. For a probe failure, inspect the verifier-visible
logs and queue status for missing permissions, a worker retry, or a nonempty DLQ. Use the existing
operator recovery procedure to investigate pending work without consuming or purging messages
with the verifier role. For a replay failure, reconcile the two approved references before
resubmitting. For a lookup failure, check the token, cutoff and receipt lineage in the approved
evidence session. Do not edit archive evidence or normalized history to make a check pass.

Keep a sanitized release record with the source revision, package digest, target, migration revision, approval reference, plan identity, stage results, and verification counts/status. Omit tokens, credentials, contact values, raw object keys, and provider payloads. Record failed stages explicitly; never report a partial or failed run as successful.

## Recovery

Stop further releases. If processing must be halted, pause only the normalization event source mapping and preserve queued messages; leave SEC collection and its archive untouched. Reconcile schema and configuration compatibility, prepare a corrected forward-only migration or artifact as needed, and repeat the same review and approval gates before applying.

Never run down migrations, overwrite or delete normalized history, or restore a database over existing history. For storage recovery, restore or replay into a separate target, compare lineage and as-of results, catch up outcomes produced during the rebuild, and switch only after approved verification. Re-run the archive-only checks before recording recovery as complete.
