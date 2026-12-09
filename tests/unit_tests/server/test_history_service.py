# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.server.control.history_service import (
    InvalidHistoryCursor,
    load_history_query,
)
from jiuwenswarm.server.runtime.session import session_history


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f"{json.dumps(record, ensure_ascii=False)}\n" for record in records),
        encoding="utf-8",
    )


def test_load_history_query_cursor_null_returns_messages(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "web_1a0ae5020cb_b84cd20ac835"
    _write_jsonl(
        tmp_path / session_id / "history.jsonl",
        [{"id": "m1", "role": "user", "content": "hello"}],
    )

    data = load_history_query(
        {"session_id": session_id, "cursor": None, "limit": 50}
    )

    assert data is not None
    assert data["messages"][0]["content"] == "hello"
    assert data["has_more"] is False
    assert data.get("snapshot_id")


def test_load_history_query_blank_cursor_is_rejected(tmp_path, monkeypatch):
    """Empty-string cursor is not coerced; callers must omit cursor or pass null."""
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "web_blank_cursor_sid"
    _write_jsonl(
        tmp_path / session_id / "history.jsonl",
        [{"id": "m1", "role": "user", "content": "restore"}],
    )

    with pytest.raises(InvalidHistoryCursor, match="non-empty string"):
        load_history_query({"session_id": session_id, "cursor": "", "limit": 50})


@pytest.mark.parametrize("paging", [{"cursor": None}, {"page_idx": 1}])
def test_history_does_not_replay_plugin_approval_as_clarification(tmp_path, monkeypatch, paging):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "web_scope_approval"
    path = tmp_path / session_id / "history.jsonl"
    question = {"role": "assistant", "event_type": "chat.ask_user_question"}
    records = [
        {**question, "id": record_id, "source": source, "questions": [{"header": header, "history_replay": record_id != "plugin"}]}
        for record_id, source, header in (
            ("plugin", "confirm_interrupt", "操作确认: extension_agent"),
            ("shell", "confirm_interrupt", "操作确认: bash"),
            ("plan", "confirm_interrupt", "Exit Plan and Execute"),
            ("clarification", "ask_user_interrupt", "操作确认: extension_agent"),
        )
    ]
    _write_jsonl(path, records)

    data = load_history_query({"session_id": session_id, **paging})

    assert {item["id"] for item in data["messages"]} == {"shell", "plan", "clarification"}
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0]) == records[0]


def test_load_history_query_without_page_idx_or_cursor_returns_none():
    assert load_history_query({"session_id": "web_missing"}) is None


def test_plugin_cancellation_is_available_from_parent_history(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "web_scope_cancelled"
    payload = {
        "parent_session_id": session_id,
        "subagent_id": f"{session_id}_sub_plugin_agent",
        "subagent_type": "extension_agent",
        "description": "extension_agent",
        "updated_at": 1000,
        "status": "idle",
        "turn_outcome": "cancelled",
        "revision": 2,
    }

    assert session_history.persist_subagent_cancellation_in_parent_history(payload)

    data = load_history_query({"session_id": session_id, "cursor": None})
    assert len(data["messages"]) == 1
    assert data["messages"][0]["event_type"] == "chat.subtask_update"
    assert data["messages"][0]["timestamp"] == 1.0
    assert data["messages"][0]["turn_outcome"] == "cancelled"


def test_load_history_query_rejects_non_string_cursor():
    with pytest.raises(InvalidHistoryCursor, match="null or a string"):
        load_history_query({"session_id": "web_abc", "cursor": 123, "limit": 50})
