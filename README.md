# Investment Research Engine

An independent, AI-assisted investment research platform designed to collect financial data, analyze investment opportunities, generate forecasts, and continuously evaluate the accuracy of its research.

## 1. Vision

Build an investment research engine that maintains an up-to-date understanding of financial markets and individual securities.

The system will combine structured financial data, market information, news, company filings, quantitative analysis, and AI-powered research to produce evidence-backed investment theses and scenario-based forecasts.

A key differentiator is its ability to evaluate its historical predictions against actual outcomes, identify weaknesses in its research methodology, and improve future analysis through controlled, measurable updates.

**The objective is not simply to generate investment predictions. It is to build a research system that can explain what it believes, why it believes it, how that belief changes over time, and how accurate its previous conclusions were.**

## 2. Core Objectives

- Collect financial and market data from external providers.
- Normalize, validate, and persist collected information.
- Maintain historical financial and market data.
- Perform fundamental, technical, and industry analysis.
- Use AI agents to interpret financial information and research investment opportunities.
- Generate bear, base, and bull investment scenarios.
- Maintain historical investment theses and forecasts.
- Evaluate forecasts against actual market outcomes.
- Identify recurring research errors and potential methodology improvements.
- Provide research results through an independent API.

## 3. Architecture

The research engine is an independent Python application.

It is designed to operate independently from the frontend and primary application backend.

### Proposed technology stack

| Component | Technology |
|---|---|
| Language | Python |
| API framework | FastAPI (proposed) |
| Database | PostgreSQL |
| Financial data storage | PostgreSQL / JSONB |
| Document storage | AWS S3 |
| Background processing | Python workers |
| Message queue | AWS SQS |
| Scheduling | AWS EventBridge Scheduler |
| Orchestration | AWS Step Functions (as needed) |
| Infrastructure | AWS / Terraform |
| AI integration | OpenAI API |
| Testing | pytest |

Technology choices are provisional and may evolve as the project develops.

### High-level architecture

```text
External Data Providers
        |
        v
  Data Ingestion
        |
        v
  Data Normalization
        |
        v
  Data Validation
        |
        v
  Knowledge Store
  PostgreSQL + S3
        |
        v
  Research Engine
        |
        +---- Fundamental Analysis
        +---- Technical Analysis
        +---- News Analysis
        +---- Earnings Analysis
        +---- Industry Analysis
        |
        v
  Forecast Generation
        |
        v
  Forecast Registry
        |
        v
  Outcome Evaluation
        |
        v
  Research Methodology Improvement
```

## 4. Main Components

### 4.1 Data Ingestion

Responsible for collecting information from external financial data sources.

Potential data sources:

- SEC EDGAR — official company filings.
- Financial Modeling Prep — financial statements and market data.
- Alpha Vantage — market and technical data.
- Finnhub — financial news and market information.

Responsibilities:

- Retrieve data from external providers.
- Schedule recurring data collection.
- Validate incoming information.
- Normalize provider-specific formats.
- Detect duplicate records.
- Preserve source information and timestamps.
- Store raw documents when appropriate.
- Track ingestion failures and retry operations.

Ingestion must be idempotent: running the same ingestion job multiple times should not create duplicate records or corrupt existing data.

### 4.2 Data Normalization

Convert provider-specific data into consistent internal representations.

Examples:

- Company financial statements.
- Stock prices and historical market data.
- Earnings reports.
- SEC filings.
- Financial ratios.
- News articles.
- Analyst estimates.

Every data record should preserve relevant metadata:

- Source provider.
- Original publication date.
- Retrieval timestamp.
- Applicable reporting period.
- Currency and units.
- Data quality or validation status.

Historical data must preserve what was actually available at a given point in time. This is essential for reliable forecast evaluation.

### 4.3 Research Engine

Responsible for interpreting financial information and producing structured research.

Initial research modules:

- Fundamental analysis.
- Technical analysis.
- Financial health analysis.
- News and sentiment analysis.
- Earnings analysis.
- SEC filing analysis.
- Industry and competitor analysis.
- Valuation analysis.

The research engine should combine deterministic calculations with AI interpretation.

Financial calculations must be performed by application code or dedicated quantitative models rather than relying on an LLM to calculate financial metrics.

AI should interpret the resulting metrics, identify relationships, explain risks, and synthesize evidence.

### 4.4 Investment Theses

An investment thesis represents the system's current research position on a particular security.

A thesis should contain:

- Security identifier.
- Creation and update timestamps.
- Investment rationale.
- Supporting evidence.
- Contradicting evidence.
- Key assumptions.
- Potential catalysts.
- Identified risks.
- Bear, base, and bull scenarios.
- Confidence assessment.
- Research methodology version.

Theses should be reassessed when meaningful new information becomes available.

Historical thesis versions must remain accessible to explain why and when the system changed its position.

### 4.5 Forecasting Engine

Generate scenario-based forecasts using financial data, assumptions, and research conclusions.

Initial forecast types:

- Revenue growth.
- Earnings growth.
- Valuation scenarios.
- Price scenarios.
- Risk assessment.
- Expected investment horizon.

Each forecast should include:

- Forecast creation timestamp.
- Target period.
- Bear, base, and bull scenarios.
- Assumptions.
- Supporting evidence.
- Confidence assessment.
- Data references.
- Model and methodology versions.

Forecasts must be immutable historical records. New forecasts should create new versions rather than overwrite previous predictions.

### 4.6 Forecast Evaluation

Evaluate historical forecasts against actual outcomes.

Responsibilities:

- Retrieve actual financial and market results.
- Compare forecasts with realized outcomes.
- Calculate forecast errors.
- Identify systematic biases.
- Classify reasons for inaccurate predictions.
- Generate potential research lessons.

Potential error categories:

- Incorrect or incomplete data.
- Incorrect assumptions.
- Missing market factors.
- Unexpected external events.
- Incorrect valuation methodology.
- Model limitations.

The evaluation process must use information available at the original forecast date when reconstructing historical research conditions.

### 4.7 Research Methodology Improvement

The system should improve its research methodology based on measurable evaluation results.

This process must be controlled.

A failed forecast should not automatically modify the system's behavior.

Instead:

1. Identify the forecast error.
2. Classify the potential cause.
3. Generate a candidate research lesson.
4. Propose a methodology or analysis change.
5. Test the proposed change against historical point-in-time datasets.
6. Compare the updated methodology against the previous version.
7. Accept changes only when evaluation demonstrates improvement.

This prevents uncontrolled self-modification and feedback loops.

## 5. Data Flow and Scheduling

The system will use scheduled and event-driven background jobs.

| Frequency | Activity |
|---|---|
| Daily | Collect prices, news, filings, and major market events |
| Weekly | Review portfolios, investment theses, valuations, and sectors |
| Quarterly | Analyze earnings, financial statements, and company guidance |
| Annually | Evaluate research methodology and forecast accuracy |
| Event-driven | Reassess research after significant company or market events |

Not every data update should trigger an AI research operation.

Meaningful thresholds and event triggers should determine when deeper analysis is necessary.

## 6. Initial Repository Structure

Proposed structure:

```text
investment-research/
│
├── src/
│   ├── api/
│   │   ├── routes/
│   │   └── dependencies/
│   │
│   ├── ingestion/
│   │   ├── jobs/
│   │   ├── providers/
│   │   └── pipelines/
│   │
│   ├── normalization/
│   │
│   ├── analysis/
│   │   ├── fundamental/
│   │   ├── technical/
│   │   ├── financial_health/
│   │   └── industry/
│   │
│   ├── research/
│   │   ├── agents/
│   │   ├── prompts/
│   │   └── theses/
│   │
│   ├── forecasting/
│   │   ├── models/
│   │   └── scenarios/
│   │
│   ├── evaluation/
│   │   ├── forecast_evaluator.py
│   │   ├── error_classifier.py
│   │   └── methodology_review.py
│   │
│   ├── storage/
│   │
│   └── core/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   └── evaluation/
│
├── docs/
│   ├── architecture.md
│   ├── data-model.md
│   └── investment-methodology.md
│
├── scripts/
│
├── .env.example
├── .gitignore
├── pyproject.toml
└── README.md
```

The structure is a starting proposal. Directories should be introduced as their functionality is implemented rather than creating unnecessary abstractions prematurely.

## 7. MVP Development Roadmap

The initial MVP should focus on one complete research workflow rather than supporting hundreds of securities immediately.

### Phase 1 — Foundation

- [ ] Initialize Python project.
- [ ] Establish project configuration and environment management.
- [ ] Set up PostgreSQL.
- [ ] Define initial database models.
- [ ] Implement logging and error handling.
- [ ] Establish automated testing.

### Phase 2 — Data Ingestion

- [ ] Integrate SEC EDGAR.
- [ ] Integrate one financial data provider.
- [ ] Implement company and security identification.
- [ ] Retrieve company financial statements.
- [ ] Retrieve historical market data.
- [ ] Implement normalization and validation.
- [ ] Persist raw and normalized data.
- [ ] Implement scheduled ingestion.

### Phase 3 — Initial Research

- [ ] Implement fundamental analysis.
- [ ] Implement financial metric calculations.
- [ ] Integrate an LLM provider.
- [ ] Define structured research output.
- [ ] Generate an investment thesis.
- [ ] Generate bear, base, and bull scenarios.
- [ ] Persist research results and evidence references.

### Phase 4 — Forecast History

- [ ] Implement immutable forecast records.
- [ ] Track forecast assumptions.
- [ ] Track model and methodology versions.
- [ ] Retrieve historical forecasts.
- [ ] Preserve source data references.

### Phase 5 — Forecast Evaluation

- [ ] Retrieve actual outcomes.
- [ ] Compare predictions against realized results.
- [ ] Calculate forecast errors.
- [ ] Classify prediction failures.
- [ ] Generate candidate research lessons.
- [ ] Establish historical evaluation datasets.

### Phase 6 — Expansion

- [ ] Add additional data providers.
- [ ] Expand research capabilities.
- [ ] Add event-driven research.
- [ ] Introduce portfolio-level analysis.
- [ ] Build integration with the primary application API.
- [ ] Expand historical evaluation and methodology testing.

## 8. Engineering Principles

### Data quality and provenance

Every important research conclusion should be traceable to its underlying data and sources.

### Historical accuracy

Never evaluate historical predictions using information that was unavailable when the original prediction was made.

### Reproducibility

A research result should retain enough information to identify the source data, assumptions, model, prompts, and methodology used to produce it.

### Immutable forecasts

Never silently replace historical predictions. Preserve every forecast and its evaluation.

### Separation of responsibilities

Keep data collection, financial calculations, AI interpretation, forecasting, and evaluation as separate responsibilities.

### Controlled AI behavior

AI-generated conclusions must be structured, validated, and traceable. AI agents should not directly modify historical records or production research methodology.

### Cost awareness

Use deterministic code and event-driven processing where possible. Reserve expensive AI operations for research tasks that provide meaningful value.

## 9. Configuration

Configuration will be provided through environment variables.

Initial `.env.example` placeholders:

```env
APP_ENV=development
LOG_LEVEL=INFO

DATABASE_URL=

OPENAI_API_KEY=

FINANCIAL_DATA_API_KEY=
FINNHUB_API_KEY=

AWS_REGION=
AWS_S3_BUCKET=
AWS_SQS_QUEUE_URL=
```

Actual configuration requirements will be defined as integrations are implemented.

Secrets must never be committed to source control.

## 10. Testing Strategy

Testing will cover multiple levels:

- Unit tests for financial calculations and normalization.
- Integration tests for external data providers and persistence.
- Pipeline tests for ingestion and deduplication.
- Research tests for structured AI output and evidence references.
- Evaluation tests for forecast accuracy and methodology changes.

Historical point-in-time datasets will be used to compare research methodology versions.

Methodology improvements should be measurable and should not be accepted solely because an LLM claims that an updated approach is better.

## 11. Initial Scope and Non-Goals

The first version focuses on research infrastructure and individual security analysis.

Out of scope initially:

- Automated stock trading.
- Brokerage account execution.
- Discretionary portfolio management.
- Real-time high-frequency trading.
- Guaranteed price predictions.
- Uncontrolled self-training or automatic methodology modification.
- Large-scale scraping without appropriate source permissions.

## 12. Financial and Regulatory Disclaimer

This project is intended as an investment research and analytical tool.

AI-generated research, forecasts, and scenarios are inherently uncertain and must not be treated as guaranteed outcomes or personalized financial advice.

Before offering personalized investment recommendations or regulated investment-advisory services, the project must undergo appropriate legal and regulatory review.

## 13. Long-Term Vision

The long-term goal is to build a research platform with three connected knowledge layers:

1. **World Knowledge:** Current financial data, news, filings, macroeconomic information, and market events.
2. **Investment Knowledge:** Research methodologies, historical patterns, valuation principles, and documented failure modes.
3. **Forecast Memory:** Immutable records of previous beliefs, assumptions, predictions, and actual outcomes.

Together, these layers should allow the system to continuously research, explain, evaluate, and improve its investment analysis.

---

**Project status:** Initial planning and architecture.

**Current priority:** Build the data ingestion and normalization foundation before expanding into AI agents or frontend development.
