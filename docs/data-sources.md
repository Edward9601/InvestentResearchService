# Data sources

Checklist for adding a provider, plus known candidates. Confirm licensing before storing or redistributing data.

## Candidates

| Provider | Data | Notes to verify before integrating |
|---|---|---|
| SEC EDGAR | Filings, XBRL company facts | Free. Requires a descriptive `User-Agent` with contact email; fair-access rate limit (currently 10 req/s). |
| Financial Modeling Prep | Statements, prices, estimates | Paid tiers; check redistribution and storage terms. |
| Alpha Vantage | Prices, technicals | Strict free-tier rate limits. |
| Finnhub | News, market data | Check news content licensing (store headline/metadata + link if full text is restricted). |

## First milestone: SEC EDGAR

Archive SEC company facts and primary submissions JSON for AMD and RDDT as raw, point-in-time
responses in S3. This source is not a price feed. The primary submissions response may point
to older files; those files and complete filing documents are outside this milestone.

The [SEC source and access evidence](../specs/001-ingest-market-data/sec-compliance.md) records
validated CIKs and official guidance. The public APIs require no API key. The collector is configured for
1 request/second, within the SEC's user-wide 10 requests/second ceiling only when other
clients are accounted for. Provision the descriptive contact-bearing User-Agent out of band
as a Standard Parameter Store `SecureString` at `/research-engine/sec/user-agent`; do not
place its value in Terraform state, logs or receipts. Terraform supplies non-secret bucket names,
Scheduler ARNs and limits as Lambda environment variables. Recheck SEC access guidance before
activation.

[T013](../specs/001-ingest-market-data/tasks.md) gates isolated provisioning and live smoke;
recurring activation requires a successful smoke and separate T015 approval. See the
[quickstart](../specs/001-ingest-market-data/quickstart.md) and [runbook](runbooks/sec-ingestion.md)
for setup, evidence retrieval, recovery and teardown.

## Adding a provider (definition of done)
- [ ] Terms of use reviewed: storage, retention, redistribution, rate limits. Recorded in this file.
- [ ] Where an API key is required, store it as a Parameter Store `SecureString`; configure only its name or ARN. SEC EDGAR does not require an API key.
- [ ] Client in `src/research_engine/ingestion/providers/<provider>.py` with timeouts, retries with backoff and
      jitter, rate limiting, and no API keys in logged URLs.
- [ ] Raw responses saved byte-for-byte via `RawDocumentStore.put` before any parsing.
- [ ] Normalizer maps fields to internal models with currency, units, period, `published_at`, and validation.
- [ ] Contract tests against recorded, sanitized responses.
- [ ] Metrics and alarms for failures and staleness.
- [ ] Provider slug and datasets documented alongside the provider's storage and normalization implementation.
