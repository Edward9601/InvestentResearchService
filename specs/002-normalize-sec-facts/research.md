# Phase 0 Research: Normalize Archived SEC Facts

## 1. Neon hosting and migration

**Decision:** Use Neon Serverless PostgreSQL in the same AWS region as Lambda. For Python, use the existing standard Psycopg TCP driver with Neon's pooled hostname for runtime transactions; the pooler uses PgBouncer transaction mode. Keep at most one client connection per invocation/batch and close it on exit. Use the direct TLS endpoint for the locked Yoyo migration process. Require `sslmode=verify-full`; test trusted system certificates against the exact built Lambda package. Neon recommends a 10–15 second connection timeout to cover restarts, bounded by the Lambda deadline. Retry only classified transient failures with bounded backoff and jitter. Keep session state out of pooled transactions. For writes, preserve stable idempotency across ambiguous commit acknowledgment. Restricted logins are created using SQL with explicit grants, not privileged Console/API-created defaults. Automated integration tests use the existing local PostgreSQL fixture and the same migration files; Neon branches are optional only for approved migration rehearsal.

**Rationale:** Regional placement limits avoidable latency. Neon supports the documented dev region and distinguishes pooled serverless runtime access from direct session-sensitive operations. Its transaction pool does not support session-level `SET`, temporary tables, or session locks; use explicit schemas or transaction-local settings. Scale-to-zero terminates idle connections and brief restarts can drop active ones, so reconnect safely instead of retaining database connections in warm Lambda environments. The existing [project dependencies](../../pyproject.toml), [test fixture](../../tests/conftest.py) and [package builder](../../scripts/build_market_data_zip.sh) already support this stack. Verify the deployed CA behavior, timeout budget, pool capacity, plan cost and limits, restore options, and residency before deployment; public quotas are not account evidence. S3 is canonical and the fact database is rebuildable.

**Alternatives considered:** AWS-managed PostgreSQL with private networking (not selected for this milestone), direct runtime connections (worse fit for Lambda bursts), pooled migrations (session-lock behavior not guaranteed), remote integration test database (not disposable/offline).

**Sources:** [Neon connection method](https://neon.com/docs/connect/choose-connection), [pooling](https://neon.com/docs/connect/connection-pooling), [TLS](https://neon.com/docs/connect/connect-securely), [scale-to-zero](https://neon.com/docs/introduction/scale-to-zero), [roles](https://neon.com/docs/manage/roles), [production checklist](https://neon.com/docs/get-started/production-checklist), [resilient applications](https://neon.com/guides/building-resilient-applications-with-postgres), [regions](https://neon.com/docs/introduction/regions), [plans](https://neon.com/docs/introduction/plans), [Yoyo](https://ollycope.com/software/yoyo/latest/), [Postgres grants](https://www.postgresql.org/docs/17/sql-grant.html), [triggers](https://www.postgresql.org/docs/17/trigger-definition.html) and [INSERT](https://www.postgresql.org/docs/17/sql-insert.html).

## 2. Bitemporal evidence and precedence

**Decision:** Model valid time and archival knowledge separately, with independently attested public availability as another eligibility axis. Derive earliest sufficient knowledge at query time from all eligible evidence, rather than updating a `known_at` on a fact. Use the archived SEC filing date tied to a validated company/accession as date-precision evidence. Use an exact public timestamp only when retained evidence establishes that it represents public availability; treat submissions `acceptanceDateTime` as acceptance metadata, not proof of when the public could see it. No exact-time assumption is needed for Phase 1.

**Rationale:** A later archive may discover an earlier verified receipt, but must not backdate the observation to a filing or period end. The query also must not use a later separate filing receipt to improve an earlier result or break a historical same-day tie. SEC public filing-date guidance was not reachable during planning; this plan makes no external dissemination-timestamp claim. See the [selection and conflict rules](data-model.md#as-of-selection).

**Alternatives considered:** Earliest processed receipt (order-dependent); knowledge as filing date (leaks later-collected evidence); sorting by accession, receipt time or insertion order (not evidence of disclosure order); assigning date-only filings a fabricated timestamp (false precision).

## 3. Live outcomes and archive replay

**Decision:** Subscribe a dedicated SQS queue to the existing immutable Spec 001 `outcomes/` PUT prefix. Read the referenced outcome and derive the canonical receipt path from its attempt identity; accept successful validation only and verify archive evidence again without invoking Spec 001's side-effecting processing. Add a scoped operator replay that reconciles and queues existing attempts by archive reference only.

**Rationale:** The [archive implementation](../../src/research_engine/ingestion/archive.py) writes a durable per-attempt outcome before the per-item success marker; the marker can cover only one attempt and is not the contract for distinct receipts. S3 filters `receipts/` and `outcomes/` are non-overlapping. Standard SQS supports partial message failures; per-receipt inserts are independently idempotent.

**Alternatives considered:** Subscribe to receipt creation (before validation); subscribe to per-item success (loses distinct valid attempts); publish directly from inside the existing handler (couples its availability to another write); live refetch for backfill (outside scope).

**Sources:** [Spec 001 contract](../001-ingest-market-data/contracts/ingestion.md), [S3 filters](https://docs.aws.amazon.com/AmazonS3/latest/userguide/notification-how-to-filtering.html), [Lambda SQS batch errors](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-errorhandling.html).

## 4. HTTPS and authorization

**Decision:** Maintainer approved the HTTP API + Cognito JWT authorizer for planning, not live provisioning. Require scope `facts/read` from the designated user's OAuth authorization-code flow; grant it to all users of the approved app client, without a group gate. Disable self sign-up, exclude machine-to-machine grants and enforce stage/route throttling. Lambda checks trusted claims for `token_use` and exact app client ID. Use the app client ID as authorizer audience for unbound access tokens (`client_id` fallback); do not request an OAuth resource binding in this contract. The .NET backend forwards the user token, not an ID token or its own machine credential.

**Rationale:** AWS does signature/issuer/time validation at the gateway. AWS checks `aud` before considering `client_id` and doesn't enforce Cognito's `token_use` claim. A scope and explicit check on trusted context close the distinction without introducing a JWT library. Group membership or an additional scope can tighten authorization without changing transport or storage.

**Alternatives considered:** Verifying JWTs inside Lambda (requires a reviewed dependency, key lifecycle and more failure paths); Lambda Function URL (no managed Cognito JWT route guard); group membership on day one (contradicts the approved testing policy).

**Sources:** [HTTP API JWT authorizers](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-jwt-authorizer.html), [Cognito access tokens and custom scopes](https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-using-the-access-token.html), and [project observability guidance](../../docs/observability.md#sec-normalization-and-facts-api-planned).

## 5. Release controls and drift

**Decision:** Use a manual dev release. Require validation, an immutable package, a reviewed saved Terraform plan and explicit maintainer approval before migrations or apply. Use pinned tools, short-lived operator access and exact Parameter Store references. Record archive-only verification separately from the apply result.

**Rationale:** A manual release preserves validation, approval and auditability without making deployment automation a prerequisite for normalization. The checked-in [Lambda configuration](../../infra/lambda.tf) already includes JSON and `SEC_STATE_BUCKET_NAME`. The [existing validation record](../../docs/validation/sec-t011-t012.md) documents enabled schedules in dev; [architecture](../../docs/architecture.md#sec-infrastructure-controls) records the heartbeat removal. The reported older runtime has not been independently queried in this plan. Reviewing the saved plan before applying it catches defaults or unrelated changes that would toggle schedules or replace evidence. Post-apply verification uses normal user and scoped evidence access, not deployment permissions.

**Alternatives considered:** An automated release pipeline (out of scope); applying without review, using long-lived deployment credentials, treating apply alone as success, or contacting the SEC during smoke tests (all rejected).

**Sources:** [AWS practices](../../docs/aws-best-practices.md) for human access and Terraform; [Spec 001 validation procedure](../001-ingest-market-data/quickstart.md) for explicit approval before applying to dev.
