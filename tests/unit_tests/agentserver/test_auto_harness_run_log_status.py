# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression tests for reverse-reading key events from auto-harness run logs."""

import json
from pathlib import Path

from jiuwenswarm.agents.harness.common.auto_harness.run_log_status import (
    read_key_events_reverse,
    summarize_progress_from_key_events,
)


def _write_log(path: Path, entries: list[dict[str, object]]) -> None:
    path.write_text("\n".join(json.dumps(entry) for entry in entries), encoding="utf-8")


def test_first_line_is_not_dropped(tmp_path: Path) -> None:
    log_path = tmp_path / "run.log"
    _write_log(
        log_path,
        [
            {"event_type": "harness.stage_result", "stage": "assess", "status": "failed", "error": "boom"},
            {"event_type": "harness.session_finished", "error": "boom"},
        ],
    )

    events = read_key_events_reverse(log_path, 20)

    assert [event["event_type"] for event in events] == [
        "harness.session_finished",
        "harness.stage_result",
    ]
    summary = summarize_progress_from_key_events(events)
    assert summary["failed_stage"] == "assess"


def test_single_line_log_is_parsed(tmp_path: Path) -> None:
    log_path = tmp_path / "single.log"
    _write_log(
        log_path,
        [{"event_type": "harness.stage_result", "stage": "verify", "status": "failed"}],
    )

    events = read_key_events_reverse(log_path, 20)

    assert len(events) == 1
    assert events[0]["stage"] == "verify"


def test_reverse_read_preserves_utf8_across_chunk_boundaries(tmp_path: Path) -> None:
    log_path = tmp_path / "run.log"
    failed = {"event_type": "harness.stage_result", "stage": "verify", "status": "failed"}
    finished = {"event_type": "harness.session_finished", "error": "验证失败"}
    # The last block contains the terminal event. The preceding block starts
    # inside a UTF-8 character, before the reader reaches the failed stage.
    suffix = '"}\n' + json.dumps(finished, ensure_ascii=False)
    padding = "x" * (2 * 4096 - len(suffix.encode("utf-8")) - 2)
    message = '{"event_type":"harness.message","content":"中' + padding + suffix
    log_path.write_bytes((json.dumps(failed) + "\n" + message).encode("utf-8"))

    events = read_key_events_reverse(log_path)

    assert events == [finished, failed]
    assert summarize_progress_from_key_events(events)["failed_stage"] == "verify"


def test_reverse_read_stops_at_limit_within_one_block(tmp_path: Path) -> None:
    log_path = tmp_path / "run.log"
    entries = [{"event_type": "harness.stage_result", "stage": str(n)} for n in range(5)]
    _write_log(log_path, entries)

    assert read_key_events_reverse(log_path, max_events=2) == entries[-2:][::-1]
    assert read_key_events_reverse(log_path, max_events=0) == []


def test_reverse_read_skips_incomplete_utf8_tail(tmp_path: Path) -> None:
    log_path = tmp_path / "run.log"
    event = {"event_type": "harness.stage_result", "stage": "verify", "status": "failed"}
    log_path.write_bytes(json.dumps(event).encode("utf-8") + b'\r\n{"error":"\xe4\xb8')

    assert read_key_events_reverse(log_path) == [event]
