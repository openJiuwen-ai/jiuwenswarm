"""Regression coverage for checklist creation and execution-plan ownership."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
from openjiuwen.harness.deep_agent import DeepAgent
from openjiuwen.harness.schema.task import TaskPlan
from openjiuwen.harness.tools.todo import TodoItem, TodoStatus
from jiuwenswarm.agents.harness.common.rails import concurrent_safe_rails as module


from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
from openjiuwen.core.sys_operation.local._rw_lock_manager import ReadWriteLockManager
import pytest_asyncio
import json
import hashlib

class LocalFiles(FsOperation):
    def __init__(self):
        super().__init__("fs", OperationMode.LOCAL, "test", LocalWorkConfig())

@pytest_asyncio.fixture(autouse=True)
async def isolate_todo_context(tmp_path, monkeypatch):
    from openjiuwen.harness.tools.todo_store import _BINDING
    token = _BINDING.set(None)
    await ReadWriteLockManager.stop()
    monkeypatch.setattr(ReadWriteLockManager, "_lock_dir", tmp_path / "locks")
    yield
    _BINDING.reset(token)
    await ReadWriteLockManager.stop()


def business_tool(tool):
    """Retain isolated plan-algorithm mocks; satisfy the snapshot boundary."""
    tool.read_todos = tool.load_todos
    if hasattr(tool, "save_todos"):
        tool.write_todos = tool.save_todos
    items = tool.load_todos.return_value
    raw = json.dumps([t.to_dict() for t in items])
    tool.get_file_path = lambda sid: f"/test/{id(tool)}/{sid}/todo.json"
    tool.fs = SimpleNamespace(read_file=AsyncMock(return_value=SimpleNamespace(code=0,
        data=SimpleNamespace(content=raw, exists=True, content_sha256=hashlib.sha256(raw.encode()).hexdigest()))))
    return tool


def make_agent(tmp_path, fs=None):
    fs = fs if fs is not None else LocalFiles()
    agent = Mock(spec=DeepAgent)
    agent.card = SimpleNamespace(id="todo-regression")
    agent.system_prompt_builder = SimpleNamespace(language="cn")
    agent.deep_config = SimpleNamespace(
        sys_operation=SimpleNamespace(fs=lambda: fs),
        workspace=SimpleNamespace(get_node_path=lambda node: tmp_path),
    )
    agent.ability_manager = Mock()
    agent.ability_manager.list.return_value = []
    return agent


@pytest.mark.asyncio
async def test_registered_create_instance_is_reset_and_new_round_replaces_list(tmp_path, monkeypatch):
    registry = {}
    manager = SimpleNamespace(
        get_tool=lambda tool_id: registry.get(tool_id),
        add_tool=lambda tool: registry.setdefault(tool.card.id, tool),
    )
    monkeypatch.setattr(module, "Runner", SimpleNamespace(resource_mgr=manager))
    fs = LocalFiles()
    first = module.ConcurrentSafeTaskPlanningRail()
    first.init(make_agent(tmp_path, fs))
    second = module.ConcurrentSafeTaskPlanningRail()
    second.init(make_agent(tmp_path, fs))
    creator = first._find_todo_create_tool()
    assert second._find_todo_create_tool() is creator
    session = SimpleNamespace(get_session_id=lambda: "session")
    ctx = AgentCallbackContext(agent=second._state_agent, session=session)
    await first.before_invoke(ctx)
    result = await creator._create_from_list("session", [{"id": "old", "content": "Old task"}])
    assert (await creator.load_todos("session"))[0].status == TodoStatus.IN_PROGRESS
    assert "Immediately execute" in result
    with pytest.raises(Exception, match="already rebuilt"):
        await creator._create_from_list("session", [{"id": "bad", "content": "Duplicate"}])
    await second.before_invoke(ctx)
    await creator._create_from_list("session", [{"id": "new", "content": "New task"}], plan_action="new")
    todos = await creator.load_todos("session")
    assert [todo.id for todo in todos] == ["new"]
    # Explicit status updates retain the original behavior.
    todos[0].status = TodoStatus.IN_PROGRESS
    await creator.save_todos("session", todos)
    assert (await creator.load_todos("session"))[0].status == TodoStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_checklist_retains_original_outer_execution_plan_bridge():
    rail = module.ConcurrentSafeTaskPlanningRail()
    tool = SimpleNamespace(load_todos=AsyncMock(return_value=[
        TodoItem(id="week", content="Wait for next week", status=TodoStatus.PENDING),
    ]))
    rail._find_todo_tool = lambda: business_tool(tool)
    state = SimpleNamespace(task_plan=None)
    agent = SimpleNamespace(load_state=lambda session: state, save_state=Mock())
    ctx = AgentCallbackContext(agent=agent, session=SimpleNamespace(get_session_id=lambda: "s"))
    for _ in range(3):
        await rail.after_task_iteration(ctx)
        assert state.task_plan.get_next_task().id == "week"
    assert agent.save_state.call_count == 3


@pytest.mark.asyncio
async def test_after_task_iteration_persists_memory_completion_before_disk_refresh():
    """OuterLoop mark_completed must land on disk; refresh must not wipe it.

    Regression for overnight token burn: after_task_iteration used to refresh
    TaskPlan from disk *before* syncing plan→disk, so in-memory mark_completed
    was overwritten by stale PENDING todos and the outer loop never advanced.
    """
    rail = module.ConcurrentSafeTaskPlanningRail()
    disk_todos = [
        TodoItem(id="a", content="Done earlier", status=TodoStatus.COMPLETED),
        TodoItem(id="b", content="Just finished in memory", status=TodoStatus.PENDING),
        TodoItem(id="c", content="Still pending", status=TodoStatus.PENDING),
    ]
    tool = SimpleNamespace(
        load_todos=AsyncMock(return_value=disk_todos),
        save_todos=AsyncMock(),
    )
    rail._find_todo_tool = lambda: business_tool(tool)
    # Executor already marked the current round's task completed in memory.
    state = SimpleNamespace(task_plan=TaskPlan(tasks=[
        TodoItem(id="a", content="Done earlier", status=TodoStatus.COMPLETED),
        TodoItem(id="b", content="Just finished in memory", status=TodoStatus.COMPLETED),
        TodoItem(id="c", content="Still pending", status=TodoStatus.PENDING),
    ]))
    agent = SimpleNamespace(load_state=lambda session: state, save_state=Mock())
    ctx = AgentCallbackContext(
        agent=agent,
        session=SimpleNamespace(get_session_id=lambda: "s"),
        inputs=SimpleNamespace(result={"result_type": "completed", "output": "ok"}),
    )

    await rail.after_task_iteration(ctx)

    tool.save_todos.assert_awaited()
    saved = tool.save_todos.await_args.args[1]
    assert [t.status for t in saved] == [
        TodoStatus.COMPLETED,
        TodoStatus.COMPLETED,
        TodoStatus.PENDING,
    ]
    assert [t.status for t in state.task_plan.tasks] == [
        TodoStatus.COMPLETED,
        TodoStatus.COMPLETED,
        TodoStatus.PENDING,
    ]
    assert state.task_plan.get_next_task().id == "c"


@pytest.mark.asyncio
async def test_after_task_iteration_skips_refresh_after_sensitive_rollback():
    from jiuwenswarm.agents.harness.common.rails.sensitive_text_recovery_rail import (
        ROLLBACK_COUNT_EXTRA_KEY,
    )
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
        _begin_turn,
        _end_turn,
    )

    rail = module.ConcurrentSafeTaskPlanningRail()
    refresh = AsyncMock()
    rail._refresh_task_plan_from_todos = refresh
    session = SimpleNamespace(get_session_id=lambda: "s")
    outer = SimpleNamespace(session=session, extra={})
    _begin_turn(outer)
    try:
        outer.extra[ROLLBACK_COUNT_EXTRA_KEY] = 1
        ctx = AgentCallbackContext(agent=SimpleNamespace(), session=session, extra={})
        await rail.after_task_iteration(ctx)
        refresh.assert_not_awaited()
    finally:
        _end_turn(outer)


@pytest.mark.asyncio
async def test_persistent_reminder_stays_pending_outside_the_plan():
    """A remembered todo must not be completed when the outer loop finishes."""
    reminder = TodoItem(
        id="submit_test_report",
        content="明天下午2点提交测试报告",
        status=TodoStatus.PENDING,
        meta_data={"persistent": True},
    )
    step = TodoItem(id="slide", content="做一页", status=TodoStatus.PENDING)
    disk = [reminder, step]
    tool = SimpleNamespace(
        load_todos=AsyncMock(return_value=disk),
        save_todos=AsyncMock(),
    )
    rail = module.ConcurrentSafeTaskPlanningRail()
    rail._find_todo_tool = lambda: business_tool(tool)
    state = SimpleNamespace(task_plan=TaskPlan(tasks=[
        TodoItem(
            id="submit_test_report",
            content="明天下午2点提交测试报告",
            status=TodoStatus.COMPLETED,
            meta_data={"persistent": True},
        ),
        TodoItem(id="slide", content="做一页", status=TodoStatus.COMPLETED),
    ]))
    agent = SimpleNamespace(load_state=lambda session: state, save_state=Mock())
    ctx = AgentCallbackContext(
        agent=agent,
        session=SimpleNamespace(get_session_id=lambda: "s"),
        inputs=SimpleNamespace(result={"result_type": "completed", "output": "ok"}),
    )

    await rail.after_task_iteration(ctx)

    assert reminder.status == TodoStatus.PENDING
    assert step.status == TodoStatus.COMPLETED
    saved = tool.save_todos.await_args.args[1]
    assert [todo.status for todo in saved] == [TodoStatus.PENDING, TodoStatus.COMPLETED]
    assert [task.id for task in state.task_plan.tasks] == ["slide"]


@pytest.mark.asyncio
async def test_reminder_only_file_clears_the_execution_plan():
    reminder = TodoItem(
        id="submit_test_report",
        content="明天下午2点提交测试报告",
        status=TodoStatus.PENDING,
        meta_data={"persistent": True},
    )
    tool = SimpleNamespace(load_todos=AsyncMock(return_value=[reminder]))
    rail = module.ConcurrentSafeTaskPlanningRail()
    rail._find_todo_tool = lambda: business_tool(tool)
    state = SimpleNamespace(task_plan=TaskPlan(tasks=[reminder.model_copy(deep=True)]))
    agent = SimpleNamespace(load_state=lambda session: state, save_state=Mock())
    ctx = AgentCallbackContext(
        agent=agent,
        session=SimpleNamespace(get_session_id=lambda: "s"),
    )

    await rail._refresh_task_plan_from_todos(ctx)

    assert state.task_plan is None
    agent.save_state.assert_called()


@pytest.mark.asyncio
async def test_inner_callback_syncs_owner_plan_without_mutating_context():
    rail = module.ConcurrentSafeTaskPlanningRail()
    todo = TodoItem(id="task", content="Task", status=TodoStatus.COMPLETED)
    tool = SimpleNamespace(load_todos=AsyncMock(return_value=[todo]))
    rail._find_todo_tool = lambda: business_tool(tool)
    state = SimpleNamespace(task_plan=TaskPlan(tasks=[
        TodoItem(id="task", content="Task", status=TodoStatus.IN_PROGRESS),
    ]))
    rail._state_agent = SimpleNamespace(load_state=lambda session: state, save_state=Mock())
    inner = SimpleNamespace()
    ctx = AgentCallbackContext(
        agent=inner, session=SimpleNamespace(get_session_id=lambda: "s"),
        inputs=ToolCallInputs(tool_name="todo_modify", tool_args={}),
    )
    await rail.after_tool_call(ctx)
    assert ctx.agent is inner
    assert state.task_plan.tasks[0].status == TodoStatus.COMPLETED
    rail._state_agent.save_state.assert_called()


@pytest.mark.asyncio
async def test_existing_plan_sync_preserves_terminal_todos():
    rail = module.ConcurrentSafeTaskPlanningRail()
    todos = [
        TodoItem(id="done", content="Done", status=TodoStatus.IN_PROGRESS),
        TodoItem(id="cancelled", content="Cancelled", status=TodoStatus.CANCELLED),
    ]
    tool = SimpleNamespace(load_todos=AsyncMock(return_value=todos), save_todos=AsyncMock())
    rail._find_todo_tool = lambda: business_tool(tool)
    state = SimpleNamespace(task_plan=TaskPlan(tasks=[
        TodoItem(id="done", content="Done", status=TodoStatus.COMPLETED),
        TodoItem(id="cancelled", content="Cancelled", status=TodoStatus.IN_PROGRESS),
    ]))
    ctx = AgentCallbackContext(
        agent=SimpleNamespace(load_state=lambda session: state),
        session=SimpleNamespace(get_session_id=lambda: "s"),
    )
    await rail._sync_todos_from_plan(ctx)
    assert [todo.status for todo in todos] == [TodoStatus.COMPLETED, TodoStatus.CANCELLED]
    tool.save_todos.assert_awaited_once_with("s", todos)


@pytest.mark.asyncio
async def test_uninitialized_rail_skips_inner_callback():
    rail = module.ConcurrentSafeTaskPlanningRail()
    ctx = AgentCallbackContext(agent=SimpleNamespace())
    await rail.after_tool_call(ctx)
    assert not hasattr(ctx.agent, "load_state")


@pytest.mark.parametrize("conflict", ["type", "workspace", "fs"])
def test_late_binding_conflict_fails_without_partial_registration(tmp_path, monkeypatch, conflict):
    fs = LocalFiles()
    agent = make_agent(tmp_path, fs)
    stale = module.TodoCreateTool(
        agent.deep_config.sys_operation, str(tmp_path / "old"), "cn", "old",
    )
    agent.ability_manager.list.return_value = [stale.card]
    wrong = SimpleNamespace(workspace=str(tmp_path), fs=fs)
    if conflict != "type":
        wrong = module.TodoModifyTool(
            agent.deep_config.sys_operation, str(tmp_path), "cn", "conflict",
        )
        if conflict == "workspace":
            wrong.workspace = str(tmp_path / "other")
        else:
            wrong.fs = LocalFiles()

    def get_tool(tool_id):
        if tool_id == stale.card.id:
            return stale
        if tool_id.startswith("TodoModifyTool_"):
            return wrong
        return None

    manager = SimpleNamespace(get_tool=get_tool, add_tool=Mock())
    monkeypatch.setattr(module, "Runner", SimpleNamespace(resource_mgr=manager))
    rail = module.ConcurrentSafeTaskPlanningRail()
    previous_tools = rail.tools
    with pytest.raises(RuntimeError, match="Todo tool binding mismatch"):
        rail.init(agent)
    assert rail.tools is previous_tools
    agent.ability_manager.add.assert_not_called()
    agent.ability_manager.remove.assert_not_called()
    manager.add_tool.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("different_workspace,different_fs", [(True, False), (False, True), (True, True)])
async def test_registry_keeps_workspace_and_filesystem_bindings_isolated(
    tmp_path, monkeypatch, different_workspace, different_fs,
):
    registry = {}
    monkeypatch.setattr(module, "Runner", SimpleNamespace(resource_mgr=SimpleNamespace(
        get_tool=lambda tool_id: registry.get(tool_id),
        add_tool=lambda tool: registry.setdefault(tool.card.id, tool),
    )))
    first_fs = LocalFiles()
    second_fs = LocalFiles() if different_fs else first_fs
    first = module.ConcurrentSafeTaskPlanningRail()
    first.init(make_agent(tmp_path / "a", first_fs))
    second_root = tmp_path / ("b" if different_workspace else "a")
    second_agent = make_agent(second_root, second_fs)
    # An inherited ability card must not keep pointing at the old binding.
    second_agent.ability_manager.list.return_value = [tool.card for tool in first.tools]
    second = module.ConcurrentSafeTaskPlanningRail()
    second.init(second_agent)
    for old, new in zip(first.tools, second.tools):
        assert old.card.id != new.card.id
        assert registry[new.card.id] is new
        assert new.fs is second_fs
        assert new.workspace == str(second_root)
    assert second_agent.ability_manager.remove.call_count == 3
    if different_workspace:
        await first._find_todo_create_tool()._create_from_list("same-session", [
            {"id": "a", "content": "Tenant A"},
        ])
        await second._find_todo_create_tool()._create_from_list("same-session", [
            {"id": "b", "content": "Tenant B"},
        ])
        for rail, expected in ((first, "a"), (second, "b")):
            for tool in rail.tools:
                assert [todo.id for todo in await tool.load_todos("same-session")] == [expected]


@pytest.mark.asyncio
async def test_close_deregisters_only_self_registered_tools(tmp_path, monkeypatch):
    """rail.close() 注销自己绑定且无其他持有者的 todo 工具；幂等。"""
    registry = {}
    removed: list[str] = []
    manager = SimpleNamespace(
        get_tool=lambda tool_id: registry.get(tool_id),
        add_tool=lambda tool: registry.setdefault(tool.card.id, tool),
        remove_tool=lambda tool_id: removed.append(tool_id) or registry.pop(tool_id, None),
    )
    monkeypatch.setattr(module, "Runner", SimpleNamespace(resource_mgr=manager))
    fs = LocalFiles()
    rail = module.ConcurrentSafeTaskPlanningRail()
    rail.init(make_agent(tmp_path, fs))
    registered = list(rail._registered_tool_ids)
    assert len(registered) == 3
    assert all(rid in registry for rid in registered)

    # 同一 rail 再次 init：命中 registry 走复用路径，binder 集合不重复。
    rail.init(make_agent(tmp_path, fs))
    assert rail._registered_tool_ids == registered

    rail.close()
    assert removed == registered
    assert all(rid not in registry for rid in registered)
    assert rail._registered_tool_ids == []

    # 幂等：重复 close 不再移除、不抛错。
    rail.close()
    assert removed == registered


@pytest.mark.asyncio
async def test_close_keeps_entries_while_another_rail_still_bound(tmp_path, monkeypatch):
    """binding 一致时第二个 rail 复用条目：前者 close 只摘自己，不移除条目；
    最后一个持有者关闭时才真正注销。"""
    registry = {}
    removed: list[str] = []
    manager = SimpleNamespace(
        get_tool=lambda tool_id: registry.get(tool_id),
        add_tool=lambda tool: registry.setdefault(tool.card.id, tool),
        remove_tool=lambda tool_id: removed.append(tool_id) or registry.pop(tool_id, None),
    )
    monkeypatch.setattr(module, "Runner", SimpleNamespace(resource_mgr=manager))
    fs = LocalFiles()
    first = module.ConcurrentSafeTaskPlanningRail()
    first.init(make_agent(tmp_path, fs))
    second = module.ConcurrentSafeTaskPlanningRail()
    second.init(make_agent(tmp_path, fs))
    # 同 fs、同 workspace → binding 一致 → 第二个 rail 复用并记账。
    first_ids = list(first._registered_tool_ids)
    assert first_ids
    assert second._registered_tool_ids == first_ids

    first.close()
    assert removed == []                       # second 仍持有，条目保留
    assert all(rid in registry for rid in first_ids)

    second.close()
    assert sorted(removed) == sorted(first_ids)
    assert all(rid not in registry for rid in first_ids)


def _make_cleanup_adapter():
    """构造仅含 cleanup() 所需状态/桩的 adapter（检视回归：rail 缺失时的清理）。"""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    adapter._is_session_scoped_adapter = True
    adapter._parent_session_id = "sess-x"
    adapter._memory_reindex_task = None
    adapter._instance = None
    adapter.stop_interaction = AsyncMock()
    adapter._cancel_evolution_watchers = AsyncMock()
    adapter._sync_personal_context_rail = AsyncMock()
    adapter._release_session_agent_callbacks = AsyncMock()
    adapter._release_sys_operations = Mock()
    adapter._close_a2x_client = AsyncMock()
    adapter._forget_skill_sleep_session = Mock()
    return adapter


@pytest.mark.asyncio
async def test_adapter_cleanup_runs_session_cleanups_without_task_planning_rail(monkeypatch):
    """检视回归：_task_planning_rail 为 None（code 模式/import 失败）时，
    else 分支的既有清理不得被 rail close 的条件块吞掉。"""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    import jiuwenswarm.agents.harness.common.tools.send_file_to_user as send_file_mod

    adapter = _make_cleanup_adapter()
    sent = Mock()
    monkeypatch.setattr(send_file_mod, "clear_sent_files_for_session", sent)
    skill_state = Mock()
    monkeypatch.setattr(interface_deep, "clear_session_skill_state", skill_state)

    await adapter.cleanup()

    sent.assert_called_once_with("sess-x")
    skill_state.assert_called_once_with("sess-x", local_only=True)
    adapter._forget_skill_sleep_session.assert_called_once_with("sess-x")


@pytest.mark.asyncio
async def test_adapter_cleanup_calls_rail_close_and_still_runs_session_cleanups(monkeypatch):
    """rail 存在时：close 被调用，且既有清理不被条件块吞掉。"""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    import jiuwenswarm.agents.harness.common.tools.send_file_to_user as send_file_mod

    adapter = _make_cleanup_adapter()
    rail_close = Mock()
    adapter._task_planning_rail = SimpleNamespace(close=rail_close)
    sent = Mock()
    monkeypatch.setattr(send_file_mod, "clear_sent_files_for_session", sent)
    skill_state = Mock()
    monkeypatch.setattr(interface_deep, "clear_session_skill_state", skill_state)

    await adapter.cleanup()

    rail_close.assert_called_once()
    sent.assert_called_once_with("sess-x")
    skill_state.assert_called_once_with("sess-x", local_only=True)
