from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from scripts import sec_normalize_replay as replay

from research_engine.normalization.sec_normalization import (
    NormalizationOrigin,
    references_from_message_body,
)
from tests.sec_archive import (
    BUCKET,
    archive_attempt,
    companyfacts_body,
    create_evidence_bucket,
    fact_entry,
)


class ReadOnlyEvidence:
    """Exposes only the read operations the replay may use, optionally in tiny pages."""

    def __init__(self, inner: Any, *, page_size: int | None = None) -> None:
        self._inner = inner
        self._page_size = page_size
        self.fail_listing: Exception | None = None
        self.broken_pagination = False
        self.listing_calls = 0

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]:
        self.listing_calls += 1
        if self.fail_listing is not None:
            raise self.fail_listing
        if self._page_size is not None:
            kwargs["MaxKeys"] = self._page_size
        response: dict[str, object] = dict(self._inner.list_objects_v2(**kwargs))
        if self.broken_pagination:
            response["IsTruncated"] = True
            response.pop("NextContinuationToken", None)
        return response

    def list_object_versions(self, **kwargs: object) -> Mapping[str, object]:
        if self._page_size is not None:
            kwargs["MaxKeys"] = self._page_size
        result: Mapping[str, object] = self._inner.list_object_versions(**kwargs)
        return result

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        result: Mapping[str, object] = self._inner.get_object(**kwargs)
        return result


class FakeSqs:
    """Records batches and can reject entries or fail whole sends."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.reject_ids: set[str] = set()
        self.raise_error: Exception | None = None
        self.malformed_reply = False

    def send_message_batch(self, **kwargs: object) -> Mapping[str, object]:
        self.calls.append(dict(kwargs))
        if self.raise_error is not None:
            raise self.raise_error
        entries = kwargs["Entries"]
        assert isinstance(entries, list)
        if self.malformed_reply:
            return {"unexpected": True}
        return {
            "Successful": [{"Id": e["Id"]} for e in entries if e["Id"] not in self.reject_ids],
            "Failed": [{"Id": e["Id"]} for e in entries if e["Id"] in self.reject_ids],
        }

    def bodies(self) -> list[dict[str, Any]]:
        return [
            json.loads(entry["MessageBody"]) for call in self.calls for entry in call["Entries"]
        ]


@pytest.fixture
def s3() -> Any:
    return create_evidence_bucket()


def _body(n: int = 0) -> bytes:
    return companyfacts_body([fact_entry(val=str(100 + n))])


def _archive_many(s3: Any, count: int, *, run_id: str = "run-1") -> None:
    for index in range(count):
        archive_attempt(s3, body=_body(index), run_id=run_id, attempt_id=f"attempt-{index:03d}")


def _replay(
    s3: Any,
    sqs: FakeSqs | None = None,
    *,
    runs: Sequence[str] = ("run-1",),
    manifest: Sequence[str] = (),
    max_items: int = 100,
    submit: bool = False,
    reader: ReadOnlyEvidence | None = None,
) -> replay.ReplayReport:
    return replay.run_replay(
        reader or ReadOnlyEvidence(s3),
        sqs,
        bucket_name=BUCKET,
        queue_url="https://sqs.example.test/queue" if submit else None,
        run_ids=runs,
        manifest_keys=manifest,
        max_items=max_items,
        submit=submit,
        correlation_id="replay-test-1",
    )


def test_preview_is_the_default_and_never_sends(s3: Any) -> None:
    _archive_many(s3, 3)
    sqs = FakeSqs()

    report = _replay(s3, sqs)

    assert (report.mode, report.eligible, report.enqueued) == ("preview", 3, 0)
    assert report.succeeded
    assert report.complete
    assert sqs.calls == []


def test_cli_defaults_to_preview_and_requires_a_queue_to_submit(
    s3: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _archive_many(s3, 2)
    sqs = FakeSqs()
    clients = {"s3": ReadOnlyEvidence(s3), "sqs": sqs}
    monkeypatch.setattr(replay.boto3, "client", lambda name, **_: clients[name])

    status = replay.main(["--evidence-bucket", BUCKET, "--run-id", "run-1"])

    summary = json.loads(capsys.readouterr().out)
    assert (status, summary["mode"], summary["eligible"], summary["enqueued"]) == (
        0,
        "preview",
        2,
        0,
    )
    assert sqs.calls == []
    with pytest.raises(SystemExit):
        replay.main(["--evidence-bucket", BUCKET, "--run-id", "run-1", "--submit"])


@pytest.mark.parametrize(
    "arguments",
    [
        [],  # no run or manifest
        ["--run-id", "run-1", "--max-items", "0"],
        ["--run-id", "run-1", "--max-items", str(replay.MAX_ITEMS_LIMIT + 1)],
    ],
)
def test_cli_rejects_unbounded_or_empty_selections(arguments: list[str]) -> None:
    with pytest.raises(SystemExit):
        replay.main(["--evidence-bucket", BUCKET, *arguments])


def test_only_successful_outcomes_are_enqueued_and_the_rest_are_reported_separately(
    s3: Any,
) -> None:
    archive_attempt(s3, body=_body(1), attempt_id="attempt-ok")
    archive_attempt(
        s3,
        body=_body(2),
        attempt_id="attempt-failed",
        outcome_overrides={"status": "failed", "reason": "http_error"},
    )
    # A captured receipt whose Spec 001 outcome was never recorded.
    archive_attempt(s3, body=_body(3), attempt_id="attempt-pending", write_outcome=False)
    # Another run is outside the explicit selection.
    archive_attempt(s3, body=_body(4), run_id="run-other")
    sqs = FakeSqs()

    report = _replay(s3, sqs, submit=True)

    assert (report.receipts_selected, report.eligible, report.enqueued) == (3, 1, 1)
    assert (report.skipped_failed_outcome, report.missing_outcomes) == (1, 1)
    assert report.succeeded
    assert report.send_failed == 0
    (message,) = sqs.bodies()
    assert message["outcome_key"] == "outcomes/run-1/amd-companyfacts/attempt-ok.json"


def test_messages_are_reference_only_versioned_and_share_one_correlation_id(s3: Any) -> None:
    _archive_many(s3, 12)
    sqs = FakeSqs()

    report = _replay(s3, sqs, submit=True)

    assert (report.eligible, report.enqueued) == (12, 12)
    assert [len(call["Entries"]) for call in sqs.calls] == [10, 2]
    assert all(call["QueueUrl"] == "https://sqs.example.test/queue" for call in sqs.calls)
    for call in sqs.calls:
        ids = [entry["Id"] for entry in call["Entries"]]
        assert len(set(ids)) == len(ids)
    bodies = sqs.bodies()
    assert {frozenset(body) for body in bodies} == {
        frozenset({"schema_version", "outcome_key", "outcome_version_id", "replay_correlation_id"})
    }
    assert {body["replay_correlation_id"] for body in bodies} == {"replay-test-1"}
    assert len({body["outcome_key"] for body in bodies}) == 12
    # The worker's parser accepts exactly what the command sends.
    for entry in (e for call in sqs.calls for e in call["Entries"]):
        (reference,) = references_from_message_body(entry["MessageBody"], expected_bucket=BUCKET)
        assert reference.origin is NormalizationOrigin.REPLAY
        assert reference.outcome_version_id


def test_every_listing_page_is_followed(s3: Any) -> None:
    _archive_many(s3, 5)
    reader = ReadOnlyEvidence(s3, page_size=2)

    report = _replay(s3, reader=reader)

    assert (report.receipts_selected, report.eligible) == (5, 5)
    assert reader.listing_calls == 3  # two full pages and a final partial one


def test_selection_beyond_the_bound_fails_closed_and_sends_nothing(s3: Any) -> None:
    _archive_many(s3, 3)
    sqs = FakeSqs()

    report = _replay(s3, sqs, max_items=2, submit=True)

    assert (report.complete, report.reason, report.succeeded) == (
        False,
        "selection_too_large",
        False,
    )
    assert (report.eligible, report.enqueued) == (0, 0)
    assert sqs.calls == []


def test_an_exact_bound_is_allowed(s3: Any) -> None:
    _archive_many(s3, 2)
    assert _replay(s3, max_items=2).succeeded


@pytest.mark.parametrize("bound", [0, replay.MAX_ITEMS_LIMIT + 1])
def test_bound_outside_the_supported_range_is_refused(s3: Any, bound: int) -> None:
    report = _replay(s3, max_items=bound)
    assert (report.succeeded, report.reason) == (False, "selection_too_large")


def test_a_listing_failure_is_non_success_and_nothing_is_enqueued(s3: Any) -> None:
    _archive_many(s3, 2)
    reader = ReadOnlyEvidence(s3)
    reader.fail_listing = ClientError({"Error": {"Code": "SlowDown", "Message": "x"}}, "List")
    sqs = FakeSqs()

    report = _replay(s3, sqs, reader=reader, submit=True)

    assert (report.complete, report.reason, report.succeeded) == (
        False,
        "incomplete_listing",
        False,
    )
    assert sqs.calls == []


def test_a_broken_continuation_token_is_an_incomplete_listing(s3: Any) -> None:
    _archive_many(s3, 3)
    reader = ReadOnlyEvidence(s3, page_size=2)
    reader.broken_pagination = True
    report = _replay(s3, reader=reader)
    assert (report.complete, report.reason) == (False, "incomplete_listing")


def test_send_failures_are_counted_and_make_the_run_non_success(s3: Any) -> None:
    _archive_many(s3, 4)
    sqs = FakeSqs()
    sqs.reject_ids = {"1", "3"}

    report = _replay(s3, sqs, submit=True)

    assert (report.eligible, report.enqueued, report.send_failed) == (4, 2, 2)
    assert (report.succeeded, report.reason) == (False, "send_failed")


@pytest.mark.parametrize("problem", ["raise", "malformed"])
def test_unacknowledged_sends_never_count_as_enqueued(s3: Any, problem: str) -> None:
    _archive_many(s3, 3)
    sqs = FakeSqs()
    if problem == "raise":
        sqs.raise_error = ClientError({"Error": {"Code": "Throttling", "Message": "x"}}, "Send")
    else:
        sqs.malformed_reply = True

    report = _replay(s3, sqs, submit=True)

    assert (report.enqueued, report.send_failed, report.succeeded) == (0, 3, False)


def test_unreadable_or_ambiguous_outcomes_make_the_run_non_success(s3: Any) -> None:
    archive_attempt(s3, body=_body(1), attempt_id="attempt-garbled", write_outcome=False)
    s3.put_object(
        Bucket=BUCKET, Key="outcomes/run-1/amd-companyfacts/attempt-garbled.json", Body=b"{nope"
    )
    # Outcomes are create-only, so a second version of one outcome means an inconsistent archive.
    archive_attempt(s3, body=_body(2), attempt_id="attempt-ambiguous")
    s3.put_object(
        Bucket=BUCKET,
        Key="outcomes/run-1/amd-companyfacts/attempt-ambiguous.json",
        Body=b'{"status":"success"}',
    )
    sqs = FakeSqs()

    report = _replay(s3, sqs, submit=True)

    assert (report.invalid_items, report.eligible) == (2, 0)
    assert report.succeeded is False
    assert sqs.calls == []


def test_manifest_receipts_are_selected_and_malformed_keys_are_non_success(s3: Any) -> None:
    archive_attempt(s3, body=_body(1), run_id="run-a", attempt_id="attempt-1")
    archive_attempt(s3, body=_body(2), run_id="run-b", attempt_id="attempt-2")
    good = [
        "receipts/run-a/amd-companyfacts/attempt-1.json",
        "receipts/run-b/amd-companyfacts/attempt-2.json",
        "receipts/run-a/amd-companyfacts/attempt-1.json",  # duplicates collapse
    ]

    clean = _replay(s3, runs=(), manifest=good)
    dirty = _replay(
        s3,
        runs=(),
        manifest=[*good, "receipts/run-a/msft-companyfacts/attempt-1.json", "raw/not-a-receipt"],
    )

    assert (clean.receipts_selected, clean.eligible, clean.succeeded) == (2, 2, True)
    assert (dirty.eligible, dirty.invalid_items, dirty.succeeded) == (2, 2, False)


def test_run_identity_must_be_a_single_safe_key_segment(s3: Any) -> None:
    report = _replay(s3, runs=("run-1/../other",))
    assert (report.succeeded, report.reason) == (False, "invalid_reference")


def test_archive_access_is_read_only_and_the_sec_is_never_contacted(s3: Any) -> None:
    _archive_many(s3, 1)
    reader = ReadOnlyEvidence(s3)
    assert not hasattr(reader, "put_object")
    assert not hasattr(reader, "delete_object")
    # The unit-test network guard would fail this test on any socket use; no SEC client exists.
    assert _replay(s3, FakeSqs(), submit=True, reader=reader).enqueued == 1


def test_manifest_file_ignores_blank_lines_and_comments(tmp_path: Path) -> None:
    path = tmp_path / "manifest.txt"
    path.write_text(
        "# reviewed 2026-12-23\n\nreceipts/run-a/amd-companyfacts/attempt-1.json\n  \n"
        "  receipts/run-b/amd-submissions/attempt-2.json  \n",
        encoding="utf-8",
    )
    assert replay._read_manifest(path) == [
        "receipts/run-a/amd-companyfacts/attempt-1.json",
        "receipts/run-b/amd-submissions/attempt-2.json",
    ]


def test_submit_and_failure_events_carry_counts_and_the_correlation_id_only(
    s3: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _archive_many(s3, 2)
    failing = FakeSqs()
    failing.reject_ids = {"0"}

    with caplog.at_level(logging.INFO):
        _replay(s3, FakeSqs(), submit=True)
        _replay(s3, failing, submit=True)

    submitted = [
        r for r in caplog.records if r.getMessage() == "sec_normalization_replay_submitted"
    ]
    failed = [r for r in caplog.records if r.getMessage() == "sec_normalization_replay_failed"]
    assert len(submitted) == 1
    assert len(failed) == 1
    assert submitted[0].__dict__["replay_correlation_id"] == "replay-test-1"
    assert (submitted[0].__dict__["enqueued"], submitted[0].__dict__["failed"]) == (2, 0)
    assert (failed[0].__dict__["enqueued"], failed[0].__dict__["failed"]) == (1, 1)
    assert failed[0].__dict__["reason"] == "send_failed"
    text = " ".join(str(record.__dict__) for record in caplog.records)
    assert "outcomes/" not in text
    assert "receipts/" not in text
