# Roadmap

Focus on one complete research workflow for a small set of securities before scaling.

**Status (2026-12-23):** The AMD/RDDT SEC raw archive is deployed to `dev`; both weekday schedules
were confirmed enabled in the [December 20 verification](validation/sec-t011-t012.md#t015-schedule-activation-and-verification).
The repository now also implements PostgreSQL normalization and authenticated point-in-time facts
lookup. The local suite passed 412 tests, including disposable PostgreSQL integration tests, but
full release validation is still open. The normalization release and newer collector changes have
not been verified in `dev`. Market data, metrics, theses, forecasts and evaluation remain future work.

## Phase 1 — Foundation
- [X] Initialize Python project (`pyproject.toml`, src layout, Ruff, mypy, pytest, `.gitignore`, `.env.example`).
- [X] Provide a pinned, runtime-only [requirements.txt](../requirements.txt) for pip installs; Lambda packaging still uses the Linux ARM64 lock.
- [X] Configuration via Parameter Store and environment (`core/config.py`); the contact-bearing SEC User-Agent is stored as Parameter Store `SecureString`.
- [X] Structured logging (`core/logging.py`) and safe SEC log redaction. Powertools is available but not yet adopted.
- [X] Implement the SEC content-addressed, immutable and idempotent S3 archive, receipts, outcomes and success markers (`ingestion/archive.py`).
- [ ] CI pipeline (GitHub Actions): lint, format, type check, tests, coverage, `pip-audit`.
- [X] Terraform foundation: remote-state bootstrap, environment configuration, service-managed encryption, evidence/state buckets, log retention and budget alerts. AWS resources have been deployed for `dev`.
- [X] Select Neon as the initial PostgreSQL provider.
- [X] Implement pooled PostgreSQL runtime connections, a separate direct migration endpoint, and forward-only Yoyo migrations for SEC facts. Verify append-only history and worker/reader grants in disposable local PostgreSQL; hosted Neon verification remains pending. See the [normalization plan](../specs/002-normalize-sec-facts/plan.md).
- [ ] Initial schema: `issuer`, `security`, `identifier_history`, `ingestion_run`, `data_quality_issue`.
- [X] Error-handling conventions for Lambda + SQS partial batch failures.

## Phase 2 — Data ingestion
- [X] SEC EDGAR raw ingestion for AMD and RDDT (company facts and submissions), with durable rate state, retries, validation, recovery and runbooks. Weekday schedules are enabled and operationally verified; see the [T015 validation record](validation/sec-t011-t012.md).
- [ ] One market data provider (prices, corporate actions).
- [ ] Security master: CIK ↔ ticker ↔ FIGI mapping with history. Current SEC ingestion uses explicit AMD/RDDT CIK mappings; it does not yet provide a versioned security master.
- [ ] Assemble complete financial statements and add historical and corporate-action-adjusted prices. The existing SEC projection covers reported company-level numeric facts only.
- [X] Normalize validated AMD/RDDT archive evidence into append-only bitemporal PostgreSQL tables. A dedicated SQS worker verifies pinned S3 evidence and supports bounded, archive-only replay without refetching.
- [ ] Reuse successful SEC normalization results when the company (CIK), dataset, raw SHA-256 and normalization version match. Verify each receipt and its raw bytes, then link the receipt to the existing facts without parsing the payload again. Retry failed attempts and reprocess changed payloads or normalization versions. Test duplicate delivery and out-of-order replay to preserve point-in-time accuracy.
- [X] Implement the authenticated, read-only [facts API](../specs/002-normalize-sec-facts/contracts/facts-api.md). Lookup enforces both the public-disclosure and archived-knowledge cutoffs and returns auditable evidence lineage.
- [X] Scheduled SEC ingestion (EventBridge Scheduler → fetch Lambda → S3 receipt → SQS → processing Lambda) with DLQs and delivery alarms. The repository removes the 26-hour stale-run alarm and heartbeat and raises processing concurrency; these changes were not part of the recorded `dev` verification. Immutable scheduled-run success markers remain as evidence.
- [X] Remove active X-Ray tracing, trace-write grants and the tracer dependency from source configuration, and document the approval-gated [dev release and recovery procedure](runbooks/sec-normalization.md).
- [X] Complete [Spec 002 local acceptance](validation/sec-normalization-t025.md), including the Lambda package inspection, Linux lock audits and Checkov review.
- [ ] Implement the optional deployed normalization checker. Run it only after a separately approved `dev` release; the live check is not a local acceptance requirement.
- [ ] Trading calendar and timezone handling (exchange holidays, market close times).

## Phase 3 — Initial research
- [ ] Deterministic fundamental metrics (growth, margins, leverage, cash flow, valuation multiples).
- [ ] LLM provider decision behind an interface; prompt versioning; token/cost budget.
- [ ] Structured research output schema with mandatory evidence references.
- [ ] Thesis generation with bear/base/bull scenarios; persist with provenance.

## Phase 4 — Forecast history
- [ ] Immutable forecast records (DB-enforced append-only).
- [ ] Assumptions, model/prompt/methodology versions, data references.
- [ ] Read API (API Gateway + Lambda) for theses and forecasts.

## Phase 5 — Forecast evaluation
- [ ] Realized outcome retrieval; error metrics; baselines; calibration.
- [ ] Error classification and candidate research lessons.
- [ ] Frozen point-in-time evaluation datasets and backtest harness.

## Phase 6 — Expansion
- [ ] More providers, event-driven research, portfolio-level analysis.
- [ ] Integration with the primary application API.
- [ ] Methodology A/B evaluation at scale.

## Additional needs identified (not in the original plan)
- **Point-in-time correctness** — extend the SEC facts cutoff rules to new datasets and the backtest
  harness so backtests cannot use information unavailable at the original decision time.
- **Security master and corporate actions** — tickers change, companies merge, stocks split; without this, history is wrong.
- **Survivorship-bias-free universe** — include delisted securities in evaluation datasets.
- **Data licensing review** per provider — storage and redistribution rights.
- **LLM governance** — prompt registry, output schemas, evaluation set for prompts, cost/latency budgets,
  prompt-injection defenses for news/filing text.
- **Data quality framework** — validation rules, freshness/staleness alarms, quarantine of bad data.
- **Schema migrations and DB-enforced immutability** — extend the SEC facts migration and role/trigger
  patterns to future schemas.
- **CI/CD with OIDC**, separate AWS accounts per environment, gradual Lambda deployments.
- **Cost controls** — AWS Budgets, LLM spend metrics, S3 lifecycle, log retention.
- **Disaster recovery** — verify point-in-time restore options and retention for the chosen Neon plan; plan S3 replication and restore drills.
- **API security** — extend the facts API's authentication, authorization and throttling controls to
  future routes; assess WAF needs for public endpoints.
- **Runbooks** — DLQ redrive, backfill, provider outage, re-normalization from raw.
- **Regulatory review** before any personalized recommendations (see README disclaimer).
