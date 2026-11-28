# Investment research methodology

How the engine forms beliefs, records them, and changes its methodology. Moved and expanded from the original README.

## 1. Research modules
Fundamental, technical, financial health, news/sentiment, earnings, SEC filing, industry/competitor, and
valuation analysis. Each module:
1. Takes a security and an `as_of` timestamp.
2. Reads only normalized data with `known_at <= as_of` (point-in-time).
3. Computes metrics deterministically in Python.
4. Optionally passes metrics and source excerpts to an LLM for interpretation.

## 2. Role of AI
- The LLM **interprets** metrics, identifies relationships, explains risks, and synthesizes evidence.
- The LLM **never** computes financial metrics, writes to historical tables, or changes methodology.
- Output must match a Pydantic schema; invalid output is rejected and logged, not repaired silently.
- Every claim in the output must cite an `evidence_reference` (normalized row or raw object). Uncited claims are rejected.
- Prompts are versioned files under `src/research_engine/research/prompts/`; the prompt hash, model name,
  and parameters are stored with every result (`prompt_version`).
- Cost control: only run AI research when a trigger fires (see §5) and within a per-run token budget.

## 3. Investment thesis
Security identifier; created/updated timestamps; rationale; supporting and contradicting evidence; key
assumptions; catalysts; risks; bear/base/bull scenarios; confidence; methodology version.
Theses are versioned: a reassessment appends a new `thesis_version` with the reason for change.

## 4. Forecasts
Types: revenue growth, earnings growth, valuation scenarios, price scenarios, risk assessment, investment horizon.
Each forecast stores: creation time, `as_of`, target period, bear/base/bull values (and probabilities when
available), assumptions, evidence, confidence, data references, model/prompt/methodology versions.
**Forecasts are immutable.** A new view creates a new forecast.

## 5. Triggers and cadence

| Frequency | Activity |
|---|---|
| Daily | Collect prices, news, filings, major market events |
| Weekly | Review theses, valuations, sectors |
| Quarterly | Earnings, financial statements, guidance |
| Annually | Evaluate methodology and forecast accuracy |
| Event-driven | Reassess after significant company/market events |

Not every data update triggers AI research. Thresholds (e.g. price move > N σ, new 8-K/10-Q, earnings surprise,
guidance change) decide when deeper analysis runs. Thresholds are part of the methodology version.

## 6. Forecast evaluation
- Fetch realized outcomes once the target period ends; compute errors (absolute, percentage, scenario hit/miss,
  calibration of confidence, directional accuracy).
- Reconstruct research conditions using only information available at the forecast's `as_of`.
- Classify errors: incorrect/incomplete data, incorrect assumptions, missing market factors, unexpected external
  events, incorrect valuation methodology, model limitations.
- Compare against simple baselines (e.g. consensus, random walk, sector average) — accuracy only matters relative to a baseline.

## 7. Controlled methodology improvement
A failed forecast never changes behavior automatically.
1. Identify the forecast error.
2. Classify the likely cause.
3. Record a candidate `research_lesson`.
4. Propose a methodology change as a new `methodology_version` (status `testing`).
5. Backtest on frozen point-in-time datasets (beware survivorship and look-ahead bias).
6. Compare against the current version with predefined metrics and a significance threshold.
7. A human approves promotion to `accepted`. An LLM's claim that a change is better is not evidence.
