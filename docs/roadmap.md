# Roadmap

Focus on one complete research workflow for a small set of securities before scaling.

**Status (2026-12-20):** The Python foundation and scheduled SEC raw-archive workflow for
AMD and RDDT are implemented. The schedules are enabled and have passed read-only operational
verification. This is not yet a complete investment research workflow: market data, normalization,
PostgreSQL, metrics, theses, forecasts and evaluation remain future work. The repository's latest
Terraform edits to remove the 26-hour stale-run alarm and raise processing concurrency have not
been applied to AWS; the deployed environment still reflects the earlier configuration.

## Phase 1 — Foundation
- [X] Initialize Python project (`pyproject.toml`, src layout, Ruff, mypy, pytest, `.gitignore`, `.env.example`).
- [X] Configuration via Parameter Store and environment (`core/config.py`); the contact-bearing SEC User-Agent is stored as Parameter Store `SecureString`.
- [X] Structured logging (`core/logging.py`) and safe SEC log redaction. Powertools is available but not yet adopted.
- [X] Implement the SEC content-addressed, immutable and idempotent S3 archive, receipts, outcomes and success markers (`core/archive.py`).
- [ ] CI pipeline (GitHub Actions): lint, format, type check, tests, coverage, `pip-audit`.
- [X] Terraform foundation: remote-state bootstrap, environment configuration, service-managed encryption, evidence/state buckets, log retention and budget alerts. AWS resources have been deployed for `dev`.
- [X] Select Neon as the initial PostgreSQL provider.
- [ ] Decide how the application connects to Neon and choose a migration tool.
- [ ] Initial schema: `issuer`, `security`, `identifier_history`, `ingestion_run`, `data_quality_issue`.
- [X] Error-handling conventions for Lambda + SQS partial batch failures.

## Phase 2 — Data ingestion
- [X] SEC EDGAR raw ingestion for AMD and RDDT (company facts and submissions), with durable rate state, retries, validation, recovery and runbooks. Weekday schedules are enabled and operationally verified; see the [T015 validation record](validation/sec-t011-t012.md).
- [ ] One market data provider (prices, corporate actions).
- [ ] Security master: CIK ↔ ticker ↔ FIGI mapping with history. Current SEC ingestion uses explicit AMD/RDDT CIK mappings; it does not yet provide a versioned security master.
- [ ] Financial statements and historical prices; corporate-action-adjusted prices.
- [ ] Normalization + validation into bitemporal tables.
- [X] Scheduled SEC ingestion (EventBridge Scheduler → fetch Lambda → S3 receipt → SQS → processing Lambda) with DLQs and delivery alarms. The 26-hour stale-run alarm and heartbeat metric were removed because the weekday schedule made the alarm fire during normal weekends; immutable scheduled-run success markers remain as evidence. Terraform changes for the alarm removal and processing concurrency are pending deployment.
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
- **Point-in-time correctness** — every fact must record when it was true and when it became known, so backtests
  cannot use information unavailable at the original decision time.
- **Security master and corporate actions** — tickers change, companies merge, stocks split; without this, history is wrong.
- **Survivorship-bias-free universe** — include delisted securities in evaluation datasets.
- **Data licensing review** per provider — storage and redistribution rights.
- **LLM governance** — prompt registry, output schemas, evaluation set for prompts, cost/latency budgets,
  prompt-injection defenses for news/filing text.
- **Data quality framework** — validation rules, freshness/staleness alarms, quarantine of bad data.
- **Schema migrations and DB-enforced immutability** (roles + triggers).
- **CI/CD with OIDC**, separate AWS accounts per environment, gradual Lambda deployments.
- **Cost controls** — AWS Budgets, LLM spend metrics, S3 lifecycle, log retention.
- **Disaster recovery** — verify point-in-time restore options and retention for the chosen Neon plan; plan S3 replication and restore drills.
- **API security** — authN/authZ, throttling, WAF if public.
- **Runbooks** — DLQ redrive, backfill, provider outage, re-normalization from raw.
- **Regulatory review** before any personalized recommendations (see README disclaimer).
