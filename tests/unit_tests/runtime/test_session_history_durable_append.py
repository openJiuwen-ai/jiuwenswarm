"""Confirmed history appends must be power-loss durable, matching the projection."""

import json
from unittest import mock

from jiuwenswarm.server.runtime.session.session_history import _append_record_unfenced


def test_confirmed_append_fsyncs_and_unconfirmed_does_not(tmp_path) -> None:
    path = tmp_path / "history.jsonl"
    record = {"session_id": "s", "request_id": "r", "role": "assistant",
              "event_type": "chat.final", "content": "answer"}
    with mock.patch("os.fsync") as fsync:
        _append_record_unfenced(path, dict(record), durable=True)
        assert fsync.call_count == 1
        _append_record_unfenced(path, {**record, "request_id": "r2"}, durable=False)
        assert fsync.call_count == 1
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [item["request_id"] for item in lines] == ["r", "r2"]
