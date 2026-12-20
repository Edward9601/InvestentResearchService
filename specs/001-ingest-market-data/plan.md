# Implementation Plan: SEC Data Ingestion

**Status**: Revised design proposal, 2026-11-26. Supersedes the fixture-only market-price plan for this feature; no cloud resources or live data have been created.

## Goal and scope

Deploy an event-driven fetch and processing pipeline to archive the SEC EDGAR company facts and primary submissions responses for AMD and RDDT in S3, initially by manual invocation and then on a Monday-to-Friday schedule. This is a raw-evidence milestone: no PostgreSQL, Neon, normalized facts, price data, third-party vendor or provider-switch framework is required. The former 60-session, exchange-calendar and price-provider acceptance criteria no longer apply.

## Flow

1. EventBridge Scheduler invokes the fetch Lambda asynchronously once per configured company at a shared nominal daily slot. Both events carry the same slot-derived run ID and full canonical watchlist plus their own selected company; manual submission invokes one event per selected company with a caller-provided run ID and the same full scope. Each event carries an explicit `scheduled` or `manual` origin. Atomically create an immutable run-scope and origin binding before any SEC request: matching deliveries resume; a conflicting scope or origin fails before fetching. Legacy bindings without origin remain readable but cannot qualify for scheduled-success markers.
2. The fetch Lambda has reserved concurrency one across its aliases and processes requests serially. Before each send, atomically update a shared S3 operational state using conditional compare-and-swap to reserve the attempt and next permitted send time. Persist a validated `Retry-After` as a collector-wide UTC `not_before` immediately after response headers and before another request; a new invocation must reload it. On a known cooldown, record deferred work and create a deterministic one-time Scheduler retry at or after `not_before`; the event preserves the original run/scope and traverses the same rate gate. If scheduling fails, keep the work visibly pending, surface the failure and reconcile scheduling on the next trigger. If an attempt was interrupted before its response and cooldown were durably resolved, pause all sends, alarm and require operator investigation and explicit safe clearance; never assume it was not sent. Fail closed on missing/corrupt state, ambiguous writes or clock uncertainty. Bound timeouts, retries and backoff; no hidden HTTP retries or redirects. Coordinate unrelated clients separately under the SEC's user-wide limit.
3. The fetch Lambda conditionally stores the exact complete entity body in versioned S3, verifies its checksum and size, then creates a distinct immutable receipt per completed retrieval. An S3 `ObjectCreated` notification filtered to the receipt prefix sends the receipt reference to an SQS processing queue. It must not be triggered by the content object: identical bytes may be reused while a new retrieval still needs processing. No raw body is placed on SQS.
4. The processing Lambda reads the exact receipt and referenced raw object version, verifies integrity, then validates status, JSON and CIK. It conditionally records an immutable per-item outcome; only validated items succeed. Duplicate S3/SQS notifications are harmless, and SQS partial batch failures retry only failed messages. Use stable run/item/attempt identities; retain independent successful items. If raw capture succeeds but the receipt does not, report failure and permit a replacement request subject to the same rate gate. If a receipt exists without an outcome, replay that receipt without fetching again.
5. Provide an authorized evidence-reader command that lists receipts for a run with company, dataset, attempt status and count, safe failure reason, retrieval time, digest, size and exact object version, then retrieves each selected exact object version to a caller-selected local destination and verifies SHA-256 and length without contacting the SEC. Reject malformed or incomplete receipt data rather than presenting a partial listing as complete. Detect a missing outcome after a bounded processing interval and provide a restricted idempotent receipt requeue/reconciliation path; do not assume event notifications alone prove processing completed.
6. Scheduler delivery failure and exhausted asynchronous fetch failure use separate DLQs; the processing queue has its own DLQ and redrive policy. Alarm on each DLQ and on missing processing outcomes. Dedicated Lambda error alarms are deferred for this milestone. A run bound with `scheduled` origin is successful only after all admitted company/dataset items are validated (four for the full watchlist); manual runs never create the run-success marker, regardless of run-ID prefix. The 26-hour stale-run alarm was removed by maintainer decision because it fired on every weekend.

See [data model](./data-model.md), [contract](./contracts/ingestion.md) and [tasks](./tasks.md) for precise acceptance and recovery semantics.

## Infrastructure and safeguards

- Terraform-managed Lambda, EventBridge Scheduler, versioned S3, scoped IAM, SQS failure handling, CloudWatch logs/metrics/alarms and cost alerts. Use SSE-S3 for archive, state and access-log buckets, and SSE-SQS for queues. The dedicated notification SNS topic omits SNS KMS encryption because CloudWatch and AWS Budgets cannot publish to `alias/aws/sns`; customer-managed KMS keys are prohibited. This approved exception is limited to operational and budget metadata, with source-scoped publish permissions and out-of-band email subscriptions. Preserve state locking and protection; verify the approved account's effective controls before deployment.
- Pass non-secret bucket names, Scheduler role/DLQ ARNs and response/rate limits to the Lambdas
  as Terraform-managed environment variables. Provision the contact-bearing SEC User-Agent out
  of band as a Standard `SecureString` with the AWS-managed `aws/ssm` key; restrict fetch-role
  access to its exact parameter ARN and omit the value from logs and Terraform state. The public
  SEC data APIs require no API key. Any future secret also belongs in `SecureString`, never
  plaintext `String`. AWS-managed and AWS-owned keys are allowed; they are not customer-managed
  keys.
- Keep S3 Block Public Access, TLS-only policies, checksums and access logging. Enforce `If-None-Match: *` conditional creation for raw objects, receipts, run-scope bindings and outcome markers in bucket policy; explicitly deny runtime roles `DeleteObject` and `DeleteObjectVersion` on those prefixes. Deny unconditional overwrites even when a client bypasses the application. The operational rate state is a separate mutable prefix, not historical evidence. Initialize it before activation, enforce conditional compare-and-swap for updates, restrict its writer and deny its deletion; prevent processor and evidence roles from mutating it. Test effective IAM/bucket-policy denials, including overwrite without the header and version deletion; document that privileged administrators remain outside the runtime boundary.
- Configure bounded response size and runtime/memory for both SEC datasets; do not truncate a body and call it archived. Choose limits based on representative sizes before live activation and surface breaches. Keep archives and receipts append-only.
- Use a descriptive User-Agent with contact address, held in configuration and omitted from logs. SEC APIs do not require API keys. Do not include credentials, full payloads or untrusted error text in logs, traces, event or DLQ contents.
- Configure bounded scheduler (including deferred retries) and asynchronous Lambda retries/event age, SQS visibility timeout of at least six times the processing Lambda timeout plus any batch window, and redrive. Protect and alarm scheduler-delivery, asynchronous fetch-exhaustion and processing-queue DLQs independently. Permit restricted manual redrive and receipt reconciliation without bypassing the shared rate gate.
- Unit tests use fake HTTP and AWS; integration tests use mocks or disposable resources only. Verify code via `pytest`, `ruff check .`, `ruff format --check .`, `mypy --strict`, and applicable Terraform formatting, validation and static security scanning.

## Decisions and approval gates

- SEC company facts and primary submissions, AMD/RDDT, S3-first, receipt-triggered SQS processing,
  Terraform-managed environment configuration, a SecureString User-Agent, and no customer-managed
  KMS keys are selected by the maintainer. AWS-managed and AWS-owned keys remain allowed. Daily
  scheduling is a proposed default, configurable before activation.
- On 2026-12-06, the maintainer approved a dedicated notification SNS topic without SNS KMS encryption to avoid customer-managed key cost and the AWS-managed-key publishing limitation. Email subscriptions are out of band and never stored in Terraform state. The existing billing topic is not reused unless its subscription is separately confirmed.
- Before adding any new runtime dependency, obtain approval under [AGENTS.md](../../AGENTS.md). Prefer the standard library and already approved components when suitable; the old ADR approves only its explicitly listed local dependency groups, not a live transport.
- Confirm SEC's current official access and use guidance for this collection and retention before enabling live collection. This is a focused SEC check, **not** a search for another provider, a paid plan, or a requirement to obtain commercial-vendor archival rights.
- Before provisioning or live SEC collection, obtain explicit approval and confirm account/region, verified CIK mappings, contact User-Agent, cost envelope, notification route, effective IAM and recovery/teardown runbook. The maintainer separately approved up to two manual read-only submissions requests to verify the T003 mappings before those deployment prerequisites; this does not authorize deployment or collection. Do not use real credentials or call external APIs during offline tests.
- The prior [ADR 0001](../../docs/adr/0001-market-data-poc.md) remains a historical record of approval for a different local POC, not approval of live SEC collection or this design.

## Constitution check and sources

| Principle | How this milestone addresses it |
|---|---|
| Point-in-time | Record actual retrieval time; don't publish normalized facts or claim earlier knowledge. A future normalizer must test `known_at <= as_of`. |
| Immutable evidence | Content-addressed bytes and append-only receipts preserve corrections and provenance. |
| AI control | No calculations, AI or methodology changes. |
| Retry safety | Stable run items, conditional writes, independent failure handling, DLQs and fault tests. |
| Security and operations | Scoped IAM, encryption, safe telemetry, alarms, approval and offline tests. |

Sources read: [AGENTS.md](../../AGENTS.md), [constitution](../../.specify/memory/constitution.md), [architecture](../../docs/architecture.md), [AWS guidance](../../docs/aws-best-practices.md), [infra instructions](../../.github/instructions/infra.instructions.md), [Python rules](../../.github/instructions/python.instructions.md), [test instructions](../../.github/instructions/tests.instructions.md), [observability](../../docs/observability.md), [testing](../../docs/testing.md), [data sources](../../docs/data-sources.md), and [glossary](../../docs/glossary.md). These impose the safeguards above. The source evidence and limitations are in [research](./research.md).
