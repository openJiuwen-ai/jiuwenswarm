"""Host rails/writers against the new SDK and actual temporary Todo files."""

import asyncio
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio
from openjiuwen.core.session.agent import Session
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
from openjiuwen.core.sys_operation.local._rw_lock_manager import ReadWriteLockManager
from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
from openjiuwen.harness.tools.todo import TodoCreateTool, TodoModifyTool, TodoTool
from openjiuwen.harness.tools.todo_store import (
    _BINDING,
    bind_todo_batch,
    prepare_todo_batch,
)

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    JiuSwarmStreamEventRail,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.stream_router import (
    DEEPRESEARCH_STAGES,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.todo_progress import (
    capture_deepresearch_todo_target,
    persist_deepresearch_task_update,
)
from jiuwenswarm.agents.harness.common.tools.todo_compat import (
    CompatibleTodoModifyTool,
    _install_backlog_create_patch,
)
from jiuwenswarm.agents.harness.common.tools.todo_resume import (
    mark_persistent_todo,
    remember_turn_user_query,
)
from jiuwenswarm.common.todo_snapshot import TODO_SNAPSHOT_MODE
from jiuwenswarm.server.runtime.agent_adapter.plan_pause_helpers import (
    pause_pending_todos_on_tool,
    snapshot_and_isolate_unfinished_todos,
)


def _create_payload(items):
    """按已安装 Core 的契约包 create 入参（新 Core 为 todos，旧 Core 为 tasks）。

    CI 可能尚未升级到键统一后的 Core；直接驱动引擎的用例跟随实际契约，
    模型面契约（todos）由 flash / code 分发层的用例覆盖。
    """
    from jiuwenswarm.agents.harness.common.tools.todo_compat import core_todo_container_key

    return {core_todo_container_key(): items}


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    await ReadWriteLockManager.stop()
    monkeypatch.setattr(ReadWriteLockManager, "_lock_dir", tmp_path / "locks")
    token = _BINDING.set(None)
    output_token = TODO_SNAPSHOT_MODE.set("versioned")
    fs = FsOperation("fs", OperationMode.LOCAL, "test", LocalWorkConfig())
    op = SimpleNamespace(fs=lambda: fs)
    session = Session("s")
    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import (
        bind_todo_lifecycle,
    )
    from jiuwenswarm.server.runtime.session.session_metadata import (
        init_session_metadata,
    )
    root = tmp_path / "sessions"
    init_session_metadata(session_id="s", sessions_root=root, new_todo_object=True)
    monkeypatch.setattr("jiuwenswarm.agents.harness.flash.rails.flash_todo_rail.get_agent_sessions_dir", lambda: root)
    creator, modifier = TodoCreateTool(op, str(tmp_path)), TodoModifyTool(op, str(tmp_path))
    bind_todo_lifecycle(creator)
    bind_todo_lifecycle(modifier)
    yield (
        creator,
        modifier,
        session,
        tmp_path / "s/todo.json",
    )
    _BINDING.reset(token)
    TODO_SNAPSHOT_MODE.reset(output_token)
    await ReadWriteLockManager.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "cn"])
@pytest.mark.parametrize("task_id", [None, "stable-id"])
async def test_flash_create_schema_accepts_optional_id_and_persists_it(env, language, task_id):
    from jsonschema import Draft7Validator
    from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool

    creator, _, session, path = env
    creator.require_explicit_plan_action = True
    tool = UnifiedTodoTool({"create": creator}, language)
    task = {"content": "Create task"}
    if task_id is not None:
        task["id"] = task_id
    inputs = {"action": "create", "todos": [task]}
    validator = Draft7Validator(tool.card.input_params)
    validator.validate(inputs)
    # 卡片保持 simple schema：缺 content 由分发层拒绝，空 content 仍由 minLength 拦住。
    assert not validator.is_valid({"action": "create", "todos": [{"content": ""}]})
    rejected = await tool.invoke({"action": "create", "todos": [{}]}, session=session)
    assert rejected.success is False
    assert not path.exists()
    result = await tool.invoke(inputs, session=session)
    saved = json.loads(path.read_text())
    assert saved == result.todo_snapshot
    saved_id = saved["todos"][0]["id"]
    assert isinstance(saved_id, str) and saved_id
    if task_id is not None:
        assert saved_id == task_id


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "cn"])
async def test_flash_todo_rejects_item_shape_mismatch(env, language):
    """条目形态按动作校验：create 需 content，update/append 需 id。

    工具卡保持 simple schema（禁 if/then/allOf，见 test_todo_schema_compatibility），
    单容器键无法在卡片层按动作区分必填，因此校验落在分发层。
    """
    from jsonschema import Draft7Validator
    from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool

    creator, modifier, session, path = env
    tool = UnifiedTodoTool({"create": creator, "modify": modifier}, language)
    validator = Draft7Validator(tool.card.input_params)
    assert validator.is_valid({"action": "create", "todos": [{"content": "A"}]})
    assert validator.is_valid(
        {"action": "modify", "modify_action": "update", "todos": [{"id": "env", "status": "completed"}]}
    )
    bad_create = await tool.invoke({"action": "create", "todos": [{"id": "A"}]}, session=session)
    assert bad_create.success is False
    assert "content" in bad_create.error
    assert not path.exists()
    await tool.invoke({"action": "create", "todos": [{"content": "A"}]}, session=session)
    bad_update = await tool.invoke(
        {"action": "modify", "modify_action": "update", "todos": [{"content": "B"}]},
        session=session,
    )
    assert bad_update.success is False
    assert "id" in bad_update.error


@pytest.mark.asyncio
async def test_flash_create_accepts_legacy_tasks_key(env):
    """flash 入口与 Core 装饰器入口对旧键的处理一致：tasks 回落为 todos。"""
    from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool

    creator, _, session, _ = env
    tool = UnifiedTodoTool({"create": creator}, "cn")
    result = await tool.invoke({"action": "create", "tasks": [{"content": "Legacy"}]}, session=session)
    assert "Successfully created 1 task(s)" in result["message"]


@pytest.mark.asyncio
async def test_flash_create_rejects_both_container_keys(env):
    """双容器键同传属于歧义输入，flash 入口须拒绝而非静默取其一。"""
    from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool

    creator, _, session, path = env
    tool = UnifiedTodoTool({"create": creator}, "cn")
    result = await tool.invoke(
        {"action": "create", "todos": [{"content": "A"}], "tasks": [{"content": "B"}]},
        session=session,
    )
    assert result.success is False
    assert "same container" in result.error
    assert not path.exists()
    # todos 存在但取值非法时同样算双键歧义，不能静默拿 tasks 落盘。
    null_todos = await tool.invoke(
        {"action": "create", "todos": None, "tasks": [{"content": "B"}]},
        session=session,
    )
    assert null_todos.success is False
    assert "same container" in null_todos.error
    assert not path.exists()


@pytest.mark.asyncio
async def test_flash_list_normalizes_legacy_tasks_output(env):
    """旧 Core 的 list 出口是 tasks；flash 必须归一到 todos 再交给模型。"""
    from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool

    class _LegacyList:
        async def invoke(self, inputs, **kwargs):
            return {"tasks": [{"id": "A", "content": "old", "status": "pending"}]}

    tool = UnifiedTodoTool({"list": _LegacyList()}, "cn")
    result = await tool.invoke({"action": "list"}, session=env[2])
    assert [row["id"] for row in result["todos"]] == ["A"]
    assert "tasks" not in result


@pytest.mark.asyncio
async def test_code_create_rejects_both_container_keys(env):
    """Code 侧同样按容器键存在性拒绝歧义输入，避免旧 Core 按旧键落盘。"""
    from jiuwenswarm.agents.harness.code.tools.code_todo_tools import CodeTodoCreateTool

    _, base, session, path = env
    create = CodeTodoCreateTool(SimpleNamespace(fs=lambda: base.fs), str(path.parent.parent), agent_id="code")
    with pytest.raises(Exception, match="same container"):
        await create.invoke(
            {"todos": [{"content": "A"}], "tasks": [{"content": "B"}]}, session=session
        )
    assert not path.exists()


@pytest.mark.asyncio
async def test_core_create_accepts_legacy_tasks_key(env):
    """Core 侧兼容分支在 jiuwenswarm 依赖版本上真实生效。"""
    creator, _, session, _ = env
    result = await creator.invoke({"tasks": [{"id": "A", "content": "legacy"}]}, session=session)
    assert "Successfully created 1 task(s)" in result["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "cn", "unsupported"])
async def test_code_tools_preserve_native_creation_and_incremental_updates(env, language):
    from jiuwenswarm.agents.harness.code.tools.code_todo_tools import (
        CodeTodoCreateTool,
        CodeTodoGetTool,
        CodeTodoListTool,
        CodeTodoModifyTool,
    )

    _, base, session, path = env
    op = SimpleNamespace(fs=lambda: base.fs)
    workspace = str(path.parent.parent)
    create = CodeTodoCreateTool(op, workspace, language=language, agent_id="code")
    modify = CodeTodoModifyTool(op, workspace, language=language, agent_id="code")
    get = CodeTodoGetTool(op, workspace, language=language, agent_id="code")
    listing = CodeTodoListTool(op, workspace, language=language, agent_id="code")

    await create.invoke(
        {"todos": [{"id": "A", "content": "first"}, {"id": "B", "content": "second"}]}, session=session
    )
    await modify.invoke({"action": "update", "todos": [{"id": "A", "status": "completed"}]}, session=session)
    await modify.invoke(
        {"action": "append", "todos": [{"id": "C", "content": "third", "status": "pending"}]}, session=session
    )
    assert [task["id"] for task in (await listing.invoke({}, session=session))["todos"]] == ["B", "C"]
    assert (await get.invoke({"id": "A"}, session=session))["todo"]["status"] == "completed"
    assert [item["id"] for item in json.loads(path.read_text())["todos"]] == ["A", "B", "C"]
    # Code keeps the prior default: a new turn may replace an active plan.
    create.reset_invoke_marker(session.get_session_id())
    await create.invoke({"todos": [{"id": "D", "content": "new plan"}]}, session=session)
    assert [item["id"] for item in json.loads(path.read_text())["todos"]] == ["D"]


@pytest.mark.asyncio
async def test_code_read_tools_preserve_read_only_legacy_backend(env):
    from unittest.mock import AsyncMock

    from jiuwenswarm.agents.harness.code.tools.code_todo_tools import (
        CodeTodoGetTool,
        CodeTodoListTool,
    )

    _, _, session, path = env
    data = SimpleNamespace(
        content=json.dumps([{"id": "A", "content": "old task", "status": "pending"}]),
        exists=None,
        content_sha256=None,
    )
    fs = SimpleNamespace(mode="sandbox", read_file=AsyncMock(return_value=SimpleNamespace(code=0, data=data)))
    op = SimpleNamespace(fs=lambda: fs)
    listing = CodeTodoListTool(op, str(path.parent.parent))
    get = CodeTodoGetTool(op, str(path.parent.parent))

    assert (await listing.invoke({}, session=session))["todos"][0]["id"] == "A"
    assert (await get.invoke({"id": "A"}, session=session))["todo"]["id"] == "A"


@pytest.mark.parametrize("language", ["cn", "en"])
def test_flash_prompt_keeps_explicit_rebuild_rule(language):
    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail
    from jiuwenswarm.agents.harness.flash.prompt.offline import assemble

    sections = []
    rail = FlashTodoRail()
    rail.system_prompt_builder = SimpleNamespace(language=language, add_section=sections.append)
    rail._tools = [object()]
    rail._inject_todo_section()
    content = sections[0].content[language]
    assert "plan_action=new/rebuild" in content
    assert 'todo(action="modify")' in content
    assert "todo_create" not in content
    offline = next(section for section in assemble(language) if section.name == "todo")
    assert content == offline.content[language]
    assert sections[0].priority == offline.priority == 430


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [False, True])
async def test_normal_plan_refresh_preserves_legacy_empty_behavior(env, versioned):
    from openjiuwen.harness.schema.task import TaskPlan, TodoItem

    from jiuwenswarm.agents.harness.common.rails.concurrent_safe_rails import (
        ConcurrentSafeTaskPlanningRail,
    )

    _, modifier, session, path = env
    path.parent.mkdir()
    path.write_text(json.dumps({"plan_id": "P", "revision": 1, "todos": []} if versioned else []))
    state = SimpleNamespace(task_plan=TaskPlan(tasks=[TodoItem(id="old", content="old")]))
    agent = SimpleNamespace(load_state=lambda _session: state, save_state=lambda *_args: None)
    rail = ConcurrentSafeTaskPlanningRail()
    rail.tools = [modifier]
    await rail._refresh_task_plan_from_todos(SimpleNamespace(session=session, agent=agent))
    assert (state.task_plan is None) is versioned


@pytest.mark.asyncio
async def test_flash_creation_policy_differs_from_default_creator(env):
    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail

    creator, _, session, path = env
    await creator.invoke(_create_payload([{"id": "A", "content": "First"}]), session=session)
    creator.reset_invoke_marker(session.get_session_id())
    await creator.invoke(_create_payload([{"id": "B", "content": "Default replacement"}]), session=session)
    assert [item["id"] for item in json.loads(path.read_text())["todos"]] == ["B"]

    registered = {}
    rail = FlashTodoRail()
    rail.set_workspace(SimpleNamespace(get_node_path=lambda _node: creator.workspace))
    rail.set_sys_operation(SimpleNamespace(fs=lambda: creator.fs))
    agent = SimpleNamespace(
        card=SimpleNamespace(id="flash-policy"),
        system_prompt_builder=SimpleNamespace(language="cn"),
        ability_manager=SimpleNamespace(add_ability=lambda card, tool: registered.setdefault(card.name, tool)),
    )
    rail.init(agent)
    await rail.before_invoke(SimpleNamespace(extra={}, session=session))
    before = path.read_bytes()
    with pytest.raises(Exception, match="active plan"):
        await registered["todo"].invoke(
            {"action": "create", "todos": [{"id": "C", "content": "Flash replacement"}]}, session=session
        )
    assert path.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("has_marker", [False, True])
async def test_flash_assembly_enforces_lifecycle_on_real_unified_tool(env, has_marker):
    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail

    creator, _, session, path = env
    if not has_marker:
        metadata_path = path.parent.parent / "sessions/s/metadata.json"
        metadata = json.loads(metadata_path.read_text())
        metadata.pop("todo_initialized")
        metadata_path.write_text(json.dumps(metadata))
    registered = {}
    rail = FlashTodoRail()
    rail.set_workspace(SimpleNamespace(get_node_path=lambda _node: creator.workspace))
    rail.set_sys_operation(SimpleNamespace(fs=lambda: creator.fs))
    agent = SimpleNamespace(
        card=SimpleNamespace(id="flash-lifecycle"),
        system_prompt_builder=SimpleNamespace(language="cn"),
        ability_manager=SimpleNamespace(add_ability=lambda card, tool: registered.setdefault(card.name, tool)),
    )
    rail.init(agent)
    ctx = SimpleNamespace(extra={}, session=session)
    await rail.before_invoke(ctx)
    tool = registered["todo"]
    result = await tool.invoke({"action": "create", "todos": [
        {"id": "A", "content": "Flash"}, {"id": "B", "content": "Keep"},
    ]}, session=session)
    assert json.loads(path.read_text()) == result.todo_snapshot
    completed, appended = await asyncio.gather(
        tool.invoke({"action": "modify", "modify_action": "update",
                     "todos": [{"id": "A", "status": "completed"}]}, session=session),
        tool.invoke({"action": "modify", "modify_action": "append",
                     "todos": [{"id": "C", "content": "Added", "status": "pending"}]}, session=session),
    )
    saved = json.loads(path.read_text())
    assert [(row["id"], row["status"]) for row in saved["todos"]] == [
        ("A", "completed"), ("B", "pending"), ("C", "pending"),
    ]
    assert saved["todos"][1] == result.todo_snapshot["todos"][1]
    assert {completed.todo_snapshot["revision"], appended.todo_snapshot["revision"]} == {2, 3}
    await rail.before_invoke(ctx)
    before = path.read_bytes()
    with pytest.raises(Exception, match="active plan"):
        await tool.invoke({"action": "create", "todos": [{"id": "new", "content": "New"}]}, session=session)
    assert path.read_bytes() == before

    from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
        JiuwenSwarmFlashAdapter,
    )

    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    adapter._instance = SimpleNamespace()
    adapter._task_planning_rail = rail
    adapter._stream_event_rail = adapter._build_stream_event_rail()
    adapter._bind_flash_task_outputs()
    rail.set_runtime_request("stop-request")
    await rail.before_invoke(ctx)
    assert adapter._get_todo_modify_tool("s") is rail.engines["modify"]
    # 用户停止只结束本次执行，原计划与版本必须完整保留，供下一轮继续。
    assert await adapter._cancel_pending_todos("s") is None
    assert rail.was_stopped("stop-request")
    assert path.read_bytes() == before
    path.unlink()
    await rail.before_invoke(ctx)
    with pytest.raises(Exception, match="first initialization"):
        await tool.invoke(
            {"action": "create", "plan_action": "rebuild", "todos": [{"id": "A", "content": "bad"}]},
            session=session,
        )
    assert not path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("had_legacy_todo", [False, True])
async def test_unknown_legacy_empty_and_lost_file_share_the_accepted_initialization_boundary(env, had_legacy_todo):
    creator, _, session, path = env
    metadata_path = path.parent.parent / "sessions/s/metadata.json"
    metadata = json.loads(metadata_path.read_text())
    metadata.pop("todo_initialized")
    metadata_path.write_text(json.dumps(metadata))
    if had_legacy_todo:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"id": "previous", "content": "Previous"}]))
        path.unlink()
    result = await creator.invoke(_create_payload([{"id": "A", "content": "New"}]), session=session)
    assert result.todo_snapshot == json.loads(path.read_text())
    assert json.loads(metadata_path.read_text())["todo_initialized"] is True
    path.unlink()
    creator.reset_invoke_marker("s")
    with pytest.raises(Exception, match="first initialization"):
        await creator.invoke(_create_payload([{"id": "B", "content": "must not recreate"}]), session=session)
    assert not path.exists()


@pytest.mark.asyncio
async def test_legacy_session_with_existing_todo_can_modify_and_records_origin(env):
    _, modifier, session, path = env
    metadata_path = path.parent.parent / "sessions/s/metadata.json"
    metadata = json.loads(metadata_path.read_text())
    metadata.pop("todo_initialized")
    metadata_path.write_text(json.dumps(metadata))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"id": "A", "content": "old", "status": "in_progress"}]))
    result = await modifier.invoke({"action": "update", "todos": [{"id": "A", "status": "completed"}]},
                                   session=session)
    assert result.todo_snapshot == json.loads(path.read_text())
    assert result.todo_snapshot["plan_id"] == "legacy"
    assert result.todo_snapshot["revision"] == 1
    assert result.todo_snapshot["todos"][0]["status"] == "completed"
    assert json.loads(metadata_path.read_text())["todo_initialized"] is True
    path.unlink()
    with pytest.raises(Exception, match="first initialization"):
        await modifier.invoke({"action": "update", "todos": [{"id": "A", "status": "pending"}]}, session=session)
    assert not path.exists()


@pytest.mark.asyncio
async def test_reminder_create_and_mark_are_one_commit(env, monkeypatch):
    c, _, session, path = env

    # Patch a disposable subclass so no other test's global tool gets rebound.
    class ReminderCreator(TodoCreateTool):
        pass

    _install_backlog_create_patch(ReminderCreator)
    tool = ReminderCreator(SimpleNamespace(fs=lambda: c.fs), c.workspace)
    tool.snapshot_guard = c.snapshot_guard
    remember_turn_user_query(session, "提醒我明天下午提交报告")
    writes = []
    original = tool.fs.write_file

    async def capture(*args, **kwargs):
        writes.append(args)
        return await original(*args, **kwargs)

    monkeypatch.setattr(tool.fs, "write_file", capture)
    result = await tool.invoke(
        _create_payload([{"id": "reminder", "content": "明天下午提交报告"}]), session=session
    )
    assert len(writes) == 1
    saved = json.loads(path.read_text())
    assert saved["revision"] == 1
    assert saved["todos"][0]["status"] == "pending"
    assert saved["todos"][0]["meta_data"]["persistent"] is True
    assert result.todo_snapshot == saved


@pytest.mark.asyncio
async def test_pause_isolation_preserves_reminder_without_legacy_cache(env, monkeypatch):
    creator, original, session, path = env
    await creator.invoke(
        _create_payload([{"id": "reminder", "content": "remind"}, {"id": "work", "content": "work"}]),
        session=session,
    )

    async def mark(items):
        mark_persistent_todo(items[0])

    await original.update_todos("s", mark)
    before = json.loads(path.read_text())
    modifier = CompatibleTodoModifyTool(SimpleNamespace(fs=lambda: original.fs), original.workspace)
    modifier.snapshot_guard = original.snapshot_guard

    async def legacy_cache(*args, **kwargs):
        raise AssertionError("Pause isolation must not use the legacy cache")

    monkeypatch.setattr(TodoTool, "load_todos", legacy_cache)
    monkeypatch.setattr(TodoTool, "save_todos", legacy_cache)
    snapshot = await snapshot_and_isolate_unfinished_todos(modifier, "s")
    saved = json.loads(path.read_text())
    assert saved["revision"] == before["revision"] + 1
    assert [(item["id"], item["status"]) for item in saved["todos"]] == [("reminder", "pending")]
    assert {item["id"] for item in snapshot["unfinished"]} == {"reminder", "work"}


@pytest.mark.asyncio
async def test_pause_and_concurrent_completion_preserve_new_state(env):
    c, m, session, path = env
    await c.invoke(
        _create_payload([{"id": "A", "content": "A"}, {"id": "B", "content": "B"}]),
        session=session,
    )
    await asyncio.gather(
        pause_pending_todos_on_tool(m, "s"),
        m.invoke(
            {"action": "update", "todos": [{"id": "A", "status": "completed"}]},
            session=session,
        ),
    )
    assert json.loads(path.read_text())["todos"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_cancelled_research_cannot_write_back_to_same_plan(env):
    c, m, session, path = env
    await c.invoke(_create_payload([
        {"id": f"deepresearch_stage_{i}", "content": title}
        for i, title in enumerate(DEEPRESEARCH_STAGES, 1)
    ]), session=session)
    ready = asyncio.Event()
    captured = []

    async def research():
        ctx = SimpleNamespace(extra={}, session=session)
        prepare_todo_batch(ctx)
        bind_todo_batch(ctx, m)
        captured.append(await capture_deepresearch_todo_target(path))
        ready.set()
        await asyncio.Event().wait()

    owner = asyncio.create_task(research())
    await ready.wait()
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    before = path.read_bytes()
    payload = {"event_type": "task.update", "tasks": [
        {"task_id": f"deepresearch_stage_{i}", "task_content": title, "status": "completed"}
        for i, title in enumerate(DEEPRESEARCH_STAGES, 1)
    ]}
    with pytest.raises(ValueError, match="inactive request"):
        await persist_deepresearch_task_update(payload, todo_path=path, target=captured[0])
    assert path.read_bytes() == before
    with pytest.raises(ValueError, match="no captured owner"):
        await persist_deepresearch_task_update(payload, todo_path=path)
    # The subsequent request can continue the same plan.
    await m.invoke({"action": "update", "todos": [
        {"id": "deepresearch_stage_1", "status": "completed"}
    ]}, session=session)
    assert json.loads(path.read_text())["revision"] == json.loads(before)["revision"] + 1


@pytest.mark.asyncio
async def test_recreated_tools_reject_missing_file_even_with_explicit_rebuild(env):
    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import (
        bind_todo_lifecycle,
    )

    c, _, session, path = env
    result = await c.invoke(_create_payload([{"id": "A", "content": "first"}]), session=session)
    committed = path.read_bytes()
    path.unlink()
    restarted = TodoCreateTool(SimpleNamespace(fs=lambda: c.fs), c.workspace)
    bind_todo_lifecycle(restarted)
    with pytest.raises(Exception, match="first initialization"):
        await restarted.invoke(
            {**_create_payload([{"id": "A", "content": "bad"}]), "plan_action": "rebuild"}, session=session
        )
    assert not path.exists()
    # Restoring this exact latest authoritative file keeps the version sequence.
    path.write_bytes(committed)
    after = await restarted.invoke(
        {**_create_payload([{"id": "A", "content": "new"}]), "plan_action": "rebuild"}, session=session
    )
    assert after.todo_snapshot["revision"] == result.todo_snapshot["revision"] + 1


@pytest.mark.asyncio
async def test_event_uses_its_commit_even_after_another_write(env):
    c, m, session, path = env
    result = await c.invoke(_create_payload([{"id": "A", "content": "A"}]), session=session)
    await m.invoke(
        {"action": "update", "todos": [{"id": "A", "status": "completed"}]},
        session=session,
    )
    events = []

    async def write_stream(event):
        events.append(event)

    sink = SimpleNamespace(write_stream=write_stream)
    rail = JiuSwarmStreamEventRail()
    await rail._emit_todo_updated(sink, "s", snapshot=result.todo_snapshot)
    assert events[0].payload["todo_meta"]["revision"] == 1
    assert events[0].payload["todos"][0]["status"] == "in_progress"
    assert json.loads(path.read_text())["revision"] == 2


@pytest.mark.asyncio
async def test_research_updates_only_captured_plan_existing_stages(env):
    c, m, session, path = env
    tasks = [
        {"id": f"deepresearch_stage_{i}", "content": title}
        for i, title in enumerate(DEEPRESEARCH_STAGES, 1)
    ]
    tasks.append({"id": "keep", "content": "unrelated"})
    await c.invoke(_create_payload(tasks), session=session)
    ctx = SimpleNamespace(extra={}, session=session)
    prepare_todo_batch(ctx)
    bind_todo_batch(ctx, m)
    target = await capture_deepresearch_todo_target(path)
    payload = {
        "event_type": "task.update",
        "tasks": [
            {"task_id": t["id"], "task_content": t["content"], "status": "completed"}
            for t in tasks[:-1]
        ],
    }
    assert await persist_deepresearch_task_update(
        payload, todo_path=path, target=target
    )
    saved = json.loads(path.read_text())
    assert (
        saved["todos"][-1]["id"] == "keep" and saved["todos"][-1]["status"] == "pending"
    )
    c.reset_invoke_marker("s")
    await c.invoke({**_create_payload(tasks), "plan_action": "new"}, session=session)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="older plan"):
        await persist_deepresearch_task_update(payload, todo_path=path, target=target)
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_auto_advance_uses_latest_plan_and_refuses_old_work(env):
    from openjiuwen.harness.schema.task import TodoStatus

    from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
        TaskExecutionRail,
    )

    c, m, session, path = env
    await c.invoke(
        _create_payload([{"id": "A", "content": "A"}, {"id": "B", "content": "B"}]),
        session=session,
    )
    await m.invoke(
        {"action": "update", "todos": [{"id": "A", "status": "completed"}]},
        session=session,
    )
    events = []

    async def stream(event):
        events.append(event)

    session.write_stream = stream
    rail = TaskExecutionRail()
    rail._deep_agent = SimpleNamespace(
        deep_config=SimpleNamespace(
            sys_operation=SimpleNamespace(fs=lambda: m.fs),
            workspace=SimpleNamespace(get_node_path=lambda _node: path.parent.parent),
        )
    )
    ctx = SimpleNamespace(session=session, extra={}, inputs=SimpleNamespace())
    prepare_todo_batch(ctx)
    bind_todo_batch(ctx, m)
    rail._todo_map = rail._build_map_from_todo_items(rail._load_todo_from_json("s"))
    await rail._auto_advance_pending_to_in_progress(ctx, task_id="B")
    assert (await m.load_todos("s"))[1].status == TodoStatus.IN_PROGRESS
    assert (
        events[-1].payload["todo_meta"]["revision"]
        == json.loads(path.read_text())["revision"]
    )
    c.reset_invoke_marker("s")
    await c.invoke(
        {
            **_create_payload([{"id": "A", "content": "New"}, {"id": "B", "content": "New B"}]),
            "plan_action": "new",
        },
        session=session,
    )
    rail._todo_map["B"]["status"] = "pending"
    before = path.read_bytes()
    await rail._auto_advance_pending_to_in_progress(ctx, task_id="B")
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_flash_unified_update_errors_preserve_file_and_allow_valid_batch(env):
    from openjiuwen.harness.tools.todo import TodoListTool

    from jiuwenswarm.agents.harness.flash.tools.flash_todo import UnifiedTodoTool

    creator, modifier, session, path = env
    listing = TodoListTool(SimpleNamespace(fs=lambda: modifier.fs), creator.workspace)
    unified = UnifiedTodoTool({"create": creator, "modify": modifier, "list": listing}, "cn")
    await unified.invoke({"action": "create", "todos": [
        {"id": "env", "content": "Prepare"}, {"id": "build", "content": "Build"},
    ]}, session=session)
    before = path.read_bytes()
    plan_id = json.loads(before)["plan_id"]

    malformed = await unified.invoke(
        {"action": "modify", "modify_action": "update", "id": "env", "status": "completed"}, session=session
    )
    assert malformed.success is False
    assert '"todos":[{"id":"env"' in malformed.error
    assert path.read_bytes() == before

    conflict = await unified.invoke({"action": "modify", "modify_action": "update", "todos": [
        {"id": "build", "status": "in_progress"},
    ]}, session=session)
    assert conflict.success is False
    assert "Current in_progress task IDs: ['env']" in conflict.error
    assert "not committed" in conflict.error
    assert path.read_bytes() == before

    await unified.invoke({"action": "modify", "modify_action": "update", "todos": [
        {"id": "env", "status": "completed"}, {"id": "build", "status": "in_progress"},
    ]}, session=session)
    saved = json.loads(path.read_text())
    assert saved["plan_id"] == plan_id and saved["revision"] == 2
    assert [(row["id"], row["status"]) for row in saved["todos"]] == [
        ("env", "completed"), ("build", "in_progress"),
    ]


@pytest.mark.asyncio
async def test_flash_interactive_input_resume_blocks_second_create_while_plain_text_resets(env):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail

    creator, _, session, path = env
    registered = {}
    rail = FlashTodoRail()
    rail.set_workspace(SimpleNamespace(get_node_path=lambda _node: creator.workspace))
    rail.set_sys_operation(SimpleNamespace(fs=lambda: creator.fs))
    agent = SimpleNamespace(
        card=SimpleNamespace(id="flash-hitl-guard"),
        system_prompt_builder=SimpleNamespace(language="cn"),
        ability_manager=SimpleNamespace(add_ability=lambda card, tool: registered.setdefault(card.name, tool)),
    )
    rail.init(agent)
    tool = registered["todo"]

    # 1. 新用户消息 -> InteractiveInput(user_inputs) 续跑 #1 -> 首次 create 成功
    await rail.before_invoke(SimpleNamespace(extra={}, session=session, inputs=SimpleNamespace(query="重新推进")))
    resume_1 = InteractiveInput()
    resume_1.update("call_ask_1", "方案B")
    await rail.before_invoke(SimpleNamespace(extra={}, session=session, inputs=SimpleNamespace(query=resume_1)))
    await tool.invoke(
        {
            "action": "create",
            "plan_action": "new",
            "todos": [
                {"id": "room-layout", "content": "空间细化"},
                {"id": "budget", "content": "预算分配"},
            ],
        },
        session=session,
    )

    # 完成首批任务后进入第二次 ask_user (InteractiveInput(user_inputs)) 续跑
    await tool.invoke(
        {
            "action": "modify",
            "modify_action": "update",
            "todos": [
                {"id": "room-layout", "status": "completed"},
                {"id": "budget", "status": "completed"},
            ],
        },
        session=session,
    )
    before = path.read_bytes()

    # 2. InteractiveInput 续跑 #2（raw_inputs is None）不得重置 _created_in_invoke；再次 create 被拒，改用 append 成功
    resume_2 = InteractiveInput()
    resume_2.update("call_ask_2", "继续深化")
    await rail.before_invoke(SimpleNamespace(extra={}, session=session, inputs=SimpleNamespace(query=resume_2)))
    with pytest.raises(Exception, match="already rebuilt"):
        await tool.invoke(
            {
                "action": "create",
                "plan_action": "new",
                "todos": [{"id": "schedule", "content": "施工排期表"}],
            },
            session=session,
        )
    assert path.read_bytes() == before

    await tool.invoke(
        {
            "action": "modify",
            "modify_action": "append",
            "todos": [{"id": "schedule", "content": "施工排期表", "status": "in_progress"}],
        },
        session=session,
    )
    saved_after_append = json.loads(path.read_text(encoding="utf-8"))
    assert [row["id"] for row in saved_after_append["todos"]] == ["room-layout", "budget", "schedule"]

    # 3. raw_inputs 非空的 InteractiveInput 是未绑定挂起 ID 的首次新交互，必须重置守卫
    await rail.before_invoke(
        SimpleNamespace(extra={}, session=session, inputs=SimpleNamespace(query=InteractiveInput(raw_inputs="新交互重开")))
    )
    await tool.invoke(
        {
            "action": "create",
            "plan_action": "new",
            "todos": [{"id": "fresh-interactive", "content": "新交互任务"}],
        },
        session=session,
    )
    assert [row["id"] for row in json.loads(path.read_text(encoding="utf-8"))["todos"]] == ["fresh-interactive"]

    # 4. 后续普通文本消息（即使是“继续”）开启新气泡，必须重置守卫并允许新一轮 create
    await rail.before_invoke(SimpleNamespace(extra={}, session=session, inputs=SimpleNamespace(query="继续")))
    await tool.invoke(
        {
            "action": "create",
            "plan_action": "new",
            "todos": [{"id": "next-round", "content": "新一轮任务"}],
        },
        session=session,
    )
    saved_next_turn = json.loads(path.read_text(encoding="utf-8"))
    assert [row["id"] for row in saved_next_turn["todos"]] == ["next-round"]
