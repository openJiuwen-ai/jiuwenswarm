from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from openjiuwen.core.single_agent.rail.base import ToolCallInputs

from jiuwenswarm.agents.harness.common.rails.task_execution_rail import TaskExecutionRail


class _FakeSession:
    def __init__(self) -> None:
        self.events: list[object] = []

    def get_session_id(self) -> str:
        return "sess-todo-failure"

    async def write_stream(self, schema: object) -> None:
        self.events.append(schema)


def _event_types(session: _FakeSession) -> list[str | None]:
    return [getattr(ev, "type", None) for ev in session.events]


@pytest.fixture(autouse=True)
def persisted_snapshot_boundary(tmp_path, monkeypatch):
    original = TaskExecutionRail._get_todo_workspace_path

    def path_for(rail, session_id):
        if "_load_todo_from_json" not in rail.__dict__:
            return original(rail, session_id)
        path = tmp_path / f"{id(rail)}.json"
        path.write_text(json.dumps(rail._load_todo_from_json(session_id)))
        return path

    monkeypatch.setattr(TaskExecutionRail, "_get_todo_workspace_path", path_for)


def _todo_ctx(
    session: _FakeSession,
    *,
    tool_name: str = "todo_create",
    tool_result=None,
    exception=None,
):
    tool_call = SimpleNamespace(
        id="todo-call-1",
        name=tool_name,
        arguments={"tasks": [{"content": "task one"}]},
    )
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name=tool_name,
            tool_args=tool_call.arguments,
            tool_result=tool_result,
        ),
        extra={},
        exception=exception,
    )


@pytest.mark.asyncio
async def test_failed_todo_call_without_snapshot_skips_disk_read_and_events(monkeypatch):
    rail = TaskExecutionRail()
    session = _FakeSession()
    load_calls: list[str] = []

    def _load(session_id: str):
        load_calls.append(session_id)
        return []

    monkeypatch.setattr(rail, "_load_todo_from_json", _load)

    await rail.after_tool_call(
        _todo_ctx(
            session,
            tool_result=SimpleNamespace(success=False, data=None, error=""),
            exception=RuntimeError("[182503] tasks: each task requires nonempty content"),
        )
    )

    assert _event_types(session) == []
    assert load_calls == []


@pytest.mark.asyncio
async def test_failed_todo_call_with_snapshot_still_emits_task_update(monkeypatch):
    rail = TaskExecutionRail()
    session = _FakeSession()
    snapshot = {
        "plan_id": "P",
        "revision": 1,
        "todos": [
            {"id": "t1", "content": "task one", "status": "in_progress"},
        ],
    }

    class _TodoResult(SimpleNamespace):
        pass

    result = _TodoResult(success=True, data=None, error="", todo_snapshot=snapshot)

    await rail.after_tool_call(
        _todo_ctx(session, tool_result=result, exception=RuntimeError("post-commit failure"))
    )

    event_types = _event_types(session)
    assert "task.update" in event_types
    task_update = [ev for ev in session.events if getattr(ev, "type", None) == "task.update"][-1]
    assert [t["task_id"] for t in task_update.payload["tasks"]] == ["t1"]


@pytest.mark.asyncio
async def test_successful_todo_call_without_snapshot_still_emits_task_update(monkeypatch):
    rail = TaskExecutionRail()
    session = _FakeSession()
    after_items = [
        {"id": "t2", "content": "task two", "status": "in_progress"},
    ]
    monkeypatch.setattr(rail, "_load_todo_from_json", lambda _sid: after_items)

    await rail.after_tool_call(
        _todo_ctx(session, tool_result=SimpleNamespace(success=True, data=None, error=""))
    )

    event_types = _event_types(session)
    assert "task.update" in event_types
    task_update = [ev for ev in session.events if getattr(ev, "type", None) == "task.update"][-1]
    assert [t["task_id"] for t in task_update.payload["tasks"]] == ["t2"]
