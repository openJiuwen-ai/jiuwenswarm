# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Flash-only publication contract. Use real Core receipts and both adapter codecs."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.tools.todo_store import TodoResult, TodoSnapshot

from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as guard_module
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.agents.harness.flash.rails.flash_stream_event_rail import FlashStreamEventRail
from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import _parse_stream_chunk
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import JiuwenSwarmFlashAdapter
from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk


class Session:
    def __init__(self, sid="s", rid="r"):
        self.sid = sid
        self.rid = rid
        self.events = []
        self.fail = None
        self.gate = None
        self.blocked = asyncio.Event()

    def get_session_id(self):
        return self.sid

    def get_state(self, key):
        return {"request_id": self.rid} if key == "turn_finalizer_request" else None

    async def write_stream(self, frame):
        if self.fail == len(self.events):
            raise OSError("injected")
        if self.gate is not None:
            self.blocked.set()
            await self.gate.wait()
        self.events.append(frame)

    def kinds(self):
        return [frame.type for frame in self.events]


def snapshot(rev, *states, plan="P"):
    rows = [{"id": key, "content": key, "activeForm": f"doing {key}", "status": state}
            for key, state in zip("ABCDE", states)]
    return TodoSnapshot(rows, plan, rev)


def tool(session, snap=None, action="modify", *, state="committed", name="todo"):
    result = TodoResult({}, snap, commit_state=state)
    return NS(session=session, extra={}, exception=None, inputs=ToolCallInputs(
        tool_name=name, tool_args={"action": action}, tool_call=NS(id="c"), tool_result=result,
    ))


def model(session, text):
    return NS(session=session, inputs=NS(response=AssistantMessage(content=text), react_iteration=1),
              extra={}, exception=None)


async def build(session, restore=None):
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    stream = adapter._stream_event_rail = adapter._build_stream_event_rail()
    rail = adapter._task_planning_rail = FlashTodoRail()
    rail._agent = NS(_react_agent=NS(_config=NS(max_iterations=8)))
    rail.engines["list"] = NS(load_todos=AsyncMock(return_value=NS(snapshot=restore)))
    adapter._bind_flash_task_outputs([stream, rail])
    await rail.before_invoke(NS(session=session, inputs=NS(query="继续" if restore else "new")))
    return adapter, rail, stream


@pytest.mark.asyncio
async def test_projection_and_boundary_order():
    s = Session()
    adapter, rail, stream = await build(s)
    assert isinstance(stream, JiuSwarmStreamEventRail) and stream.priority == 80
    assert stream.get_callbacks().keys() == JiuSwarmStreamEventRail().get_callbacks().keys()
    first = snapshot(7, "in_progress", "pending", "pending")
    first.todos.insert(0, {"id": "memo", "content": "later", "meta_data": {"persistent": True}})
    await rail.after_tool_call(tool(s, first, "create"))
    await rail.after_tool_call(tool(s, snapshot(8, "completed", "cancelled", "in_progress")))
    assert s.kinds() == ["task.update", "task.start", "task.complete", "task.start",
                         "task.complete", "task.start", "task.update"]
    assert s.events[1].payload["task_index"] == 0
    assert s.events[2].payload["status"] == "succeeded"
    assert s.events[4].payload["status"] == "skipped"
    msg = _parse_stream_chunk(s.events[-1])
    assert msg == parse_stream_chunk(s.events[-1])
    assert msg["todo_meta"] == {"plan_id": "P", "revision": 8}
    assert msg["cancelled_tasks"] == msg["completed_tasks"] == msg["in_progress_tasks"] == 1
    assert [t["task_index"] for t in msg["tasks"]] == [0, 1, 2]
    assert msg["tasks"][2]["activeForm"] == "doing C"
    assert msg["tasks"][1]["status"] == "cancelled"
    history = adapter.project_task_history(snapshot(8, "completed", "cancelled", "in_progress"), None, "officeclaw")
    assert {k: v for k, v in history.items() if k != "timestamp"} == {
        k: v for k, v in msg.items() if k != "timestamp"}
    await stream._emit_todo_updated(s, "s")
    assert len(s.events) == 7
    assert rail.task_summary("r")["unfinished_todo_ids"] == ["C"]
    await rail.after_tool_call(tool(s, snapshot(9)))
    assert s.events[-2].payload["status"] == "skipped"
    assert s.events[-1].payload["tasks"] == []
    assert rail.task_summary("r")["outcome"] == "no_todos"


@pytest.mark.asyncio
async def test_stale_plan_and_read_only_no_effect():
    s = Session()
    _, rail, _ = await build(s)
    current = snapshot(8, "pending", "completed")
    for call in (tool(s, current), tool(s, snapshot(7)), tool(s, current),
                 tool(s, snapshot(9), state="not_needed"), tool(s, snapshot(9), "list"),
                 tool(s, snapshot(9), "get")):
        await rail.after_tool_call(call)
    assert s.kinds() == ["task.update"]
    assert s.events[0].payload["tasks"][1]["status"] == "completed"
    rail.engines["list"].load_todos.assert_not_called()
    await rail.after_tool_call(tool(s, snapshot(1, "pending", plan="new"), "create"))
    await rail.after_tool_call(tool(s, snapshot(10)))
    assert rail._todo_revision == 1 and len(s.events) == 2
    assert s.events[-1].payload["todo_meta"]["plan_id"] == "new"


@pytest.mark.asyncio
async def test_overlapping_writes_do_not_roll_back_guards():
    s = Session()
    _, rail, _ = await build(s)
    s.gate = asyncio.Event()
    first = asyncio.create_task(rail.after_tool_call(tool(s, snapshot(7, "in_progress", "pending"), "create")))
    await asyncio.wait_for(s.blocked.wait(), 1)
    second = asyncio.create_task(rail.after_tool_call(tool(s, snapshot(8, "completed", "in_progress"))))
    s.gate.set()
    await asyncio.gather(first, second)
    assert [f.payload["todo_meta"]["revision"] for f in s.events if f.type == "task.update"] == [7, 8]
    assert [key for key, _ in rail._unfinished_todos] == ["B"]
    assert [key for key, _ in rail._open_todos] == ["B"]


@pytest.mark.asyncio
async def test_recover_same_version_does_not_close_twice():
    s = Session()
    _, rail, _ = await build(s, snapshot(7, "in_progress"))
    await rail.after_tool_call(tool(s, name="bash"))
    assert s.kinds() == ["task.update", "task.start"]
    s.fail = 3
    done = tool(s, snapshot(8, "completed"))
    await rail.after_tool_call(done)
    assert rail._plan.written_revision == 7 and rail._plan.revision == 8
    assert s.kinds()[-1] == "task.complete"
    s.fail = None
    await rail.after_tool_call(done)
    assert rail._plan.written_revision == 8
    assert s.kinds() == ["task.update", "task.start", "task.complete", "task.update"]
    rail.engines["list"].load_todos.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [0, 1, 2, None])
async def test_prefix_and_timeout(fail):
    s = Session()
    s.fail = fail
    stream = FlashStreamEventRail()
    frames = tuple(OutputSchema(type=k, index=0, payload={"task_id": "todo:A"})
                   for k in ("task.start", "task.complete", "task.start"))
    assert await stream.publish_tasks(s, frames, request_id="r", plan_id="p", revision=1) == (
        3 if fail is None else fail, fail)
    s.fail = None
    s.gate = asyncio.Event()
    stream.task_write_timeout = 0.01
    assert await stream.publish_tasks(s, frames, request_id="r", plan_id="p", revision=1) == (0, 0)


@pytest.mark.asyncio
async def test_stop_and_rebind():
    s = Session()
    adapter, rail, stream = await build(s)
    await rail.after_tool_call(tool(s, snapshot(2, "in_progress")))
    assert await adapter._cancel_pending_todos("s") is None
    await rail.after_tool_call(tool(s, snapshot(3, "cancelled")))
    assert len(s.events) == 1 and rail.task_summary("r") is None
    rail.update_disabled_tools(["todo"])
    adapter._bind_flash_task_outputs()
    assert rail._publish_tasks is None
    rail.update_disabled_tools([])
    adapter._stream_event_rail = FlashStreamEventRail()
    with pytest.raises(RuntimeError):
        adapter._bind_flash_task_outputs([stream, rail])
    adapter._bind_flash_task_outputs()
    assert rail._publish_tasks.__self__ is adapter._stream_event_rail


@pytest.mark.asyncio
async def test_only_unfinished_tasks_spend_the_todo_nudge():
    s = Session()
    _, rail, _ = await build(s)
    ctx = model(s, "first answer")
    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    assert not ctx.inputs.response.tool_calls
    await rail.after_tool_call(tool(s, snapshot(7, "pending"), "create"))
    ctx = model(s, "not finished")
    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    call = ctx.inputs.response.tool_calls[0]
    assert ctx.inputs.response.content == ""
    feedback = tool(s)
    feedback.inputs.tool_call = call
    await rail.before_tool_call(feedback)
    assert "id=A" in feedback.inputs.tool_msg.content
    ctx = model(s, "second answer")
    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    assert not ctx.inputs.response.tool_calls
    assert "A (pending)" in ctx.inputs.response.content
    assert s.kinds().count("todo_close_hold") == 1
    assert s.kinds().count("todo_close_drop") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["hold", "drop", "released", "ok"])
async def test_drop_requires_confirmation_from_stream(failure):
    s = Session()
    _, rail, _ = await build(s)
    await rail.after_tool_call(tool(s, snapshot(7, "pending"), "create"))
    rail.set_streaming(True)
    write = s.write_stream

    async def control(frame):
        if frame.type == "todo_close_drop" and failure != "drop":
            rail.confirm_answer_drop(frame.payload["flash_drop"], failure != "released")
        if frame.type == "todo_close_" + failure:
            raise OSError("injected")
        await write(frame)

    s.write_stream = control
    ctx = model(s, "original")
    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    assert bool(ctx.inputs.response.tool_calls) == (failure == "ok")
    if failure != "ok":
        assert ctx.inputs.response.content == "original"
        assert not rail._close_gate.used


@pytest.mark.asyncio
async def test_expired_call_cannot_mutate_replacement():
    s = Session()
    _, rail, _ = await build(s)
    await rail.after_tool_call(tool(s, snapshot(1, "pending"), "create"))
    ready = asyncio.Event()

    async def late():
        await ready.wait()
        await rail.after_tool_call(tool(s, snapshot(9, "completed")))

    pending = asyncio.create_task(late())
    s.rid = "next"
    await rail.before_invoke(NS(session=s, inputs=NS(query="new")))
    await rail.after_tool_call(tool(s, snapshot(1, "in_progress", plan="Q"), "create"))
    ready.set()
    await pending
    assert len(s.events) == 2 and rail._plan.plan_id == "Q"
    assert rail.task_summary("next")["outcome"] == "closed_unconfirmed"


@pytest.mark.asyncio
async def test_compat_projection_keeps_cancellation_and_status():
    s = Session()
    adapter, rail, stream = await build(s)
    stream.task_format = "task"
    data = snapshot(2, "pending", "completed", "cancelled")
    await rail.after_tool_call(tool(s, data))
    assert s.kinds() == ["task.update"]
    live = _parse_stream_chunk(s.events[0])
    history = adapter.project_task_history(data, None, "web")
    for frame in (live, history):
        assert frame.pop("timestamp") > 0
    assert live == history
    assert [row["status"] for row in s.events[0].payload["tasks"]] == ["pending", "completed", "cancelled"]


@pytest.mark.asyncio
async def test_real_todo_engine_and_core_stream(tmp_path, monkeypatch):
    """Actual Core dispatch, file CAS, both bound Rails, no external model or files."""
    import json
    from uuid import uuid4

    from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig, ToolCall
    from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.session.agent import Session as CoreSession
    from openjiuwen.harness import create_deep_agent

    from jiuwenswarm.agents.harness.flash.rails import flash_todo_rail

    sid = "test-" + uuid4().hex
    (tmp_path / "sessions" / sid).mkdir(parents=True)
    monkeypatch.setattr(flash_todo_rail, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *_: None)
    steps = iter([
        {"action": "create", "todos": [
            {"id": "A", "content": "collect", "activeForm": "collecting", "status": "in_progress"},
            {"id": "B", "content": "check", "activeForm": "checking", "status": "pending"},
        ]},
        {"action": "list"},
        {"action": "modify", "modify_action": "update", "todos": [
            {"id": "A", "status": "completed"}, {"id": "B", "status": "cancelled"}
        ]},
    ])

    class Model:
        model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="fake", api_base="https://fake.invalid",
        )
        model_config = ModelRequestConfig(model_name="fake")

        async def invoke(self, messages, **kwargs):
            args = next(steps, None)
            if args is None:
                return AssistantMessage(content="finished")
            return AssistantMessage(content="", tool_calls=[ToolCall(
                id=uuid4().hex, type="function", name="todo", arguments=json.dumps(args)
            )])

        async def stream(self, messages, **kwargs):
            response = await self.invoke(messages, **kwargs)
            yield AssistantMessageChunk(content=response.content, tool_calls=response.tool_calls)

    rail, stream = FlashTodoRail(), FlashStreamEventRail()
    rail.bind_task_outputs(stream.publish_tasks)
    await Runner.start()
    core = create_deep_agent(model=Model(), tools=[], rails=[rail, stream], system_prompt="Test",
                             enable_task_loop=False, max_iterations=6, workspace=str(tmp_path))
    try:
        await core._ensure_initialized()
        session = CoreSession(session_id=sid, card=core.card)
        await session.pre_run(inputs={"query": "tasks"})
        frames = [frame async for frame in core.stream({"query": "tasks"}, session=session)]
        await session.post_run()
        events = [frame for frame in frames if frame.type in ("task.update", "todo.updated")]
        assert [e.type for e in events] == ["task.update", "task.update"]
        assert [e.payload["todo_meta"]["revision"] for e in events] == [1, 2]
        assert [t["status"] for t in events[-1].payload["tasks"]] == ["completed", "cancelled"]
        assert [frame.type for frame in frames if frame.type in ("task.start", "task.complete")] == [
            "task.start", "task.complete", "task.start", "task.complete",
        ]
        persisted = await rail.engines["list"].read_todos(sid)
        assert persisted.snapshot.revision == 2
        assert persisted.snapshot.plan_id == events[-1].payload["todo_meta"]["plan_id"]
        assert [row["status"] for row in persisted.snapshot.todos] == ["completed", "cancelled"]
    finally:
        await core.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("combined", [False, True])
async def test_only_legacy_file_notice_and_root_terminal_are_suppressed(monkeypatch, combined):
    from jiuwenswarm.common.schema.agent import AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter, todo, _ = await build(Session())
    recovery = {"event_type": "chat.system_notice", "content": "recovering"}
    final = {"event_type": "chat.final", "content": "ok"}

    async def run(self, request, inputs):
        for payload in (recovery, final, {"event_type": "chat.system_notice",
                                         "notice_type": "undelivered_artifacts"},
                        {"event_type": "turn.complete"}):
            yield AgentResponseChunk(request_id="r", channel_id="officeclaw", payload=payload,
                                     is_complete=combined and payload["event_type"] == "turn.complete")
        if not combined:
            yield AgentResponseChunk(request_id="r", channel_id="officeclaw", is_complete=True)

    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "process_message_stream_impl", run)
    req = NS(request_id="r", channel_id="officeclaw")
    frames = [chunk async for chunk in adapter.process_message_stream_impl(req, {})]
    assert [frame.payload or None for frame in frames] == [recovery, final, None]
    assert frames[-1].is_complete and not todo._close_gate.streaming
    todo.engines["list"].load_todos.assert_not_called()


@pytest.mark.asyncio
async def test_guard_switch_and_confirmed_refusal_use_same_publication():
    s = Session()
    _, rail, _ = await build(s)
    await rail.after_tool_call(tool(s, snapshot(7, "in_progress", "pending"), "create"))
    await rail.after_tool_call(tool(s, name="bash"))
    invoke = AsyncMock(side_effect=[
        TodoResult({}, snapshot(8, "pending", "in_progress"), commit_state="committed"),
        TodoResult({}, snapshot(8, "pending", "in_progress"), commit_state="not_needed"),
        TodoResult({}, snapshot(9, "pending", "cancelled"), commit_state="committed"),
    ])
    rail.engines["modify"] = NS(invoke=invoke)
    assert await rail._auto_advance_declaration(s, 2)
    assert s.kinds()[-3:] == ["task.complete", "task.start", "task.update"]
    assert s.events[-3].payload["status"] == "skipped"
    await rail._close_open_task_segment(s)
    assert len(s.events) == 5 and rail._open_todos[0][0] == "B"
    await rail._close_open_task_segment(s)
    assert s.kinds()[-2:] == ["task.complete", "task.update"]
    assert s.events[-1].payload["tasks"][1]["status"] == "cancelled"
    assert rail._open_todos == []
    assert rail.task_summary("r")["unfinished_todo_ids"] == ["A"]
    assert "todo.updated" not in s.kinds()


@pytest.mark.asyncio
async def test_conflict_uses_authoritative_snapshot_and_duplicate_title_keeps_open_segment():
    s = Session()
    _, rail, _ = await build(s)
    original = snapshot(8, "in_progress", "pending")
    await rail.after_tool_call(tool(s, original, "create"))
    await rail.after_tool_call(tool(s, name="bash"))
    rail.engines["list"].load_todos.return_value = NS(snapshot=original)
    await rail.after_tool_call(tool(s, snapshot(8, "completed", "pending")))
    rail.engines["list"].load_todos.assert_awaited_once()
    assert s.kinds() == ["task.update", "task.start"]
    changed = snapshot(9, "in_progress", "pending")
    changed.todos[0]["activeForm"] = "new label"
    await rail.after_tool_call(tool(s, changed))
    assert s.kinds()[-1] == "task.update" and len(s.events) == 3
    assert s.events[-1].payload["tasks"][0]["activeForm"] == "new label"
    await rail.after_tool_call(tool(s, snapshot(10, "completed", "pending")))
    await rail.after_tool_call(tool(s, snapshot(11, "in_progress", "pending")))
    assert s.kinds()[-4:] == ["task.complete", "task.update", "task.start", "task.update"]
    assert rail._plan.segment == 2


@pytest.mark.asyncio
async def test_work_before_create_only_in_same_batch_and_no_generation_leak():
    s = Session()
    _, rail, _ = await build(s)
    rail._plan.generation = "now"
    old = snapshot(1, "completed")
    old.todos[0]["generation_token"] = "previous"
    await rail.after_tool_call(tool(s, old, "create"))
    assert not s.events
    await rail.after_tool_call(tool(s, name="bash"))
    await rail.after_tool_call(tool(s, snapshot(2, "in_progress"), "create"))
    assert s.kinds() == ["task.update", "task.start"]


@pytest.mark.asyncio
async def test_partial_publish_and_newer_recovery_skip_old_list():
    s = Session()
    _, rail, _ = await build(s)
    await rail.after_tool_call(tool(s, snapshot(7, "in_progress"), "create"))
    await rail.after_tool_call(tool(s, name="bash"))
    s.fail = 3
    await rail.after_tool_call(tool(s, snapshot(8, "completed")))
    s.fail = None
    await rail.after_tool_call(tool(s, snapshot(9, "completed", "in_progress")))
    assert s.kinds() == ["task.update", "task.start", "task.complete", "task.start", "task.update"]
    assert [e.payload["todo_meta"]["revision"] for e in s.events if e.type == "task.update"] == [7, 9]


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["paused", "stop", "failed", "no_todos", "child"])
async def test_adapter_terminal_only_on_final_result(monkeypatch, end):
    from jiuwenswarm.common.schema.agent import AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    s = Session()
    adapter, _, _ = await build(s)
    adapter._is_session_scoped_adapter = True

    async def run(self, request, inputs):
        if end == "stop":
            await self._cancel_pending_todos("s")
        if end == "child":
            for child_event in ("execution.error", "turn.complete"):
                yield AgentResponseChunk(request_id="r", channel_id="officeclaw", payload={
                    "event_type": child_event, "stream_source_id": "subagent-1",
                })
        event = "chat.error" if end == "failed" else "chat.final"
        yield AgentResponseChunk(request_id="r", channel_id="officeclaw", payload={"event_type": event})
        payload = {"event_type": "chat.invocation_paused"} if end == "paused" else None
        yield AgentResponseChunk(request_id="r", channel_id="officeclaw", payload=payload, is_complete=True)

    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "process_message_stream_impl", run)
    req = NS(request_id="r", channel_id="officeclaw")
    frames = [chunk async for chunk in adapter.process_message_stream_impl(req, {})]
    if end == "child":
        assert [frame.payload.get("stream_source_id") for frame in frames[:2]] == ["subagent-1", "subagent-1"]
        frames = frames[2:]
    payloads = [frame.payload or {} for frame in frames]
    summaries = [payload for payload in payloads if payload.get("event_type") == "turn.complete"]
    assert not summaries
    assert len(frames) == 2 and frames[-1].is_complete
    assert payloads[0]["event_type"] == ("chat.error" if end == "failed" else "chat.final")
    if end == "paused":
        assert payloads[-1]["event_type"] == "chat.invocation_paused"


def test_cold_assembly_binds_actual_factory_once_and_does_not_replace_common_rail(monkeypatch):
    from unittest.mock import Mock
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep, interface_flash
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    config = adapter._apply_flash_react_override({"react": {}})
    monkeypatch.setattr(interface_deep, "get_config", lambda: config)
    monkeypatch.setattr(interface_flash, "get_config", lambda: config)
    adapter._model = adapter._instance = adapter._checkpointer = None
    adapter._config_cache = config["react"]
    adapter._config_base_cache = config
    adapter._instance_overrides = {}
    for name in dir(adapter):
        if name.startswith("_build_") and name not in {
            "_build_agent_rails", "_build_stream_event_rail", "_build_task_planning_rail",
            "_build_turn_finalizer_rail", "_build_flash_artifact_post_process_rail",
        }:
            monkeypatch.setattr(adapter, name, Mock(return_value=None))
    monkeypatch.setattr(interface_deep, "_load_extra_rails_from_env", lambda: [])
    monkeypatch.setattr(interface_deep, "_build_context_processor_rail", lambda **_: None)
    monkeypatch.setattr(adapter, "_filesystem_rail_enabled_for_profile", lambda: False)
    monkeypatch.setattr(adapter, "_task_execution_rail_enabled", lambda: False)
    for name in ("_build_heartbeat_rail", "_build_avatar_rail", "_build_llm_retry_rail",
                 "_build_skill_protocol_prompt_rail"):
        monkeypatch.setattr(interface_deep, name, Mock(return_value=None))
    monkeypatch.setattr(interface_flash, "_build_skill_protocol_prompt_rail", lambda: None)
    rails = adapter._build_agent_rails(config["react"], config, mode="flash")
    streams = [r for r in rails if isinstance(r, JiuSwarmStreamEventRail)]
    assert streams == [adapter._stream_event_rail]
    assert type(streams[0]) is FlashStreamEventRail
    assert type(JiuWenSwarmDeepAdapter._build_stream_event_rail()) is JiuSwarmStreamEventRail
    assert adapter._task_planning_rail._publish_tasks.__self__ is streams[0]
    assert getattr(adapter, "_turn_finalizer_rail", None) is None
    assert adapter._task_planning_rail.turn_guard is adapter._flash_artifact_post_process_rail
    with pytest.raises(RuntimeError):
        adapter._bind_flash_task_outputs([*rails, streams[0]])


@pytest.mark.asyncio
@pytest.mark.parametrize("event, code, reason", [
    ({"event_type": "execution.error", "code": "round_failed", "message": "执行失败"}, "round_failed", "执行失败"),
    ({"event_type": "chat.error", "code": "llm_first_chunk_timeout", "error": "首包超时"},
     "llm_first_chunk_timeout", "首包超时"),
    ({"event_type": "chat.error", "error": "调用失败"}, "tool_failed", "调用失败"),
    ({"event_type": "chat.error", "error_type": "model_error"}, "model_error", "已记录原因"),
])
async def test_flash_terminal_error_fields(monkeypatch, event, code, reason):
    from jiuwenswarm.common.schema.agent import AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter, _, _ = await build(Session())
    adapter._is_session_scoped_adapter = True

    async def run(self, request, inputs):
        yield AgentResponseChunk(request_id="r", channel_id="officeclaw", payload=event)
        yield AgentResponseChunk(request_id="r", channel_id="officeclaw", is_complete=True)

    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "process_message_stream_impl", run)
    request = NS(request_id="r", channel_id="officeclaw")
    frames = [chunk async for chunk in adapter.process_message_stream_impl(request, {})]
    assert len(frames) == 2 and frames[0].payload == event and frames[-1].is_complete
    error_type = frames[0].payload.get("error_type") or frames[0].payload.get("code")
    assert error_type == event.get("error_type", event.get("code"))


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["create", "restore", "recover"])
async def test_step_guard_and_stream_exclude_legacy_reminders(origin):
    s = Session()
    memo = {"id": "memo", "content": "备忘", "status": "pending", "meta_data": {"persistent": True}}
    current = snapshot(7, "pending", "in_progress")
    current.todos.insert(0, memo)
    _, rail, _ = await build(s, current if origin == "restore" else None)
    if origin == "create":
        await rail.after_tool_call(tool(s, current, "create"))
    elif origin == "recover":
        await rail.after_tool_call(tool(s, snapshot(6, "pending", "pending"), "create"))
        rail.engines["list"].load_todos.return_value = NS(snapshot=current)
        await rail.after_tool_call(tool(s, snapshot(6, "in_progress", "pending")))
    updated = snapshot(8, "in_progress", "pending")
    updated.todos.insert(0, memo)
    invoke = AsyncMock(return_value=TodoResult({}, updated, commit_state="committed"))
    rail.engines["modify"] = NS(invoke=invoke)
    # The first visible execution task is A, even if an old reminder precedes it on disk.
    await rail._track_step_declaration(model(s, "[当前步骤: 1 整理资料]"))
    invoke.assert_awaited_once_with({"action": "update", "todos": [
        {"id": "B", "status": "pending"}, {"id": "A", "status": "in_progress"},
    ]}, session=s)
    assert [row["id"] for row in rail._todo_rows] == ["A", "B"]
    payload = s.events[-1].payload
    assert [(t["task_id"], t["task_index"]) for t in payload["tasks"]] == [("todo:A", 0), ("todo:B", 1)]
    assert rail.task_summary("r")["todo_summary"]["total"] == 2


@pytest.mark.asyncio
async def test_detached_tool_callback_cannot_claim_next_round():
    from contextvars import Context

    s = Session()
    _, rail, _ = await build(s)
    previous = tool(s, snapshot(9, "completed"), "create")
    await asyncio.create_task(rail.before_tool_call(previous), context=Context())
    s.rid = "next"
    await rail.before_invoke(NS(session=s, inputs=NS(query="new")))
    await asyncio.create_task(rail.after_tool_call(previous), context=Context())
    assert not s.events
    current = tool(s, snapshot(1, "pending", plan="Q"), "create")
    await asyncio.create_task(rail.before_tool_call(current), context=Context())
    await asyncio.create_task(rail.after_tool_call(current), context=Context())
    assert [event.payload["todo_meta"] for event in s.events] == [{"plan_id": "Q", "revision": 1}]


@pytest.mark.asyncio
async def test_flash_task_batch_validation_precedes_any_write():
    s = Session()
    stream = FlashStreamEventRail()
    stream.bind_request("r", "versioned")
    start = OutputSchema(type="task.start", index=0, payload={"task_id": "todo:A"})
    update = OutputSchema(type="task.update", index=0, payload={
        "tasks": [], "todo_meta": {"plan_id": "P", "revision": 2},
    })
    with pytest.raises(ValueError, match="Inconsistent"):
        await stream.publish_tasks(s, [start, update], request_id="r", plan_id="P", revision=1)
    with pytest.raises(ValueError, match="Inconsistent"):
        await stream.publish_tasks(s, [update, start], request_id="r", plan_id="P", revision=2)
    assert await stream.publish_tasks(s, [start], request_id="old", plan_id="P", revision=2) == (0, 0)
    stream.stop_request()
    assert await stream.publish_tasks(s, [start], request_id="r", plan_id="P", revision=2) == (0, 0)
    assert not s.events


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    "both", "release", "write_failure", "delivery_only", "refusal", "refusal_delivery_only",
    "file_drop_failure", "budget", "contract", "cancelled", "empty",
])
async def test_delivery_guard_and_tasks_share_one_decision(tmp_path, monkeypatch, scenario):
    """当前 Flash 的待办催办与文件提醒共用一次正文暂存。"""
    from openjiuwen.core.single_agent.rail.base import ModelCallInputs

    from jiuwenswarm.agents.harness.common.rails.todo_close_gate import RoundHoldCoordinator
    from jiuwenswarm.agents.harness.flash.rails import flash_turn_guard_rail as flash_guard
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import record_turn_artifacts
    from jiuwenswarm.server.runtime.agent_adapter.todo_close_text_hold import TodoCloseTextHold

    s = Session()
    adapter, todo, stream = await build(s)
    guard = adapter._build_flash_artifact_post_process_rail()
    assert isinstance(guard, guard_module.ArtifactDeliveryGuardRail)
    assert todo.priority > guard.priority > stream.priority
    guard.bind_todo(todo)
    outer = NS(session=s, inputs=NS(query="生成报告"), extra={}, exception=None)
    await guard.before_invoke(outer)
    report = tmp_path / "report.pdf"
    report.write_bytes(b"local sample")
    record_turn_artifacts(outer, "write_file", [str(report)])
    monkeypatch.setattr(flash_guard, "_is_contract_governed", lambda: scenario == "contract")
    candidates = [] if scenario == "empty" else [str(report)]
    monkeypatch.setattr(guard_module, "resolve_delivery_candidates", AsyncMock(return_value=candidates))
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(guard_module, "call_delivery_check_model", check)
    if scenario == "refusal":
        await todo.after_tool_call(tool(s, snapshot(1, "in_progress"), "create"))
        await todo.after_tool_call(tool(s, name="bash"))
        todo.engines["modify"] = NS(invoke=AsyncMock(
            return_value=TodoResult({}, snapshot(2, "cancelled"), commit_state="committed"),
        ))
    elif scenario in ("both", "release", "write_failure"):
        await todo.after_tool_call(tool(s, snapshot(1, "pending"), "create"))
    todo.set_streaming(True, "r")
    hold = TodoCloseTextHold()
    write = s.write_stream

    async def control(frame):
        if frame.type == "todo_close_drop":
            if scenario in ("write_failure", "file_drop_failure"):
                raise OSError("injected")
            if "flash_drop" in frame.payload:
                assert todo.confirm_answer_drop(frame.payload["flash_drop"], hold.armed)
        hold.decide(frame.type)
        await write(frame)

    s.write_stream = control
    response = AssistantMessage(content="原始正文")
    if scenario == "release":
        response.finish_reason = "length"
    ctx = NS(session=s, extra={}, agent=todo._agent, exception=None, inputs=ModelCallInputs(
        response=response, tools=[], react_iteration=7 if scenario == "budget" else 1,
    ))
    if scenario.startswith("refusal"):
        from jiuwenswarm.server.runtime.agent_adapter.refusal_text_scrub import CANNED_REFUSAL_MARK

        response.content = CANNED_REFUSAL_MARK
        ctx.request_force_finish = lambda _: setattr(ctx, "has_force_finish_request", True)
    try:
        await todo.before_model_call(ctx)
        await guard.before_model_call(ctx)
        assert s.kinds().count("todo_close_hold") == 1
        if scenario.startswith("refusal"):
            assert hold.armed
            hold.push({"content": response.content})
        if scenario == "cancelled":
            ctx.has_force_finish_request = True
        await todo.after_model_call(ctx)
        await guard.after_model_call(ctx)
        assert not any(isinstance(value, RoundHoldCoordinator) for value in outer.extra.values())
        if scenario.startswith("refusal"):
            await guard.after_invoke(outer)
            events = s.kinds()
            assert events.count("todo_close_drop") == 1 and "todo_close_release" not in events
            assert events.index("todo_close_drop") < events.index("llm_output")
            if scenario == "refusal":
                assert events.index("todo_close_drop") < events.index("task.complete")
            check.assert_not_awaited()
            return
        check.assert_not_awaited()
        if scenario in ("both", "delivery_only"):
            assert todo._close_gate.used == (scenario == "both")
            assert todo._close_gate.file_nudge_used == (scenario == "delivery_only")
            assert response.content == "" and [call.name for call in response.tool_calls] == ["todo"]
            assert s.kinds().count("todo_close_drop") == 1 and "todo_close_release" not in s.kinds()
            check.assert_not_awaited()
        elif scenario == "write_failure":
            assert response.content.startswith("原始正文") and not response.tool_calls
            assert "本轮仍未完成" in response.content
            assert not todo._close_gate.used
        else:
            assert not response.tool_calls
            assert s.kinds().count("todo_close_release") == 1 and "todo_close_drop" not in s.kinds()
    finally:
        await guard.after_invoke(outer)
    assert "turn.complete" not in s.kinds() and "chat.system_notice" not in s.kinds()
    if scenario in ("both", "release", "write_failure"):
        assert todo.task_summary("r")["unfinished_todo_ids"] == ["A"]
    elif scenario != "delivery_only":
        assert response.content == "原始正文"


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_at", [1, 2, 3])
async def test_retry_unwritten_edges_in_order_without_repeating_written_prefix(fail_at):
    session = Session()
    _, rail, _ = await build(session)
    await rail.after_tool_call(tool(session, snapshot(1, "in_progress", "pending"), "create"))
    session.fail = fail_at
    await rail.after_tool_call(tool(session, name="bash"))
    if fail_at == 1:
        session.fail = None
        await rail.after_tool_call(tool(session, name="bash"))
    change = snapshot(2, "completed", "in_progress")
    await rail.after_tool_call(tool(session, change))
    session.fail = None
    await rail.after_tool_call(tool(session, change))
    await rail.after_tool_call(tool(session, change))
    assert [(e.type, e.payload["task_id"]) for e in session.events if e.type != "task.update"] == [
        ("task.start", "todo:A"), ("task.complete", "todo:A"), ("task.start", "todo:B"),
    ]
    assert session.events[-1].payload["todo_meta"]["revision"] == 2


@pytest.mark.asyncio
async def test_missing_start_precedes_close_on_newer_snapshot_but_not_on_replacement():
    for replace in (False, True):
        session = Session()
        _, rail, _ = await build(session)
        await rail.after_tool_call(tool(session, snapshot(1, "in_progress"), "create"))
        session.fail = 1
        await rail.after_tool_call(tool(session, name="bash"))
        session.fail = None
        if replace:
            replacement = tool(session, snapshot(1, "in_progress", plan="Q"), "create")
            replacement.inputs.react_iteration = 2  # not the same iteration as the previous work tool
            await rail.after_tool_call(replacement)
            assert session.kinds() == ["task.update", "task.update"]
        else:
            await rail.after_tool_call(tool(session, snapshot(2, "completed")))
            assert session.kinds() == ["task.update", "task.start", "task.complete", "task.update"]


@pytest.mark.asyncio
async def test_ambiguous_timeout_after_enqueue_does_not_replay_start():
    session = Session()
    _, rail, _ = await build(session)
    await rail.after_tool_call(tool(session, snapshot(1, "in_progress"), "create"))
    write = session.write_stream

    async def timeout_after_write(frame):
        await write(frame)
        raise TimeoutError

    session.write_stream = timeout_after_write
    await rail.after_tool_call(tool(session, name="bash"))
    session.write_stream = write
    await rail.after_tool_call(tool(session, name="bash"))
    assert session.kinds() == ["task.update", "task.start", "task.update"]


@pytest.mark.asyncio
async def test_all_cancelled_is_a_closed_turn_with_no_completed_tasks():
    session = Session()
    _, rail, _ = await build(session)
    await rail.after_tool_call(tool(session, snapshot(1, "in_progress"), "create"))
    await rail.after_tool_call(tool(session, snapshot(2, "cancelled")))
    result = rail.task_summary("r")
    assert result["outcome"] == "completed"
    assert result["todo_summary"] == {"total": 1, "pending": 0, "in_progress": 0, "cancelled": 1, "completed": 0}
    assert result["todo_verdicts"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [None, NS(id="A", content="task", status="pending")])
async def test_invalid_committed_rows_do_not_clear_last_good_plan(invalid):
    session = Session()
    _, rail, _ = await build(session)
    await rail.after_tool_call(tool(session, snapshot(1, "pending"), "create"))
    malformed = snapshot(2)
    malformed.todos.append(invalid)
    await rail.after_tool_call(tool(session, malformed))
    assert session.kinds() == ["task.update"]
    assert rail._plan.revision == 1
    assert rail.task_summary("r") is None


@pytest.mark.asyncio
async def test_unknown_synthetic_start_cannot_leave_an_orphan_close_on_retry():
    session = Session()
    _, rail, _ = await build(session)
    await rail.after_tool_call(tool(session, snapshot(1, "pending"), "create"))
    write = session.write_stream

    async def timeout(_frame):
        raise TimeoutError

    session.write_stream = timeout
    await rail.after_tool_call(tool(session, snapshot(2, "completed")))
    session.write_stream = write
    await rail.after_tool_call(tool(session, snapshot(2, "completed")))
    assert session.kinds() == ["task.update", "task.update"]
    assert session.events[-1].payload["completed_tasks"] == 1


@pytest.mark.asyncio
async def test_file_reminder_cleanup_keeps_steering_and_user_quotes():
    """模拟控制消息写入后中断，后续用户输入及真实工具调用都不能被删除。"""
    from openjiuwen.core.foundation.llm import ToolCall, ToolMessage, UserMessage
    from openjiuwen.core.single_agent.rail.base import ModelCallInputs
    from unittest.mock import Mock

    s = Session()
    adapter, todo, _ = await build(s)
    guard = adapter._build_flash_artifact_post_process_rail()
    guard.bind_todo(todo)
    prompt = "[FILE_DELIVERY_CHECK]\n\n上一请求的内部提醒"
    note = UserMessage(content=prompt)
    real = ToolCall(id="real", name="todo", type="function", arguments="{}")
    control = ToolCall(id="todo-close-nudge-file-123", name="todo", type="function", arguments="{}")
    history = [
        AssistantMessage(content="", tool_calls=[real]),
        ToolMessage(content=prompt, tool_call_id=real.id),
        AssistantMessage(content="", tool_calls=[control]),
        ToolMessage(content=prompt, tool_call_id=control.id),
        note,
    ]
    context = Mock()
    context.get_messages.return_value = list(history)
    ctx = NS(session=s, extra={}, inputs=ModelCallInputs(model_context=context, react_iteration=1))
    await guard.before_invoke(ctx)
    try:
        await guard.before_model_call(ctx)
        context.set_messages.assert_called_once_with([history[0], history[1], note])
        context.pop_messages.assert_not_called()
    finally:
        await guard.after_invoke(ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("call_id, expected", [
    ("todo-close-nudge-file-123", []),
    ("todo-close-nudge-123", []),
    ("real-todo", ["real-todo"]),
])
async def test_stop_only_collects_visible_todo_calls(call_id, expected):
    from openjiuwen.core.foundation.llm import ToolCall

    session = Session()
    session.card = NS(id="test-agent")
    rail = FlashStreamEventRail()
    ctx = tool(session)
    ctx.extra[rail._SID_KEY] = session.sid
    ctx.inputs.tool_call = ToolCall(id=call_id, name="todo", type="function", arguments="{}")
    await rail.before_tool_call(ctx)
    # 模拟工具尚未进入 after_tool_call 时用户点击停止。
    rail.collect_cancelled_tool_updates(session.sid)
    results = rail.get_cancelled_tool_results(session.sid)
    assert [item["tool_call_id"] for item in results] == expected


@pytest.mark.asyncio
async def test_file_reminder_budget_and_pending_id_are_request_scoped():
    s = Session()
    _, todo, _ = await build(s)
    gate = todo._close_gate
    await gate.hold_reply(s)
    response = AssistantMessage(content="草稿")
    assert await gate.commit_file_nudge(s, response, "内部提醒")
    call, = response.tool_calls
    assert not gate.used
    assert gate.take_file_nudge(NS(id="other")) is None
    assert gate.take_file_nudge(call) == "内部提醒"
    assert gate.take_file_nudge(call) is None
    await todo.before_invoke(NS(session=s, inputs=NS(query="继续")))
    assert todo._close_gate.file_nudge_used
    s.rid = "next-request"
    await todo.before_invoke(NS(session=s, inputs=NS(query="新任务")))
    assert not todo._close_gate.file_nudge_used


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [
    "write_file", "edit_file", "write", "write_text_file", "generate_image",
    "bash", "exec_command", "mcp_exec_command", "invoke_tool",
])
async def test_file_reminder_same_request_uses_edits_before_and_after_resume(tmp_path, name):
    """同请求重入不清空已登记文件或发送回执，不同请求从空清单开始。"""
    from jiuwenswarm.agents.harness.common.rails.artifact_delivery import file_version, path_key
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import record_turn_artifacts

    session = Session()
    adapter, todo, _ = await build(session)
    guard = adapter._build_flash_artifact_post_process_rail()
    guard.bind_todo(todo)
    first = NS(session=session, inputs=NS(query="生成报告"), extra={})
    await guard.before_invoke(first)
    sent = tmp_path / ("sent.png" if name == "generate_image" else "sent.pptx")
    draft = tmp_path / "draft.md"
    sent.write_text("v1")
    draft.write_text("待交付", encoding="utf-8")
    record_turn_artifacts(first, "write_file", [str(sent), str(draft)])
    guard._state(first).receipts[path_key(str(sent))] = file_version(str(sent))
    await guard.after_invoke(first)

    resumed = NS(session=session, inputs=NS(query="继续"), extra={})
    await todo.before_invoke(resumed)
    await guard.before_invoke(resumed)
    try:
        assert guard._registered(resumed) == [str(sent), str(draft)]
        assert guard._state(resumed).matches_delivery(str(sent))
        edit = tool(session, name=name)
        edit.inputs.tool_args = {"file_path": str(sent)}
        result = {"success": True, "file_path": str(sent)}
        if name in {"write_file", "edit_file"}:
            result = NS(success=True, data={"file_path": str(sent)})
        elif name == "invoke_tool":
            edit.inputs.tool_args = {"tool_name": "edit_file", "arguments": edit.inputs.tool_args}
            result = {"success": True, "result": result}
        elif name == "generate_image":
            result = {"success": True, "path": str(sent)}
        elif name in {"bash", "exec_command", "mcp_exec_command"}:
            result = f"💾 保存 PPTX: {sent}\n"
        await guard.before_tool_call(edit)
        sent.write_text("v2 changed")
        edit.inputs.tool_result = result
        await guard.after_tool_call(edit)
        ctx = model(session, "草稿")
        await guard.before_model_call(ctx)
        await guard.after_model_call(ctx)
        call, = ctx.inputs.response.tool_calls
        prompt = todo._close_gate.take_file_nudge(call)
        assert prompt.endswith(f"本轮尚未发送的候选文件：\n{draft}\n{sent}")
    finally:
        await guard.after_invoke(resumed)

    session.rid = "other"
    fresh = NS(session=session, inputs=NS(query="新问题"), extra={})
    await todo.before_invoke(fresh)
    await guard.before_invoke(fresh)
    try:
        assert not guard._registered(fresh)
        assert not guard._state(fresh).receipts
    finally:
        await guard.after_invoke(fresh)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["failure", "skipped", "exception", "wrapped_failure", "echo", "send"])
async def test_file_reminder_does_not_treat_late_watermark_as_edit(tmp_path, case):
    from jiuwenswarm.agents.harness.common.rails.artifact_delivery import file_version, path_key
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import record_turn_artifacts
    from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped

    session = Session()
    adapter, todo, _ = await build(session)
    guard = adapter._build_flash_artifact_post_process_rail()
    guard.bind_todo(todo)
    request = NS(session=session, inputs=NS(query="报告"), extra={})
    await guard.before_invoke(request)
    try:
        path = tmp_path / "report.pptx"
        path.write_bytes(b"sent")
        record_turn_artifacts(request, "send_file_to_user", [str(path)])
        state = guard._state(request)
        state.receipts[path_key(str(path))] = file_version(str(path))
        path.write_bytes(b"sent-marked-late")
        name = {"wrapped_failure": "invoke_tool", "echo": "bash", "send": "send_file_to_user"}.get(case, "edit_file")
        call = tool(session, name=name)
        call.inputs.tool_args = {"file_path": str(path)}
        call.inputs.tool_result = NS(success=case != "failure", data={"file_path": str(path)})
        if case == "wrapped_failure":
            call.inputs.tool_args = {"tool_name": "edit_file", "arguments": call.inputs.tool_args}
            call.inputs.tool_result = {"success": True, "result": {"success": False}}
        elif case == "echo":
            call.inputs.tool_result = f"💾 保存 PPTX: {path}\n"
        elif case == "skipped":
            mark_skipped(call)
        elif case == "exception":
            call.exception = OSError("write failed")
        await guard.before_tool_call(call)
        await guard.after_tool_call(call)
        assert not state.edited
        ctx = model(session, "已发送")
        await guard.before_model_call(ctx)
        await guard.after_model_call(ctx)
        assert not ctx.inputs.response.tool_calls
        assert not todo._close_gate.file_nudge_used
    finally:
        await guard.after_invoke(request)
