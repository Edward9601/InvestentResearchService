# Feature Specification: SEC Data Ingestion

**Created**: 2026-11-23 | **Revised**: 2026-11-26
**Status**: Complited, SEC-first milestone

## User Scenarios & Testing

### User Story 1 - Archive SEC data (P1)

As the project maintainer, I want to collect SEC company facts and submissions for AMD and RDDT and preserve the original responses, so I can begin building a personal research dataset in AWS.

**Independent test**: Trigger collection with controlled SEC responses and verify that both datasets for both companies have retrievable, byte-identical archived responses and retrieval metadata.

1. **Given** a valid configured watchlist, **when** a collection run completes, **then** the four company/dataset combinations each have an archived response and a record identifying the company, dataset, source and retrieval time.
2. **Given** an identical response is retrieved in a later run, **when** it is archived, **then** its bytes may be shared but the new retrieval remains separately traceable.
3. **Given** a duplicate delivery of the same run, **when** it is processed again, **then** already completed work is not recorded twice or overwritten.
4. **Given** an unrecognized company or mismatched response identity, **when** it is processed, **then** it is not reported as a successful collection for that company.
5. **Given** a run ID already bound to a company selection, **when** it is reused with a different selection, **then** the conflicting request is rejected before any SEC request.

### User Story 2 - Collect regularly and recover failures (P1)

As the maintainer, I want scheduled collection and clear failure reporting, so that ingestion continues without exceeding SEC fair-access limits or silently losing failed work.

**Independent test**: Exercise a schedule, duplicate delivery, one failing company/dataset and a retry using fake responses. Verify the successful work remains intact, the failure is visible, and the retry completes only outstanding work.

1. **Given** recurring collection is enabled, **when** a scheduled run is delivered, **then** the configured datasets are collected subject to the SEC's applicable access requirements.
2. **Given** a transient failure or a rate-limit response, **when** the system retries, **then** retries are bounded, respect an applicable retry delay, and exhausted work is visible for recovery.
3. **Given** one request fails and another succeeds, **when** the run finishes, **then** the successful archive remains available and the failed scope is identifiable.
4. **Given** an incomplete or oversized response, **when** collection fails, **then** it is not represented as a complete archived response.
5. **Given** an SEC retry delay, **when** the fetch worker restarts or another invocation runs, **then** no request is sent before the durable delay expires.

### User Story 3 - Inspect evidence (P2)

As the maintainer, I want to identify and retrieve the original response and its collection time without requesting it again from the SEC, so that future normalization has a reliable evidence base.

**Independent test**: Disconnect the source, locate an archived retrieval and verify its integrity and original bytes.

### Edge Cases

- The SEC submissions response can refer to additional historical files. This milestone archives the primary submissions response only; it does not claim complete filing history or download referenced files or filing documents.
- A response can contain old reporting periods or later restatements. Its retrieval time is not the time the system knew those facts in the past.
- An archive write can fail after a response is received. Report failure rather than claiming the response was saved; retrying may require a new request.
- Archive completed non-success response bodies when available, but never treat them as successful datasets. Do not retain partial bodies as complete.

## Requirements

### Functional Requirements

- **FR-001**: Collect SEC EDGAR company facts and the primary submissions JSON for AMD and RDDT. Configure and validate each company's SEC CIK; do not infer identity from an ambiguous ticker. Reject other companies in this milestone.
- **FR-002**: Support an operator-initiated run and a configurable recurring run. A run covers both datasets for the selected companies; recurring collection defaults to daily.
- **FR-003**: Preserve complete response entity bytes before parsing, including complete error responses where available. Record source, company, CIK, dataset, HTTP status, UTC retrieval completion time, run and attempt identity, checksum and size. Retain distinct successful retrievals even when their bytes match; retries of the same already-completed run item must not create another success marker.
- **FR-004**: Store raw evidence in protected, content-addressed S3 objects with integrity verification and no routine deletion. Enforce create-only writes and deny runtime deletion for raw objects and immutable receipts, including when a client omits the conditional header. Preserve append-only retrieval records separately from content so repeated identical responses remain traceable.
- **FR-005**: Check a successful response is valid JSON, identifies the expected CIK and carries the dataset's payload (`facts` for company facts, `filings` for submissions) before reporting success. Preserve the response on validation failure and report a safe reason. No normalized facts are published by this milestone.
- **FR-006**: Identify requests to the SEC with a descriptive User-Agent and contact address. Adhere to the current SEC fair-access policy, coordinate all requests made by this collector, and use bounded timeouts and retries. Persist rate-limit and retry-delay state across invocations, applying a conservative default cooldown when a throttling response carries no usable retry delay; fail closed when a previous attempt's outcome is uncertain. Surface a failure rather than silently ignoring a limit or incomplete transfer.
- **FR-007**: Bind each run ID to its canonical company and dataset scope, including the selected datasets, before source requests; reject a reuse with different scope or dataset selection without side effects. Duplicate delivery and retry must not overwrite evidence or duplicate a completed run item. Independent items remain independently recoverable; partial or failed runs must not be reported as successful.
- **FR-008**: Provide safe run diagnostics with company, dataset, outcomes and failure category, plus alerts and a recovery path for exhausted asynchronous failures. (A stale-collection alarm was removed by maintainer decision; scheduled-run success markers remain as evidence.) Do not log full responses, contact details, credentials or unsanitized provider errors.
- **FR-009**: Restrict archive access and modification, use encryption in transit and at rest, and prevent the worker from deleting archived evidence. Tests must not call real AWS or the SEC.
- **FR-010**: Make retained responses and metadata available to an authorized operator without a further SEC request. No raw retrieval or later reprocessing may be represented as information known before its actual availability.

### Key Entities

- **Company**: An allowed ticker and its validated SEC CIK.
- **Raw object**: An immutable, content-addressed response entity and integrity metadata.
- **Retrieval**: An append-only record of a completed response, its scope, time, status and raw object.
- **Run item**: A company/dataset unit with a stable run identity and observable success or failure.

## Success Criteria

- **SC-001**: A controlled initial run archives four byte-identical responses and four traceable successful retrievals, covering both datasets for both companies.
- **SC-002**: Redelivery of that run produces no additional successful item markers; a distinct later run with identical bytes produces four new retrieval records without requiring duplicate content.
- **SC-003**: For a controlled partial failure, the operator can identify the failed company/dataset and recover it without replacing the three successful items.
- **SC-004**: Tests demonstrate that incomplete, wrong-identity and invalid responses never produce successful item markers, and that failures are visible.
- **SC-005**: With SEC access disabled, an authorized operator can locate all four receipts, retrieve their exact referenced object versions and verify each checksum and size. Tests also exercise safe logging, bounded retries, duplicate delivery, run-ID conflicts, denied overwrites/deletes and rate-limit recovery after restart.
- **SC-006**: After separate deployment and live-access approval, an AWS smoke run demonstrates at least one successful live SEC retrieval and independently verifies its stored bytes and metadata. No deployment or live success is assumed before this check.

## Assumptions

- This is a personal research project. SEC EDGAR, not a commercial price vendor, is the first source; its applicable terms and fair-access policy still apply.
- S3 raw archival is the first deliverable. PostgreSQL normalization, normalized read APIs, historical point-in-time queries, stock prices, company profiles, additional providers and full filing documents are later work, not prerequisites.
- The initial submission endpoint is a snapshot, not an assurance of complete historical filing coverage. Later normalized facts must record valid time and actual knowledge time and link back to evidence.
- The operator supplies a descriptive SEC contact User-Agent and confirms the CIK mappings, AWS account, region, costs and notification route before live activation.
- Non-secret deployment configuration uses Lambda environment variables. The contact-bearing
  User-Agent uses Standard Parameter Store `SecureString`; no customer-managed KMS keys are
  provisioned. AWS-managed or AWS-owned keys remain allowed.

### Sources and Constraints

- [AGENTS.md](../../AGENTS.md), the [constitution](../../.specify/memory/constitution.md), and [glossary](../../docs/glossary.md): immutable evidence, retry safety and no look-ahead.
- [Architecture](../../docs/architecture.md), [AWS guidance](../../docs/aws-best-practices.md), [observability](../../docs/observability.md) and [testing](../../docs/testing.md): scoped permissions, protected storage, observable failures and offline tests.
- [Data sources](../../docs/data-sources.md): check the chosen source's applicable terms and access requirements. Do not make commercial provider evaluation a prerequisite for SEC collection.
