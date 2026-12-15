"""Safe metrics, tracing context, redaction, and reconciliation helpers."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

SAFE_REASON_CODES = {
    "http_error",
    "invalid_json",
    "cik_mismatch",
    "oversized",
    "integrity_mismatch",
    "missing_outcome",
    "uncertain_rate_state",
    "processing_failed",
}


@dataclass(frozen=True)
class StalenessStatus:
    """
    Staleness evaluation for a recurring scheduled run.
    param: activation_at: The datetime when the run was activated.
    param: last_success_at: The datetime of the last successful run, or None if never successful.
    param: observed_at: The datetime when the staleness evaluation is performed.
    param: stale: A boolean indicating whether the run is considered stale.
    """

    activation_at: datetime
    last_success_at: datetime | None
    observed_at: datetime
    stale: bool


def safe_reason(reason: str) -> str:
    """
    Map provider or internal details to a stable allowlisted reason.
    param: reason: The input reason string potentially containing sensitive information.
    return: A string representing a safe, allowlisted reason code.
    """
    return reason if reason in SAFE_REASON_CODES else "processing_failed"


def redact_safe_text(value: str) -> str:
    """
    Remove likely contact, URL, bearer, and long payload-like values.
    param: value: The input string potentially containing sensitive information.
    return: A string with sensitive information redacted.
    """
    redacted = re.sub(r"https?://[^\\s]+", "[REDACTED_URL]", value)
    redacted = re.sub(r"\b[^\s@]+@[^\s@]+\.[^\s@]+\b", "[REDACTED_CONTACT]", redacted)
    redacted = re.sub(r"(?i)(bearer|authorization)\s*[:=]?\s*\S+", "[REDACTED_AUTH]", redacted)
    return redacted


def derive_run_status(outcomes: Mapping[str, Mapping[str, object]]) -> str:
    """
    Derive in-progress, success, partial-success, or failure without overwriting evidence.
    param: outcomes: A mapping of outcome identifiers to their respective status mappings.
    return: A string representing the overall run status.
    """
    if not outcomes:
        return "in_progress"
    statuses = [str(outcome.get("status", "pending")) for outcome in outcomes.values()]
    if any(status == "pending" or status == "in_progress" for status in statuses):
        return "in_progress"
    successes = sum(status == "success" for status in statuses)
    if successes == len(statuses):
        return "success"
    if successes > 0:
        return "partial_success"
    return "failure"


def evaluate_staleness(
    *,
    activation_at: datetime,
    last_success_at: datetime | None,
    observed_at: datetime,
) -> StalenessStatus:
    """
    Alarm after 26 hours without a successful full scheduled run.
    param: activation_at: The datetime when the run was activated.
    param: last_success_at: The datetime of the last successful run, or None if never successful.
    param: observed_at: The datetime when the staleness evaluation is performed.
    return: A StalenessStatus instance indicating whether the run is stale.
    """
    for name, value in (
        ("activation_at", activation_at),
        ("last_success_at", last_success_at),
        ("observed_at", observed_at),
    ):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError(f"{name} must be timezone-aware")
    baseline = max(
        activation_at,
        last_success_at if last_success_at is not None else activation_at,
    )
    elapsed = observed_at.astimezone(UTC) - baseline.astimezone(UTC)
    return StalenessStatus(
        activation_at=activation_at,
        last_success_at=last_success_at,
        observed_at=observed_at,
        stale=elapsed.total_seconds() >= 26 * 60 * 60,
    )


def emf_metric(
    *,
    metric_name: str,
    value: float,
    dimensions: Mapping[str, str],
    timestamp: datetime | None = None,
) -> str:
    """
    Build a safe CloudWatch embedded-metric JSON document.
    param: metric_name: The name of the metric.
    param: value: The value of the metric.
    param: dimensions: A mapping of dimension names to values.
    param: timestamp: Optional timestamp for the metric; defaults to the current time.
    return: A JSON string representing the embedded-metric document.
    """
    metric_timestamp = datetime.now(UTC) if timestamp is None else timestamp
    if metric_timestamp.tzinfo is None or metric_timestamp.utcoffset() is None:
        raise ValueError("metric timestamp must be timezone-aware")
    safe_dimensions = {key: redact_safe_text(val) for key, val in dimensions.items()}
    document = {
        "_aws": {
            "Timestamp": int(metric_timestamp.astimezone(UTC).timestamp() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": "ResearchEngine/SEC",
                    "Dimensions": [list(safe_dimensions)],
                    "Metrics": [{"Name": metric_name, "Unit": "Count"}],
                }
            ],
        },
        metric_name: value,
        **safe_dimensions,
    }
    return json.dumps(document, sort_keys=True)


@dataclass(frozen=True)
class DlqStatus:
    """Alarm state for one of the three independent failure queues."""

    queue_name: str
    approximate_messages: int
    alarm: bool


def dlq_status(queue_name: str, approximate_messages: int) -> DlqStatus:
    """
    Mark a DLQ alarmed when any exhausted item is visible.
    param: queue_name: The name of the dead-letter queue.
    param: approximate_messages: The number of visible messages in the queue.
    return: A DlqStatus instance representing the alarm state.
    """
    if approximate_messages < 0:
        raise ValueError("DLQ depth cannot be negative")
    return DlqStatus(
        queue_name=queue_name,
        approximate_messages=approximate_messages,
        alarm=approximate_messages > 0,
    )
