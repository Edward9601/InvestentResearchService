# Feature Specification: Normalize Archived SEC Facts

**Feature Branch**: None created; the specification is tracked by feature directory.

**Created**: 2026-12-20

**Status**: Draft

**Input**: Normalize archived SEC companyfacts and primary submissions for AMD and RDDT into a bitemporal PostgreSQL knowledge store, preserve exact S3 evidence, and verify locally. An approved development live check is optional.

## Clarifications

### Session 2026-12-20

- Q: How should the maintainer request and read an as-of facts result? → A: An authenticated internal service endpoint consumed by the Angular client in a separate project.
- Q: How should the internal facts service verify users calling it from the separate Angular client? → A: Use Amazon Cognito access tokens for the client and service.
- Q: Which signed-in Cognito users should be allowed to read company facts? → A: Any user signed in to the Cognito user pool.
- Q: From where must users be able to reach the facts service through the separate Angular client? → A: Use an HTTPS endpoint reachable from the internet; Angular requests go through the separate .NET backend.

### Session 2026-12-21

- The maintainer selected Neon Serverless PostgreSQL and approved API Gateway HTTP API with a Cognito JWT authorizer as the design, not as authorization to provision. Connection, role, access-token and release verification details are defined in the [implementation plan](plan.md).

### Session 2026-12-22

- CI/CD automation is out of scope for this feature. Development releases are manual and still require explicit maintainer approval after validation.
- Defer AWS X-Ray removal to Spec 002 implementation. Use structured CloudWatch logs, metrics, and alarms with safe correlation IDs instead of a tracing stack.

### Session 2026-12-23

- The maintainer asked for a dedicated user story that verifies the deployed normalization path in the approved `dev` environment (User Story 4). It remains optional and approval-gated: local acceptance still requires no AWS deployment.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Answer a historical research question (Priority: P1)

As an authorized research user of the separate Angular client, which calls the facts service through a .NET backend, I want to see what AMD or RDDT had publicly reported and what this project had archived by a given date, so that later disclosures and newly collected history cannot leak into a past decision.

**Why this priority**: A historical result is not suitable for research if it contains facts that were not yet available to the project.

**Independent Test**: Request known facts for both companies through the authenticated read-only service, including an original, a restatement and a fact retrieved after its public filing date. Compare the results at cutoffs before, on and after the relevant dates.

**Acceptance Scenarios**:

1. **Given** eligible AMD and RDDT facts, **When** the maintainer requests AMD as of a date, **Then** only eligible AMD facts are returned with reported value, unit, reporting period or date, and disclosure and knowledge dates.
2. **Given** a retained original and a restatement for the same fact, **When** the maintainer queries before and after the restatement becomes eligible, **Then** the earlier result shows the original and the later result shows the restatement without altering the original version.
3. **Given** a fact was public by the cutoff but the earliest supporting evidence was archived later, **When** the maintainer queries the earlier date, **Then** the fact is excluded. Archiving a newer snapshot does not change what the fact's reporting period was.
4. **Given** a filing has a reliably evidenced disclosure date and its supporting receipt falls on that same cutoff date, **When** the maintainer queries as of that date, **Then** the fact is eligible, including across UTC date boundaries.
5. **Given** a valid company and date with no eligible retained facts, an invalid input, or a failed read, **When** the maintainer queries, **Then** the result distinguishes these three outcomes and does not equate absence of retained evidence with absence of a public filing.
6. **Given** a request without valid authentication or read authorization, **When** it reaches the facts service, **Then** no fact data is returned.
7. **Given** a valid user signed in to the designated Cognito user pool, **When** that user requests a facts lookup, **Then** the user can read results without membership in a separate reader group.

### User Story 2 - Normalize and audit retained evidence (Priority: P1)

As the maintainer, I want to process both new and already archived SEC receipts and independently verify every returned fact against its original evidence, without requesting the data again from the SEC.

**Why this priority**: Historical answers are useful only if the maintainer can verify their source and rerun processing safely.

**Independent Test**: Process archived examples for both companies, repeat the work with duplicate delivery and in reverse receipt order, and use a returned fact's references to locate its receipt and verify the exact source bytes.

**Acceptance Scenarios**:

1. **Given** verified companyfacts and primary-submissions evidence, **When** the receipts are normalized or replayed, **Then** the fact points to the exact object version and immutable receipt that supplied its value, and any separate evidence used to establish public availability is also traceable.
2. **Given** duplicate deliveries and distinct receipts carrying identical observations, **When** processing is repeated, **Then** no duplicate fact versions appear and distinct receipts remain traceable. An older supporting receipt discovered during replay can establish earlier knowledge only back to its verified retrieval time; the prior evidence remains intact.
3. **Given** a corrupt receipt, wrong-company evidence, or a fact whose public availability cannot be established, **When** processing runs, **Then** affected data is not served as eligible, the operator sees a safe reason, and unrelated successful work is not retried. Exhausted transient failures remain discoverable and recoverable.
4. **Given** distinct report dates, periods, or units, or conflicting values that cannot be ordered reliably, **When** the maintainer queries, **Then** distinct facts are not merged and unresolved conflicts produce a visible data-quality outcome rather than an arbitrary winner.

### User Story 3 - Document an approved revision (Priority: P2)

As the maintainer, I want a concise manual release procedure for the approved development environment so I can verify an optional deployment without distributing permanent cloud credentials.

**Why this priority**: A repeatable, auditable release makes the normalization feature maintainable without changing existing collection behavior.

**Independent Test**: Verify the release and recovery procedure, run local validation and inspect the Terraform/package outputs. If a dev release is separately approved, run the User Story 4 live check.

**Acceptance Scenarios**:

1. **Given** a candidate revision, **When** validation fails or deployment is not approved, **Then** no deployment to the target environment occurs.
2. **Given** a validated revision and a reviewed deployment plan, **When** the maintainer explicitly approves the release and the operator applies it, **Then** the maintainer can identify the revision, environment and result, and the User Story 4 live check verifies a read-only historical answer with its evidence, without a new SEC request or a change to the collection schedule.
3. **Given** a deployment change or its verification fails, **When** the operator records the result, **Then** it identifies the failed stage and does not report success. The documented recovery procedure preserves archived evidence and normalized history.
4. **Given** the approved release, **When** the operator checks the applied Terraform state, **Then** none of the project-managed dev Lambdas has active tracing or permissions to publish X-Ray traces, and the User Story 4 live check confirms that operational diagnostics still work.

### User Story 4 - Verify the deployed normalization path (Priority: P2)

As the maintainer, after an approved `dev` release, I want a bounded, repeatable live check of the behaviors that local tests cannot prove, so I can report deployment success from evidence instead of assumption.

**Why this priority**: Local tests do not enforce IAM or run S3 notifications, the transaction pooler, the SSM credential path or SQS redrive. A misconfigured permission here fails safe, but would otherwise surface only as DLQ messages after real data arrives.

**Independent Test**: With an approved `dev` release and short-lived operator access, run the documented live check. It uses only evidence already archived by Spec 001, makes no SEC request, and does not activate the collection schedule.

**Acceptance Scenarios**:

1. **Given** a fixed, never-existing archived outcome reference (the same one every run), **When** the deployed worker processes it, **Then** the worker's safe `sec_normalization_rejected` log event with reason `evidence_missing` and that reference's fingerprint appears in the worker log group, and the message is neither retried nor sent to the DLQ.
2. **Given** one archived AMD and one archived RDDT outcome, **When** they are replayed through the deployed queue, **Then** a safe `sec_normalization_completed` log event appears for each, the authenticated lookup returns its fact with receipt and raw-object lineage, the operator's evidence access re-verifies that lineage against the exact S3 version and checksum, and repeating the replay adds no fact versions.
3. **Given** the deployed bucket notification configuration, **When** the operator reads it, **Then** `outcomes/*.json` routes only to the normalization queue and `receipts/` routes only to the processing queue. The check creates no objects. Where a real approved collection run or Spec 001 reconciliation has since produced new objects, each queue's sent-message metric is also reported as observed; if none has occurred it is reported as not yet observed, which does not block success.
4. **Given** the deployed configuration, **When** the operator inspects it read-only, **Then** the normalization DLQ, redrive limit, partial-batch response, concurrency cap and DLQ, age, depth, error and throttle alarms exist and are in a healthy state.
5. **Given** any blocking check fails or cannot run, **When** the operator records the result, **Then** it names the failed check and the release is not reported successful. Scenarios 1, 2 and 4 and the configuration part of scenario 3 are blocking; the delivery observation in scenario 3 is informational. The record contains no secrets, tokens, contact values or raw payloads.

### Edge Cases

- A date-only public disclosure can establish eligibility by the end of that date, but must not be presented as an exact disclosure time. Missing or contradictory evidence is not replaced with the reporting period end or the normalization date.
- A missing value in a newer snapshot or amendment does not by itself retract an earlier reported fact. A reported zero remains a valid value.
- Facts for the same company and reporting concept but different units, period boundaries or as-of reporting dates remain distinct. Reported amounts are not converted or inferred.
- Older filing coverage may be incomplete in primary submissions. A missing filing match does not justify assuming public availability; if other retained SEC evidence does not establish it, the observation is withheld and the gap is visible.
- Failed reads, interrupted processing and incomplete deployment verification must not be presented as completed work.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Process new and previously retained Spec 001 receipts for AMD and RDDT without contacting the SEC. Before use, verify source response success, the receipt's exact raw object version, payload integrity, expected dataset and filer identity. Failed validation does not become normalized evidence.
- **FR-002**: Preserve SEC-reported numeric company-level facts as reported: filer, reporting taxonomy and concept, amount, unit, filing accession, and valid time (period start and end for a duration, or reporting date for a point in time). Use primary submissions as filing evidence; do not derive financial metrics or turn filing metadata into reported financial facts.
- **FR-003**: Record public availability from verifiable SEC evidence and actual knowledge from the earliest verified archive retrievals sufficient to establish the returned observation and its public availability. No supporting receipt required for the answer may postdate the cutoff. Processing time is not knowledge time; a later retrieval cannot be backdated to the filing date.
- **FR-004**: Provide an authenticated, read-only HTTPS service lookup, reachable from the internet, by AMD or RDDT, an optional as-of calendar date (knowledge cutoff, defaulting to the current `America/New_York` date and reported as defaulted) and an optional inclusive reporting-period range filtered on period end date. The period range filters resolved facts and never changes version selection. The separate Angular client calls it through a .NET backend. Validate Amazon Cognito access tokens and allow read access to any user signed in to the designated Cognito user pool. Return no fact data to unauthenticated callers. Interpret the cutoff as the entire date in `America/New_York`, excluding the next day's midnight and later. Return only versions whose disclosure and knowledge both satisfy the cutoff; distinguish no eligible evidence, invalid input and read failure.
- **FR-005**: Keep immutable versions. For the same filer, taxonomy/concept, unit and valid time, the latest reliably ordered eligible disclosure that reports that fact takes precedence. A later disclosure cannot alter an earlier as-of result unless replay discovers evidence already archived by that earlier cutoff. Do not infer retractions from omissions or choose arbitrarily among conflicting reports when ordering cannot be evidenced; surface the conflict.
- **FR-006**: Make every returned value traceable to the provider, filing accession, retrieval time, immutable receipt, exact raw S3 object version and checksum. Expose the same lineage for any separate source used to establish disclosure eligibility. An authorized maintainer must be able to retrieve and verify that exact evidence.
- **FR-007**: Duplicate delivery, retry and backfill must not duplicate fact versions, rewrite history, or discard distinct retrieval evidence. Replaying the same receipt set in a different order must produce the same eligible results and fact lineage. Normalization must not change Spec 001's archive, per-item outcomes or schedule behavior.
- **FR-008**: Expose normalization outcomes separately from Spec 001 validation outcomes: distinguish completed, rejected or withheld data, and retryable or exhausted processing failures. Make partial results identifiable, retry only failed work, and provide alarmed recovery for exhausted asynchronous work. Diagnostics must not expose secrets, contact values or raw payloads.
- **FR-009**: Document the manual release procedure for the approved isolated `dev` environment. Require passing validation and explicit maintainer approval of the reviewed deployment plan before applying changes. Use short-lived, least-privilege cloud identity; keep credentials out of the repository, deployment state and logs. Production deployment and collection schedule activation are excluded.
- **FR-010**: Document how to record the revision, target, stage outcomes and verification result for any approved deployment. Require successful archive-backed normalization, historical lookup and evidence tracing before reporting deployment success. Document recovery or redeployment of a known-good revision without rewriting research history or requiring a live SEC request.
- **FR-011**: Remove AWS X-Ray from the existing SEC fetch and processing Lambdas in the Spec 002 change: set tracing to `PassThrough`, remove trace-write permissions, and remove the X-Ray dependency from the Lambda package. Do not enable tracing or add tracing dependencies for the normalization worker or facts reader. Keep structured logs, metrics, alarms, and safe correlation IDs for diagnostics. Verify Terraform configuration and package contents locally; verify applied AWS state only if a dev release is separately approved.
- **FR-012**: Provide a documented, bounded live verification for the approved `dev` environment covering User Story 4's scenarios: missing-evidence classification, archive-backed replay for one filing per company with evidence lineage through the authenticated lookup, notification routing for both `outcomes/` and `receipts/`, and read-only inspection of queue, redrive, alarm and consumer settings. It runs only with explicit maintainer approval and two short-lived, least-privilege operator sessions: the existing replay role for queueing work, and a separate read-only verifier role for inspection and for reading the worker's safe log events and metrics. Operators have no database login, so results are observed through those logs, the lookup API and the evidence archive.
- **FR-013**: The live verification must not contact the SEC, change the collection schedule, create, write to or delete from the evidence archive, or delete or alter normalized history. Its only persistent effects are legitimate normalization results for already archived evidence and at most one fingerprint-only rejection record for the missing-evidence probe, which the result record states. A failed or incomplete check never reports success, and the result record excludes secrets, access tokens, contact values and raw payloads.

### Key Entities *(include if feature involves data)*

- **Reported fact version**: An SEC filing's reported value for one company, concept, unit and valid time; includes the source filing, public availability and the knowledge evidence needed to qualify it for an as-of result.
- **Filing evidence**: A retained source observation linking a filer and filing accession to an evidenced public disclosure date or timestamp.
- **Retrieval receipt and raw object version**: The immutable collection record and the exact captured payload it names, with retrieval time and integrity information. More than one receipt can support an observation.
- **Normalization outcome**: A receipt's processing status, including whether evidence was completed, rejected, withheld or failed, with a safe diagnostic.
- **Deployment record**: Approved revision, target environment, release stage results and verification evidence.
- **Live verification record**: A sanitized per-check result (pass, fail, not run or, for delivery observation only, not yet observed) with the revision, environment and time, kept in the normalization runbook.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: For both AMD and RDDT, all expected answers match a fixture matrix covering a prior period first disclosed later, a late retrieval, an eligible restatement, an unproven disclosure date, and the cutoff-date boundary. Zero ineligible facts appear in the answers.
- **SC-002**: An authorized maintainer can trace 100% of returned fixture facts and any separate disclosure evidence to the original verified bytes and associated retrieval receipts without contacting the provider.
- **SC-003**: A repeated run and a reverse-order replay of the same fixture receipts each produce zero duplicate versions, zero changes to prior versions, and the same final as-of answers and lineage; a mixed-success fixture makes failed work identifiable without retrying successful work.
- **SC-004**: Local acceptance tests return at least one verified fixture fact for each company with its evidence lineage, and report invalid evidence or an unavailable read as failures. No AWS deployment is required for acceptance.
- **SC-005**: Terraform configuration sets all project-managed Lambda functions to `PassThrough`, their roles have no X-Ray trace-write grants, and the built package contains no X-Ray SDK. Verify with local Terraform checks and package inspection; live AWS state verification is not required for acceptance.
- **SC-006**: In an approved `dev` release, every check in User Story 4 passes, or the record names each failed or skipped check and the release is not reported successful. The record contains no secrets or raw payloads. Live verification is not required for local acceptance.

## Assumptions

- Initial coverage is limited to reported company-level numeric facts present in retained AMD and RDDT companyfacts. Primary submissions supply filing evidence where available; there is no promise of exhaustive historical filing or fact coverage.
- The lookup answers what this project had archived by the selected date, not everything the public could have known then. There is no public-only reconstruction mode. A later backfill can reveal earlier archived knowledge, but cannot manufacture it.
- No stock prices, additional companies or providers, full filing downloads, anonymous service access, implementation of the separate Angular client or .NET backend, calculations, forecasts, or trading are in scope.
- Neon PostgreSQL and exact S3 versions are design constraints. Any new runtime dependency or cloud resource provisioning still requires maintainer approval. Production deployment and live SEC requests are excluded from feature acceptance; an optional development deployment requires separate maintainer approval.

### Sources and constraints

- [Repository guidance](../../AGENTS.md), [constitution](../../.specify/memory/constitution.md), and [glossary](../../docs/glossary.md): distinguish valid time from actual knowledge, keep corrections append-only, and require replay to exclude future evidence.
- [Spec 001](../001-ingest-market-data/spec.md) and its [tasks](../001-ingest-market-data/tasks.md): reuse verified, immutable receipts and exact archived bytes; preserve scope, partial outcomes and the archive contract.
- [Architecture](../../docs/architecture.md), [AWS practices](../../docs/aws-best-practices.md), and [SEC runbook](../../docs/runbooks/sec-ingestion.md): keep normalization distinct from collection, use short-lived human access and an approved isolated target for manual releases, and preserve existing collection controls.
- [Observability guidance](../../docs/observability.md): expose safe, actionable failure outcomes and recoverable exhausted work without logging sensitive input.