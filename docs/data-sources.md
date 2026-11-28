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

The selected first source is SEC EDGAR company facts and primary submissions for AMD and RDDT, archived as raw responses in S3. See the [feature specification](../specs/001-ingest-market-data/spec.md). This is not a price feed; commercial price-provider research is deferred. Check the SEC's current official access and use guidance before activation, including the User-Agent and fair-access policy. The SEC APIs do not require an API key. The initial submissions response can reference older files; collecting those and full filing documents is deferred.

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
