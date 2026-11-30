<!--
Sync Impact Report (temporary; remove before committing)
Version change: 1.0.0 -> 2.0.0
Modified principles: I-V retain their titles and now define Spec Kit evidence gates.
Added sections: None.
Removed sections: None. General coding rules are maintained in AGENTS.md.
Governance: The constitution applies to Spec Kit and cannot override coding guidance.
Follow-up TODOs: None.
-->

# Investment Research Engine Constitution

## Core Principles

### I. Point-in-Time Correctness

Specs and plans affecting historical data MUST identify the decision-time cutoff and distinguish
input data from later outcomes used in scoring. Plans MUST identify a check that detects
look-ahead bias.

### II. Immutable History and Traceable Evidence

Plans that change research data or artifacts MUST show how corrections preserve existing records
and how a reviewer traces the affected results to their original evidence and versions.

### III. Deterministic Analysis and Human-Controlled AI

Specs that introduce or change AI MUST distinguish calculation from interpretation. Plans MUST
identify how output and evidence are checked and, when methodology changes, how the
[methodology approval gates](../../docs/investment-methodology.md) will be met.

### IV. Retry-Safe Processing

Plans for ingestion or async processing MUST identify how to verify duplicate delivery and
partial failures, and describe where unhandled failures go and how operators detect them.

### V. Secure and Observable Operations

Plans for a new or changed operational flow MUST identify permission and data-protection
boundaries, applicable telemetry, and how to verify that sensitive data is kept out of logs
and traces. Use the [observability guide](../../docs/observability.md) for telemetry requirements.

## System and Research Constraints

- Specs MUST stay within the research boundaries in [AGENTS.md](../../AGENTS.md). If a
  capability depends on provider rights or regulatory review, state the prerequisite in the spec.
- Plans MUST align with the [architecture](../../docs/architecture.md) and applicable
  [AWS requirements](../../docs/aws-best-practices.md). Open decisions MUST remain explicit
  until documented and reviewed.

## Development and Review Workflow

- Specs and plans MUST name the sources read and the constraints that informed decisions. Plans
  MUST record the evidence for each applicable gate or explain why the gate does not apply.
- Tasks MUST carry forward the checks, documentation updates, and approval dependencies that
  the plan identifies. Code changes follow [AGENTS.md](../../AGENTS.md), including its
  validation requirements and stop conditions.

## Governance

- This constitution governs Spec Kit workflows and artifacts only. [AGENTS.md](../../AGENTS.md)
  is authoritative for all coding sessions, including Spec Kit implementation. If the two
  sources conflict, stop the affected decision and resolve the conflict before proceeding.
- Amendments MUST be proposed in a pull request that explains the rationale, identifies affected
  rules and workflows, and includes a transition plan when existing work is affected. A
  repository maintainer MUST approve the change before merge.
- Amendments MUST use semantic versioning: MAJOR for incompatible removals or redefinitions,
  MINOR for additions or materially expanded guidance, and PATCH for non-semantic
  clarifications. Each amendment MUST record its date without replacing the original
  ratification date.
- When a pull request implements Spec Kit artifacts, authors MUST link the relevant plan and
  record evidence of compliance. Reviewers MUST verify that evidence before merge and block
  unresolved violations of applicable gates.

**Version**: 2.0.0 | **Ratified**: 2026-11-23 | **Last Amended**: 2026-11-23
