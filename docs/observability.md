# Observability: logging, metrics, and alarms

Uses [AWS Lambda Powertools for Python](https://docs.powertools.aws.dev/lambda/python/latest/).

Use structured CloudWatch logs, metrics and alarms with safe correlation IDs. Do not add
AWS X-Ray or other tracing instrumentation. All project-managed Lambda functions use
`PassThrough` tracing and have no X-Ray trace-write permissions; use logs, metrics and alarms
for diagnostics.

## Structured logging

Get a logger with:

```python
from research_engine.core.logging import get_logger

logger = get_logger(__name__)
logger.info(
    "raw_document_stored", extra={"provider": "sec_edgar", "sha256": checksum, "size_bytes": 1024}
)
```

Repository Terraform declares native Lambda JSON logging (`INFO` application, `WARN` system)
for SEC fetch and processing. Verify the effective format on the invoked versions during deployment;
Text logs do not preserve standard Python logging `extra` fields. The table below describes the
Powertools fields for handlers that use Powertools; the SEC handlers currently use standard Python logging.

| Field | Source |
|---|---|
| `timestamp`, `level`, `location`, `message` | Powertools |
| `service` | `SERVICE_NAME` setting (`research-engine` by default) |
| `environment` | `APP_ENV` setting |
| `function_name`, `function_request_id`, `cold_start` | `@logger.inject_lambda_context` on handlers |
| `correlation_id` | `@logger.inject_lambda_context(correlation_id_path=...)` or `logger.set_correlation_id` |

### Rules
1. `message` is a stable `snake_case` event name (`ingestion_run_started`, `provider_rate_limited`), not a sentence.
   This makes CloudWatch Logs Insights queries and metric filters reliable.
2. Allowlist context fields in `extra={...}` for each event. Use stable keys such as `provider`,
   `dataset`, `security_id`, `run_id`, `sha256`, `size_bytes`, `duration_ms`, `attempt`, and
   `error_code`. Prefer registered names, internal IDs, checksums, and mapped error codes.
   An allowlisted field does not make its value safe.
3. Levels: `DEBUG` diagnostic detail; `INFO` state changes and outcomes; `WARNING` handled anomalies
   (retry, skipped record, validation warning); `ERROR` failed unit of work; `CRITICAL` system-wide failure.
4. Treat provider and user input, raw object keys, filenames, event and record fields, and
   upstream error text as untrusted. Omit those values or map them to a safe representation
   before logging. Never log secrets, API keys, auth headers, DB credentials, full provider
   payloads, sensitive LLM prompts, or PII.
5. Use `logger.exception("event_name", extra=...)` inside `except` only when the exception
   message and traceback are safe to emit. Otherwise log the event with safe context and a
   mapped error code, without attaching the exception. Preserve the existing retry and
   failure handling.
6. Long-running Lambdas append safe run context once with `logger.append_keys(run_id=...)`.

### SEC ingestion events

| Event | Additional fields |
|---|---|
| `sec_fetch_run_started`, `sec_fetch_run_scope_conflict` | `run_log_id`, `company`, `origin` |
| `sec_fetch_completed` | `run_log_id`, `company`, `origin`, `status` |
| `sec_fetch_rate_state_deferred` | `run_log_id`, `company`, `dataset`, UTC `not_before` |
| `sec_fetch_receipt_created` | `run_log_id`, `company`, `dataset` (only after a new receipt is stored) |
| `sec_receipt_processing_started` | `run_log_id`, `company`, `dataset` |
| `sec_receipt_validated`, `sec_receipt_validation_failed` | `run_log_id`, `company`, `dataset`, `reason` (fixed success code or mapped failure category) |
| `sec_receipt_processing_failed` | `reason` (retryable processing error; no exception details); `run_log_id`, `company`, `dataset` once a receipt was read and its identity is valid |

These events omit caller-supplied run IDs, queue message IDs, and object keys. A validation
failure is a recorded outcome; a processing error still triggers the existing SQS retry behavior.
To follow a healthy run, select both SEC Lambda log groups and filter on `run_log_id`, the
lowercase SHA-256 of the UTF-8 run ID:

```text
fields @timestamp, message, company, dataset, status, reason
| filter run_log_id = "<run_log_id>"
| sort @timestamp asc
```

### Example Logs Insights query
```text
fields @timestamp, provider, sha256
| filter message = "raw_document_stored" and environment = "production"
| stats count() by provider, bin(1d)
```

### SEC normalization and facts API (planned)

Use the native JSON format for both new Lambdas. Keep the events below separate from SEC
collector events. Emit only named fields with validated values. For example, `work_log_id`
is a hash of the stable work reference, and `reason` is a fixed enum, not an exception string.

| Events | Safe fields |
|---|---|
| `sec_normalization_completed`, `sec_normalization_withheld`, `sec_normalization_rejected` | `work_log_id`, validated `company`, `dataset`, `origin` (`live`/`replay`), `reason`, committed/withheld counts, SQS `receive_count`, hashed `replay_log_id` when supplied, `duration_ms` |
| `sec_normalization_retryable_failure` | `work_log_id` and hashed `replay_log_id` if available, `reason`, SQS `receive_count` and `duration_ms` |
| `sec_normalization_replay_submitted`, `sec_normalization_replay_failed` | generated replay correlation ID, enqueued/skipped/failed counts, `reason`, `duration_ms` |
| `sec_facts_lookup_completed`, `sec_facts_lookup_denied`, `sec_facts_lookup_failed` | generated or Gateway `request_id`, validated `company` if available, outcome or `reason`, result/conflict counts on success, `duration_ms` |
| `sec_facts_db_connect_retry` | `component` (`worker`/`reader`), attempt count, mapped reason, `duration_ms` |
| `sec_facts_deployment_verified`, `sec_facts_deployment_failed` | approved environment, stage, revision/package digest, run ID and sanitized outcome counts |

Use low-cardinality EMF counters for completed/rejected/withheld/retryable normalization and
lookup outcomes, conflict counts, DB connection retries/failures and latency. Use SQS's visible
depth for exhaustion and monitor age/depth on the source queue. Use HTTP API access logs for
request ID, route key, status and integration latency; collect `4xx`, `5xx` and throttle indicators
without recording headers, claims, request paths with user input, query parameters or bodies.

Correlate the API access-log request ID with the reader's structured logs. Use `work_log_id`
or the generated replay correlation ID where available to follow normalization work. Never
include raw S3 keys, provider payloads, SQL parameters, upstream error text, contact values,
connection strings or credentials in logs or deployment output.

Alarm on normalization DLQ visible depth greater than zero, a sustained source-queue age/depth
backlog, Lambda errors/throttles, API read failures/throttling and sustained DB connection failures.
Set the sustained thresholds from dev budgets before release. Route only safe operational metadata
to the existing notification topic and keep failed verification visible in the release record.

## Metrics
Use Powertools `Metrics` or CloudWatch Embedded Metric Format (no extra API calls).
Namespace `ResearchEngine` or a workflow namespace such as `ResearchEngine/SEC`; dimensions `service`, `environment`, and low-cardinality keys only
(`provider`, `dataset` — never `security_id` or `s3_key`).

Starter metrics: `RawDocumentsStored`, `RawDocumentsDuplicate`, `ProviderRequestFailed`,
`NormalizationRejected`, `LlmTokensUsed`, `LlmCostUsd`, `ForecastsCreated`, `ForecastsEvaluated`.
The SEC collector does not emit a run heartbeat. A fully successful scheduled run is recorded only by
its immutable `scheduled-run-success/<run-id>.json` marker; the former 26-hour stale-run alarm was
removed because the weekday-only schedule made it fire every weekend.

## Alarms (minimum)
DLQ depth > 0; Lambda error rate and throttles; failed or missing workflow outcomes; database connection failures and latency;
LLM daily cost over budget; staleness alarms that match the workflow's schedule (the SEC collector
currently has none; see above).
