# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.session import session_history


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f"{json.dumps(record, ensure_ascii=False)}\n" for record in records),
        encoding="utf-8",
    )


def _all_records(record: dict) -> bool:
    return True


def test_cursor_reads_snapshot_newest_first_without_rescanning_file(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_large"
    records = [
        {"id": f"r-{index}", "role": "user", "content": "内容" * 800}
        for index in range(120)
    ]
    path = tmp_path / session_id / "history.jsonl"
    _write_jsonl(path, records)
    file_size = path.stat().st_size

    cursor = None
    restored: list[str] = []
    total_scanned = 0
    while True:
        page = session_history.read_history_cursor_page(
            session_id,
            cursor=cursor,
            limit=17,
            is_restorable=_all_records,
            read_block_bytes=4096,
        )
        restored.extend(record["id"] for record in page["messages"])
        total_scanned += page["scanned_bytes"]
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break

    assert restored == [f"r-{index}" for index in reversed(range(120))]
    # 每批为了精确判断 has_more 会重读一条 lookahead 记录；其余字节只扫一次。
    max_record_bytes = max(
        len((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        for record in records
    )
    batch_count = (len(records) + 16) // 17
    assert total_scanned <= file_size + batch_count * (max_record_bytes + 4096)


def test_cursor_snapshot_excludes_appends_and_retry_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_append"
    path = tmp_path / session_id / "history.jsonl"
    _write_jsonl(
        path,
        [{"id": f"r-{index}", "role": "user", "content": str(index)} for index in range(6)],
    )

    first = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=2,
        is_restorable=_all_records,
    )
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": "new", "role": "user", "content": "new"}) + "\n")

    second = session_history.read_history_cursor_page(
        session_id,
        cursor=first["next_cursor"],
        limit=2,
        is_restorable=_all_records,
    )
    repeated = session_history.read_history_cursor_page(
        session_id,
        cursor=first["next_cursor"],
        limit=2,
        is_restorable=_all_records,
    )

    assert [record["id"] for record in first["messages"]] == ["r-5", "r-4"]
    assert second == repeated
    assert [record["id"] for record in second["messages"]] == ["r-3", "r-2"]
    assert all(record["id"] != "new" for record in second["messages"])


def test_cursor_skips_non_restorable_records_without_losing_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_filter"
    path = tmp_path / session_id / "history.jsonl"
    _write_jsonl(
        path,
        [
            {"id": "keep-1", "keep": True},
            {"id": "skip-1", "keep": False},
            {"id": "skip-2", "keep": False},
            {"id": "keep-2", "keep": True},
            {"id": "skip-3", "keep": False},
            {"id": "keep-3", "keep": True},
        ],
    )
    def predicate(record: dict) -> bool:
        return record.get("keep") is True

    first = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=2,
        is_restorable=predicate,
    )
    second = session_history.read_history_cursor_page(
        session_id,
        cursor=first["next_cursor"],
        limit=2,
        is_restorable=predicate,
    )

    # This predicate rejects the synthetic plain user probe row, so alignment
    # is skipped and the page breaks at the ordinary limit (probe outcome only
    # disables alignment; which rows a page returns is unchanged).
    assert [record["id"] for record in first["messages"]] == ["keep-3", "keep-2"]
    assert first["has_more"] is True
    assert [record["id"] for record in second["messages"]] == ["keep-1"]
    assert second["has_more"] is False
    assert second["next_cursor"] is None


def test_cursor_detects_atomic_rewrite(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_rewrite"
    path = tmp_path / session_id / "history.jsonl"
    _write_jsonl(
        path,
        [{"id": f"r-{index}", "role": "user", "content": str(index)} for index in range(4)],
    )
    first = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=1,
        is_restorable=_all_records,
    )

    session_history.write_history_records(session_id, [{"id": "replacement"}])

    with pytest.raises(session_history.HistorySnapshotChanged):
        session_history.read_history_cursor_page(
            session_id,
            cursor=first["next_cursor"],
            limit=1,
            is_restorable=_all_records,
        )


def test_cursor_handles_utf8_and_one_record_larger_than_block(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_utf8"
    path = tmp_path / session_id / "history.jsonl"
    huge = "汉字🙂" * 100_000
    _write_jsonl(
        path,
        [
            {"id": "first", "role": "user", "content": "开始"},
            {"id": "huge", "role": "assistant", "event_type": "chat.final", "content": huge},
        ],
    )

    page = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=2,
        is_restorable=_all_records,
        read_block_bytes=1024,
    )

    assert [record["id"] for record in page["messages"]] == ["huge", "first"]
    assert page["messages"][0]["content"] == huge


def test_cursor_aligns_page_to_turn_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_turn_align"
    path = tmp_path / session_id / "history.jsonl"
    # Newest turn has 4 assistant rows; limit=2 would cut it in the middle
    # and the frontend「任务用时」would be computed from a truncated span.
    _write_jsonl(
        path,
        [
            {"id": "u-old", "role": "user", "content": "old question"},
            {"id": "a-old", "role": "assistant", "event_type": "chat.final", "content": "old answer"},
            {"id": "u-new", "role": "user", "content": "new question"},
            {"id": "a-1", "role": "assistant", "event_type": "chat.tool_call", "content": "t1"},
            {"id": "a-2", "role": "assistant", "event_type": "chat.tool_result", "content": "r1"},
            {"id": "a-3", "role": "assistant", "event_type": "chat.reasoning", "content": "think"},
            {"id": "a-4", "role": "assistant", "event_type": "chat.final", "content": "answer"},
        ],
    )

    first = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=2,
        is_restorable=_all_records,
        align_turn_boundaries=True,
    )
    second = session_history.read_history_cursor_page(
        session_id,
        cursor=first["next_cursor"],
        limit=2,
        is_restorable=_all_records,
        align_turn_boundaries=True,
    )

    # The boundary turn is absorbed whole: its user opener joins page 1, so
    # the turn span (and the displayed duration) is complete before any
    # older batch is revealed.
    assert [record["id"] for record in first["messages"]] == [
        "a-4", "a-3", "a-2", "a-1", "u-new",
    ]
    assert first["has_more"] is True
    assert [record["id"] for record in second["messages"]] == ["a-old", "u-old"]
    assert second["has_more"] is False
    assert second["next_cursor"] is None


def test_cursor_alignment_ignores_supplemental_user_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_turn_align_supplement"
    path = tmp_path / session_id / "history.jsonl"
    # A steering supplement is part of the running turn, not a turn opener:
    # alignment must keep absorbing past it until the real opener joins.
    _write_jsonl(
        path,
        [
            {"id": "u-old", "role": "user", "content": "old question"},
            {"id": "u-new", "role": "user", "content": "new question"},
            {"id": "u-steer", "role": "user", "content": "more detail",
             "supplemental_input": {"execution_id": "e", "stream_offset": 0}},
            {"id": "a-1", "role": "assistant", "event_type": "chat.reasoning", "content": "think"},
            {"id": "a-2", "role": "assistant", "event_type": "chat.final", "content": "answer"},
        ],
    )

    first = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=2,
        is_restorable=_all_records,
        align_turn_boundaries=True,
    )

    assert [record["id"] for record in first["messages"]] == [
        "a-2", "a-1", "u-steer", "u-new",
    ]
    assert first["has_more"] is True


def test_cursor_alignment_stops_at_absorb_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_turn_align_budget"
    path = tmp_path / session_id / "history.jsonl"
    # One pathological turn far beyond the absorb budget: alignment gives up
    # and the page breaks at the ordinary limit, pagination stays lossless.
    rows: list[dict] = [{"id": "u-1", "role": "user", "content": "q"}]
    rows.extend(
        {"id": f"a-{index}", "role": "assistant", "event_type": "chat.tool_call", "content": "t"}
        for index in range(session_history._HISTORY_TURN_ALIGN_MAX_RECORDS + 10)
    )
    _write_jsonl(path, rows)

    limit = 10
    seen: list[str] = []
    cursor = None
    while True:
        page = session_history.read_history_cursor_page(
            session_id,
            cursor=cursor,
            limit=limit,
            is_restorable=_all_records,
            align_turn_boundaries=True,
        )
        seen.extend(record["id"] for record in page["messages"])
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break

    assert len(seen) == len(set(seen)), "分页不得重复或丢失记录"
    assert set(seen) == {row["id"] for row in rows}
    assert seen[0] == f"a-{len(rows) - 2}", "最旧方向最后读到 user 开场行"


def test_cursor_alignment_opt_in_only_default_off(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_align_default_off"
    path = tmp_path / session_id / "history.jsonl"
    # Same shape as session messaging read_session: user+assistant rows, no
    # explicit opt-in. Plain limit pagination must be unchanged — the absorb
    # scan is reserved for interactive history replay.
    _write_jsonl(
        path,
        [
            {"id": "u-old", "role": "user", "content": "old question"},
            {"id": "u-new", "role": "user", "content": "new question"},
            {"id": "a-1", "role": "assistant", "event_type": "chat.reasoning", "content": "think"},
            {"id": "a-2", "role": "assistant", "event_type": "chat.final", "content": "answer"},
        ],
    )

    def user_or_assistant(record: dict) -> bool:
        return record.get("role") in {"user", "assistant"}

    first = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=2,
        is_restorable=user_or_assistant,
    )
    second = session_history.read_history_cursor_page(
        session_id,
        cursor=first["next_cursor"],
        limit=2,
        is_restorable=user_or_assistant,
    )

    assert [record["id"] for record in first["messages"]] == ["a-2", "a-1"]
    assert first["has_more"] is True
    assert [record["id"] for record in second["messages"]] == ["u-new", "u-old"]
    assert second["has_more"] is False


def test_cursor_alignment_skipped_for_user_rejecting_predicate(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_align_probe"
    path = tmp_path / session_id / "history.jsonl"
    # Same shape as the final-answer reader (session_message_service):
    # a predicate that structurally rejects user rows can never close the
    # boundary turn. Alignment must be skipped instead of burning the absorb
    # budget on every page while holding FILE_LOCK.
    rows: list[dict] = [{"id": "u-1", "role": "user", "content": "q"}]
    rows.extend(
        {"id": f"f-{index}", "role": "assistant", "event_type": "chat.final", "content": f"a{index}"}
        for index in range(30)
    )
    _write_jsonl(path, rows)

    def final_only(record: dict) -> bool:
        return (
            record.get("role") == "assistant"
            and record.get("event_type") == "chat.final"
            and bool(str(record.get("content") or "").strip())
        )

    first = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=5,
        is_restorable=final_only,
        align_turn_boundaries=True,
    )

    # No alignment: the page stops at the plain limit, extra rows are left
    # for the next page instead of being absorbed.
    assert [record["id"] for record in first["messages"]] == [
        f"f-{index}" for index in reversed(range(25, 30))
    ]
    assert first["has_more"] is True


def test_cursor_alignment_stops_at_bytes_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "cursor_align_bytes_budget"
    path = tmp_path / session_id / "history.jsonl"
    # A boundary turn whose opener is unrestorable for this predicate (the
    # user row is filtered out): alignment scans past the limit but must
    # stop within one read block of extra bytes and break the page normally.
    rows: list[dict] = [{"id": "u-1", "role": "user", "content": "q"}]
    rows.extend(
        {"id": f"a-{index}", "role": "assistant", "event_type": "chat.tool_call",
         "content": "x" * 200}
        for index in range(40)
    )
    _write_jsonl(path, rows)

    def assistant_only(record: dict) -> bool:
        return record.get("role") == "assistant"

    limit = 2
    block = 2048
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        page = session_history.read_history_cursor_page(
            session_id,
            cursor=cursor,
            limit=limit,
            is_restorable=assistant_only,
            read_block_bytes=block,
            align_turn_boundaries=True,
        )
        seen.extend(record["id"] for record in page["messages"])
        pages += 1
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break

    assert len(seen) == len(set(seen)), "分页不得重复或丢失记录"
    assert set(seen) == {row["id"] for row in rows if row["role"] == "assistant"}
    # The record-count budget (limit + 500) alone would absorb the whole
    # file in one page; the bytes budget must keep pages small.
    assert pages > 1, "字节预算必须生效：不得一页吸收整份文件"


def test_cursor_migrates_legacy_json_once(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.delenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", raising=False)
    session_id = "cursor_legacy"
    legacy = tmp_path / session_id / "history.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(
        json.dumps([{"id": "legacy", "role": "user", "content": "ok"}]),
        encoding="utf-8",
    )

    page = session_history.read_history_cursor_page(
        session_id,
        cursor=None,
        limit=50,
        is_restorable=_all_records,
    )

    assert [record["id"] for record in page["messages"]] == ["legacy"]
    assert (legacy.parent / "history.jsonl").exists()
