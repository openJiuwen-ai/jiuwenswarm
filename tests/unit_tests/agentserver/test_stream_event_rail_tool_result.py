# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tool-result streaming behaviour of JiuSwarmStreamEventRail."""

# pylint: disable=protected-access

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.core.single_agent.rail.base import InvokeInputs, ToolCallInputs
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
from openjiuwen.harness.tools.base_tool import ToolOutput
from openjiuwen.harness.tools.todo import TodoCreateTool, TodoListTool, TodoModifyTool
from openjiuwen.harness.tools.todo_store import TodoItems, TodoResult, TodoSnapshot

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    JiuSwarmStreamEventRail,
    _format_tool_result_for_stream,
    _structured_tool_result_payload,
    extract_tool_interrupt,
)
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY,
)
from jiuwenswarm.agents.harness.common.tool_result_schema import (
    MAX_TOOL_TEXT_CHARS,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.execution import (
    EXECUTION_SCHEMA,
)
from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool
from jiuwenswarm.server.runtime.skill_turbo.context_binding import (
    reset_skill_turbo_context,
)
from jiuwenswarm.server.runtime.skill_turbo.skill_run_ledger import LedgerBusy
from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
    get_skill_turbo_outer_todo_active,
)


class _FakeSession:
    def __init__(self):
        self.outputs = []

    async def write_stream(self, output):
        self.outputs.append(output)

    @staticmethod
    def get_session_id() -> str:
        return "sess-1"


def _pending_approval_exception() -> AbortError:
    """Mirror what the approval rail raises out of ``before_tool_call``."""
    return AbortError(
        "Tool execution interrupted: exit_plan_mode",
        cause=ToolInterruptException(request=InterruptRequest(message="计划审批")),
    )


def _ctx(session: _FakeSession, *, exception: object = None):
    tool_call = SimpleNamespace(id="call_1", name="exit_plan_mode", arguments={})
    return SimpleNamespace(
        session=session,
        agent=None,
        context=None,
        extra={},
        exception=exception,
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name="exit_plan_mode",
            tool_args={},
            tool_result=SimpleNamespace(success=False, data=None, error=""),
        ),
    )


@pytest.mark.parametrize("shape", ["tool_output", "json", "json_result", "json_data", "dict", "failure"])
@pytest.mark.parametrize("normalize", [True, False])
async def test_standard_save_receipt_survives_tool_normalization(monkeypatch, shape, normalize):
    from jiuwenswarm.agents.harness.common.rails.tool_result_normalize_rail import (
        PRE_NORMALIZE_RESULT_KEY, ToolResultNormalizeRail,
    )
    from jiuwenswarm.server.runtime.skill_turbo import execution_contract
    from jiuwenswarm.server.runtime.skill_turbo.live_edit_handoff import save_receipt

    ctx = _ctx(_FakeSession())
    ctx.inputs.tool_name = ctx.inputs.tool_call.name = "save_pptx"
    receipt = {
        "status": "saved", "saveStatus": "saved", "revision": 7, "documentId": "ppt-1",
        "deliveryOwnership": "verified", "deliveryStatus": "delivered", "deliverySyncRequired": False,
        "deliveryPath": str(Path.cwd() / "final.pptx"), "deliveryHash": "b" * 64,
    }
    ctx.inputs.tool_result = {
        "tool_output": ToolOutput(success=True, data=receipt),
        "json": json.dumps(receipt),
        "json_result": json.dumps({"result": json.dumps(receipt)}),
        "json_data": json.dumps({"success": True, "data": receipt}),
        "dict": {"result": json.dumps(receipt)},
        "failure": ToolOutput(success=False, data=receipt, error="save failed"),
    }[shape]
    record = AsyncMock()
    monkeypatch.setattr(execution_contract, "record_standard_save", record)
    await ToolResultNormalizeRail(normalize_enabled=normalize, llm_render_enabled=False).after_tool_call(ctx)
    await JiuSwarmStreamEventRail().after_tool_call(ctx)
    assert PRE_NORMALIZE_RESULT_KEY not in ctx.extra
    if shape == "failure":
        record.assert_not_awaited()
    else:
        record.assert_awaited_once()
        assert save_receipt(record.await_args.args[1]) == receipt


@pytest.mark.parametrize("error", [KeyError("bad key"), TypeError("bad ledger"), LedgerBusy("busy")])
async def test_standard_save_ledger_failure_preserves_tool_frame(monkeypatch, caplog, error):
    from jiuwenswarm.server.runtime.skill_turbo import execution_contract

    session = _FakeSession()
    ctx = _ctx(session)
    ctx.inputs.tool_name = ctx.inputs.tool_call.name = "save_pptx"
    ctx.inputs.tool_result = {"result": "saved", "success": True}
    rail = JiuSwarmStreamEventRail()
    rail._inflight_tool_calls["call_1"] = ctx.inputs.tool_call
    monkeypatch.setattr(execution_contract, "record_standard_save", AsyncMock(side_effect=error))
    await rail.after_tool_call(ctx)
    assert "call_1" not in rail._inflight_tool_calls
    assert session.outputs[0].payload["tool_result"]["raw_output"] == ctx.inputs.tool_result
    assert "保存回执" in caplog.text


@pytest.mark.parametrize("stop", [asyncio.CancelledError(), _pending_approval_exception()])
async def test_standard_save_propagates_stop_and_resets_context(monkeypatch, stop):
    from jiuwenswarm.agents.harness.common.rails import stream_event_rail
    from jiuwenswarm.server.runtime.skill_turbo import execution_contract

    ctx = _ctx(_FakeSession())
    ctx.inputs.tool_name = ctx.inputs.tool_call.name = "save_pptx"
    ctx.inputs.tool_result = {"result": "saved", "success": True}
    reset = Mock(wraps=reset_skill_turbo_context)
    monkeypatch.setattr(stream_event_rail, "reset_skill_turbo_context", reset)
    monkeypatch.setattr(execution_contract, "record_standard_save", AsyncMock(side_effect=stop))
    with pytest.raises(type(stop)):
        await JiuSwarmStreamEventRail().after_tool_call(ctx)
    reset.assert_called_once_with(ctx)


async def _invoke_turn(rail, session, query, sid="sess-1"):
    ctx = SimpleNamespace(session=session, agent=None, extra={}, inputs=InvokeInputs(query=query, conversation_id=sid))
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)


async def _turbo_state(rail, session, *, active=None, name="skill_acceleration_exec"):
    ctx = _ctx(session)
    ctx.inputs.tool_name = ctx.inputs.tool_call.name = name
    if active is not None:
        ctx.extra[SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY] = active
    try:
        await rail.before_tool_call(ctx)
        return get_skill_turbo_outer_todo_active()
    finally:
        reset_skill_turbo_context(ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("row, expected", [
    ({"status": "pending"}, True),
    ({"status": "in_progress"}, True),
    ({"status": "completed"}, False),
    ({"status": "pending", "meta_data": {"persistent": True}}, False),
    ({"status": "pending", "generation_token": "old"}, False),
])
async def test_turbo_uses_current_committed_todo_plan(monkeypatch, row, expected):
    rail = JiuSwarmStreamEventRail()
    session = _FakeSession()
    session.get_state = lambda key: "current"
    snapshot = TodoSnapshot([{"id": "ppt", **row}], "plan", 2)
    load = AsyncMock(return_value=TodoItems(snapshot))
    monkeypatch.setattr(rail, "_main_todo_tool", SimpleNamespace(load_todos=load))
    monkeypatch.setattr(rail, "_rebind_runtime_cwd", lambda **kwargs: None)
    await _invoke_turn(rail, session, "制作PPT")
    ctx = _ctx(session)
    ctx.inputs.tool_name = ctx.inputs.tool_call.name = "todo"
    ctx.inputs.tool_result = TodoResult({}, snapshot, commit_state="not_needed")
    await rail.after_tool_call(ctx)
    assert await _turbo_state(rail, session) is None
    ctx.inputs.tool_result = TodoResult({}, snapshot, commit_state="committed")
    await rail.after_tool_call(ctx)
    for active in (True, False):
        assert await _turbo_state(rail, session, active=active) is active
    assert await _turbo_state(rail, session, name="bash") is None
    load.assert_not_awaited()
    assert await _turbo_state(rail, session) is expected
    load.assert_awaited_once_with("sess-1")
    load.return_value = TodoItems(TodoSnapshot(snapshot.todos, "replacement", 3))
    assert await _turbo_state(rail, session) is None
    load.return_value = TodoItems(TodoSnapshot(snapshot.todos, "plan", 1))
    assert await _turbo_state(rail, session) is None


@pytest.mark.asyncio
async def test_turbo_ignores_late_todo_commit(monkeypatch):
    rail = JiuSwarmStreamEventRail()
    session = _FakeSession()
    session.get_state = lambda key: None
    monkeypatch.setattr(rail, "_rebind_runtime_cwd", lambda **kwargs: None)
    await _invoke_turn(rail, session, "制作PPT")
    latest = TodoSnapshot([{"id": "ppt", "status": "completed"}], "plan", 2)
    stale = TodoSnapshot([{"id": "ppt", "status": "pending"}], "plan", 1)
    load = AsyncMock(return_value=TodoItems(stale))
    monkeypatch.setattr(rail, "_main_todo_tool", SimpleNamespace(load_todos=load))
    for snapshot in (latest, stale):
        ctx = _ctx(session)
        ctx.inputs.tool_name = ctx.inputs.tool_call.name = "todo"
        ctx.inputs.tool_result = TodoResult({}, snapshot, commit_state="committed")
        await rail.after_tool_call(ctx)
    assert await _turbo_state(rail, session) is None
    load.return_value = TodoItems(latest)
    assert await _turbo_state(rail, session) is False


@pytest.mark.asyncio
async def test_turbo_discards_resume_read_after_new_request(monkeypatch):
    rail = JiuSwarmStreamEventRail()
    session = _FakeSession()
    session.get_state = lambda key: None
    monkeypatch.setattr(rail, "_rebind_runtime_cwd", lambda **kwargs: None)
    snapshot = TodoSnapshot([{"id": "ppt", "status": "pending"}], "plan", 1)
    load = AsyncMock(return_value=TodoItems(snapshot))
    monkeypatch.setattr(rail, "_main_todo_tool", SimpleNamespace(load_todos=load))
    await _invoke_turn(rail, session, "继续")
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_read(sid):
        started.set()
        await release.wait()
        return TodoItems(snapshot)

    load.side_effect = delayed_read
    pending = asyncio.create_task(_turbo_state(rail, session))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        await _invoke_turn(rail, session, "新的需求")
    finally:
        release.set()
    assert await pending is None
    load.reset_mock()
    assert await _turbo_state(rail, session) is None
    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_turbo_loads_real_main_todo_only_for_owned_turn(monkeypatch, tmp_path):
    rail = JiuSwarmStreamEventRail()
    session = _FakeSession()
    session.get_state = lambda key: None
    fs = FsOperation("fs", OperationMode.LOCAL, "test", LocalWorkConfig())
    operation = SimpleNamespace(fs=lambda: fs)
    todo = UnifiedTodoTool({
        "create": TodoCreateTool(operation, str(tmp_path)),
        "modify": TodoModifyTool(operation, str(tmp_path)),
    }, language="zh")
    rail._main_todo_tool = TodoListTool(operation, str(tmp_path))
    monkeypatch.setattr(rail, "_rebind_runtime_cwd", lambda **kwargs: None)
    await _invoke_turn(rail, session, "制作PPT，再写邮件")
    ctx = _ctx(session)
    ctx.inputs.tool_name = ctx.inputs.tool_call.name = "todo"
    ctx.inputs.tool_result = await todo.invoke(
        {"action": "create", "todos": [{"id": "ppt", "content": "制作PPT"}, {"id": "mail", "content": "写邮件"}]},
        session=session,
    )
    await rail.after_tool_call(ctx)
    assert await _turbo_state(rail, session) is True
    assert await _turbo_state(rail, _FakeSession()) is None
    await _invoke_turn(rail, session, "另做一份旅游PPT")
    assert await _turbo_state(rail, session) is None
    await _invoke_turn(rail, session, "继续")
    assert await _turbo_state(rail, session) is True
    ctx = _ctx(session)
    ctx.inputs.tool_name = ctx.inputs.tool_call.name = "todo"
    ctx.inputs.tool_result = await todo.invoke(
        {"action": "modify", "modify_action": "update",
         "todos": [{"id": "ppt", "status": "completed"}, {"id": "mail", "status": "completed"}]},
        session=session,
    )
    await rail.after_tool_call(ctx)
    assert await _turbo_state(rail, session) is False


@pytest.mark.asyncio
async def test_flash_supplement_restores_turbo_outer_plan_until_new_request(monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import bind_turn_request, reset_turn_request
    from jiuwenswarm.agents.harness.flash.rails.flash_stream_event_rail import FlashStreamEventRail
    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail

    rail = FlashStreamEventRail()
    flash = FlashTodoRail()
    flash.bind_task_outputs(rail.publish_tasks)
    session = _FakeSession()
    session.get_state = lambda key: None
    items = TodoItems(TodoSnapshot([
        {"id": "ppt", "content": "制作PPT", "status": "in_progress"},
        {"id": "mail", "content": "发送邮件", "status": "pending"},
    ], "plan", 2))
    monkeypatch.setattr(flash, "_load_todo_items", AsyncMock(return_value=items))
    monkeypatch.setattr(rail, "_main_todo_tool", SimpleNamespace(load_todos=AsyncMock(return_value=items)))
    monkeypatch.setattr(rail, "_rebind_runtime_cwd", lambda **kwargs: None)
    ctx = SimpleNamespace(session=session, agent=None, extra={}, inputs=InvokeInputs(
        query="把大纲改成五页", conversation_id=session.get_session_id(),
    ))
    token = bind_turn_request(request_id="supplement", is_supplement=True)
    try:
        await rail.before_invoke(ctx)
        await flash.before_invoke(ctx)
        assert any(frame.type == "task.update" for frame in session.outputs)
        assert await _turbo_state(rail, session) is True
    finally:
        reset_turn_request(token)
        await flash.after_invoke(ctx)
        await rail.after_invoke(ctx)

    await _invoke_turn(rail, session, "另做一份旅游PPT")
    assert await _turbo_state(rail, session) is None


@pytest.mark.asyncio
async def test_turbo_resume_isolated_from_new_turn_and_other_sessions(monkeypatch):
    rail = JiuSwarmStreamEventRail()
    session, other = _FakeSession(), _FakeSession()
    session.get_state = other.get_state = lambda key: None
    snapshot = TodoSnapshot([{"id": "ppt", "status": "pending"}], "plan", 1)
    load = AsyncMock(return_value=TodoItems(snapshot))
    monkeypatch.setattr(rail, "_main_todo_tool", SimpleNamespace(load_todos=load))
    monkeypatch.setattr(rail, "_rebind_runtime_cwd", lambda **kwargs: None)
    await _invoke_turn(rail, session, "继续")
    await _invoke_turn(rail, other, "新的需求", "sess-2")
    load.reset_mock()
    assert await _turbo_state(rail, other) is None
    load.assert_not_awaited()
    assert await _turbo_state(rail, session) is True
    snapshot.read_authoritative = False
    assert await _turbo_state(rail, session) is None
    load.side_effect = OSError("unavailable")
    assert await _turbo_state(rail, session) is None
    await _invoke_turn(rail, session, "新的需求")
    load.reset_mock()
    assert await _turbo_state(rail, session) is None
    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_tool_result_emitted_while_waiting_for_approval() -> None:
    """A call suspended for approval has no result to report yet."""
    session = _FakeSession()
    ctx = _ctx(session, exception=_pending_approval_exception())

    await JiuSwarmStreamEventRail().after_tool_call(ctx)

    assert [output.type for output in session.outputs] == []


@pytest.mark.asyncio
async def test_tool_result_emitted_for_executed_tool_call() -> None:
    session = _FakeSession()
    ctx = _ctx(session)

    await JiuSwarmStreamEventRail().after_tool_call(ctx)

    assert [output.type for output in session.outputs] == ["tool_result"]


def test_shared_interrupt_unwrap_handles_deep_and_cyclic_chains() -> None:
    interrupt = ToolInterruptException(request=InterruptRequest(message="approve"))
    wrapped = interrupt
    for index in range(10):
        wrapped = SimpleNamespace(cause=wrapped, marker=index)

    assert extract_tool_interrupt(wrapped) is interrupt

    first = SimpleNamespace(cause=None)
    second = SimpleNamespace(cause=first)
    first.cause = second
    assert extract_tool_interrupt(first) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("first_finished", ["todo_modify", "bash"])
async def test_parallel_tools_preserve_results_and_todo_update(monkeypatch, first_finished):
    from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
        get_subagent_parent_session,
    )

    session = _FakeSession()
    rail = JiuSwarmStreamEventRail()
    monkeypatch.setattr(rail, "_rebind_runtime_cwd", lambda **kwargs: None)
    todo_updated = AsyncMock()
    monkeypatch.setattr(rail, "_emit_todo_updated", todo_updated)
    shared_extra = {}
    todo_bound = asyncio.Event()
    shell_bound = asyncio.Event()
    first_done = asyncio.Event()

    async def call(name):
        ctx = _ctx(session)
        ctx.extra = shared_extra
        ctx.inputs.tool_call.id = name
        ctx.inputs.tool_call.name = name
        ctx.inputs.tool_name = name
        ctx.inputs.tool_result = {"message": "ok"}
        original_parent = get_subagent_parent_session()
        if name == "bash":
            await todo_bound.wait()
        await rail.before_tool_call(ctx)
        if name == "todo_modify":
            todo_bound.set()
            await shell_bound.wait()
        else:
            shell_bound.set()
        if name != first_finished:
            await first_done.wait()
        try:
            await rail.after_tool_call(ctx)
            assert get_subagent_parent_session() is original_parent
            assert ctx.extra is shared_extra
        finally:
            if name == first_finished:
                first_done.set()

    results = await asyncio.wait_for(
        asyncio.gather(call("todo_modify"), call("bash"), return_exceptions=True),
        timeout=5,
    )
    assert results == [None, None]
    emitted = [o.payload["tool_result"] for o in session.outputs if o.type == "tool_result"]
    assert {r["tool_call_id"] for r in emitted} == {"todo_modify", "bash"}
    assert all(r["raw_output"] == {"message": "ok"} for r in emitted)
    todo_updated.assert_awaited_once()


def _deepresearch_completed_envelope(*, content: str, workflow_llm_token_usage: dict | None = None) -> dict:
    return {
        "schema_version": EXECUTION_SCHEMA,
        "kind": "completed",
        "content": content,
        "state": {
            "schema_version": 1,
            "phase": "completed",
            "query": "深度研究AI芯片行业",
            "file_name": "ai_chip_report",
            "conversation_id": "cid-1",
            "requested_report_type": "brief",
            "revision": 3,
        },
        "workflow_llm_token_usage": workflow_llm_token_usage or {"input_tokens": 10, "output_tokens": 5},
    }


def test_format_tool_result_for_stream_deepresearch_completed_returns_content() -> None:
    """deepresearch completed 信封：emitted result 取 content（→ history/下一轮 LLM 语境），而非 str(大字典)。"""
    content = "✅ 深度研究已完成！\n\nai_chip_report已成功生成并交付。"
    envelope = _deepresearch_completed_envelope(content=content)
    assert _format_tool_result_for_stream(envelope) == content


def test_format_tool_result_for_stream_non_envelope_dict_uses_json() -> None:
    """非 deepresearch completed 信封的 dict 仍走 str(result)，保持既有口径（回归防护）。"""
    # CR-6：非 deepresearch 完成态的 dict 输出 JSON（不再是 str(dict) repr），
    # 前端直接把 result 作为工具卡片 detail。
    other = {"schema_version": "other.v1", "kind": "completed", "content": "x"}
    assert _format_tool_result_for_stream(other) == json.dumps(other, ensure_ascii=False)
    interaction = {"schema_version": EXECUTION_SCHEMA, "kind": "interaction", "content": "x"}
    assert _format_tool_result_for_stream(interaction) == json.dumps(interaction, ensure_ascii=False)
    assert _structured_tool_result_payload(other) == other


@pytest.mark.asyncio
async def test_emit_tool_result_deepresearch_completed_emits_content_result_and_structured_raw_output() -> None:
    """Plan A 端到端契约：同一 ctx.inputs.tool_result（dict）同时满足两条消费链。

    - emitted ``result`` = 完成文案（→ history 记录 → restart 恢复的 ToolMessage 看到文案，不读大字典）
    - emitted ``raw_output`` = 结构化信封（含 kind=completed + workflow_llm_token_usage，
      → interface_deep._extract_deepresearch_sdk_usage 可提取 SDK token 用量）
    """
    content = "✅ 深度研究已完成！\n\nai_chip_report已成功生成并交付。"
    sdk_usage = {"input_tokens": 999999, "output_tokens": 99999}
    envelope = _deepresearch_completed_envelope(content=content, workflow_llm_token_usage=sdk_usage)

    session = _FakeSession()
    tool_call = SimpleNamespace(id="call_dr", name="deepresearch_execute", arguments={})
    ctx = SimpleNamespace(
        session=session,
        agent=None,
        context=None,
        extra={},
        exception=None,
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name="deepresearch_execute",
            tool_args={},
            tool_result=envelope,
        ),
    )

    await JiuSwarmStreamEventRail().after_tool_call(ctx)

    emitted = [o for o in session.outputs if o.type == "tool_result"]
    assert len(emitted) == 1
    payload = emitted[0].payload["tool_result"]
    assert payload["result"] == content
    assert "workflow_llm_token_usage" not in payload["result"]
    assert isinstance(payload["raw_output"], dict)
    assert payload["raw_output"]["kind"] == "completed"
    assert payload["raw_output"]["workflow_llm_token_usage"] == sdk_usage


@pytest.mark.asyncio
async def test_emit_tool_result_bounds_promoted_fields_and_raw_output() -> None:
    """提升到帧顶层的 error_message/display 与 raw_output 必须有界。

    不变量：result 已按展示上限截断，但提升到帧顶层的 error_message/display
    也必须同口径有界；否则单帧会超过 6MB 发送预算。
    """
    session = _FakeSession()
    huge = "E" * 8_000_000
    result = {
        "status": "error",
        "success": False,
        "error_message": huge,
        "display": huge,
        "data": {"content": huge},
    }
    tool_call = SimpleNamespace(id="call_1", name="bash", arguments={})

    await JiuSwarmStreamEventRail()._emit_tool_result(session, tool_call, result)

    assert len(session.outputs) == 1
    payload = session.outputs[0].payload["tool_result"]
    assert len(payload["result"]) <= 60_000
    assert len(payload["error_message"]) <= MAX_TOOL_TEXT_CHARS
    assert len(payload["display"]) <= MAX_TOOL_TEXT_CHARS
    assert payload["raw_output"]["_truncated"] is True
    assert payload["raw_output"]["_original_chars"] > 8_000_000
    frame_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    assert frame_bytes < 6 * 2**20


def test_bound_raw_output_preserves_contract_keys(monkeypatch) -> None:
    """超限结构化 raw_output 仍保留 MCP App / deepresearch 契约键。"""
    import jiuwenswarm.agents.harness.common.rails.stream_event_rail as rail

    monkeypatch.setattr(rail, "_MAX_RAW_OUTPUT_BYTES", 1_000)
    raw_output = {
        "kind": "completed",
        "schema_version": "openjiuwen.deepresearch.execute.v1",
        "workflow_llm_token_usage": {"prompt": 1, "completion": 2},
        "mcp_app": {"ui": "u" * 5_000},
        "big": "b" * 5_000,
    }

    bounded = rail._bound_raw_output(raw_output)

    assert bounded["_truncated"] is True
    assert bounded["kind"] == "completed"
    assert bounded["schema_version"] == "openjiuwen.deepresearch.execute.v1"
    assert bounded["workflow_llm_token_usage"] == {"prompt": 1, "completion": 2}
    assert bounded["mcp_app"] == {"ui": "u" * 5_000}
    assert "_preview" in bounded


@pytest.mark.asyncio
async def test_emit_tool_result_respects_display_limit(monkeypatch) -> None:
    import jiuwenswarm.agents.harness.common.rails.stream_event_rail as rail

    monkeypatch.setattr(rail, "_resolve_tool_result_display_max_chars", lambda: 100_000)
    session = _FakeSession()
    result = {
        "status": "error",
        "success": False,
        "error_message": "E" * 200_000,
        "display": "D" * 200_000,
    }
    tool_call = SimpleNamespace(id="call_1", name="bash", arguments={})

    await rail.JiuSwarmStreamEventRail()._emit_tool_result(session, tool_call, result)

    payload = session.outputs[0].payload["tool_result"]
    assert len(payload["display"]) == 100_000
    assert len(payload["error_message"]) <= MAX_TOOL_TEXT_CHARS
    assert len(payload["result"]) <= 100_000


def test_rebase_agent_artifact_uses_runtime_cwd(tmp_path, monkeypatch):
    agent_dir = tmp_path / "agent_default"
    cwd = tmp_path / "project" / "work"
    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_workspace_dir", lambda: agent_dir)
    rail = JiuSwarmStreamEventRail()
    rail.set_runtime_cwd_paths(cwd=str(cwd), project_root=str(cwd.parent), workspace=str(tmp_path))

    source = agent_dir / "reports" / "result.pptx"
    assert rail._rebase_path_from_agent_workspace(str(source)) == str(cwd / "reports" / "result.pptx")
    assert rail._rebase_path_from_agent_workspace(str(agent_dir / ".checkpoint" / "state")) is None
