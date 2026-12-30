from types import SimpleNamespace

import pytest

from openjiuwen.core.single_agent.rail.base import ToolCallInputs

from jiuwenswarm.agents.harness.common.rails import stream_event_rail
from jiuwenswarm.agents.harness.common.rails.symphony.tool_stream_events import (
    SymphonyToolStreamHandler,
)


class _FakeTodoTool:
    def __init__(self) -> None:
        self.load_calls: list[str] = []

    async def load_todos(self, session_id: str):
        self.load_calls.append(session_id)
        return []


class _FakeSession:
    def __init__(self) -> None:
        self.outputs: list = []

    async def write_stream(self, output) -> None:
        self.outputs.append(output)


def _make_rail(todo_tool: _FakeTodoTool):
    rail = object.__new__(stream_event_rail.JiuSwarmStreamEventRail)
    rail._member_name = "member"  # Skip unrelated perf recording.
    rail._main_todo_tool = todo_tool
    rail._symphony_stream_handler = SymphonyToolStreamHandler()
    rail._inflight_tool_calls = {}
    rail._main_sessions = {}
    rail._conversation_ids = {}
    rail._turbo_todo_plans = {}
    rail._deep_agent = None
    return rail


def _todo_ctx(session, *, tool_result, exception):
    tool_call = SimpleNamespace(
        id="todo-call-1",
        name="todo_create",
        arguments={"tasks": [{"content": "task one"}]},
    )
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name="todo_create",
            tool_args=tool_call.arguments,
            tool_result=tool_result,
        ),
        extra={
            stream_event_rail.JiuSwarmStreamEventRail._SID_KEY: "sess-1",
        },
        exception=exception,
    )


class _TodoResult(dict):
    def __init__(self, snapshot):
        super().__init__({"success": True})
        self.todo_snapshot = snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_result",
    [
        None,
        SimpleNamespace(success=False, data=None, error=""),
        SimpleNamespace(success=False, data=None, error="", todo_snapshot=None),
    ],
    ids=["result-none", "no-snapshot-attr", "snapshot-none"],
)
async def test_failed_todo_call_without_snapshot_does_not_emit_todo_updated(tool_result):
    todo_tool = _FakeTodoTool()
    rail = _make_rail(todo_tool)
    session = _FakeSession()

    await rail.after_tool_call(
        _todo_ctx(
            session,
            tool_result=tool_result,
            exception=RuntimeError("[182503] tasks: each task requires nonempty content"),
        )
    )

    assert [o for o in session.outputs if o.type == "todo.updated"] == []
    assert todo_tool.load_calls == []


@pytest.mark.asyncio
async def test_failed_todo_call_with_snapshot_still_emits_todo_updated():
    todo_tool = _FakeTodoTool()
    rail = _make_rail(todo_tool)
    session = _FakeSession()
    snapshot = {
        "plan_id": "P",
        "revision": 1,
        "todos": [
            {"id": "t1", "content": "task one", "status": "in_progress"},
        ],
    }

    await rail.after_tool_call(
        _todo_ctx(
            session,
            tool_result=_TodoResult(snapshot),
            exception=RuntimeError("post-commit failure"),
        )
    )

    todo_outputs = [o for o in session.outputs if o.type == "todo.updated"]
    assert len(todo_outputs) == 1
    assert [t["id"] for t in todo_outputs[0].payload["todos"]] == ["t1"]


@pytest.mark.asyncio
async def test_successful_todo_call_without_snapshot_still_emits_todo_updated():
    todo_tool = _FakeTodoTool()
    rail = _make_rail(todo_tool)
    session = _FakeSession()

    await rail.after_tool_call(
        _todo_ctx(session, tool_result=None, exception=None)
    )

    todo_outputs = [o for o in session.outputs if o.type == "todo.updated"]
    assert len(todo_outputs) == 1
    assert todo_outputs[0].payload == {"todos": []}
    assert todo_tool.load_calls == ["sess-1"]
