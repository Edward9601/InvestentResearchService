# T025 local validation of SEC normalization

**2026-12-24 · T025 passed locally.** The run used the working
tree based on `527012b`, including the pending dev authentication and replay changes.
The results apply to this local snapshot. The [quickstart](../../specs/002-normalize-sec-facts/quickstart.md#local-validation)
describes how to repeat the checks.

## Acceptance results

| Check | Result |
|---|---|
| `pytest` | 425 passed, including all eight local scenarios. Python 3.13.18 and pytest 9.2.0 ran in a network-isolated Linux ARM64 container with disposable PostgreSQL 18.7. |
| `mypy --strict` | Passed for 26 source files. |
| `ruff check .` and `ruff format --check .` | Both passed in a temporary snapshot of the working copies of tracked files and new project files. The only excluded directory was `.agents/skills/`, which holds personal tools. Running Ruff in the full workspace also scans those tools and reported 49 lint errors and four files needing formatting there. |
| Terraform | Recursive formatting passed. Both `infra` and `infra/bootstrap` passed backend-disabled initialization and validation. Five mocked Terraform tests passed, including the bootstrap access logging test. |
| Dependency audit | The development locks flagged pytest 8.4.2 for `PYSEC-2026-1845`. After updating both to 9.2.0, `pip-audit --require-hashes --no-deps` found no known vulnerabilities in the Linux runtime, Linux development or macOS development locks. |
| Tracing | All four Lambda definitions use `PassThrough`. Terraform source contains no X-Ray trace-write grants. The runtime lock and ZIP contain no X-Ray SDK or distribution metadata. |

The offline Python 3.13 AL2023 ARM64 build passed the size, ABI, import and license checks.
The previous local ZIP contained the X-Ray SDK. The rebuilt `build/market-data.zip` matches
the current application source and has SHA-256
`984a0afc3381122f7ce4f790781451e5c78e146ca78ca2d7118f947237270ae7`.

## Checkov findings

Checkov 3.4.16 scanned `infra` with the Terraform framework. **420 checks passed, 41 failed,
0 skipped, 0 parsing errors.** A second scan of the Git archive at `527012b` produced the same
41 failures by check ID and resource. These are the original results before applying the
documented exceptions below.

| Area | Check IDs and failed checks |
|---|---|
| Lambda | VPC placement (`CKV_AWS_117`, 4), dead-letter queues (`CKV_AWS_116`, 4), environment encryption (`CKV_AWS_173`, 4), code signing (`CKV_AWS_272`, 4) |
| CloudWatch Logs | Retention (`CKV_AWS_338`, 5), KMS encryption (`CKV_AWS_158`, 5) |
| S3 | Event notifications (`CKV2_AWS_62`, 3), access logging (`CKV_AWS_18`, 1), replication (`CKV_AWS_144`, 4), KMS encryption (`CKV_AWS_145`, 4) |
| Scheduler and SNS | Schedule encryption (`CKV_AWS_297`, 2), topic encryption (`CKV_AWS_26`, 1) |

### Resource-specific exceptions

After adding inline Checkov comments, the same scan reported **420 passed, 16 failed,
25 skipped and 0 parsing errors**. The failed and skipped pairs of check ID and resource
matched the original 41 exactly. That intermediate scan exited with status 1. The final scan passed after the personal project review below.

| Decision | Skipped | Scope |
|---|---:|---|
| 30-day dev retention (`CKV_AWS_338`) | 5 | Four Lambda log groups and the facts API log group |
| Service-managed encryption (`CKV_AWS_158`, `CKV_AWS_173`, `CKV_AWS_297`) | 11 | Five log groups, four Lambda environments and both SEC fetch schedules |
| SSE-S3 (`CKV_AWS_145`) | 4 | Evidence, application state, access logs and Terraform state |
| Lambda outside a VPC (`CKV_AWS_117`) | 4 | Fetch, processing, normalization and facts reader |
| [SEC notification exception](../adr/0003-sec-notification-topic.md) (`CKV_AWS_26`) | 1 | Dedicated alarm and budget topic only |

The [previous review](sec-t011-t012.md#checkov-findings) and [AWS project guidance](../aws-best-practices.md)
explain these choices. Checkov reads the comments on each resource block across all environments.
Review retention before production and review the Scheduler exception when adding tickers to
`for_each`. Remove or revise a comment when its design assumption changes.

### Personal project review

The owner deferred the remaining replication, event notification, Lambda signing and function-level
DLQ findings for personal use. The exceptions apply to these Terraform blocks in every environment.
Review them before production or when the recovery, event routing or deployment requirements change.

Bootstrap now configures server access logging for the remote state bucket. The destination is a
separate private, versioned bucket with a TLS-only policy and SSE-S3. A mocked Terraform test
verified the destination and the delivery grant. Live delivery requires an approved bootstrap apply.

Checkov 3.4.16 reported **435 passed, 0 failed, 43 skipped and 0 parsing errors**. A focused
`CKV_AWS_18` scan passed for all five buckets with zero skips. Scanning a temporary copy without
the exception comments also cleared `CKV_AWS_18`. The 43 skips cover the previous 25 decisions,
15 deferrals below and three checks on the new log destination (SSE-S3, replication and notifications).

| Check | Count | Scope and decision |
|---|---:|---|
| `CKV_AWS_272` | 4 | Signing is optional for this personal project. All four Lambda packages have Terraform source hashes. |
| `CKV_AWS_144` | 4 | The owner accepts single-region storage for versioned evidence, application state, access logs and Terraform state. |
| `CKV2_AWS_62` | 3 | Application state, access logs and Terraform state have no event consumers. Evidence notifications remain enabled. |
| `CKV_AWS_116` | 4 | Fetch routes failures to SQS. Processing and normalization use SQS redrive. The facts reader handles synchronous HTTP requests. Checkov looks for a function-level DLQ on each. |
