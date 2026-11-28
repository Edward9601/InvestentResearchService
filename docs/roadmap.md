# Roadmap

Focus on one complete research workflow for a small set of securities before scaling.

## Phase 1 — Foundation
- [ ] Initialize Python project (`pyproject.toml`, src layout, ruff, mypy, pytest, `.gitignore`, `.env.example`).
- [ ] Configuration via Parameter Store and environment (`core/config.py`), secrets by Parameter Store `SecureString`.
- [ ] Structured JSON logging (`core/logging.py`, Powertools).
- [ ] Immutable, idempotent S3 raw document store (`storage/raw_store.py`).
- [ ] CI pipeline (GitHub Actions): lint, format, type check, tests, coverage, `pip-audit`.
- [ ] Terraform skeleton: state backend, accounts/environments, service-managed encryption, raw bucket, log retention, budgets.
- [ ] Decide Aurora access (RDS Proxy vs Data API) and migration tool.
- [ ] Initial schema: `issuer`, `security`, `identifier_history`, `ingestion_run`, `data_quality_issue`.
- [ ] Error-handling conventions for Lambda + SQS partial batch failures.

## Phase 2 — Data ingestion
- [ ] SEC EDGAR integration (company facts, submissions).
- [ ] One market data provider (prices, corporate actions).
- [ ] Security master: CIK ↔ ticker ↔ FIGI mapping with history.
- [ ] Financial statements and historical prices; corporate-action-adjusted prices.
- [ ] Normalization + validation into bitemporal tables.
- [ ] Scheduled ingestion (EventBridge Scheduler → fetch Lambda → S3 receipt → SQS → processing Lambda) with DLQs and alarms.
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
- **Disaster recovery** — Aurora PITR, S3 versioning/replication, restore drills.
- **API security** — authN/authZ, throttling, WAF if public.
- **Runbooks** — DLQ redrive, backfill, provider outage, re-normalization from raw.
- **Regulatory review** before any personalized recommendations (see README disclaimer).
