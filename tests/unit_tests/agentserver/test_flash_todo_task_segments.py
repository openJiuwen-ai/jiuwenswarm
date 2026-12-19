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
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.schema.task import TodoStatus

from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY,
)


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
@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ({}, False),
        ({"prep": TodoStatus.IN_PROGRESS, "outline": TodoStatus.PENDING}, True),
        ({"outline": TodoStatus.PENDING}, True),
        ({"outline": TodoStatus.COMPLETED}, False),
    ],
)
async def test_turbo_receives_unfinished_outer_todo_state(statuses, expected) -> None:
    rail, _ = _rail(statuses)
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    if statuses:
        await rail.after_tool_call(_todo_ctx(session, "create"))
    before = list(session.events)
    ctx = _work_ctx(session, "skill_acceleration_exec")
    await rail.before_tool_call(ctx)
    assert ctx.extra[SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY] is expected
    other = _work_ctx(session)
    await rail.before_tool_call(other)
    assert SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY not in other.extra
    assert session.events == before


@pytest.mark.asyncio
async def test_turbo_ignores_persistent_reminders_after_last_step_completes() -> None:
    rail, _ = _rail({})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    reminder = {"id": "remind", "content": "提醒", "status": "pending", "meta_data": {"persistent": True}}
    for status, expected in (("in_progress", True), ("completed", False)):
        rows = [reminder, {"id": "prep", "content": "准备", "status": status}]
        await rail._apply_rows(session, rows, rail._todo_rows)
        ctx = _work_ctx(session, "skill_acceleration_exec")
        await rail.before_tool_call(ctx)
        assert ctx.extra[SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY] is expected


@pytest.mark.asyncio
async def test_turbo_loads_prior_todos_only_on_resume() -> None:
    rail, _ = _rail({"outline": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    for query, expected in (("继续", True), ("新建文档", False)):
        await rail.before_invoke(SimpleNamespace(inputs=SimpleNamespace(query=query)))
        ctx = _work_ctx(session, "skill_acceleration_exec")
        await rail.before_tool_call(ctx)
        assert ctx.extra[SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY] is expected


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
async def test_work_tool_finishing_before_create_still_opens_first_segment() -> None:
    """create 与首个工作工具同批调用：工作工具先结束时，create 回调要立即补发 start。"""
    rail, engine = _rail({})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())

    # 工作工具先结束：此时任务列表还不存在，懒启动无事可做。
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == []

    engine.statuses = {"material": TodoStatus.IN_PROGRESS, "outline": TodoStatus.PENDING}
    await rail.after_tool_call(_todo_ctx(session, "create"))
    assert session.events == ["task.update", "task.start"]
    assert _payload(session, 1)["task_id"] == "todo:material"

    # 之后的工作工具不重复打开。
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.update", "task.start"]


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

    # 续跑会话：首个工作工具为仍在进行中的项打开任务段。本次请求已有 todo 回执发过
    # 任务快照，这里不再重复发。
    await rail.after_tool_call(_work_ctx(session))
    assert _events_since(session, 1) == ["task.start"]
    assert _payload(session, 1)["task_id"] == "todo:build"
    assert rail._rows_loaded is True


@pytest.mark.asyncio
async def test_task_segments_reset_per_invoke() -> None:
    rail, _ = _rail({"material": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    resume = SimpleNamespace(inputs=SimpleNamespace(query="继续"))
    await rail.before_invoke(resume)
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.start", "task.update"]

    await rail.before_invoke(resume)
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.start", "task.update", "task.start", "task.update"]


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
async def test_paused_item_closes_as_skipped_and_restarts_when_resumed() -> None:
    """已开始的项退回待办：任务段关闭但不记作完成；回头继续时重新打开。"""
    rail, engine = _rail({"early": TodoStatus.IN_PROGRESS, "late": TodoStatus.PENDING})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace())
    await rail.after_tool_call(_todo_ctx(session, "create"))
    await rail.after_tool_call(_work_ctx(session))

    engine.statuses = {"early": TodoStatus.PENDING, "late": TodoStatus.IN_PROGRESS}
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert _events_since(session, 2) == ["task.complete", "task.start", "task.update"]
    assert _payload(session, 2)["task_id"] == "todo:early"
    assert _payload(session, 2)["status"] == "skipped"

    engine.statuses = {"early": TodoStatus.IN_PROGRESS, "late": TodoStatus.COMPLETED}
    await rail.after_tool_call(_todo_ctx(session, "modify"))
    assert _events_since(session, 5) == ["task.complete", "task.start", "task.update"]
    assert _payload(session, 6)["task_id"] == "todo:early"


@pytest.mark.asyncio
async def test_resumed_invoke_with_declaration_still_publishes_snapshot() -> None:
    """续跑时模型先输出带序号的步骤声明：声明检查会先加载列表，懒启动仍须补发快照。"""
    rail, _ = _rail({"done": TodoStatus.COMPLETED, "build": TodoStatus.IN_PROGRESS})
    session = _FakeSession()
    await rail.before_invoke(SimpleNamespace(inputs=SimpleNamespace(query="继续")))
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")
    ctx = SimpleNamespace(
        session=session,
        inputs=SimpleNamespace(
            response=AssistantMessage(content="[当前步骤: 2 逐页构建]", tool_calls=[work_call]),
            react_iteration=1,
        ),
        extra={},
    )
    ctx.request_force_finish = lambda result: None

    await rail.after_model_call(ctx)
    assert session.events == []
    assert rail._rows_loaded is True

    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.start", "task.update"]
    assert _payload(session, 0)["task_id"] == "todo:build"

    # 同一请求里快照只补一次。
    await rail.after_tool_call(_work_ctx(session))
    assert len(session.events) == 2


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
