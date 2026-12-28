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
