# Data Model: SEC Raw Archive

This milestone stores raw SEC responses and retrieval records in S3. It does not create normalized financial facts or a PostgreSQL schema.

| Entity | Identity and fields |
|---|---|
| Company | Configured ticker and verified SEC CIK; only AMD and RDDT are allowed. The SEC CIK identifies a filer, not a stock exchange listing. |
| Raw object | SHA-256 digest, exact complete HTTP entity bytes, byte count and protected S3 key/version. Identical bytes can share one object. Conditional creation and checksum verification prevent replacement. |
| Retrieval receipt | Immutable run/item/attempt identity, provider `sec_edgar`, dataset `companyfacts` or `submissions`, ticker and CIK, HTTP status, UTC retrieval completion time, content type/coding when safe, digest, byte count and S3 object/version reference. Each completed attempt has its own receipt. A successful run item has at most one success marker referencing a receipt. Distinct runs retain distinct receipts even for identical content. |
| Run/item | Stable scheduled slot or caller-supplied run identity, immutable binding to the canonical company/dataset scope, and one item per company/dataset. A conflicting scope is rejected before that request sends; duplicate events retain the same identity and a deliberately new run has a new identity. Append attempt outcomes and one conditional item-success marker; derive pending, successful or failed state without overwriting evidence. |
| Scheduled run success | One create-only marker for a scheduled run, written only after all four company/dataset success markers exist. It records the UTC completion time and is the durable basis for the staleness heartbeat. |
| Collector rate state | A separate mutable S3 operational record with version/ETag, last reservation, `not_before` and unresolved attempt identity. Compare-and-swap updates are restricted to the fetch role. A missing, invalid or uncertain state blocks sending until explicitly resolved. |

## Archive and recovery

- Store the complete received entity body before decoding or parsing. A completed error response is also evidence; a truncated, interrupted or oversized response is not a completed body.
- Only after the object's bytes, checksum and size are verified may an immutable receipt reference it. An S3 notification for that receipt queues its reference; the processing Lambda validates status, JSON shape and expected CIK against the referenced object version. Invalid or error responses are retained but are not successful collection results.
- Use stable, conditionally created receipt keys, per-attempt outcomes and item-success markers to prevent duplicate successful run items. A duplicate fetch checks the existing successful item or pending receipt before sending. If a receipt exists but its outcome was not committed, requeue the receipt for verification without a new request. If a failure happens between capture and the receipt, do not claim a complete retrieval; a retry may refetch and create an unreferenced raw object. Do not delete it automatically.
- A scheduled run writes one create-only `scheduled-run-success/` marker only after all four item-success markers exist. Duplicate SQS delivery can replay the marker's original heartbeat timestamp but cannot move it forward.
- Enforce create-only writes at the bucket boundary on immutable prefixes and deny runtime deletion of objects and versions. Operational state uses separate scoped conditional updates; it is not raw evidence and cannot overwrite it.
- Before sending, persist an attempt reservation and next permitted send time in the operational record. Record validated rate-limit cooldown before the next request, including after a restart. An interrupted attempt whose status or retry delay cannot be established remains blocked for operator resolution, not automatic refetch. Successful acknowledgement follows only after the outcome or cooldown is durable.
- Receipt/outcome reconciliation detects and requeues a missing processing result using the same receipt identity. Duplicate S3 or SQS delivery cannot duplicate a success marker. S3 events are at least once, not exactly once.
- A later run is a new observation, even if its body hashes to the same object. Attempt errors do not replace earlier evidence. Record failures without storing unsanitized response headers, payloads, contact details or URLs in logs.
- Raw retrieval time states when this collector received the snapshot, not when each fact first became public or when this system knew it historically. When normalized data is introduced later, its valid time, actual knowledge time, rule version and raw provenance must be modeled separately and cutoff-tested.
