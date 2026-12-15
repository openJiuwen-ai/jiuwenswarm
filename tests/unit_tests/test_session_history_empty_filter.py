# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import time
from concurrent.futures import Future

import pytest

from jiuwenswarm.server.runtime.session import session_history


def _wait_history(session_id: str, *, min_count: int = 1):
    deadline = time.time() + 5
    while time.time() < deadline:
        data = session_history.load_history_records(session_id)
        if len(data) >= min_count:
            return data
        time.sleep(0.05)
    return session_history.load_history_records(session_id)


def test_append_history_skips_empty_chat_final_and_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    session_history.append_history_record(
        session_id="s-empty",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.final",
        content="   ",
        timestamp=1.0,
    )
    session_history.append_history_record(
        session_id="s-empty",
        request_id="r2",
        channel_id="web",
        role="assistant",
        event_type="chat.final",
        content="HEARTBEAT_OK",
        timestamp=2.0,
    )
    session_history.append_history_record(
        session_id="heartbeat_abc",
        request_id="r3",
        channel_id="heartbeat",
        role="user",
        content="heartbeat prompt",
        timestamp=3.0,
    )
    session_history.append_history_record(
        session_id="health_check_abc",
        request_id="r-health-check",
        channel_id="__health_check__",
        role="assistant",
        event_type="chat.final",
        content="HEALTH_CHECK_OK",
        timestamp=3.5,
    )
    session_history.append_history_record(
        session_id="s-empty",
        request_id="r4",
        channel_id="web",
        role="assistant",
        event_type="chat.file",
        content="",
        timestamp=4.0,
        extra={"files": [{"path": "/tmp/a.md", "name": "a.md"}]},
    )
    session_history.append_history_record(
        session_id="s-empty",
        request_id="r5",
        channel_id="web",
        role="assistant",
        event_type="chat.final",
        content="hello",
        timestamp=5.0,
    )

    data = _wait_history("s-empty", min_count=2)
    assert [item.get("event_type") for item in data] == ["chat.file", "chat.final"]
    assert data[1]["content"] == "hello"
    assert session_history.load_history_records("heartbeat_abc") == []
    assert session_history.load_history_records("health_check_abc") == []


def test_append_history_limits_user_event_types_to_designer(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    session_history.append_history_record(
        session_id="s-user-events",
        request_id="assistant",
        channel_id="web",
        role="assistant",
        event_type="chat.final",
        content="assistant message",
        timestamp=1.0,
    )
    session_history.append_history_record(
        session_id="s-user-events",
        request_id="designer-user",
        channel_id="web",
        role="user",
        event_type="design.user",
        content="designer message",
        timestamp=2.0,
    )
    session_history.append_history_record(
        session_id="s-user-events",
        request_id="regular-user",
        channel_id="web",
        role="user",
        event_type="chat.custom",
        content="regular message",
        timestamp=3.0,
    )

    data = _wait_history("s-user-events", min_count=3)
    assert [item.get("event_type") for item in data] == [
        "chat.final",
        "design.user",
        None,
    ]


def test_assistant_file_event_is_restored_for_team_history() -> None:
    assert session_history._is_team_relevant(
        {
            "event_type": "chat.file",
            "role": "assistant",
            "files": [
                {
                    "name": "report.xlsx",
                    "download_url": "/file-api/download?token=signed",
                }
            ],
        }
    )


def test_has_persistable_assistant_payload_tool_result_with_tool_call_id():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.tool_result",
        extra={"tool_call_id": "call_abc", "tool_name": "list_files", "result": "ok"},
    ) is True


def test_has_persistable_assistant_payload_tool_result_with_nested_tool_result():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.tool_result",
        extra={"tool_result": {"tool_name": "test", "tool_call_id": "call_abc", "result": "ok"}},
    ) is True


def test_has_persistable_assistant_payload_tool_result_empty_rejected():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.tool_result",
        extra={},
    ) is False


def test_has_persistable_assistant_payload_tool_result_falsy_values_rejected():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.tool_result",
        extra={"tool_call_id": "", "tool_result": None},
    ) is False


def test_has_persistable_assistant_payload_subagent_activity():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.subagent_activity",
        extra={
            "subagent_activity": {
                "subagent_id": "sub-a",
                "task_id": "turn-1",
                "seq": 1,
                "kind": "thinking",
                "summary": "planning",
            }
        },
    ) is True


def test_has_persistable_assistant_payload_subtask_update():
    # Parent-stream roster frames use description/subagent_id without content;
    # dropping them prevents refresh from rediscovering the subagent panel (#4887).
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.subtask_update",
        extra={
            "subagent_id": "web_session_sub_general-purpose_1",
            "parent_session_id": "web_session",
            "description": "Agent A",
            "status": "completed",
        },
    ) is True
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.subtask_update",
        extra={"description": "Agent A"},
    ) is True
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.subtask_update",
        extra={},
    ) is False


def test_list_session_subagent_ids_discovers_on_disk_buckets(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    parent = "web_parent_session"
    sub_a = "web_parent_session_sub_general-purpose_1"
    sub_b = "web_parent_session_sub_general-purpose_2"

    session_history.append_history_record(
        session_id=parent,
        subagent_id=sub_a,
        request_id="roster-a",
        channel_id="subagent",
        role="assistant",
        event_type="chat.subtask_update",
        content="Agent A",
        timestamp=1.0,
        extra={
            "subagent_id": sub_a,
            "parent_session_id": parent,
            "description": "Agent A",
            "status": "completed",
        },
        mode="subagent",
    )
    session_history.append_history_record(
        session_id=parent,
        subagent_id=sub_b,
        request_id="roster-b",
        channel_id="subagent",
        role="assistant",
        event_type="chat.subtask_update",
        content="Agent B",
        timestamp=2.0,
        extra={
            "subagent_id": sub_b,
            "parent_session_id": parent,
            "description": "Agent B",
            "status": "completed",
        },
        mode="subagent",
    )
    session_history.flush_history_writes()

    assert session_history.list_session_subagent_ids(parent) == [sub_a, sub_b]
    assert session_history.list_session_subagent_ids("missing-session") == []


def test_has_persistable_assistant_payload_ask_user_question():
    # 问题澄清对话框载荷在 questions[] 里（无 content），必须落盘才能在刷新后恢复。
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.ask_user_question",
        extra={
            "request_id": "req-1",
            "source": "ask_user_interrupt",
            "questions": [
                {"question": "用哪种方案?", "header": "Question", "options": []},
            ],
        },
    ) is True
    # 空 questions 列表仍应被拒绝（空壳）。
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.ask_user_question",
        extra={"request_id": "req-2", "source": "ask_user_interrupt", "questions": []},
    ) is False
    # 缺少 questions 字段也应被拒绝。
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.ask_user_question",
        extra={"request_id": "req-3", "source": "ask_user_interrupt"},
    ) is False


def test_has_persistable_assistant_payload_ask_user_answer():
    # 问题澄清答案载荷在 answers[] 里（无 content），必须落盘才能在刷新后回显。
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.ask_user_answer",
        extra={
            "request_id": "req-1",
            "source": "ask_user_interrupt",
            "answers": [
                {"question": "用哪种方案?", "selected_options": ["方案A"]},
            ],
        },
    ) is True
    # 空 answers 列表仍应被拒绝（空壳）。
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.ask_user_answer",
        extra={"request_id": "req-2", "source": "ask_user_interrupt", "answers": []},
    ) is False
    # 缺少 answers 字段也应被拒绝。
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.ask_user_answer",
        extra={"request_id": "req-3", "source": "ask_user_interrupt"},
    ) is False


def test_has_persistable_assistant_payload_usage_summary():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.usage_summary",
        extra={
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
            },
            "model": "test-model",
        },
    ) is True


def test_has_persistable_assistant_payload_context_usage_requires_snapshot_fields():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="context.usage",
        extra={"rate": 0},
    ) is False
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="context.usage",
        extra={"context_window": {}, "parts": {}},
    ) is True


def test_append_history_persists_complete_context_usage_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    payload = {
        "event_type": "context.usage",
        "schema_version": "context-usage.v1",
        "phase": "post_call",
        "request_id": "context-request",
        "product_session_id": "s-context-usage",
        "context_window": {"limit_tokens": 2000, "input_tokens": 1000},
        "parts": {"tools": {"category": "tools", "tokens": 136}},
        "kv_cache": {"session": {"weighted_hit_rate": 0.6}},
        "measurement": {"tokenizer": "unicode_codepoints"},
    }
    session_history.append_history_record(
        session_id="s-context-usage",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="context.usage",
        content="",
        timestamp=1.0,
        extra={key: value for key, value in payload.items() if key != "event_type"},
    )

    data = _wait_history("s-context-usage", min_count=1)
    assert len(data) == 1
    assert data[0]["event_type"] == "context.usage"
    assert data[0]["context_window"] == payload["context_window"]
    assert data[0]["parts"] == payload["parts"]
    assert data[0]["kv_cache"] == payload["kv_cache"]
    assert data[0]["measurement"] == payload["measurement"]


def test_append_history_persists_usage_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    session_history.append_history_record(
        session_id="s-usage-summary",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.usage_summary",
        content="",
        timestamp=1.0,
        extra={
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
                "input_cost": 0.01,
                "output_cost": 0.02,
                "total_cost": 0.03,
            },
            "model": "test-model",
        },
    )

    data = _wait_history("s-usage-summary", min_count=1)
    assert len(data) == 1
    assert data[0]["event_type"] == "chat.usage_summary"
    assert data[0]["usage"] == {
        "input_tokens": 100,
        "output_tokens": 20,
        "total_tokens": 120,
        "input_cost": 0.01,
        "output_cost": 0.02,
        "total_cost": 0.03,
    }
    assert data[0]["model"] == "test-model"


def test_has_persistable_assistant_payload_processing_status_still_rejected():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.processing_status",
        extra={"is_processing": True},
    ) is False


def test_has_persistable_assistant_payload_tool_update_still_rejected():
    assert session_history._has_persistable_assistant_payload(
        content_text="",
        event_type="chat.tool_update",
        extra={"tool_call_id": "call_abc", "beam_search": {}},
    ) is False


def test_append_history_persists_tool_result(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    session_history.append_history_record(
        session_id="s-tool-result",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.tool_call",
        content="",
        timestamp=1.0,
        extra={"tool_call": {"name": "list_files", "id": "call_abc", "arguments": "{}"}},
    )
    session_history.append_history_record(
        session_id="s-tool-result",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.tool_result",
        content="",
        timestamp=2.0,
        extra={"tool_call_id": "call_abc", "tool_name": "list_files", "result": "file1.txt", "success": True},
    )
    session_history.append_history_record(
        session_id="s-tool-result",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.final",
        content="Done",
        timestamp=3.0,
    )

    data = _wait_history("s-tool-result", min_count=3)
    event_types = [item.get("event_type") for item in data]
    assert event_types == ["chat.tool_call", "chat.tool_result", "chat.final"]

    tool_result_record = data[1]
    assert tool_result_record["event_type"] == "chat.tool_result"
    assert tool_result_record["tool_call_id"] == "call_abc"
    assert tool_result_record["tool_name"] == "list_files"


def test_subagent_history_mode_does_not_replace_parent_session_mode(
    tmp_path,
    monkeypatch,
):
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    metadata_updates = []
    monkeypatch.setattr(
        session_metadata,
        "update_session_metadata",
        lambda **kwargs: metadata_updates.append(kwargs),
    )

    session_history.append_history_record(
        session_id="parent-session",
        subagent_id="subagent-1",
        request_id="subagent-1:1",
        channel_id="subagent",
        role="assistant",
        event_type="chat.final",
        content="subagent result",
        timestamp=1.0,
        mode="subagent",
    )

    deadline = time.time() + 5
    records = []
    while time.time() < deadline:
        records = session_history.load_history_records(
            "parent-session",
            subagent_id="subagent-1",
        )
        if records:
            break
        time.sleep(0.05)
    assert records[0]["mode"] == "subagent"
    # ``mode`` is a transcript label, never a routing decision: no history
    # write may carry it into session metadata (routing is owned by mode.set).
    assert "mode" not in metadata_updates[0]


def test_team_plan_output_does_not_replace_session_mode(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    metadata_updates = []
    monkeypatch.setattr(
        session_metadata,
        "update_session_metadata",
        lambda **kwargs: metadata_updates.append(kwargs),
    )

    session_history.append_history_record(
        session_id="team-plan-output",
        request_id="plan-turn",
        channel_id="web",
        role="assistant",
        event_type="chat.final",
        content="Plan implementation result",
        timestamp=1.0,
        mode="team.work.plan",
    )

    records = _wait_history("team-plan-output")
    assert records[0]["mode"] == "team.work.plan"
    assert "mode" not in metadata_updates[0]


def test_request_completion_is_persisted_after_prior_history(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    session_history.append_history_record(
        session_id="s-complete",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.final",
        content="Done",
        timestamp=1.0,
    )
    receipt = session_history.enqueue_history_request_completion(
        "s-complete",
        "r1",
        terminal_status="success",
    )
    assert receipt is not None
    receipt.result(timeout=2)

    records = session_history.load_history_records("s-complete")
    assert [record.get("event_type") for record in records] == [
        "chat.final",
        session_history.SESSION_REQUEST_COMPLETED_EVENT,
    ]
    assert records[-1]["status"] == "success"


@pytest.mark.asyncio
async def test_history_receipt_timeout_does_not_cancel_writer_future() -> None:
    receipt: Future[None] = Future()

    with pytest.raises(TimeoutError):
        await session_history.wait_for_history_receipt(receipt, timeout=0.001)

    assert receipt.cancelled() is False
    receipt.set_result(None)


def test_history_worker_ignores_a_cancelled_receipt() -> None:
    receipt: Future[None] = Future()
    receipt.cancel()

    session_history._settle_history_receipt(receipt)


def test_append_history_persists_tool_result_with_nested_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    session_history.append_history_record(
        session_id="s-nested",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.tool_result",
        content="cancelled",
        timestamp=1.0,
        extra={
            "tool_result": {
                "tool_name": "code",
                "tool_call_id": "call_xyz",
                "result": "cancelled",
                "status": "error",
            },
        },
    )

    data = _wait_history("s-nested", min_count=1)
    assert len(data) == 1
    assert data[0]["event_type"] == "chat.tool_result"


def test_append_history_tool_result_empty_payload_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    session_history.append_history_record(
        session_id="s-empty-tr",
        request_id="r1",
        channel_id="web",
        role="assistant",
        event_type="chat.tool_result",
        content="",
        timestamp=1.0,
        extra={},
    )

    import time as _t
    _t.sleep(0.3)
    data = session_history.load_history_records("s-empty-tr")
    assert data == []


def test_append_history_keeps_only_structurally_valid_tool_results(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    records = (
        ("valid-flat", {"tool_call_id": "call-flat", "success": False}),
        (
            "valid-nested",
            {"tool_result": {"tool_call_id": "call-nested", "status": "denied"}},
        ),
        ("missing-id", {"result": "orphan"}),
        ("empty-shell", {"tool_call_id": "call-empty"}),
        ("heuristic-only", {"tool_name": "bash", "status": "denied"}),
    )
    for request_id, extra in records:
        session_history.append_history_record(
            session_id="s-tool-results",
            request_id=request_id,
            channel_id="web",
            role="assistant",
            event_type="chat.tool_result",
            content="",
            timestamp=1.0,
            extra=extra,
        )

    data = _wait_history("s-tool-results", min_count=2)
    assert [item["request_id"] for item in data] == ["valid-flat", "valid-nested"]
    assert data[0]["tool_call_id"] == "call-flat"
    assert data[0]["success"] is False
    assert data[1]["tool_result"]["tool_call_id"] == "call-nested"
    assert data[1]["tool_result"]["status"] == "denied"


def test_tool_result_content_does_not_bypass_structural_validation() -> None:
    assert session_history._has_persistable_assistant_payload(
        content_text="orphan result",
        event_type="chat.tool_result",
        extra={},
    ) is False


@pytest.mark.parametrize(
    "extra",
    (
        {"tool_call_id": "call-flat", "success": False},
        {"tool_call_id": "call-flat", "result": ""},
        {"tool_result": {"tool_call_id": "call-nested", "error": None}},
        {
            "tool_call_id": "call-shared",
            "tool_result": {
                "tool_call_id": "call-shared",
                "status": "denied",
            },
        },
    ),
)
def test_structurally_valid_tool_result_keeps_falsy_terminal_values(
    extra: dict,
) -> None:
    assert session_history._is_structurally_valid_tool_result(extra) is True


@pytest.mark.parametrize(
    "extra",
    (
        {"tool_call_id": 123, "result": "done"},
        {"tool_call_id": " ", "result": "done"},
        {"tool_result": {"tool_call_id": None, "result": "done"}},
        {
            "tool_call_id": "call-a",
            "tool_result": {"tool_call_id": "call-b", "result": "done"},
        },
        {"tool_call_id": "call-a", "tool_result": {"result": "done"}},
        {"result": "done", "tool_result": {"tool_call_id": "call-b"}},
        {"tool_call_id": "call-a", "tool_result": "done"},
        {"tool_call_id": "call-a", "result": "done", "tool_result": {}},
        {
            "tool_call_id": "call-a",
            "result": "done",
            "tool_result": {"tool_call_id": "call-a"},
        },
    ),
)
def test_structurally_invalid_tool_result_is_rejected(extra: dict) -> None:
    assert session_history._is_structurally_valid_tool_result(extra) is False
