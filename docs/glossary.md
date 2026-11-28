# Glossary

| Term | Meaning in this project |
|---|---|
| As-of time (`as_of`) | The moment a research or forecast is made "from"; only data with `known_at <= as_of` may be used. |
| Bitemporal | Tracking both when a fact was true (valid time) and when the system knew it (knowledge time). |
| Point-in-time (PIT) | Reconstructing exactly what was known at a past moment, excluding later restatements. |
| Look-ahead bias | Using information in a backtest that was not available at the time — invalidates results. |
| Survivorship bias | Evaluating only securities that still exist today, which inflates historical performance. |
| Restatement | A company revising previously reported figures; stored as a new version, never an overwrite. |
| Raw object | Exact provider payload stored in S3, addressed by SHA-256. |
| Normalized record | Provider-independent representation in PostgreSQL with provenance to raw objects. |
| Thesis | The system's current, versioned research position on a security. |
| Scenario (bear/base/bull) | Pessimistic, expected, and optimistic outcomes with explicit assumptions. |
| Forecast | Immutable, dated prediction for a metric over a target period. |
| Evaluation | Comparison of a forecast with the realized outcome, including error classification. |
| Methodology version | Versioned set of rules, thresholds, prompts, and models used to produce research. |
| Research lesson | Candidate improvement derived from evaluation; must pass backtesting and approval. |
| CIK | SEC Central Index Key — identifies a filer. |
| FIGI | Financial Instrument Global Identifier — stable security identifier across ticker changes. |
| Corporate action | Split, dividend, merger, spin-off; affects price history adjustments. |
| DLQ | Dead-letter queue receiving messages that repeatedly fail processing. |
| Idempotent | Running an operation multiple times has the same effect as running it once. |
