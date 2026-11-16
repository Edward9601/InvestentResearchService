<!--
Sync Impact Report
Version change: unversioned scaffold -> 1.0.0
Modified principles: None; this is the initial adoption.
Principles established: Evidence and Data Provenance; Deterministic Finance and Bounded AI;
  Reproducible, Immutable Research; Verification and Observability; Controlled Improvement.
Added sections: Additional Constraints; Development Workflow.
Removed sections: None.
Follow-up TODO: Confirm the original ratification date.
-->

# Investment Research Engine Constitution

## Core Principles

### I. Evidence and Data Provenance
Every material research conclusion MUST be traceable to its source data, source provider,
applicable reporting period, retrieval time, and validation status. Historical analysis and
forecast evaluation MUST use only information available at the time being reconstructed.
This preserves the integrity and auditability of research.

### II. Deterministic Finance and Bounded AI
Financial metrics and quantitative calculations MUST be produced by application code or dedicated
quantitative models, not delegated to an LLM. AI MAY interpret validated results, synthesize
evidence, and explain risks, but generated outputs MUST be structured and validated before use.
This keeps numerical results reproducible while using AI for interpretation.

### III. Reproducible, Immutable Research
Research results MUST retain the relevant source references, assumptions, model and methodology
versions, and creation time needed to explain and reproduce them. Forecasts and historical thesis
versions MUST be preserved; new results MUST create new versions rather than silently overwrite
prior beliefs or predictions.

### IV. Verification and Observability
Changes MUST include tests appropriate to their behavior and risk, including unit tests for
calculations and integration or pipeline tests for data boundaries they affect. Failures in data
collection, validation, or research processing MUST be observable and MUST NOT be represented as
successful results. These requirements make defects detectable and research operations diagnosable.

### V. Controlled Improvement
Forecast errors and AI-generated lessons MUST NOT automatically change production methodology.
Methodology changes MUST be versioned and evaluated against historical point-in-time data, compared
with the prior version, and accepted only when documented evaluation demonstrates improvement.
This prevents uncontrolled feedback loops and unsubstantiated self-modification.

## Additional Constraints

Data collection MUST respect source permissions and applicable usage restrictions. Secrets MUST
not be committed to source control. Expensive AI operations MUST be reserved for research tasks
that provide meaningful value; deterministic and event-driven processing MUST be preferred where
it can meet the requirement.

## Development Workflow

Each change MUST be scoped to a documented requirement and reviewed for consistency with these
principles. Tests MUST cover changed behavior and relevant data, API, or persistence contracts.
Before release, automated checks MUST pass, and any known failures or omitted checks MUST be
reported rather than concealed.

Designs and implementations MUST preserve separation between ingestion, normalization, financial
calculation, AI interpretation, forecasting, and evaluation. New abstractions or infrastructure
MUST have a documented need; the proposed technology stack remains provisional and may evolve when
the change is justified.

## Governance

This constitution governs project requirements, designs, implementation, and review. To amend it,
contributors MUST submit a proposed change with its rationale and impact on existing work. The
maintainers MUST review and approve the amendment, update the version and amendment date, and
document any required migration or follow-up work. Changes that conflict with an existing
principle MUST amend the constitution explicitly rather than silently bypassing it.

The constitution version follows semantic versioning: MAJOR for backward-incompatible governance
or principle changes, MINOR for new principles or materially expanded guidance, and PATCH for
clarifications and non-semantic refinements. The original ratification date is not recorded in the
available project materials and requires confirmation.

Contributors and reviewers MUST check relevant changes against this constitution. Reviews MUST
verify that required tests and evidence are present, that historical forecasts remain immutable,
and that AI or methodology changes follow the stated controls. Any exception MUST be explicit,
justified, and approved by maintainers.

**Version**: 1.0.0 | **Ratified**: TODO(RATIFICATION_DATE): original adoption date unknown | **Last Amended**: 2026-11-12
