# Contract: Outcome Handoff and Archive-Only Replay

## Sources and admission

| Source | Input |
|---|---|
| Live | S3 `ObjectCreated:Put` from the approved versioned evidence bucket, filtered to `outcomes/` and `.json`; use the notification's exact outcome key and version. Keep the existing `receipts/` notification unchanged. Treat the S3 test event separately. |
| Operator replay | Explicit bounded archive run(s) or receipt manifest, preview by default. Page all selected receipts/outcomes and enqueue one versioned work reference per eligible attempt: schema version, exact outcome key/version, and replay correlation ID. Report enqueued, skipped and failed counts; exit non-success on incomplete enumeration or sends. Operator scope is archive read and normalization-queue send only. |

The S3 outcome body reports `status`, reason, HTTP status, digest and size; identify the receipt using the canonical run/item/attempt key mapping, not by assuming the outcome contains its receipt key. Decode the event key once and reuse the producer's path rules. Revalidate outcome and receipt identity, dataset, CIK, successful status and retrieval time; persist the receipt object version read. Then verify the exact raw object version, bytes and digest using the existing archive-validation logic without calling its outcome-writing operation. Queue messages are references only: no SEC response, DB material or contact value. Do not grant the worker an archive writer role, the SEC contact parameter, or collection/schedule permissions.

Previously captured receipts with no successful outcome do not bypass the handoff: report them separately and, if appropriate, use Spec 001's existing archive-only reconciliation to produce the missing outcome. Do not requeue permanent Spec 001 failures, infer success from a receipt alone, or call the fetch function.

## Acknowledgment and recovery

| Outcome | Meaning and SQS disposition |
|---|---|
| `completed` | Accepted evidence committed; includes duplicate/no-new-version delivery and distinct receipts linked to the same observation. Acknowledge. |
| `rejected` | Definitive source validation failure, corrupt reference/receipt/payload, wrong filer, non-success Spec 001 result, or archive evidence that S3 reports as missing (`evidence_missing`; an access-denied response is a retryable failure instead). Record a safe code and acknowledge after recording. No eligible data from that work. |
| `withheld` | Some observations cannot be used (e.g. invalid numeric input or unproved filing date); persist verified observations/evidence as applicable, count the withheld pieces and acknowledge when committed. A later independently verified filing link can establish eligibility; a withheld attempt does not get rewritten. A mixed committed outcome is identifiable by counts. |
| `retryable_failure` | Transient S3/DB read, commit uncertainty, or inability to persist the outcome. Log a safe category and include the SQS message ID in `batchItemFailures`; do not acknowledge as successful. Unexpected faults likewise fail the message. |
| `exhausted_failure` | SQS moved the message to the dedicated DLQ after bounded redrive. The DLQ and depth alarm make exhaustion visible even if the worker database is down. Record replay/redrive separately, never mutate an earlier outcome. |

Use a Standard SSE-SQS queue and dedicated SSE-SQS DLQ with restricted redrive and longer DLQ retention. Start with five receives; visibility timeout is at least six times the worker timeout plus its batching window. Set explicit retention, concurrency and `ReportBatchItemFailures`. For an S3 message with multiple records, continue independent records and fail just that SQS message if any record requires retry; its already committed records are no-ops on redelivery. Other successful SQS messages are not returned as failures. Monitor normalization DLQ visible depth greater than zero, main queue depth/oldest age and failed work. Keep normalization results separate from Spec 001 outcomes and scheduled-success markers.

Operators investigate with safe correlation IDs and scoped evidence access, then redrive the same reference or re-enqueue the reconciled archive set. Use the same path for a bounded backfill or a rebuild of a replacement database. Neither path invokes the SEC fetcher. Monitor incomplete listings, sends or pending outcomes; do not report an accepted replay submission as completed normalization.
