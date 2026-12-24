# SEC Ingestion Contract

This is a proposed internal contract, not an implemented API.

## Run

- A manual or scheduled event contains a stable run identity, canonical full selection of AMD, RDDT or both, one selected company in that scope, and an explicit `manual` or `scheduled` origin. It contains no credentials, contact address or response data. Scheduled events for the two companies share a run identity derived from the same original nominal slot, not the invocation ID.
- A scheduled run includes `companyfacts` and `submissions` for each selected company; a manual event may select a single dataset. The dataset selection is part of the bound scope. Use the explicit [verified mappings](../sec-company-mappings.json), recheck them before activation, and reject unknown companies and malformed CIKs before requests. A conditional immutable run binding records canonical scope and origin before fetching. An existing run ID with identical scope (companies and datasets) and origin resumes; a different scope, dataset selection or origin returns `run_scope_conflict` and sends no SEC requests for that conflicting event. Legacy bindings without origin remain readable but cannot produce scheduled-success markers.
- Duplicate run/item delivery skips already successful items and requeues an existing receipt lacking an outcome, rather than refetching. A new run identity represents a new retrieval. A retry of failed work keeps existing successful items intact.
- Fetch writes raw objects and retrieval receipts. Only receipt-created S3 notifications go to the processing SQS queue; the processing Lambda validates the referenced bytes and writes attempt outcomes and a conditional success marker. A receipt is not itself proof of a successful item. Handle S3's notification-configuration test event separately; when an SQS message has multiple records, retry the message on any failed record and make all record effects idempotent.

## Results

For each company and dataset, expose a safe outcome (`success`, `failed`, or `pending`), attempt count and mapped reason when applicable. Evidence listings include retrieval time, digest, size and exact object version per attempt. Malformed or incomplete receipt data fails the listing instead of silently omitting entries. Run status is `success` only if all items succeed; `partial_success` means at least one success and one failure; `failure` means no successes and at least one failure. A run with pending items remains `in_progress`.

After all four items in a binding with `scheduled` origin succeed, append one create-only scheduled-run success marker. Manual origin never creates it, even when the run ID begins with `scheduled-`. No partial or failed run may create it. No heartbeat metric or stale-run alarm is emitted (removed by maintainer decision).

A success requires a complete captured response, verified object and immutable retrieval receipt, successful HTTP status, valid JSON, the expected CIK and the dataset payload (`facts` for `companyfacts`, `filings` for `submissions`; otherwise `shape_mismatch`). Failures must be visible and allow recovery. A fetch invocation reports responses with a non-2xx status under `failed_items`, separately from `completed_items`, with status `captured_with_errors` when nothing else is pending or deferred. Do not report a receipt before durable capture.

An authorized operator can list a run's receipt IDs and their company, dataset, status, retrieval time, digest, size and object version; select a receipt to download its exact referenced object version to a local destination and verify SHA-256 and length. Reading evidence requires no SEC request. Access is read-only and independently scoped from the worker. Never expose raw payloads or contact details in routine logs or DLQ events.

## Scope

The primary submissions JSON may reference older submissions files; they and full filing documents are not collected in this milestone. Financial facts are archived as received, not normalized or made available through a research query API. Prices and commercial providers are out of scope.
