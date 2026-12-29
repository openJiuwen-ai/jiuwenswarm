from jiuwenswarm.server.wire_truncate import (
    _HISTORY_COLLAPSE_KEEP_KEYS,
    _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES,
)


def test_subagent_roster_updates_are_restorable_history_events() -> None:
    assert "chat.subtask_update" in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES


def test_agent_identity_survives_oversized_history_collapse() -> None:
    assert "agent_template_name" in _HISTORY_COLLAPSE_KEEP_KEYS


def test_context_usage_is_restorable_history_event() -> None:
    assert "context.usage" in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES


def test_ask_user_question_is_restorable_history_event() -> None:
    # 问题澄清对话框刷新后需从历史恢复，event_type 必须在后端白名单里放行。
    assert "chat.ask_user_question" in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES


def test_ask_user_answer_is_restorable_history_event() -> None:
    # 问题澄清答案刷新后需从历史恢复回显，event_type 必须在后端白名单里放行。
    assert "chat.ask_user_answer" in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES


def test_team_quota_notice_is_restorable_history_event() -> None:
    # 人数上限拒绝只在当场弹出。落盘后必须放行，刷新才能把同一句提示读回来。
    # 其它 chat.notice 仍不进可恢复历史。
    from jiuwenswarm.server.wire_truncate import history_assistant_event_is_restorable

    assert "chat.notice" not in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES
    assert history_assistant_event_is_restorable(
        {"event_type": "chat.notice", "notice_type": "team_quota"}
    )
    assert history_assistant_event_is_restorable(
        {"event_type": "chat.notice", "notice_type": "requested_team_size"}
    )
    assert history_assistant_event_is_restorable(
        {"event_type": "chat.notice", "notice_type": "team_teammate_quota"}
    )
    assert history_assistant_event_is_restorable(
        {"event_type": "chat.notice", "notice_type": "team_predefined_size"}
    )
    assert not history_assistant_event_is_restorable(
        {"event_type": "chat.notice", "notice_type": "image_tool_fallback"}
    )


def test_chat_error_is_restorable_history_event() -> None:
    # chat.error 落盘后（interface.py:4040）刷新/恢复会话时需从历史恢复展示，
    # event_type 必须在后端白名单里放行，否则 read_history_cursor_page 在
    # _is_restorable_history_record 处丢弃，前端收不到。
    assert "chat.error" in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES


def _plan_approval_record(plan: str) -> dict:
    """chat.ask_user_question 的 history 行是扁平的：字段直接在 record 顶层。"""
    return {
        "id": "rec-plan",
        "role": "assistant",
        "event_type": "chat.ask_user_question",
        "request_id": "call-plan-1",
        "source": "confirm_interrupt",
        "timestamp": 1794881929473,
        "content": "",
        "plan_approval_kind": "plan_approval",
        "plan_content": plan,
        "plan_language": "cn",
        "questions": [{"question": "**计划审批**", "options": [{"label": "执行", "value": "plan_execute"}]}],
    }


def test_long_plan_approval_body_reaches_the_client_in_ordered_parts() -> None:
    from jiuwenswarm.server.wire_truncate import (
        _HISTORY_WIRE_STRING_LIMIT,
        _sanitize_history_record_for_wire,
    )

    plan = "# 冒泡排序实现计划\n\n" + "".join(
        f"- 第{i}条实现细节说明文本\n" for i in range(1, 2000)
    ) + "\n## 测试用例\n- 新增5条测试用例"
    assert len(plan.encode("utf-8")) > _HISTORY_WIRE_STRING_LIMIT

    wire = _sanitize_history_record_for_wire(_plan_approval_record(plan))

    parts = wire["plan_content_parts"]
    assert len(parts) > 1
    assert all(len(part.encode("utf-8")) <= _HISTORY_WIRE_STRING_LIMIT for part in parts)
    assert "".join(parts) == plan
    assert wire["plan_content"] == ""


def test_short_plan_approval_body_stays_inline_on_the_history_wire() -> None:
    from jiuwenswarm.server.wire_truncate import _sanitize_history_record_for_wire

    plan = "# 计划\n- 新增5条测试用例"
    wire = _sanitize_history_record_for_wire(_plan_approval_record(plan))
    assert wire["plan_content"] == plan
    assert "plan_content_parts" not in wire


def test_final_plan_body_keeps_the_revised_tail_after_long_plan_approval() -> None:
    from jiuwenswarm.server.wire_truncate import _sanitize_history_record_for_wire

    first = "# 冒泡排序实现计划\n\n" + "".join(f"- 第{i}条实现细节说明文本\n" for i in range(1, 2000))
    revised = first + "\n## 测试用例\n- 新增5条测试用例"
    wire = _sanitize_history_record_for_wire(_plan_approval_record(revised))
    assert "\n## 测试用例\n- 新增5条测试用例" in "".join(wire["plan_content_parts"])


def test_plan_approval_body_far_above_the_record_budget_is_not_truncated() -> None:
    """超过普通单条 record 预算（64KB）的计划正文仍整篇下发，不折叠也不截断。"""
    from jiuwenswarm.server.wire_truncate import (
        _HISTORY_WIRE_RECORD_MAX_BYTES,
        _json_wire_size,
        _sanitize_history_record_for_wire,
    )

    first = "# 冒泡排序实现计划\n\n" + "".join(
        f"- 第{i}条实现细节说明文本\n" for i in range(1, 30000)
    )
    revised = first + "\n## 测试用例\n- 新增5条测试用例"
    assert len(revised.encode("utf-8")) > _HISTORY_WIRE_RECORD_MAX_BYTES * 4

    wire = _sanitize_history_record_for_wire(_plan_approval_record(revised))

    parts = wire["plan_content_parts"]
    assert "".join(parts) == revised
    assert _json_wire_size(wire) > _HISTORY_WIRE_RECORD_MAX_BYTES
    assert wire.get("truncated") is None
