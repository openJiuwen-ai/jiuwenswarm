# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Internal session filtering for dreaming sweeper and situation report.

Covers:
- _is_internal_session_dir / _is_internal_session_metadata helpers
- Sweeper.scan_new_sessions() skips heartbeat/prewarm/diagnosis internal dirs
- situation_report._scan_sessions() skips internal dirs and __prewarm__ channel sessions
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from jiuwenswarm.server.runtime.session.session_metadata import (
    _is_internal_session_dir,
    _is_internal_session_metadata,
)


def _touch_old(path: Path, days: int = 10) -> None:
    old = time.time() - days * 86400
    os.utime(path, (old, old))


def _write_history(session_dir: Path, rounds: int = 4) -> None:
    history: list[dict] = []
    for i in range(rounds):
        history.append({"role": "user", "content": f"question {i}"})
        history.append({"role": "assistant", "content": f"answer {i}"})
    (session_dir / "history.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in history) + "\n",
        encoding="utf-8",
    )


def _write_metadata(session_dir: Path, *, channel_id: str = "web") -> None:
    (session_dir / "metadata.json").write_text(
        json.dumps({"mode": "agent", "last_message_at": time.time(), "channel_id": channel_id}),
        encoding="utf-8",
    )


def test_internal_session_dir_classification() -> None:
    for sid in (
        "heartbeat_123",
        "__prewarm__abc",
        "__prewarm___session",
        "diagnosis_20260101",
        ".prewarm",
    ):
        assert _is_internal_session_dir(sid) is True, sid
    for sid in ("user_session", "prewarm_notes"):
        assert _is_internal_session_dir(sid) is False, sid


def test_internal_session_metadata_classification() -> None:
    assert _is_internal_session_metadata({"channel_id": "__prewarm__"}) is True
    assert _is_internal_session_metadata({"channel_id": "web"}) is False
    assert _is_internal_session_metadata({}) is False
    assert _is_internal_session_metadata(None) is False
    assert _is_internal_session_metadata("not-a-dict") is False


def test_sweeper_skips_internal_session_dirs(tmp_path: Path) -> None:
    from jiuwenswarm.agents.harness.common.memory.dreaming.sweeper import Sweeper

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    internal_names = ("heartbeat_1", "__prewarm__abc", "__prewarm___session", "diagnosis_1")
    for name in (*internal_names, "user_ok"):
        d = sessions / name
        d.mkdir()
        _write_metadata(d)
        _write_history(d)
        # Older than the new-session count bypass so the sweep actually runs.
        _touch_old(d)

    sweeper = Sweeper(str(sessions), str(tmp_path / "out"), mode="agent", language="en")
    results = sweeper.scan_new_sessions()
    returned_ids = {item["session_id"] for item in results if "session_id" in item}
    assert returned_ids == {"user_ok"}
    assert set(sweeper.scanned_sessions).isdisjoint(internal_names)


def test_situation_report_skips_internal_dirs_and_prewarm_channel(monkeypatch, tmp_path: Path) -> None:
    from jiuwenswarm.agents.harness.common.recommendation import situation_report as sr
    from jiuwenswarm.server.runtime.session import session_history

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    session_names = (
        "heartbeat_1",
        "__prewarm__abc",
        "__prewarm___session",
        "diagnosis_1",
        "user_prewarm_like",
        "user_ok",
    )
    for name in session_names:
        d = sessions / name
        d.mkdir()
        (d / "metadata.json").write_text(
            json.dumps({"mode": "agent", "last_message_at": time.time(), "channel_id": "web"}),
            encoding="utf-8",
        )

    # Session id that looks user-created but carries the internal prewarm channel.
    (sessions / "user_prewarm_like" / "metadata.json").write_text(
        json.dumps({"mode": "agent", "last_message_at": time.time(), "channel_id": "__prewarm__"}),
        encoding="utf-8",
    )

    history_file = tmp_path / "history.jsonl"
    history_file.write_text("", encoding="utf-8")

    monkeypatch.setattr(sr, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_history, "get_read_history_path", lambda *_a, **_k: history_file)

    seen: list[str] = []

    def fake_get_metadata(session_id, enable_writeback=False):  # noqa: ARG001
        seen.append(session_id)
        channel = "__prewarm__" if session_id == "user_prewarm_like" else "web"
        return {"mode": "agent", "last_message_at": time.time(), "channel_id": channel}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        fake_get_metadata,
    )

    result = sr._scan_sessions(max_sessions=10, max_rounds=5, mode_prefix=None)
    assert [item.session_id for item in result] == ["user_ok"]
    assert sorted(seen) == ["user_ok", "user_prewarm_like"]
