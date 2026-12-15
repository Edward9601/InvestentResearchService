# Observability: logging, metrics, tracing

Uses [AWS Lambda Powertools for Python](https://docs.powertools.aws.dev/lambda/python/latest/).

## Structured logging

Get a logger with (module to be created in Phase 1):

```python
from research_engine.core.logging import get_logger

logger = get_logger()
logger.info("raw_document_stored", extra={"provider": "sec_edgar", "sha256": checksum, "size_bytes": 1024})
```

Every log line is one JSON object. Fields added automatically:

| Field | Source |
|---|---|
| `timestamp`, `level`, `location`, `message` | Powertools |
| `service` | `SERVICE_NAME` setting (`research-engine` by default) |
| `environment` | `APP_ENV` setting |
| `function_name`, `function_request_id`, `cold_start` | `@logger.inject_lambda_context` on handlers |
| `correlation_id` | `@logger.inject_lambda_context(correlation_id_path=...)` or `logger.set_correlation_id` |
| `xray_trace_id` | Automatically when X-Ray tracing is active |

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

### Example Logs Insights query
```text
fields @timestamp, provider, sha256
| filter message = "raw_document_stored" and environment = "production"
| stats count() by provider, bin(1d)
```

## Metrics
Use Powertools `Metrics` or CloudWatch Embedded Metric Format (no extra API calls).
Namespace `ResearchEngine` or a workflow namespace such as `ResearchEngine/SEC`; dimensions `service`, `environment`, and low-cardinality keys only
(`provider`, `dataset` — never `security_id` or `s3_key`).

Starter metrics: `RawDocumentsStored`, `RawDocumentsDuplicate`, `ProviderRequestFailed`,
`NormalizationRejected`, `LlmTokensUsed`, `LlmCostUsd`, `ForecastsCreated`, `ForecastsEvaluated`.
The SEC collector emits `ScheduledRunHeartbeat` only after every scheduled company/dataset item has a
success marker. A one-time activation baseline starts the rolling 26-hour stale-run alarm; replayed
heartbeats retain the immutable completion timestamp, and partial runs do not refresh it.

## Tracing
Use Powertools `Tracer` (X-Ray) on handlers and outbound calls (providers, S3, DB, LLM).
Annotate with safe `provider`, `dataset`, and `run_id` values for filtering. Apply the same
allowlist and untrusted-value rules to traces. Disable automatic response and exception capture
where it could record raw input or upstream error text.

## Alarms (minimum)
DLQ depth > 0; Lambda error rate and throttles; failed or missing workflow outcomes; Aurora CPU/connections;
LLM daily cost over budget; no successful ingestion run in 26 hours (staleness).
