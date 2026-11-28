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
recovery and evidence access. The architecture below remains a proposed later
expansion, not a deployment prerequisite.

## 1. Principles

- Serverless and event-driven: pay per use, scale to zero, no servers to patch. Split long work into
  bounded, retry-safe queue items to stay within Lambda's 15-minute limit.
- Two-tier storage: immutable raw payloads in S3 (re-normalization and audits are always possible), normalized
  point-in-time facts in PostgreSQL (relational, time-range queries).
- Separation of responsibilities: ingestion, normalization, calculation, AI interpretation, forecasting, and
  evaluation are separate modules and separate Lambdas, connected by events and queues.
- The research engine is independent of any frontend or primary application backend; it exposes an API.

## 2. Future AWS component map

```text
EventBridge Scheduler -> Lambda: ingest-<provider> -> S3 raw object + receipt
                                                          |
                                           receipt event -> SQS (+DLQ)
                                                          |
                                                          v
                                               Lambda: process / normalize
                                                          |
                                                          v
                                      Aurora PostgreSQL (normalized, bitemporal)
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
| Normalized storage | Aurora PostgreSQL Serverless v2 | Accessed via RDS Proxy (or RDS Data API — open decision) |
| Secrets | SSM Parameter Store `SecureString` | AWS-managed `aws/ssm` key; scoped access and tested rotation |
| Config | SSM Parameter Store `String`, Lambda env vars (non-secret) | Standard parameters and throughput by default |
| Encryption | Service-managed and AWS-managed keys | SSE-S3, SSE-SQS and service defaults; no customer-managed KMS keys |
| Observability | CloudWatch Logs (JSON), Metrics (EMF), X-Ray, Alarms | Via AWS Lambda Powertools |
| API | API Gateway HTTP API + Lambda | Auth: IAM or Cognito JWT (open decision) |
| LLM | OpenAI API (provisional) or Amazon Bedrock | Open decision; calls behind an interface |
| IaC | Terraform | `infra/`, remote state in S3 |
| CI/CD | GitHub Actions with OIDC to AWS | No long-lived AWS keys |

## 3. Main flows

### 3.1 Ingestion
1. Scheduler invokes the fetch Lambda with the company and run scope.
2. The fetch Lambda respects provider rate limits, writes the **exact bytes received** to content-addressed S3
   and creates an immutable retrieval receipt.
3. A receipt-created event sends a reference to SQS. A processing Lambda verifies the response and records
   the outcome; the initial SEC milestone does not normalize data.
4. Failed work retries with backoff; exhausted failures reach the appropriate DLQ and raise an alarm.

### 3.2 Normalization
1. Future normalization consumes retained retrieval receipts through a queue.
2. `normalize-<dataset>` parses the raw object, validates it, maps it to internal models, and upserts
   **new versions** into bitemporal tables with a reference to the raw object key and checksum.
3. Validation failures are recorded in a data-quality table; the raw object is never modified.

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
- Create SDK clients and DB connections outside the handler for reuse across invocations.
- SQS consumers use Powertools batch processing and return `batchItemFailures` (partial batch response).
- Set timeouts explicitly; SQS visibility timeout ≥ 6× function timeout.
- Split long-running workflows into bounded, retry-safe queue items; never chain Lambdas directly
  or rely on work exceeding the 15-minute invocation limit.
- Lambdas that reach Aurora run in private subnets; use VPC endpoints (S3 gateway, SQS, Systems Manager)
  instead of NAT Gateway where possible to reduce cost.