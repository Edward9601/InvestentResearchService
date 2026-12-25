# Architecture

Status: **Proposed** (Phase 1).

## Current SEC milestone

The maintainer selected an event-driven first milestone:

```text
Scheduler -> fetch Lambda -> S3 raw object + retrieval receipt
                                      |
                         receipt-created notification
                                      v
                             SQS -> processing Lambda
```

Each scheduled event identifies one configured company; the fetch Lambda requests
company facts and primary submissions. The processing Lambda validates archived
responses and records status, not normalized PostgreSQL facts. S3 notifications
carry receipt references, not response bodies; separate receipts ensure repeated
identical responses still trigger processing. Configure independent scheduler,
fetch and processing failure paths, DLQs and alarms, plus duplicate-safe handling.
The [SEC plan](../specs/001-ingest-market-data/plan.md) defines rate limiting,
recovery and evidence access. The [normalization plan](../specs/002-normalize-sec-facts/plan.md)
adds a separate path: an `outcomes/` S3 notification feeds a dedicated normalization queue (with
its own SSE-SQS DLQ, alarms and partial-batch responses) and a read-only normalization Lambda,
which re-verifies the receipt and raw bytes and writes point-in-time facts to PostgreSQL through
an INSERT-only worker login. Operators replay archived outcomes with
`scripts/sec_normalize_replay.py` (preview by default). This path never writes to the archive
and does not change the collector's schedule or archive contract.

### SEC infrastructure controls

`infra/` defines the approved design but does not provision it. The Terraform configuration includes:

- Separate fetch, processing, evidence-reader and Scheduler execution IAM roles.
- Immutable run-scope bindings record whether a run is manual or scheduled; processing reads the binding before creating scheduled-success evidence.
- Versioned SSE-S3 evidence and state buckets, public-access blocks, TLS-only policies and access logs.
- Create-only evidence prefixes, including full scheduled-run success markers, and runtime deletion denies for objects and object versions.
- A separate mutable rate-state prefix in the state bucket.
- State-bucket noncurrent versions expire after 30 days; incomplete multipart uploads expire after 7 days.
- Three independent alarmed DLQs and a Scheduler target-error alarm. The 26-hour stale-run alarm and its heartbeat metric were removed because the weekday-only schedule made it fire every weekend.
- One immutable `scheduled-run-success/` marker is created only for a scheduled-origin run after all four item-success markers exist. A caller-chosen run-ID prefix is not origin evidence; duplicate delivery cannot rewrite the marker.
- The contact-bearing SEC User-Agent is the only SSM configuration used by the Spec 001 collector. It uses exact-ARN
  fetch access; bucket names, Scheduler ARNs and response/rate limits are Lambda environment
  variables populated directly from Terraform resources and variables.
- Terraform creates a dedicated SNS alert topic for DLQ alarms and budget notices. Its policy limits publishing to approved CloudWatch alarms and AWS Budgets in this account; the email subscription is created out of band and is not stored in Terraform state.
- The notification topic omits SNS KMS encryption because CloudWatch and AWS Budgets cannot publish to `alias/aws/sns`, while customer-managed keys are prohibited. This narrow exception is limited to operational and budget metadata; it never carries SEC payloads, contact values, credentials or customer data.
- SSE-SQS queues, a processing visibility timeout of 185 seconds, redrive after five receives and batch-item
  failure reporting.
- Disabled Scheduler schedules by default and a $10/month cost alert threshold; the alert does not cap spending.
- Remote-state bootstrap with bucket versioning, SSE-S3 and TLS-only protection. Bootstrap owns a
  separate private log bucket so Terraform state access logging survives application teardown.
  The delivery policy restricts S3 to this account, the state bucket and the `terraform-state/`
  prefix. Logs expire after 365 days and noncurrent versions expire after seven days.

Deployment and live activation are blocked on explicit maintainer approval. The repository does not contain
account IDs or live contact values. Operational commands and recovery are in
[the SEC runbook](runbooks/sec-ingestion.md).

## 1. Principles

- Serverless and event-driven: pay per use, scale to zero, no servers to patch. Split long work into
  bounded, retry-safe queue items to stay within Lambda's 15-minute limit.
- Two-tier storage: immutable raw payloads in S3 (re-normalization and audits are always possible), normalized
  point-in-time facts in PostgreSQL (relational, time-range queries).
- Separation of responsibilities: ingestion, normalization, calculation, AI interpretation, forecasting, and
  evaluation are separate modules and separate Lambdas, connected by events and queues.
- The research engine is independent of any frontend or primary application backend; it exposes an API.

## 2. Planned component map

```text
EventBridge Scheduler -> Lambda: ingest-<provider> -> S3 raw object + receipt
                                                          |
                                           receipt event -> SQS (+DLQ)
                                                          |
                                                          v
                                              Lambda: validate archive receipt
                                                          |
                                   validation outcome -> SQS (+DLQ) -> normalize Lambda
                                                          |
                                                          v
                                      Neon PostgreSQL (normalized, bitemporal)
                                                          |
                                   events -> SQS (+DLQ) -> research Lambdas
                                                          |
                                                          v
                                        Forecast registry (append-only tables)
                                                          |
                           Scheduler -> Lambda: evaluate -> evaluation tables
                                                          |
                                  API Gateway -> Lambda: read-only research API
```

| Concern | Service | Notes |
|---|---|---|
| Compute | AWS Lambda, Python 3.13, `arm64` | Thin handlers; logic in `research_engine` package |
| Scheduling | EventBridge Scheduler | Initial SEC target is the fetch Lambda; later targets may use SQS |
| Event flow | S3 notifications and SQS | Receipt-triggered processing with bounded, retry-safe work |
| Buffering / retries | SQS standard queues + DLQs | At-least-once → handlers must be idempotent |
| Raw storage | S3 | Content-addressed keys, conditional writes, SSE-S3, versioning, lifecycle to Glacier |
| Normalized storage | Neon Serverless PostgreSQL | See [database design](database.md) for hosting, connection abstraction and recovery |
| Secrets | SSM Parameter Store `SecureString` | AWS-managed `aws/ssm` key; scoped access and tested rotation |
| Config | Lambda env vars (non-secret), SSM `SecureString` (secret) | Terraform supplies exact references and limits; the SEC User-Agent and each database credential are managed out of band |
| Encryption | Service-managed and AWS-managed keys | SSE-S3, SSE-SQS and service defaults; no customer-managed KMS keys. Dedicated notification SNS topic is the documented no-KMS exception. |
| Observability | CloudWatch Logs (JSON), Metrics (EMF), Alarms | Via AWS Lambda Powertools; active tracing is disabled with `PassThrough` |
| API | API Gateway HTTP API + Lambda | Cognito access tokens for the facts route; Lambda checks trusted claims for token type and exact app client |
| LLM | OpenAI API (provisional) or Amazon Bedrock | Open decision; calls behind an interface |
| IaC | Terraform | `infra/`, remote state in S3 |
| CI/CD | GitHub Actions with OIDC to AWS | No long-lived AWS keys |

## 3. Main flows

### 3.1 Ingestion
1. Scheduler invokes the fetch Lambda with the company and run scope.
2. The fetch Lambda respects provider rate limits, writes the **exact bytes received** to content-addressed S3
   and creates an immutable retrieval receipt.
3. A receipt-created event sends a reference to SQS. A processing Lambda verifies the response and records
   the outcome. The outcome object's creation event starts normalization (section 3.2):
   the worker verifies the pinned evidence and persists facts, disclosures and an attempt
   record in one transaction; duplicate deliveries are no-ops.
4. Once all four scheduled items succeed, processing creates one immutable run-success marker. It
   records no metric; the marker is evidence for operators and future freshness checks.
5. Failed work retries with backoff; exhausted failures reach the appropriate DLQ and raise an alarm.

### 3.2 Normalization
1. A separate queue receives immutable Spec 001 per-attempt validation outcomes. An archive-only
   replay can also requeue previously verified attempts. Neither starts a fetch.
2. The worker verifies the exact receipt and raw object version, then inserts new fact versions
   and evidence links. Duplicate work does not rewrite existing rows or discard distinct receipts.
3. Normalization outcomes are separate from archive validation. The read-only facts API applies
   both the evidenced public-availability and archival-knowledge cutoffs; the separate .NET backend
   forwards the Angular user's access token. See the [normalization plan](../specs/002-normalize-sec-facts/plan.md).

Dev uses its own Cognito user pool and a public Angular client. Administrators invite users,
who sign in directly with Cognito and enroll a TOTP authenticator. The browser uses the
authorization code flow with PKCE and requests `openid facts/read`. API Gateway and the facts
reader share the dev pool issuer and client ID. Staging and production require separately
approved issuer and client settings.

The [approved dev live check](runbooks/sec-normalization.md#run-the-live-check) uses three scoped
operator roles. The replay role queues a fixed missing-evidence probe and bounded archived
references. The verifier reads deployed settings and correlated worker logs. The evidence role
reads exact object versions for facts returned by the authenticated API.

### 3.3 Research and forecasting
1. Deterministic analysis modules compute metrics from normalized data as of a specific `as_of` time.
2. Research Lambdas call the LLM with versioned prompts and the computed metrics; output is validated against a
   Pydantic schema.
3. Thesis versions and forecasts are appended with full provenance (data references, prompt/model/methodology versions).

### 3.4 Evaluation
Scheduled jobs find forecasts whose target period has ended, fetch realized outcomes, compute errors, and
append evaluations. Methodology changes follow [investment-methodology.md](investment-methodology.md).

## 4. Lambda design rules

- Handler = parse/validate event → call service → return. No business logic in handlers.
- Initialize SDK clients outside the handler. Services depend on narrow, typed read and write
  interfaces, not on database connections. The PostgreSQL adapter owns SQL and transactions; its
  injected connection factory owns endpoint selection, credential retrieval, TLS and connection
  retries. Open at most one connection per lookup or worker batch and close it on exit.
- To switch PostgreSQL hosts, change deployment settings or the connection factory, not the
  handlers or business rules. See the [database design](database.md) for the adapter and connection
  boundary. A different database engine would need a new adapter and schema.
- SQS consumers use Powertools batch processing and return `batchItemFailures` (partial batch response).
- Set timeouts explicitly; SQS visibility timeout ≥ 6× function timeout.
- Split long-running workflows into bounded, retry-safe queue items; never chain Lambdas directly
  or rely on work exceeding the 15-minute invocation limit.

## 5. Code layout

The `research_engine` package mirrors the separation of responsibilities in section 1.

| Package | Holds |
|---|---|
| `core/` | Shared by every stage: configuration, structured logging, observability helpers and role-scoped PostgreSQL connections. |
| `ingestion/` | SEC retrieval, rate state, the immutable raw archive, receipt verification and recovery (Spec 001). |
| `normalization/` | The point-in-time fact model, resolution rules, storage protocols and PostgreSQL adapters (Spec 002). |
| `api/` | Read-only research API request parsing, authorization checks and response shaping. |
| `handlers/` | Thin Lambda entry points that parse the event, call one of the packages above and return. |

Dependencies point one way: `handlers/` may import any package, `api/` may import `normalization/`,
and every package may import `core/`. `core/` imports none of the stage packages. Future
calculation, research, forecasting and evaluation code gets its own package rather than joining `core/`.
