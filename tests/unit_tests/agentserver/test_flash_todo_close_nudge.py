# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall, UsageMetadata
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.schema.task import TodoStatus

from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    TODO_CLOSE_NUDGE_ID_PREFIX,
)
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import TodoCloseGate
from jiuwenswarm.agents.harness.common.skip_tool_compat import was_skipped
from jiuwenswarm.agents.harness.flash.rails import flash_todo_rail
from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import (
    MODEL_REFUSAL_BODY,
    FlashTodoRail,
    is_canned_model_refusal,
)


class _FakeSession:
    def __init__(self, *, fail_writes: int = 0) -> None:
        self.events: list[str] = []
        self.payloads: list[object] = []
        self.fail_writes = fail_writes

    def get_session_id(self) -> str:
        return "sess-flash"

    async def write_stream(self, schema: object) -> None:
        if self.fail_writes:
            self.fail_writes -= 1
            raise RuntimeError("stream closed")
        self.events.append(str(getattr(schema, "type", "")))
        self.payloads.append(getattr(schema, "payload", None))


class _RecordingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _FakeModify:
    def __init__(self, engine: "_FakeListEngine", *, fail: bool = False, message: str | None = None) -> None:
        self.engine = engine
        self.fail = fail
        self.message = message
        self.calls: list[dict] = []

    async def invoke(self, inputs: dict, session=None) -> dict:
        assert session is not None
        self.calls.append(inputs)
        if self.fail:
            raise RuntimeError("cancel failed")
        if self.message is not None:
            return {"message": self.message}
        for todo_id in inputs["ids"]:
            self.engine.statuses[todo_id] = TodoStatus.CANCELLED
        return {"message": f"Successfully cancelled {len(inputs['ids'])} task(s)"}


class _FakeListEngine:
    def __init__(self, statuses: dict[str, TodoStatus], *, error: Exception | None = None) -> None:
        self.statuses = statuses
        self.error = error

    async def load_todos(self, session_id: str) -> list:
        assert session_id == "sess-flash"
        if self.error is not None:
            raise self.error
        return [SimpleNamespace(id=k, content=f"任务 {k}", status=v) for k, v in self.statuses.items()]


def _rail(statuses: dict[str, TodoStatus], **kwargs) -> tuple[FlashTodoRail, _FakeListEngine]:
    rail = FlashTodoRail()
    engine = _FakeListEngine(statuses, **kwargs)
    rail.engines = {"list": engine}
    rail._agent = SimpleNamespace(_react_agent=SimpleNamespace(_config=SimpleNamespace(max_iterations=5)))
    return rail, engine


def _todo_ctx(session: _FakeSession, action: str, call_id: str = "call-todo") -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="todo", tool_args={"action": action}, tool_call=SimpleNamespace(id=call_id),
            tool_result={"message": "Successfully updated tasks"},
        ),
        extra={},
    )


def _envelope(text: str) -> str:
    """适配层交给 rail 的用户消息：用户原文包在应用信封里。"""
    return "你收到一条消息：\n" + json.dumps({
        "type": "user input", "content": text, "source": "officeclaw",
        "preferred_response_language": "中文",
    }, ensure_ascii=False)


def _work_ctx(session: _FakeSession) -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="write_file", tool_args={}, tool_call=SimpleNamespace(id="call-w"),
            tool_result="ok",
        ),
        extra={},
    )


@pytest.mark.asyncio
async def test_failed_modify_does_not_enroll_open_tasks_for_close_nudge():
    rail, _ = _rail({"existing": TodoStatus.IN_PROGRESS})
    ctx = _todo_ctx(_FakeSession(), "modify")
    ctx.inputs.tool_result = {"status": "error", "success": False, "error": "Missing modify_action"}

    await rail.after_tool_call(ctx)

    assert not rail._open_todos
    assert not rail._unfinished_todos


def _refusal_usage(**overrides) -> UsageMetadata:
    usage = {
        "output_tokens": 47,
        "reasoning_tokens": 0,
        "cache_read_tokens": None,
        "cache_tokens": 0,
    }
    usage.update(overrides)
    return UsageMetadata(**usage)


def _model_ctx(
    session: _FakeSession,
    content: str,
    tool_calls: list | None = None,
    *,
    reasoning_content: str = "",
    usage_metadata: UsageMetadata | None = None,
    **inputs,
) -> SimpleNamespace:
    response = AssistantMessage(
        content=content,
        tool_calls=tool_calls or [],
        reasoning_content=reasoning_content,
        usage_metadata=usage_metadata,
    )
    inputs.setdefault("react_iteration", 1)
    ctx = SimpleNamespace(session=session, inputs=SimpleNamespace(response=response, **inputs), extra={}, finished=None)

    def request_force_finish(result: dict) -> None:
        ctx.finished = result

    ctx.request_force_finish = request_force_finish
    return ctx


async def _final_turn(
    rail: FlashTodoRail,
    session: _FakeSession,
    content: str,
    tool_calls: list | None = None,
    **inputs,
) -> SimpleNamespace:
    ctx = _model_ctx(session, content, tool_calls=tool_calls, **inputs)
    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    return ctx


@pytest.mark.asyncio
async def test_text_ending_with_open_todo_is_nudged_once() -> None:
    rail, _ = _rail({"export": TodoStatus.COMPLETED, "deliver": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    ctx = await _final_turn(rail, session, "以下是完成情况概要：PPT 已生成。")

    calls = ctx.inputs.response.tool_calls
    assert len(calls) == 1
    assert calls[0].name == "todo"
    assert str(calls[0].id).startswith(TODO_CLOSE_NUDGE_ID_PREFIX)
    assert ctx.inputs.response.content == ""
    assert session.events == ["task.update", "todo_close_hold", "todo_close_drop"]

    session.events.clear()
    again = await _final_turn(rail, session, "模型仍不改状态，这次放行。")
    assert again.inputs.response.tool_calls == []
    assert again.inputs.response.content.startswith("模型仍不改状态，这次放行。")
    assert "本轮仍未完成的待办：deliver" in again.inputs.response.content
    assert session.events == ["refusal_scrub_hold", "refusal_scrub_release", "llm_output"]


@pytest.mark.asyncio
async def test_rollback_closing_reply_keeps_original_text_and_closes_task_segment_first() -> None:
    """回退收尾说明不是任务结果:正文发出前关闭任务段,保留模型原文,不催办、不追加后缀。"""
    from jiuwenswarm.agents.harness.common.rails.sensitive_text_recovery_rail import (
        ROLLBACK_COUNT_EXTRA_KEY,
    )

    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))
    assert "task.start" in session.events

    content = "刚才的请求被内容安全审核拦截，已中止。"
    ctx = _model_ctx(session, content)
    ctx.extra[ROLLBACK_COUNT_EXTRA_KEY] = 1

    await rail.before_model_call(ctx)
    body_start = len(session.events)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.content == content
    assert ctx.inputs.response.tool_calls == []
    assert "task.complete" in session.events[:body_start]
    complete = session.payloads[session.events.index("task.complete")]
    assert complete["task_id"] == "todo:deliver" and complete["status"] == "skipped"
    assert "todo_close_drop" not in session.events
    assert "llm_output" not in session.events


@pytest.mark.asyncio
async def test_rollback_closes_bound_flash_task_plan_before_answer() -> None:
    from unittest.mock import AsyncMock

    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    rail._task_events_enabled = True
    rail._plan = SimpleNamespace(close_segments=AsyncMock())

    await rail.close_started_tasks_as_skipped(session)

    rail._plan.close_segments.assert_awaited_once_with(session)


_CANNED_REFUSAL = "作为一个人工智能语言模型，我还没学习如何回答这个问题，您可以向我问一些其它的问题，我会尽力帮您解决的。"


@pytest.mark.asyncio
async def test_refusal_after_nudge_is_still_held() -> None:
    rail, engine = _rail({"deliver": TodoStatus.IN_PROGRESS})
    rail.engines["modify"] = _FakeModify(engine)
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    await _final_turn(rail, session, "以下是完成情况概要：PPT 已生成。")
    assert rail._close_gate.used is True

    session.events.clear()
    ctx = await _final_turn(rail, session, _CANNED_REFUSAL, usage_metadata=_refusal_usage())

    assert ctx.inputs.response.content == MODEL_REFUSAL_BODY
    assert ctx.finished == {"output": MODEL_REFUSAL_BODY, "result_type": "answer"}
    assert session.events[0] == "refusal_scrub_hold"
    assert "refusal_scrub_drop" in session.events
    assert "llm_output" in session.events
    assert engine.statuses["deliver"] == TodoStatus.CANCELLED


def _canned_response(**kwargs) -> AssistantMessage:
    defaults = {
        "content": _CANNED_REFUSAL,
        "reasoning_content": "",
        "usage_metadata": _refusal_usage(),
        "tool_calls": [],
    }
    defaults.update(kwargs)
    return AssistantMessage(**defaults)


@pytest.mark.asyncio
async def test_canned_refusal_replaces_the_answer_body_and_stops() -> None:
    rail, engine = _rail({
        "collect": TodoStatus.IN_PROGRESS,
        "script": TodoStatus.PENDING,
    })
    modify = _FakeModify(engine)
    rail.engines["modify"] = modify
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))

    ctx = await _final_turn(rail, session, _CANNED_REFUSAL, usage_metadata=_refusal_usage())

    assert ctx.inputs.response.tool_calls == []
    assert ctx.inputs.response.content == MODEL_REFUSAL_BODY
    assert ctx.finished == {"output": MODEL_REFUSAL_BODY, "result_type": "answer"}
    assert modify.calls == [{"action": "cancel", "ids": ["collect"]}]
    assert engine.statuses["collect"] == TodoStatus.CANCELLED
    assert engine.statuses["script"] == TodoStatus.PENDING
    assert rail._open_todos == []
    updated = next(
        payload for event, payload in zip(session.events, session.payloads)
        if event == "todo.updated"
    )
    assert updated["todos"] == [{
        "id": "script",
        "content": "任务 script",
        "activeForm": "任务 script",
        "status": "pending",
    }]
    assert session.events == [
        "task.update",
        "todo_close_hold",
        "todo_close_drop",
        "todo.updated",
        "task.complete",
        "llm_output",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "versioned"])
async def test_refusal_publishes_committed_snapshot_without_rereading(mode):
    from unittest.mock import AsyncMock

    from openjiuwen.harness.tools.todo_store import TodoResult, decode_snapshot

    from jiuwenswarm.common.e2a.wire_codec import (
        encode_agent_chunk_for_wire,
        parse_agent_server_wire_chunk,
    )
    from jiuwenswarm.common.schema.agent import AgentResponseChunk
    from jiuwenswarm.common.todo_snapshot import TODO_SNAPSHOT_MODE
    from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import (
        _parse_stream_chunk,
    )

    rail, engine = _rail({"collect": TodoStatus.IN_PROGRESS, "script": TodoStatus.PENDING})
    snapshot = decode_snapshot({"plan_id": "P", "revision": 5, "todos": [
        {"id": "collect", "content": "collect", "status": "cancelled"},
        {"id": "script", "content": "script", "status": "pending"},
    ]})
    rail.engines["modify"] = SimpleNamespace(invoke=AsyncMock(return_value=TodoResult(
        {"message": "Successfully cancelled 1 task(s)"}, snapshot,
    )))
    rail._open_todos = [("collect", {"content": "collect"})]
    engine.error = AssertionError("Must use the cancellation receipt, not a later read")
    session = _FakeSession()
    session.write_stream = AsyncMock(wraps=session.write_stream)
    token = TODO_SNAPSHOT_MODE.set(mode)
    try:
        await rail._close_open_task_segment(session)
    finally:
        TODO_SNAPSHOT_MODE.reset(token)
    payload = next(payload for event, payload in zip(session.events, session.payloads) if event == "todo.updated")
    schema = next(call.args[0] for call in session.write_stream.await_args_list if call.args[0].type == "todo.updated")
    parsed = _parse_stream_chunk(schema)
    wire = encode_agent_chunk_for_wire(AgentResponseChunk(
        request_id="refusal", channel_id="web", payload=parsed,
    ), response_id="refusal", sequence=0)
    assert parse_agent_server_wire_chunk(wire).payload == {"event_type": "todo.updated", **payload}
    assert [row["id"] for row in payload["todos"]] == ["script"]
    if mode == "versioned":
        assert payload["todo_meta"] == {"plan_id": "P", "revision": 5}
    else:
        assert "todo_meta" not in payload


@pytest.mark.asyncio
async def test_refusal_does_not_announce_cancel_when_persist_fails() -> None:
    rail, engine = _rail({"collect": TodoStatus.IN_PROGRESS})
    rail.engines["modify"] = _FakeModify(engine, fail=True)
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))

    ctx = await _final_turn(rail, session, _CANNED_REFUSAL, usage_metadata=_refusal_usage())

    assert ctx.finished["result_type"] == "answer"
    assert engine.statuses["collect"] == TodoStatus.IN_PROGRESS
    assert "todo.updated" not in session.events
    assert "task.complete" not in session.events


@pytest.mark.asyncio
async def test_canned_refusal_without_open_todo_still_writes_the_body() -> None:
    rail, _ = _rail({})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())

    ctx = await _final_turn(
        rail, session, f"  {_CANNED_REFUSAL}\n", usage_metadata=_refusal_usage()
    )

    assert ctx.inputs.response.content == MODEL_REFUSAL_BODY
    assert ctx.finished["result_type"] == "answer"
    assert session.events == ["refusal_scrub_hold", "refusal_scrub_drop", "llm_output"]


def test_ordinary_or_quoted_text_is_not_a_canned_refusal() -> None:
    assert is_canned_model_refusal(_canned_response()) is True
    assert is_canned_model_refusal(_canned_response(content="口播稿已写完。")) is False
    quoted = "报道原句是：" + _CANNED_REFUSAL + "。这里继续写完核查和口播稿。" * 3
    assert is_canned_model_refusal(_canned_response(content=quoted)) is False


def test_refusal_needs_empty_reasoning_and_no_cache_hit() -> None:
    assert is_canned_model_refusal(
        _canned_response(reasoning_content="先核查来源再写稿。")
    ) is False
    assert is_canned_model_refusal(
        _canned_response(usage_metadata=_refusal_usage(reasoning_tokens=12))
    ) is False
    assert is_canned_model_refusal(
        _canned_response(usage_metadata=_refusal_usage(cache_read_tokens=128))
    ) is False
    assert is_canned_model_refusal(
        _canned_response(usage_metadata=_refusal_usage(cache_read_tokens=0))
    ) is True


@pytest.mark.asyncio
async def test_canned_refusal_with_tool_call_is_left_alone() -> None:
    rail, _ = _rail({"collect": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    call = ToolCall(id="call-search", type="function", name="web_flash", arguments="{}")

    ctx = await _final_turn(
        rail, session, _CANNED_REFUSAL, tool_calls=[call], usage_metadata=_refusal_usage()
    )

    assert ctx.finished is None
    assert ctx.inputs.response.tool_calls[0].name == "web_flash"
    assert "llm_output" not in session.events

@pytest.mark.asyncio
async def test_refusal_text_with_reasoning_is_not_stopped() -> None:
    rail, _ = _rail({})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())

    ctx = await _final_turn(
        rail,
        session,
        _CANNED_REFUSAL,
        reasoning_content="这段是正常推理。",
        usage_metadata=_refusal_usage(),
    )

    assert ctx.finished is None
    assert ctx.inputs.response.content == _CANNED_REFUSAL
    assert "llm_output" not in session.events


@pytest.mark.asyncio
async def test_nudge_tool_is_skipped_with_flash_tool_wording() -> None:
    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    nudge_ctx = _todo_ctx(session, "", call_id=f"{TODO_CLOSE_NUDGE_ID_PREFIX}abc")

    await rail.before_tool_call(nudge_ctx)

    assert was_skipped(nudge_ctx) is True
    msg = nudge_ctx.inputs.tool_result
    assert "[TODO_CLOSE_REQUIRED]" in msg
    assert "id=deliver" in msg
    assert 'todo(action="modify")' in msg
    assert "todo_modify" not in msg
    assert nudge_ctx.inputs.tool_msg.tool_call_id == f"{TODO_CLOSE_NUDGE_ID_PREFIX}abc"
    rail.engines["list"].statuses = {}
    await rail.after_tool_call(nudge_ctx)
    assert [todo_id for todo_id, _ in rail._open_todos] == ["deliver"]


@pytest.mark.asyncio
async def test_closed_todos_release_text_without_nudge() -> None:
    rail, engine = _rail({"deliver": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    engine.statuses = {"deliver": TodoStatus.COMPLETED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    ctx = await _final_turn(rail, session, "全部完成。")

    assert ctx.inputs.response.tool_calls == []
    assert session.events == [
        "task.update", "task.complete", "task.update",
        "refusal_scrub_hold", "refusal_scrub_release",
    ]


@pytest.mark.asyncio
async def test_stale_todos_without_write_this_invoke_are_ignored() -> None:
    rail, _ = _rail({"old": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "list"))

    ctx = await _final_turn(rail, session, "普通问答的回复。")

    assert ctx.inputs.response.tool_calls == []
    assert session.events == ["refusal_scrub_hold", "refusal_scrub_release"]


@pytest.mark.asyncio
async def test_resumed_invoke_refreshes_unfinished_todos_after_lazy_load() -> None:
    """续跑会话：本请求没碰 todo 工具，首个工作工具懒加载后，未完成项同样进入收尾催办。"""
    rail, engine = _rail({"done": TodoStatus.COMPLETED, "build": TodoStatus.IN_PROGRESS})
    modify = _FakeModify(engine)
    rail.engines["modify"] = modify
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace(session=session, inputs=SimpleNamespace(query=_envelope("继续"))))
    await rail.after_tool_call(_work_ctx(session))

    ctx = await _final_turn(rail, session, "页面已生成，其余稍后继续。")

    assert len(ctx.inputs.response.tool_calls) == 1
    assert ctx.inputs.response.content == ""
    assert rail._close_gate.used is True
    assert rail._open_todos == []
    assert session.events == ["task.start", "task.update", "todo_close_hold", "todo_close_drop"]
    # 只是读到的历史进行中项：催办不取消它，磁盘状态保持原样。
    assert modify.calls == []
    assert engine.statuses["build"] == TodoStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_refusal_after_lazy_start_closes_segment_without_cancelling() -> None:
    rail, engine = _rail({"build": TodoStatus.IN_PROGRESS})
    modify = _FakeModify(engine)
    rail.engines["modify"] = modify
    session = _FakeSession()
    # 卡片作答 / 权限确认后的恢复：用户输入是交互应答对象。
    await rail.before_invoke(SimpleNamespace(session=session, inputs=SimpleNamespace(query=InteractiveInput())))
    await rail.after_tool_call(_work_ctx(session))

    ctx = await _final_turn(rail, session, _CANNED_REFUSAL, usage_metadata=_refusal_usage())

    assert ctx.inputs.response.content == MODEL_REFUSAL_BODY
    assert ctx.finished == {"output": MODEL_REFUSAL_BODY, "result_type": "answer"}
    # 懒启动打开的任务段先收口，停止提示才落在回答气泡；本请求没碰过的任务不改写。
    assert session.events == [
        "task.start", "task.update",
        "todo_close_hold", "todo_close_drop",
        "task.complete", "llm_output",
    ]
    assert session.payloads[4]["task_id"] == "todo:build"
    assert session.payloads[4]["status"] == "skipped"
    assert modify.calls == []
    assert engine.statuses["build"] == TodoStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_new_question_does_not_reopen_leftover_task() -> None:
    """上一轮留下未完成任务时，新问题不重开旧任务卡，也不因旧任务被催办。"""
    rail, engine = _rail({"old": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(
        SimpleNamespace(session=session, inputs=SimpleNamespace(query=_envelope("帮我在工作区写一个说明文件")))
    )

    await rail.after_tool_call(_work_ctx(session))
    assert session.events == []

    final = await _final_turn(rail, session, "说明文件已写好。")
    assert final.inputs.response.tool_calls == []
    assert final.inputs.response.content == "说明文件已写好。"
    assert session.events == ["refusal_scrub_hold", "refusal_scrub_release"]

    # 模型在本轮调用了 todo 工具：之后照常按回执处理，这里只剩同步一份任务快照。
    engine.statuses["old"] = TodoStatus.COMPLETED
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert session.events[-1] == "task.update"
    assert rail._unfinished_todos == []


@pytest.mark.asyncio
async def test_resumed_invoke_nudges_first_text_only_reply() -> None:
    """续跑请求首轮就用文字收尾：未完成清单在请求开始时已加载，照样催办一次。"""
    rail, _ = _rail({"done": TodoStatus.COMPLETED, "build": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace(session=session, inputs=SimpleNamespace(query="继续")))
    assert [todo_id for todo_id, _ in rail._unfinished_todos] == ["build"]

    ctx = await _final_turn(rail, session, "其余部分稍后再做。")

    assert len(ctx.inputs.response.tool_calls) == 1
    assert session.events == ["todo_close_hold", "todo_close_drop"]


@pytest.mark.asyncio
async def test_new_question_first_text_only_reply_is_not_nudged() -> None:
    rail, _ = _rail({"old": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace(session=session, inputs=SimpleNamespace(query="新问题")))

    final = await _final_turn(rail, session, "新问题的回答。")

    assert final.inputs.response.tool_calls == []
    assert final.inputs.response.content == "新问题的回答。"
    assert session.events == ["refusal_scrub_hold", "refusal_scrub_release"]


@pytest.mark.parametrize(
    ("query", "resumed"),
    [
        ("继续", True),
        ("继续吧。", True),
        (_envelope("接着做"), True),
        (InteractiveInput(), True),
        ("帮我在工作区写一个说明文件", False),
        # 打字确认不算续跑：旧任务卡要等模型更新状态时才重新亮起。
        ("可以，开始生成吧", False),
        ("", False),
        (None, False),
    ],
)
def test_resume_turn_detection(query, resumed: bool) -> None:
    assert flash_todo_rail._is_resume_turn(SimpleNamespace(query=query)) is resumed


@pytest.mark.asyncio
async def test_tool_call_turn_releases_held_text() -> None:
    rail, _ = _rail({"regen": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    real_call = ToolCall(id="call-bash", type="function", name="bash", arguments="{}")
    ctx = _model_ctx(session, "继续生成页面。", tool_calls=[real_call])

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert ctx.inputs.response.tool_calls == [real_call]
    assert ctx.inputs.response.content == "继续生成页面。"
    assert session.events == ["task.update", "todo_close_hold", "todo_close_release"]


@pytest.mark.asyncio
async def test_truncated_or_last_iteration_ending_is_not_nudged() -> None:
    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    truncated = _model_ctx(session, "被截断的回复")
    truncated.inputs.response.finish_reason = "length"
    await rail.after_model_call(truncated)
    assert truncated.inputs.response.tool_calls == []

    for iteration in (4, 5):
        tail = await _final_turn(rail, session, "收尾回复", react_iteration=iteration)
        assert tail.inputs.response.tool_calls == []
        assert tail.inputs.response.content.startswith("收尾回复")
        assert "本轮仍未完成的待办：deliver" in tail.inputs.response.content
    assert rail._close_gate.used is False
    assert session.events == [
        "task.update",
        "refusal_scrub_hold",
        "refusal_scrub_release",
        "llm_output",
        "refusal_scrub_hold",
        "refusal_scrub_release",
        "llm_output",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("max_iterations", "nudged"), [(3, False), (4, True)])
async def test_nudge_needs_rounds_to_close_todo_and_rewrite_reply(max_iterations, nudged) -> None:
    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS})
    rail._agent._react_agent._config.max_iterations = max_iterations
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    ctx = await _final_turn(rail, session, "PPT 已生成，下载链接：/files/a.pptx", react_iteration=2)

    if nudged:
        assert ctx.inputs.response.content == ""
        assert session.events == ["task.update", "todo_close_hold", "todo_close_drop"]
    else:
        assert ctx.inputs.response.tool_calls == []
        assert ctx.inputs.response.content.startswith("PPT 已生成，下载链接：/files/a.pptx")
        assert "本轮仍未完成的待办：deliver" in ctx.inputs.response.content
        assert session.events == [
            "task.update", "refusal_scrub_hold", "refusal_scrub_release", "llm_output",
        ]


@pytest.mark.asyncio
async def test_load_failure_and_new_invoke_reset_state() -> None:
    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS}, error=RuntimeError("todo.json missing"))
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    ctx = await _final_turn(rail, session, "读取失败时不拦。")
    assert ctx.inputs.response.tool_calls == []

    rail.engines["list"].error = None
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    await _final_turn(rail, session, "第一次被拦。")
    assert rail._close_gate.used is True
    await rail.before_invoke(SimpleNamespace())
    assert rail._close_gate.used is False
    assert rail._open_todos == []


@pytest.mark.asyncio
async def test_gate_retries_failed_release_before_next_hold() -> None:
    gate = TodoCloseGate("todo")
    session = _FakeSession()
    await gate.arm(session, can_nudge=True)
    session.fail_writes = 1
    await gate.finish(session, dropped=False)
    assert session.events == ["todo_close_hold"]

    await gate.arm(session, can_nudge=True)
    assert session.events == ["todo_close_hold", "todo_close_release", "todo_close_hold"]


@pytest.mark.asyncio
async def test_gate_failed_drop_is_retried_and_never_released() -> None:
    gate = TodoCloseGate("todo")
    session = _FakeSession()
    await gate.arm(session, can_nudge=True)
    assert gate.attach(AssistantMessage(content="草稿", tool_calls=[]), can_nudge=True) is True
    session.fail_writes = 1
    await gate.finish(session, dropped=True)
    assert session.events == ["todo_close_hold"]

    await gate.finish(session, dropped=False)
    assert session.events == ["todo_close_hold", "todo_close_drop"]


def test_rail_is_not_inherited_by_general_purpose_subagent() -> None:
    from openjiuwen.harness.factory import _inject_general_purpose_subagent

    todo_rail = FlashTodoRail()
    specs = _inject_general_purpose_subagent(
        [],
        add_general_purpose_agent=True,
        resolved_language="cn",
        rails=[todo_rail],
        system_prompt=None,
        tools=None,
        mcps=None,
        model=None,
        skills=None,
    )

    gp_rails = list(getattr(specs[0], "rails", None) or [])
    assert gp_rails
    assert all(rail is not todo_rail for rail in gp_rails)


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [None, SimpleNamespace(_react_agent=None)])
async def test_unknown_iteration_limit_never_nudges(agent) -> None:
    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS})
    rail._agent = agent
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    # Whether "jiuwenswarm" propagates depends on logging setup, so caplog may
    # see each record 0 or 2 times; count through our own handler instead.
    rail_logger = logging.getLogger(flash_todo_rail.__name__)
    handler = _RecordingHandler()
    old_level = rail_logger.level
    rail_logger.addHandler(handler)
    rail_logger.setLevel(logging.WARNING)
    try:
        first = await _final_turn(rail, session, "第一次收尾")
        second = await _final_turn(rail, session, "第二次收尾")
    finally:
        rail_logger.removeHandler(handler)
        rail_logger.setLevel(old_level)

    assert first.inputs.response.content.startswith("第一次收尾")
    assert "本轮仍未完成的待办：deliver" in first.inputs.response.content
    assert second.inputs.response.tool_calls == []
    assert session.events == [
        "task.update",
        "refusal_scrub_hold",
        "refusal_scrub_release",
        "llm_output",
        "refusal_scrub_hold",
        "refusal_scrub_release",
        "llm_output",
    ]
    assert len([r for r in handler.records if "react iteration unknown" in r.getMessage()]) == 1


@pytest.mark.asyncio
async def test_call_outside_react_loop_is_not_nudged() -> None:
    rail, _ = _rail({"deliver": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    ctx = await _final_turn(rail, session, "循环外的模型调用", react_iteration=0)

    assert ctx.inputs.response.tool_calls == []
    assert ctx.inputs.response.content == "循环外的模型调用"
    assert session.events == ["task.update", "refusal_scrub_hold", "refusal_scrub_release"]


@pytest.mark.asyncio
async def test_pending_only_work_gets_one_continuation_then_incomplete_notice() -> None:
    rail, engine = _rail({"env": TodoStatus.COMPLETED, "pages": TodoStatus.PENDING,
                          "build": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    first = await _final_turn(rail, session, "继续更新 pages，然后开始 build。")
    assert len(first.inputs.response.tool_calls) == 1
    assert rail._open_todos == []
    assert rail._close_gate.used is True
    nudge = _todo_ctx(session, "", call_id=first.inputs.response.tool_calls[0].id)
    await rail.before_tool_call(nudge)
    assert was_skipped(nudge) is True
    assert "id=pages status=pending" in nudge.inputs.tool_result
    assert "实际调用工具执行" in nudge.inputs.tool_result
    assert "保留真实状态" in nudge.inputs.tool_result

    second = await _final_turn(rail, session, "接下来继续生成。")
    assert second.inputs.response.tool_calls == []
    assert "pages (pending)" in second.inputs.response.content
    assert "build (pending)" in second.inputs.response.content
    assert "env" not in second.inputs.response.content
    assert session.payloads[-1]["content"] in second.inputs.response.content
    assert engine.statuses["pages"] == engine.statuses["build"] == TodoStatus.PENDING


@pytest.mark.asyncio
async def test_completion_after_nudge_has_no_incomplete_notice() -> None:
    rail, engine = _rail({"build": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await _final_turn(rail, session, "开始构建。")
    engine.statuses["build"] = TodoStatus.COMPLETED
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    final = await _final_turn(rail, session, "PPT 已实际生成并保存。")
    assert final.inputs.response.content == "PPT 已实际生成并保存。"
    assert final.inputs.response.tool_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["interruption", "cancelled", "force_finish"])
async def test_pending_work_does_not_override_waiting_or_stopped_request(blocked) -> None:
    import asyncio

    rail, _ = _rail({"build": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    ctx = _model_ctx(session, "请确认后再继续。")
    if blocked == "interruption":
        session.get_state = lambda _key: {"waiting": True}
    elif blocked == "cancelled":
        ctx.exception = asyncio.CancelledError()
    else:
        ctx.has_force_finish_request = True
    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    assert ctx.inputs.response.content == "请确认后再继续。"
    assert ctx.inputs.response.tool_calls == []
    # 任务快照事件照发；等待/停止状态下不得有催办或收口动作。
    assert session.events == ["task.update"]
    assert rail._close_gate.used is False


@pytest.mark.asyncio
async def test_failed_mutation_does_not_arm_historical_pending_work() -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    rail, _ = _rail({"old": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    ctx = _todo_ctx(session, "modify")
    ctx.inputs.tool_result = ToolOutput(success=False, error="invalid arguments")
    await rail.after_tool_call(ctx)
    final = await _final_turn(rail, session, "本次操作失败。")
    assert final.inputs.response.content == "本次操作失败。"
    assert final.inputs.response.tool_calls == []


@pytest.mark.asyncio
async def test_missing_session_does_not_publish_another_sessions_remaining_work() -> None:
    rail, _ = _rail({"build": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    final = await _final_turn(rail, None, "没有会话的模型回复。")
    assert final.inputs.response.content == "没有会话的模型回复。"
    assert final.inputs.response.tool_calls == []
    assert session.events == ["task.update"]


@pytest.mark.asyncio
async def test_saved_reminder_does_not_trigger_execution_nudge() -> None:
    from unittest.mock import AsyncMock

    from jiuwenswarm.agents.harness.common.tools.todo_resume import mark_persistent_todo

    rail, engine = _rail({})
    item = SimpleNamespace(id="later", content="明天提醒", status=TodoStatus.PENDING, meta_data={})
    mark_persistent_todo(item)
    engine.load_todos = AsyncMock(return_value=[item])
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    final = await _final_turn(rail, session, "已记下提醒。")
    assert final.inputs.response.content == "已记下提醒。"
    assert final.inputs.response.tool_calls == []


@pytest.mark.asyncio
async def test_reminder_query_survives_card_answer_but_not_a_new_user_message():
    from jiuwenswarm.agents.harness.common.tools.todo_resume import read_turn_user_query

    rail, _ = _rail({})
    session = _FakeSession()
    state = {}
    session.update_state = state.update
    session.get_state = state.get
    request = "添加待办：提交测试报告"
    for query, expected in [
        (InteractiveInput(_envelope(request)), request),
        (InteractiveInput(), request),
        (_envelope("我有哪些待办事项？"), "我有哪些待办事项？"),
        (_envelope(""), ""),
    ]:
        await rail.before_invoke(SimpleNamespace(session=session, inputs=SimpleNamespace(query=query)))
        assert read_turn_user_query(session) == expected
