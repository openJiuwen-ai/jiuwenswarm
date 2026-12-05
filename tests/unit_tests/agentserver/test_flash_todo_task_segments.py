# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashTodoRail 任务段事件（S_05 N23）。

relay-claw 把正文归进任务卡需要 task.start 打开任务段、task.update 快照里有进行中项；
这里覆盖 flash 侧的状态→事件映射：

1. create 轮不立即发 start（「只建待办 + 回复用户」的正文留在主气泡），首个工作工具补发。
2. modify 轮的转换：先 complete 已结束项、再 start 新进行中项、最后发全量快照。
3. 待办直接 completed 先 start 再 complete；cancelled 以 skipped 关闭；被删除的进行中项也关闭。
4. 本 invoke 首份快照不重放早已发生的转换；续跑会话由首个工作工具补发 start。
5. 任务段计数按请求重置。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.schema.task import TodoStatus


class _FakeSession:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.payloads: list[dict] = []

    def get_session_id(self) -> str:
        return "sess-flash"

    async def write_stream(self, schema: object) -> None:
        self.events.append(str(getattr(schema, "type", "")))
        self.payloads.append(getattr(schema, "payload", None))


class _FakeListEngine:
    def __init__(self, statuses: dict[str, TodoStatus]) -> None:
        self.statuses = statuses

    async def load_todos(self, session_id: str) -> list:
        return [
            SimpleNamespace(id=k, content=f"任务 {k}", status=v) for k, v in self.statuses.items()
        ]


def _rail(statuses: dict[str, TodoStatus]) -> tuple:
    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail

    rail = FlashTodoRail()
    engine = _FakeListEngine(statuses)
    rail.engines = {"list": engine}
    rail._agent = SimpleNamespace(
        _react_agent=SimpleNamespace(_config=SimpleNamespace(max_iterations=5)),
    )
    return rail, engine


def _todo_ctx(session: _FakeSession, action: str) -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="todo", tool_args={"action": action},
            tool_call=SimpleNamespace(id=f"call-{action}"),
            tool_result={"message": "Successfully updated tasks"},
        ),
        extra={},
    )


def _work_ctx(session: _FakeSession, name: str = "write_file") -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name=name, tool_args={}, tool_call=SimpleNamespace(id="call-w"),
            tool_result="ok",
        ),
        extra={},
    )


def _events_since(session: _FakeSession, start: int) -> list[str]:
    return session.events[start:]


def _payload(session: _FakeSession, index: int) -> dict:
    return session.payloads[index]


@pytest.mark.asyncio
async def test_create_defers_start_until_first_work_tool() -> None:
    rail, _ = _rail({"material": TodoStatus.IN_PROGRESS, "outline": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())

    await rail.after_tool_call(_todo_ctx(session, "create"))
    assert session.events == ["task.update"]
    update = _payload(session, 0)
    assert update["total_tasks"] == 2
    assert update["in_progress_tasks"] == 1 and update["pending_tasks"] == 1
    assert update["tasks"][0] == {
        "task_id": "todo:material", "task_content": "任务 material",
        "task_index": 0, "source": "todo", "status": "in_progress",
    }

    await rail.after_tool_call(_work_ctx(session))
    assert _events_since(session, 1) == ["task.start"]
    start = _payload(session, 1)
    assert start["task_id"] == "todo:material"
    assert start["task_content"] == "任务 material"
    assert start["task_index"] == 0 and start["total_tasks"] == 2
    assert start["source"] == "todo"

    # 同一进行中项不重复打开。
    await rail.after_tool_call(_work_ctx(session))
    assert _events_since(session, 2) == []


@pytest.mark.asyncio
async def test_modify_closes_finished_item_then_opens_next() -> None:
    rail, engine = _rail({"material": TodoStatus.IN_PROGRESS, "outline": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))

    engine.statuses = {"material": TodoStatus.COMPLETED, "outline": TodoStatus.IN_PROGRESS}
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    assert _events_since(session, 2) == ["task.complete", "task.start", "task.update"]
    complete, start, update = (_payload(session, i) for i in (2, 3, 4))
    assert complete["task_id"] == "todo:material" and complete["status"] == "succeeded"
    assert isinstance(complete["duration_ms"], int)
    assert start["task_id"] == "todo:outline" and start["task_index"] == 1
    assert update["completed_tasks"] == 1 and update["in_progress_tasks"] == 1


@pytest.mark.asyncio
async def test_pending_item_completed_directly_emits_start_then_complete() -> None:
    rail, engine = _rail({"material": TodoStatus.IN_PROGRESS, "outline": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))

    engine.statuses = {"material": TodoStatus.COMPLETED, "outline": TodoStatus.COMPLETED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    assert _events_since(session, 2) == [
        "task.complete", "task.start", "task.complete", "task.update",
    ]
    assert _payload(session, 3)["task_id"] == "todo:outline"
    assert _payload(session, 4)["task_id"] == "todo:outline"
    assert _payload(session, 4)["status"] == "succeeded"


@pytest.mark.asyncio
async def test_cancelled_item_closes_segment_as_skipped() -> None:
    rail, engine = _rail({"material": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))

    engine.statuses = {"material": TodoStatus.CANCELLED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    assert _events_since(session, 2)[:2] == ["task.complete", "task.update"]
    assert _payload(session, 2)["status"] == "skipped"


@pytest.mark.asyncio
async def test_deleted_in_progress_item_closes_its_segment() -> None:
    rail, engine = _rail({"material": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))

    engine.statuses = {}
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    assert _events_since(session, 2)[:2] == ["task.complete", "task.update"]
    assert _payload(session, 3)["tasks"] == []


@pytest.mark.asyncio
async def test_first_snapshot_of_invoke_does_not_replay_old_transitions() -> None:
    rail, _ = _rail({"done": TodoStatus.COMPLETED, "build": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())

    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert session.events == ["task.update"]

    # 续跑会话：首个工作工具为仍在进行中的项打开任务段。
    await rail.after_tool_call(_work_ctx(session))
    assert _events_since(session, 1) == ["task.start"]
    assert _payload(session, 1)["task_id"] == "todo:build"
    assert rail._rows_loaded is True


@pytest.mark.asyncio
async def test_task_segments_reset_per_invoke() -> None:
    rail, _ = _rail({"material": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.start"]

    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.start", "task.start"]


@pytest.mark.asyncio
async def test_close_precedes_start_regardless_of_list_order() -> None:
    """新进行中项排在已结束项前面时，complete 仍先于 start（先关后开与列表顺序无关）。"""
    rail, engine = _rail({"early": TodoStatus.PENDING, "late": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.update", "task.start"]
    assert session.payloads[1]["task_id"] == "todo:late"

    engine.statuses = {"early": TodoStatus.IN_PROGRESS, "late": TodoStatus.COMPLETED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))

    assert _events_since(session, 2) == ["task.complete", "task.start", "task.update"]
    assert _payload(session, 2)["task_id"] == "todo:late"
    assert _payload(session, 3)["task_id"] == "todo:early"


@pytest.mark.asyncio
async def test_failed_todo_call_emits_nothing() -> None:
    rail, _ = _rail({"material": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    ctx = _todo_ctx(session, "modify")
    ctx.inputs.tool_result = {"success": False, "error": "invalid"}

    await rail.after_tool_call(ctx)
    assert session.events == []


@pytest.mark.asyncio
async def test_closed_item_is_not_completed_again_on_later_snapshots() -> None:
    rail, engine = _rail({"material": TodoStatus.IN_PROGRESS, "outline": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))

    engine.statuses = {"material": TodoStatus.COMPLETED, "outline": TodoStatus.IN_PROGRESS}
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert _events_since(session, 2) == ["task.complete", "task.start", "task.update"]

    # material 在后续快照里仍是已完成：不重复发 complete。
    engine.statuses = {"material": TodoStatus.COMPLETED, "outline": TodoStatus.COMPLETED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert _events_since(session, 5) == ["task.complete", "task.update"]
    assert _payload(session, 5)["task_id"] == "todo:outline"


@pytest.mark.asyncio
async def test_reopened_item_starts_a_new_segment() -> None:
    rail, engine = _rail({"material": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))

    engine.statuses = {"material": TodoStatus.COMPLETED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert _events_since(session, 2) == ["task.complete", "task.update"]

    # 已完成的项被模型改回进行中：重新打开任务段，再次完成后正常收口。
    engine.statuses = {"material": TodoStatus.IN_PROGRESS}
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert _events_since(session, 4) == ["task.start", "task.update"]

    engine.statuses = {"material": TodoStatus.COMPLETED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert _events_since(session, 6) == ["task.complete", "task.update"]
