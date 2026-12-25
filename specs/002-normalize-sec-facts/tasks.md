---
description: "Implementation tasks for normalizing archived SEC facts"
---

# Tasks: Normalize Archived SEC Facts

**Input**: Design documents from `specs/002-normalize-sec-facts/`

**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/`, and `quickstart.md`

**Tests**: Focused unit and disposable local PostgreSQL integration tests are included because the specification defines acceptance scenarios and requires offline/local verification.

**Organization**: Tasks are grouped by user story. User Stories 1 and 2 are P1 and can be implemented independently after the shared database foundation. User Story 3 depends on both. User Story 4 is an optional live check that depends on a User Story 3 release.

## Phase 1: Setup

**Purpose**: The repository already has the Python 3.13 project, migration dependency group, package layout, and test harness. No project initialization changes are needed.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Establish append-only persistence, role boundaries, and a replaceable database connection layer before implementing either user story.

- [X] T001 Create forward-only Yoyo schema migrations in `migrations/` for reported fact versions, disclosure assertions, distinct value/disclosure receipt links, normalization attempts, constraints, deterministic identities, indexes, roles, grants, and rejecting history-mutation triggers. Preserve these data-model constraints verbatim: "For durations require a valid start and end with start <= end"; "For a point use only valid_end as the reported date, with null start and explicit valid_kind=instant"; "zero is valid, never use binary floats or convert units."
- [X] T002 [P] Define typed fact reader/writer protocols and an injectable connection factory using a transaction-pooled runtime endpoint and a separate direct migration endpoint, exact role-specific SSM credential resolution, hostname-verified TLS, bounded timeouts/retries, one connection per invocation or batch, no VPC/NAT, and guaranteed connection closure in `src/research_engine/normalization/fact_store.py` and `src/research_engine/core/database.py`.
- [X] T003 Update the disposable PostgreSQL fixture and role-group mapping to apply the new migrations and provide the worker, reader, and migrator roles without remote database access in `tests/conftest.py`.
- [X] T004 Add unit tests for connection-factory role selection, transient retry classification, local-factory substitution, and connection closure on success/failure in `tests/unit/test_database.py`; add local PostgreSQL integration checks for migration application, effective grants, default privileges, uniqueness, append-only triggers, and worker/reader permission denials in `tests/integration/test_sec_facts_schema.py`.

**Checkpoint**: Migrations and the injected database boundary work against the disposable local PostgreSQL fixture; no user story can start before this phase is complete.

---

## Phase 3: User Story 1 - Answer a historical research question (Priority: P1)

**Goal**: Serve authenticated, read-only AMD/RDDT facts that satisfy both public-disclosure and actual-archive knowledge cutoffs.

**Independent Test**: Seed the disposable database with AMD and RDDT facts, original/restated versions, late evidence, date-only disclosures, and unresolved conflicts; verify exact as-of results, response semantics, and evidence lineage through the API handler without AWS or network access.

### Tests for User Story 1

- [X] T005 [P] [US1] Add unit tests for exclusive next-midnight `America/New_York` cutoffs, UTC/DST boundaries, proof eligibility before version selection, restatement precedence, same-day unresolved ordering, exact decimal output, and post-resolution inclusive period filtering in `tests/unit/test_facts.py`.
- [X] T006 [P] [US1] Add API contract unit tests for accepted query parameters, defaulted `as_of`, cursor binding, authorization-context validation, safe error envelopes, and `400`/`404`/`503`/`500` distinctions in `tests/unit/test_facts_api.py`.

### Implementation for User Story 1

- [X] T007 [P] [US1] Implement the PostgreSQL read adapter with one consistent read-only snapshot, eligible-proof filtering before conflict/version resolution, deterministic lineage selection, canonical ordering, and bound pagination in `src/research_engine/normalization/postgres_fact_reader.py`.
- [X] T008 [P] [US1] Implement domain resolution for reported fact versions, contradictory disclosure evidence, unresolved version ordering, exact amounts, and post-resolution period filtering in `src/research_engine/normalization/facts.py`.
- [X] T009 [US1] Implement request parsing, New York date defaulting, page cursor validation/binding, response models, and safe application errors in `src/research_engine/api/facts_api.py`.
- [X] T010 [US1] Add the thin API Gateway handler that checks only trusted authorizer context for the approved issuer, exact client ID, `token_use=access`, and `facts/read`, then calls the lookup service in `src/research_engine/handlers/facts_lookup.py`.
- [X] T011 [US1] Configure the internet-reachable API Gateway HTTP API route, Cognito JWT authorizer, `facts/read` scope, throttling, route/stage-scoped Lambda invoke permission, and reader Lambda wiring in `infra/api.tf`, `infra/lambda.tf`, `infra/iam.tf`, and `infra/variables.tf`.
- [X] T012 [US1] Add disposable PostgreSQL integration tests for returned fact/disclosure lineage, authenticated read-only access, pagination, conflicts, and `404` versus read failures in `tests/integration/test_facts_lookup.py`.

**Checkpoint**: The read-only lookup returns only eligible facts and preserves the contract's response, conflict, and error semantics.

---

## Phase 4: User Story 2 - Normalize and audit retained evidence (Priority: P1)

**Goal**: Normalize only successfully validated archived receipts, preserve immutable source lineage, and safely support duplicate delivery and archive-only replay.

**Independent Test**: Process verified AMD/RDDT fixtures, repeat and reverse receipt order, and verify identical fact identities and as-of results, preserved distinct receipt links, isolated per-message failures, and exact S3 version/checksum lineage.

### Tests for User Story 2

- [X] T013 [P] [US2] Add unit tests for outcome/receipt identity checks, canonical receipt paths, filer and dataset validation, malformed numeric facts, disclosure proof rules, duplicate deliveries, mixed batch results, and log canaries proving secrets, contact values, raw keys, and payloads are excluded in `tests/unit/test_sec_normalization.py`.
- [X] T014 [P] [US2] Add replay utility unit tests for preview-by-default, bounded selection, pagination, reference-only messages, counts, and non-success on incomplete listing or send results in `tests/unit/test_sec_normalize_replay.py`.

### Implementation for User Story 2

- [X] T015 [US2] Implement the normalization service to admit successful Spec 001 outcomes only, verify the pinned receipt and raw object bytes using the existing archive verification helper without writing Spec 001 outcomes, parse companyfacts and filing evidence, and classify completed/rejected/withheld/retryable results in `src/research_engine/normalization/sec_normalization.py`.
- [X] T016 [US2] Implement transactional per-receipt persistence for fact versions, disclosure assertions, distinct evidence links, and immutable normalization outcomes with replay-stable identities in `src/research_engine/normalization/postgres_fact_writer.py`.
- [X] T017 [US2] Add a thin SQS handler that processes independent records, reports only failed SQS message IDs for retry, acknowledges committed definitive outcomes, and emits safe structured diagnostics in `src/research_engine/handlers/sec_normalize.py`.
- [X] T018 [P] [US2] Add the dedicated normalization queue, SSE-SQS DLQ, redrive and visibility settings, partial batch response mapping, `outcomes/` notification, least-privilege worker/replay policies, and queue/DLQ alarms while preserving the existing `receipts/` route in `infra/sqs.tf`, `infra/s3.tf`, `infra/lambda.tf`, `infra/iam.tf`, and `infra/alarms.tf`.
- [X] T019 [P] [US2] Implement the bounded archive-only replay command with preview by default, full listing/send reconciliation, and reference-only queue messages in `scripts/sec_normalize_replay.py`.
- [X] T020 [US2] Add local PostgreSQL integration tests for forward/reverse/duplicate replay equivalence, transactional outcome persistence, distinct receipt lineage, partial failures, and role-limited writes in `tests/integration/test_sec_normalization.py`.

**Checkpoint**: Live outcome handoff and bounded replay normalize archived evidence only; duplicate/reversed work is idempotent and failures remain discoverable and recoverable.

---

## Phase 5: User Story 3 - Document an optional development release (Priority: P2)

**Goal**: Document a concise, manually approved optional `dev` release and recovery path without permanent credentials or changes to SEC collection controls.

**Independent Test**: Run local validation and inspect Terraform configuration/package output; no AWS deployment is required. If a dev release is separately approved, run the User Story 4 live check.

### Implementation for User Story 3

- [X] T021 [US3] Remove active tracing and trace-write grants for fetch, processing, normalization, and lookup Lambdas; remove the Powertools tracer extra and X-Ray SDK from the package, then refresh `pyproject.toml`, `infra/lambda.tf`, `infra/iam.tf`, `uv.lock`, `requirements-runtime-linux-arm64.lock`, `requirements-dev-linux-arm64.lock`, and `requirements-dev-macos-arm64.lock`.
- [X] T022 [P] [US3] Document the optional dev release procedure with explicit maintainer approval, short-lived least-privilege access, credential safety, a reviewed plan, locked migration-before-apply ordering, a pointer to the User Story 4 live check, a sanitized result record, and history-preserving recovery in `docs/runbooks/sec-normalization.md`.
- [X] T023 [P] [US3] Update architecture, observability, and infrastructure guidance for the new reader/worker telemetry and the no-X-Ray design; remove stale X-Ray requirements and references in `docs/architecture.md`, `docs/observability.md`, `.github/instructions/infra.instructions.md`, and `docs/runbooks/sec-ingestion.md`.
- [X] T024 [P] [US3] Align the acceptance procedures with the implemented test modules, log-safety canaries, Python/Terraform/security validation commands, package checks, and the optional dev live check in `specs/002-normalize-sec-facts/quickstart.md`.

**Checkpoint**: Release and recovery are gated, auditable, and do not alter the collection schedule, raw archive, or normalized history.

---

## Phase 6: User Story 4 - Verify the deployed normalization path (Priority: P2)

**Goal**: Give the maintainer a bounded, approval-gated live check for the behaviors local tests cannot prove, using only already archived evidence.

**Independent Test**: Unit tests for the check tool run offline. The live run itself needs an approved `dev` release and short-lived operator access; it is never a feature acceptance prerequisite.

### Tests for User Story 4

- [X] T026 [P] [US4] Add unit tests (fake clients, no AWS or network) proving the live check previews by default, refuses to run without an explicit execute flag and a `dev` target, is bounded to one outcome per company plus one constant missing-evidence probe, uses separate replay and verifier sessions, never creates, writes or deletes archive objects, treats only the delivery observation as non-blocking, reports each check as pass/fail/not-run, exits non-zero on any failed or skipped check, and keeps tokens, credentials, contact values, raw keys and payloads out of its record and logs, in `tests/unit/test_sec_normalize_live_check.py`.

### Implementation for User Story 4

- [X] T027 [P] [US4] Add a read-only verifier role to `infra/iam.tf` (assumed like the existing operator roles) that allows only the calls the check needs: `sqs:GetQueueAttributes` on the normalization queue and DLQ, event source mapping and function configuration reads, `cloudwatch:DescribeAlarms` and `GetMetricStatistics`, `s3:GetBucketNotification` on the evidence bucket, and `logs:FilterLogEvents` on the normalization log group only, with static policy tests in `tests/unit/test_s3_bucket_policies.py`. It must not grant message send or receive, archive access, database access or any secret read; queueing stays with the replay role.
- [X] T028 [US4] Implement `scripts/sec_normalize_live_check.py` covering the constant missing-evidence probe, replay of one archived AMD and one RDDT outcome through the existing replay planner, confirmation from safe worker log events by reference fingerprint, repeat-replay idempotence, lookup of lineage with an operator-supplied access token read from an environment variable and its re-verification against the exact S3 version with the existing archive verification helper, a read-only check of the two bucket notification routes (no objects created), and read-only configuration inspection, ending in a sanitized record.
- [X] T029 [US4] Document the live check, its expected results, the one fingerprint-only rejection record it leaves behind, and the failure and recovery steps in `docs/runbooks/sec-normalization.md` (extends T022) and align `specs/002-normalize-sec-facts/quickstart.md` after T024.

**Checkpoint**: The live check can only report success when every scenario passes, leaves archive evidence and normalized history intact, and is separable from local acceptance.

---

## Phase 7: Polish & Cross-Cutting Validation

**Purpose**: Verify implementation against the complete acceptance matrix and repository definition of done.

[Local validation results](../../docs/validation/sec-normalization-t025.md) cover the local acceptance scenarios, project checks and Checkov decisions.

- [X] T025 Run the local acceptance scenarios and validation commands from `specs/002-normalize-sec-facts/quickstart.md`, including `pytest`, `ruff check .`, `ruff format --check .`, `mypy --strict`, Terraform format/validation, Checkov, dependency audit, a source check for `PassThrough`/no X-Ray trace-write grants, and the Lambda package X-Ray SDK check. No AWS deployment or state inspection is required; if the dev live check is separately approved, record only its sanitized result in `docs/runbooks/sec-normalization.md`.

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: Existing project scaffolding is reused; no setup changes are required.
- **Foundational (Phase 2)**: Blocks both user stories. T001 and T002 may start in parallel; T003 depends on T001, and T004 depends on T001-T003.
- **User Stories (Phase 3+)**: Start after the foundation. User Stories 1 and 2 are independent after Phase 2 and may proceed in parallel; both precede the approved release story.
- **Polish (Phase 7)**: Depends on the desired stories and their documentation being complete.

### User Story Dependencies

- **User Story 1 (P1)**: Depends on Phase 2; no dependency on User Story 2 because its independent tests use seeded local fixtures.
- **User Story 2 (P1)**: Depends on Phase 2; no dependency on User Story 1.
- **User Story 3 (P2)**: The optional release procedure documents how to verify both User Stories 1 and 2 if a dev deployment is separately approved; local acceptance does not depend on deployment.

- **User Story 4 (P2)**: T026-T028 can be built and unit-tested offline after User Story 2. Running the check needs the T021-T022 release and separate maintainer approval; T029 extends the T022 runbook and edits the same quickstart as T024, so it follows T022, T024 and T028.

### Within Each User Story

- Write and run the focused tests before implementation tasks.
- Complete the reader adapter and domain resolver before wiring the API service and handler.
- Complete receipt verification and persistence before enabling the queue handler and replay path.
- Complete both P1 stories before executing any approved release procedure.

## Parallel Opportunities

- After Phase 2, the User Story 1 and User Story 2 phases can be assigned independently.
- **User Story 1**: T005 and T006 can be authored in parallel; T007 and T008 are separate adapter/domain modules; T011 can proceed separately from handler implementation once the contract is fixed.
- **User Story 2**: T013 and T014 can be authored in parallel; T018 infrastructure and T019 replay CLI use separate files and can proceed alongside the normalization service after the contract is fixed.
- **User Story 3**: T022, T023, and T024 update distinct documentation files and can be done in parallel after the release gates are agreed.
- **User Story 4**: T026 and T027 touch separate files and can be authored in parallel; T028 follows T026; T029 follows T022, T024 and T028.

## Parallel Example: User Story 1

```text
Task: "Add cutoff and conflict unit tests in tests/unit/test_facts.py"
Task: "Add API contract unit tests in tests/unit/test_facts_api.py"
Task: "Implement the read-only PostgreSQL adapter in src/research_engine/normalization/postgres_fact_reader.py"
Task: "Implement fact resolution in src/research_engine/normalization/facts.py"
```

## Implementation Strategy

### MVP First

1. Complete Phase 2 so append-only storage, grants, and local integration tests are established.
2. Deliver User Story 1 against deterministic seeded data as the first independently testable read-only increment.
3. Complete User Story 2 to supply real archived AMD/RDDT evidence; the user-visible feature release requires both P1 stories.
4. Stop and validate both stories independently; User Story 3 documents an optional follow-up release, and User Story 4 adds an optional live check for it.

### Incremental Delivery

1. Complete the database foundation and prove role/immutability constraints locally.
2. Deliver the historical lookup and verify as-of behavior and evidence lineage.
3. Deliver normalization, live outcome handoff, and archive-only replay; compare reverse and duplicate runs.
4. Complete the optional dev-release and recovery documentation, then run all local quickstart validation gates.

### Parallel Team Strategy

1. Complete Phase 2 together.
2. Assign User Story 1 and User Story 2 to separate contributors after the foundation is verified.
3. Assign User Story 3 to document the optional dev-release procedure and User Story 4 to the live check; do not make a live deployment a feature prerequisite.
