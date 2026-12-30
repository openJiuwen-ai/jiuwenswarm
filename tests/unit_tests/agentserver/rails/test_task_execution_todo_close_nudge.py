# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall
from openjiuwen.core.single_agent.rail.base import ToolCallInputs

from jiuwenswarm.agents.harness.common.rails.sensitive_text_recovery_rail import (
    ROLLBACK_COUNT_EXTRA_KEY,
)
from jiuwenswarm.agents.harness.common.rails.skill_protocol_prompt_rail import (
    _build_skill_protocol_section_text,
)
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    JiuSwarmStreamEventRail,
)
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    TODO_CLOSE_NUDGE_ID_PREFIX,
    TODO_CLOSE_NUDGE_TOOL_NAME,
    TaskExecutionContext,
    TaskExecutionRail,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import was_skipped


class _FakeSession:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.payloads: list[dict] = []

    def get_session_id(self) -> str:
        return "sess-1"

    async def write_stream(self, schema: object) -> None:
        self.events.append(str(getattr(schema, "type", "")))
        self.payloads.append(dict(getattr(schema, "payload", None) or {}))


def _rail_with_open_task() -> TaskExecutionRail:
    rail = TaskExecutionRail()
    rail._todo_map = {
        "env": {
            "id": "env",
            "content": "环境预检",
            "status": "in_progress",
        },
        "source": {
            "id": "source",
            "content": "清点源文件",
            "status": "pending",
        },
    }
    rail._todo_started.add("env")
    rail._active_tasks["todo:env"] = TaskExecutionContext(
        task_id="todo:env",
        task_content="环境预检",
        task_index=0,
        total_tasks=2,
        parent_request_id="",
        start_time=0.0,
        source="todo",
    )
    return rail


def _text_ctx(content: str, tool_calls: list | None = None) -> SimpleNamespace:
    response = AssistantMessage(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(
        session=_FakeSession(),
        inputs=SimpleNamespace(response=response),
        extra={},
    )


@pytest.mark.asyncio
async def test_text_only_ending_attaches_one_todo_close_nudge() -> None:
    rail = _rail_with_open_task()
    ctx = _text_ctx("流程在此暂停，请上传源文件。")

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    calls = ctx.inputs.response.tool_calls
    assert len(calls) == 1
    assert calls[0].name == TODO_CLOSE_NUDGE_TOOL_NAME
    assert str(calls[0].id).startswith(TODO_CLOSE_NUDGE_ID_PREFIX)
    assert ctx.inputs.response.content == ""
    assert rail._todo_close_nudge_used is True
    assert ctx.session.events == ["todo_close_hold", "todo_close_drop"]
    assert rail._todo_close_hold_pending is False

    await rail.after_model_call(ctx)
    assert len(ctx.inputs.response.tool_calls) == 1

    ctx.session.events.clear()
    follow = _text_ctx("补刀已经用过，这段应该直接流式发出。")
    follow.session = ctx.session
    await rail.before_model_call(follow)
    assert ctx.session.events == []


@pytest.mark.asyncio
async def test_truncated_text_does_not_attach_nudge() -> None:
    rail = _rail_with_open_task()
    ctx = _text_ctx("正文被截断")
    ctx.inputs.response.finish_reason = "length"

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == []
    assert ctx.inputs.response.content == "正文被截断"
    assert rail._todo_close_nudge_used is False
    assert ctx.session.events == ["todo_close_hold", "todo_close_release"]


@pytest.mark.asyncio
async def test_rollback_closing_reply_does_not_attach_nudge() -> None:
    """回退收尾说明不是任务结果:有待办未完成属预期,正文保留,待办状态不动。"""
    rail = _rail_with_open_task()
    ctx = _text_ctx("刚才的请求被内容安全审核拦截，未能处理。")
    ctx.extra[ROLLBACK_COUNT_EXTRA_KEY] = 1

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == []
    assert ctx.inputs.response.content == "刚才的请求被内容安全审核拦截，未能处理。"
    assert rail._todo_close_nudge_used is False
    assert ctx.session.events == ["todo_close_hold", "todo_close_release"]
    assert rail._todo_map["env"]["status"] == "in_progress"


@pytest.mark.asyncio
async def test_close_started_tasks_as_skipped_only_emits_frontend_events() -> None:
    """关闭任务段只发界面事件:进行中的待办标为跳过,待办文件与状态不变。"""
    rail = _rail_with_open_task()
    session = _FakeSession()

    await rail.close_started_tasks_as_skipped(session)

    assert session.events == ["task.complete"]
    assert session.payloads[0]["task_id"] == "todo:env"
    assert session.payloads[0]["status"] == "skipped"
    assert rail._todo_map["env"]["status"] == "in_progress"


@pytest.mark.asyncio
async def test_last_react_iteration_does_not_attach_nudge() -> None:
    rail = _rail_with_open_task()
    rail._deep_agent = SimpleNamespace(
        _react_agent=SimpleNamespace(
            _config=SimpleNamespace(max_iterations=15),
        ),
    )
    ctx = _text_ctx("最后一轮正文")
    ctx.inputs.react_iteration = 15

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == []
    assert rail._todo_close_nudge_used is False
    assert ctx.session.events == []


@pytest.mark.asyncio
async def test_task_loop_last_iteration_uses_hard_limit() -> None:
    """task loop 下 max_iterations 被覆盖为 sys.maxsize，最后一轮应按 hard limit 判定。"""
    rail = _rail_with_open_task()
    rail._deep_agent = SimpleNamespace(
        _react_agent=SimpleNamespace(
            _config=SimpleNamespace(
                max_iterations=sys.maxsize,
                max_iterations_hard_limit=1000,
            ),
        ),
    )
    ctx = _text_ctx("最后一轮正文")
    ctx.inputs.react_iteration = 1000

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == []
    assert rail._todo_close_nudge_used is False
    assert ctx.session.events == []


@pytest.mark.asyncio
async def test_text_only_ending_keeps_real_tool_calls() -> None:
    rail = _rail_with_open_task()
    existing = ToolCall(
        id="call-1", type="function", name="todo_modify", arguments="{}",
    )
    ctx = _text_ctx("同时改状态", tool_calls=[existing])

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == [existing]
    assert rail._todo_close_nudge_used is False
    assert ctx.session.events == ["todo_close_hold", "todo_close_release"]


class _FailTimes(_FakeSession):
    def __init__(self, fail_type: str, times: int) -> None:
        super().__init__()
        self.fail_type = fail_type
        self.times = times

    async def write_stream(self, schema: object) -> None:
        if str(getattr(schema, "type", "")) == self.fail_type and self.times > 0:
            self.times -= 1
            raise RuntimeError("stream down")
        await super().write_stream(schema)


@pytest.mark.asyncio
async def test_failed_release_is_retried_before_the_next_hold() -> None:
    rail = _rail_with_open_task()
    session = _FailTimes("todo_close_release", 1)
    existing = ToolCall(
        id="call-1", type="function", name="read_file", arguments="{}",
    )
    ctx = _text_ctx("进度说明", tool_calls=[existing])
    ctx.session = session

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert rail._todo_close_undelivered == "release"
    assert session.events == ["todo_close_hold"]

    follow = _text_ctx("下一轮纯文本，必须还能作废。")
    follow.session = session
    await rail.before_model_call(follow)
    await rail.after_model_call(follow)

    assert session.events == [
        "todo_close_hold",
        "todo_close_release",
        "todo_close_hold",
        "todo_close_drop",
    ]
    assert rail._todo_close_undelivered is None
    assert rail._todo_close_hold_pending is False


@pytest.mark.asyncio
async def test_failed_drop_is_retried_and_not_released() -> None:
    rail = _rail_with_open_task()
    session = _FailTimes("todo_close_drop", 1)
    ctx = _text_ctx("这段应该作废。")
    ctx.session = session

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert rail._todo_close_nudge_used is True
    assert rail._todo_close_undelivered == "drop"
    assert session.events == ["todo_close_hold"]

    follow = _text_ctx("补刀已经用过。")
    follow.session = session
    await rail.before_model_call(follow)

    assert session.events == ["todo_close_hold", "todo_close_drop"]
    assert "todo_close_release" not in session.events
    assert rail._todo_close_undelivered is None
    assert rail._todo_close_hold_pending is False


@pytest.mark.asyncio
async def test_text_only_ending_skipped_without_open_task() -> None:
    rail = TaskExecutionRail()
    ctx = _text_ctx("没有进行中的步骤。")

    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == []
    assert rail._todo_close_nudge_used is False


@pytest.mark.asyncio
async def test_nudge_tool_is_skipped_and_does_not_advance_todos() -> None:
    rail = _rail_with_open_task()
    tool_call = ToolCall(
        id="todo-close-nudge-1",
        type="function",
        name=TODO_CLOSE_NUDGE_TOOL_NAME,
        arguments="{}",
    )
    ctx = SimpleNamespace(
        session=_FakeSession(),
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name=TODO_CLOSE_NUDGE_TOOL_NAME,
            tool_args={},
        ),
        extra={},
    )
    advanced: list[str] = []

    async def _record_advance(_ctx: object, task_id: str | None = None) -> None:
        advanced.append(task_id or "")

    rail._auto_advance_pending_to_in_progress = _record_advance  # type: ignore[method-assign]

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert was_skipped(ctx) is True
    assert "todo_modify" in ctx.inputs.tool_result
    assert "没有送达用户" in ctx.inputs.tool_result
    assert "完整重写" in ctx.inputs.tool_result
    assert "本轮只调用 todo_modify" not in ctx.inputs.tool_result
    assert "不要写给用户的正文" not in ctx.inputs.tool_result
    assert "env" in ctx.inputs.tool_result
    assert ctx.inputs.tool_msg.tool_call_id == "todo-close-nudge-1"
    assert rail._todo_map["env"]["status"] == "in_progress"
    assert rail._todo_map["source"]["status"] == "pending"
    assert advanced == []


@pytest.mark.asyncio
async def test_waiting_external_task_can_keep_in_progress_and_explain() -> None:
    """等待后台任务时，nudge 给模型合法出口：保留 in_progress 并文本说明进度。"""
    rail = _rail_with_open_task()
    ctx = _text_ctx("后台升级仍在执行，当前还是 verify 进行中。")

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    calls = ctx.inputs.response.tool_calls
    assert len(calls) == 1
    assert ctx.session.events == ["todo_close_hold", "todo_close_drop"]

    nudge_ctx = SimpleNamespace(
        session=ctx.session,
        inputs=ToolCallInputs(
            tool_call=calls[0],
            tool_name=TODO_CLOSE_NUDGE_TOOL_NAME,
            tool_args={},
        ),
        extra={},
    )
    await rail.before_tool_call(nudge_ctx)
    msg = nudge_ctx.inputs.tool_result
    assert "等待后台任务" in msg
    assert "保留真实 in_progress" in msg
    assert "向用户说明" in msg
    assert "不要为了绕过提示反复调用" in msg
    assert "不要谎标 completed" in msg
    assert rail._todo_map["env"]["status"] == "in_progress"

    # 模型不调无状态 todo_modify，下一轮直接用文本说明阻塞：N1 已用，纯文本放行。
    ctx.session.events.clear()
    follow = _text_ctx("后台升级仍在执行（uv sync），当前等待中，完成后我再核对版本、网关和飞书。")
    follow.session = ctx.session
    await rail.before_model_call(follow)
    await rail.after_model_call(follow)

    assert follow.inputs.response.tool_calls == []
    assert follow.inputs.response.content.startswith("后台升级仍在执行")
    assert ctx.session.events == []
    assert rail._todo_map["env"]["status"] == "in_progress"


def test_skill_turbo_success_hint_closes_todo_before_summary() -> None:
    from jiuwenswarm.server.runtime.skill_turbo.rails.skill_prompt_rail import (
        _build_skill_turbo_guide_text,
    )
    from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
        _PPT_DELIVERY_SUMMARY_POST_TOOL_HINT,
    )

    cn = _build_skill_turbo_guide_text("cn", ["pptx-craft"])
    en = _build_skill_turbo_guide_text("en", ["pptx-craft"])
    assert "先单独调 `todo_modify`" in cn
    assert "直接向用户总结结果即可" not in cn
    assert "first call `todo_modify` alone" in en
    assert "just summarize the result to the user" not in en
    assert "todo_modify" in _PPT_DELIVERY_SUMMARY_POST_TOOL_HINT["cn"]
    assert "禁止 tool_call" not in _PPT_DELIVERY_SUMMARY_POST_TOOL_HINT["cn"]
    assert "No further tool calls" not in _PPT_DELIVERY_SUMMARY_POST_TOOL_HINT["en"]


def test_skill_protocol_allows_standalone_todo_modify_before_final() -> None:
    cn = _build_skill_protocol_section_text("cn")
    en = _build_skill_protocol_section_text("en")
    assert "纯文本最终回复的前一轮" in cn
    assert "第 9 条的用户打断" in cn
    assert "including the user-interruption cases in rule 9" in en
    assert "所有工作完成后" not in cn
    assert "the turn immediately before the plain-text final reply" in en
    assert "when all work is done" not in en


def test_skill_protocol_keeps_main_agent_todos_above_research_steps() -> None:
    cn = _build_skill_protocol_section_text("cn")
    en = _build_skill_protocol_section_text("en")
    for text in (cn, en):
        assert 'deepresearch_execute(task_mode="main_agent")' in text
        assert "fallback.mode=model_research" in text
        assert "todo_create" in text
        assert "todo_modify" in text
    assert "先分析用户原始 query" in cn
    assert "不拆成顶层 todo" in cn
    assert "HTML 已交付不等于 Word 完成" in cn
    assert "not top-level todos" in en
    assert "HTML delivery does not complete a Word request" in en
    assert "必须先创建 todo 列表" in cn
    assert "MUST create a todo list" in en


def test_skill_protocol_exempts_single_deliverable_acceleration_channel() -> None:
    """单份交付物走 skill_acceleration_exec 时不强制 todo（根因① prompt 冲突）。"""
    cn = _build_skill_protocol_section_text("cn")
    en = _build_skill_protocol_section_text("en")
    assert "加速通道例外" in cn
    assert "skill_acceleration_exec" in cn
    assert "不要创建 todo" in cn
    assert "Acceleration-channel exception" in en
    assert "do **NOT** create a todo" in en
    assert "skill_acceleration_exec" in en


@pytest.mark.asyncio
async def test_stream_rail_does_not_emit_todo_close_nudge(monkeypatch) -> None:
    rail = JiuSwarmStreamEventRail()
    emitted: list[str] = []

    async def _record(name: str, *_args: object, **_kwargs: object) -> None:
        emitted.append(name)

    monkeypatch.setattr(rail, "_emit_tool_call", lambda *a, **k: _record("call", *a, **k))
    monkeypatch.setattr(
        rail, "_emit_tool_update", lambda *a, **k: _record("update", *a, **k),
    )
    monkeypatch.setattr(
        rail, "_emit_tool_result", lambda *a, **k: _record("result", *a, **k),
    )
    tool_call = ToolCall(
        id="todo-close-nudge-1",
        type="function",
        name=TODO_CLOSE_NUDGE_TOOL_NAME,
        arguments="{}",
    )
    ctx = SimpleNamespace(
        session=_FakeSession(),
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name=TODO_CLOSE_NUDGE_TOOL_NAME,
            tool_args={},
            tool_result="nudge",
        ),
        extra={},
        exception=None,
    )

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert emitted == []


@pytest.mark.asyncio
async def test_text_only_resume_nudges_stamped_disk_in_progress() -> None:
    rail = TaskExecutionRail()
    rail._todo_map = {
        "env": {
            "id": "env",
            "content": "环境预检",
            "status": "in_progress",
            "generation_token": "gen-1",
        },
    }
    ctx = _text_ctx("问答之后直接说明卡点。")

    await rail.after_model_call(ctx)

    calls = ctx.inputs.response.tool_calls
    assert len(calls) == 1
    assert str(calls[0].id).startswith(TODO_CLOSE_NUDGE_ID_PREFIX)


@pytest.mark.asyncio
async def test_unstamped_legacy_in_progress_does_not_nudge() -> None:
    rail = TaskExecutionRail()
    rail._todo_map = {
        "legacy": {
            "id": "legacy",
            "content": "上一问留下的步骤",
            "status": "in_progress",
        },
        "current": {
            "id": "current",
            "content": "这一问的步骤",
            "status": "pending",
            "generation_token": "gen-1",
        },
    }
    ctx = _text_ctx("新问题直接回答。")

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == []
    assert ctx.session.events == []


@pytest.mark.asyncio
async def test_before_invoke_resets_nudge_budget() -> None:
    rail = _rail_with_open_task()
    rail._todo_close_nudge_used = True
    rail._todo_close_hold_pending = True
    rail._todo_close_undelivered = "drop"
    ctx = SimpleNamespace(session=None, inputs=object(), extra={})

    await rail.before_invoke(ctx)

    assert rail._todo_close_nudge_used is False
    assert rail._todo_close_hold_pending is False
    assert rail._todo_close_undelivered is None
