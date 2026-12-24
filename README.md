# Investment Research Engine

An independent, AI-assisted investment research platform that collects financial data, analyzes investment
opportunities, generates scenario-based forecasts, and continuously evaluates the accuracy of its own research.

> **The goal is not just to make predictions.** It is a research system that can explain what it believes,
> why it believes it, how that belief changes over time, and how accurate its previous conclusions were.

**Status:** Phase 1 – Foundation. **Current priority:** data ingestion and normalization before AI agents or a frontend.

## What it does

- Collects filings, financial statements, prices, and news from external providers.
- Stores raw payloads immutably and normalizes them into a point-in-time knowledge store.
- Computes financial metrics deterministically; uses AI to interpret and synthesize evidence.
- Produces versioned investment theses with bear, base, and bull scenarios.
- Keeps an immutable forecast history and grades forecasts against actual outcomes.
- Improves its methodology only through measured, human-approved changes.
- Exposes research through an independent API.

## Architecture at a glance

The initial SEC milestone is proposed as:

```text
EventBridge Scheduler -> Lambda (fetch) -> S3 (raw object + receipt)
                                              |
                                  receipt notification
                                              v
                                   SQS -> Lambda (process)
```

Normalization, PostgreSQL, research and forecasting follow in later milestones.

| Component | Technology |
|---|---|
| Language | Python 3.12+  |
| Compute | AWS Lambda, SQS, EventBridge Scheduler |
| Raw data | Amazon S3 |
| Normalized data | PostgreSQL |
| Observability | AWS Lambda Powertools, CloudWatch, X-Ray |
| Infrastructure | Terraform |
| AI | OpenAI API or Amazon Bedrock (to be decided) |
| Testing | pytest, moto |

Details: [docs/architecture.md](docs/architecture.md).

## Install runtime dependencies

With the project's Python 3.13 environment active, run:

```bash
python -m pip install -r requirements.txt
```

[requirements.txt](requirements.txt) is a runtime-only export of [uv.lock](uv.lock).
Test and migration tools are managed separately via the `dev` and `migrate` groups in
[pyproject.toml](pyproject.toml). Lambda packaging still uses the
[Linux ARM64 runtime lock](requirements-runtime-linux-arm64.lock).

## Documentation

| Document | Purpose |
|---|---|
| [AGENTS.md](AGENTS.md) | Rules and workflow for AI coding agents (and a good checklist for humans) |
| [docs/architecture.md](docs/architecture.md) | AWS architecture, flows, open decisions |
| [docs/investment-methodology.md](docs/investment-methodology.md) | Research, forecasting, evaluation, methodology changes |
| [docs/data-sources.md](docs/data-sources.md) | Providers and the checklist for adding one |
| [docs/aws-best-practices.md](docs/aws-best-practices.md) | Well-Architected requirements for this project |
| [docs/observability.md](docs/observability.md) | Structured logging, metrics, tracing, alarms |
| [docs/testing.md](docs/testing.md) | Test strategy and conventions |
| [docs/roadmap.md](docs/roadmap.md) | MVP phases and identified gaps |
| [docs/glossary.md](docs/glossary.md) | Domain terms |

## Engineering principles

Data provenance · point-in-time accuracy · reproducibility · immutable forecasts · separation of responsibilities ·
controlled AI behavior · cost awareness. See [AGENTS.md](AGENTS.md#2-non-negotiable-invariants).

## SEC raw archive operations

The SEC raw-archive milestone is defined in Terraform. [T013](specs/001-ingest-market-data/tasks.md)
requires approval before isolated provisioning and a manual SEC smoke; recurring collection
remains disabled until separate T015 approval. Configured defaults are 25 MiB per response,
1 request/second and a $10/month cost alert threshold. The alert does not cap spending.

The contact-bearing User-Agent must be supplied out of band as a Parameter Store `SecureString`;
keep its value out of chat, Terraform state and logs. See the [SEC guidance and CIK evidence](specs/001-ingest-market-data/sec-compliance.md),
[quickstart](specs/001-ingest-market-data/quickstart.md), [runbook](docs/runbooks/sec-ingestion.md)
and [validation status](docs/validation/sec-t011-t012.md).
Terraform supplies the evidence/state bucket names, Scheduler role/DLQ ARNs and response/rate
limits directly as Lambda environment variables.
Alarm and budget email subscriptions are created out of band from the dedicated SNS topic, so
recipient addresses do not enter Terraform state.

## Scope and non-goals (initial)

Out of scope: automated trading, brokerage execution, discretionary portfolio management, real-time/high-frequency
trading, guaranteed predictions, uncontrolled self-modification, and scraping without source permission.

## Long-term vision

Three connected knowledge layers: **World Knowledge** (data, news, filings, macro, events),
**Investment Knowledge** (methodologies, patterns, valuation principles, failure modes), and
**Forecast Memory** (immutable beliefs, assumptions, predictions, and outcomes).

## Financial and regulatory disclaimer

This is an investment research and analytical tool. AI-generated research, forecasts, and scenarios are uncertain
and are not guaranteed outcomes or personalized financial advice. Offering personalized recommendations or
regulated advisory services requires legal and regulatory review first.
