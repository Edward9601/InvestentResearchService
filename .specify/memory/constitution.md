<!--
Sync Impact Report (temporary; remove before committing)
Version change: 2.0.0 -> 3.0.0
Modified principles:
I. Point-in-Time Correctness -> I. Build One Useful Slice for One Owner
II. Immutable History and Traceable Evidence -> II. Keep Research Reproducible (includes former I)
III. Deterministic Analysis and Human-Controlled AI -> III. Keep Calculations Deterministic
IV. Retry-Safe Processing -> IV. Make Repeated Work Safe
V. Secure and Observable Operations -> V. Protect Access and Keep Failures Visible
Added sections: Personal Project Scope, Lightweight Development Workflow.
Removed sections: System and Research Constraints, Development and Review Workflow.
Governance: Owner decisions replace mandatory PR review. Apply to new work and explicitly
rescoped tasks. Existing evidence and deployment approvals keep their original scope.
Follow-up TODOs: None.
-->

# Investment Research Engine Constitution

## Core Principles

### I. Build One Useful Slice for One Owner

The default user is the project owner in a private development environment. A spec MUST
start with one outcome the owner can try and one concrete example of success. Choose the
smallest change that delivers it. Add another user story only when the request needs it.

### II. Keep Research Reproducible

When a change touches historical facts, preserve the original evidence and record when the
fact became known. A lookup for an earlier date MUST exclude later information. A correction
adds a version. Use an example with a later correction to check changes to historical queries.

### III. Keep Calculations Deterministic

Calculate financial metrics in Python. AI interpretations MUST cite their evidence and pass
validation before storage. The owner controls methodology changes. Apply the
[methodology rules](../../docs/investment-methodology.md) when changing that methodology.

### IV. Make Repeated Work Safe

Ingestion and asynchronous writes MUST tolerate duplicate delivery. Reuse existing retry
and failure handling. When a change affects delivery, check what happens on a retry or
partial failure. A local calculation can stay a plain function.

### V. Protect Access and Keep Failures Visible

Keep credentials and sensitive data out of source, logs and Terraform state. Preserve
authorization and the read-only research boundary. Make failures visible to the owner.
Add operational controls when a deployed path requires them.

## Personal Project Scope

- Start with one environment and the current data set. Prefer an existing module, a local
  command or a query when it meets the request. For example, a request to see one company's
  latest facts can start with one query and a fixture showing the expected answer.
- Defer multi-user roles, additional environments, scaling, regional recovery, performance
  targets and production rollout until the owner asks or a concrete need arises. Revisit
  those decisions before sharing access, moving to production or taking on new costs.
- Follow [AGENTS.md](../../AGENTS.md) for coding and approval boundaries. Keep existing
  safeguards in place. Roadmap items and examples describe possible future work.

## Lightweight Development Workflow

- **Specify:** State the owner goal, a small example with an expected result and any
  meaningful limit. Use sensible defaults for reversible choices. Ask about decisions that
  affect the outcome, data safety, cost or access.
- **Plan:** Describe the simplest implementation and how to check it. A short paragraph
  can satisfy the Constitution Check. Cite only guidance that changes the design. Omit
  inapplicable checks. Keep required template sections brief.
- **Tasks:** Aim for one to five tasks for a small change. Combine implementation and
  focused verification. Add a separate contract, data model, runbook or research task only
  when it resolves a real need or the selected command requires it.
- **Implement:** Verify the requested behavior locally. Give the result and any remaining
  limits in the reply. Keep deployment, live checks and release sign-off separate unless
  explicitly requested. A local pass MUST be described as local.
- For a small, reversible fix the owner MAY ask for direct implementation without Spec Kit.
  Existing tasks keep their acceptance criteria until explicitly rescoped. An unrelated
  finding belongs in the result of the check that found it.

## Governance

- The owner can amend these rules directly. Record the reason, scope and effective date
  in the change. A solo project needs no separate reviewer or pull request.
- Use a major version for removed or redefined obligations, a minor version for added
  guidance, and a patch for clarifications. Preserve the original ratification date.
- Review work against the requested outcome and the principles the change touches.
  [AGENTS.md](../../AGENTS.md) governs coding sessions. Resolve genuine conflicts with
  the owner before proceeding on the affected decision.

**Version**: 3.0.0 | **Ratified**: 2026-11-23 | **Last Amended**: 2026-12-24
