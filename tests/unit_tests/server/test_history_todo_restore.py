from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.todo_snapshot import TODO_SNAPSHOT_MODE
from jiuwenswarm.server.context import AgentServerServices, RequestContext
from jiuwenswarm.server.handlers import session as session_handlers


class _Sink:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.consumer_tasks = [{"id": "old"}]

    async def send_wire(self, wire: dict) -> bool:
        self.sent.append(wire)
        if wire.get("payload", {}).get("event_type") == "todo.updated":
            self.consumer_tasks = wire["payload"]["todos"]
        return True


def _context(page_idx: int) -> tuple[RequestContext, _Sink]:
    sink = _Sink()
    request = AgentRequest(
        request_id=f"history-{page_idx}",
        channel_id="web",
        req_method="history.get",
        params={"session_id": "web_todo_1", "page_idx": page_idx},
        is_stream=True,
    )
    return RequestContext(request, sink, "test", SimpleNamespace()), sink


def _with_reader(ctx, sink, reader):
    owner = object()
    return RequestContext(ctx.request, sink, "test", SimpleNamespace(
        agent_manager=SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: owner),
        resolve_adapter=lambda agent: SimpleNamespace(read_todo_snapshot=reader) if agent is owner else None,
    ))


@pytest_asyncio.fixture(autouse=True)
async def _isolated_todo_io(tmp_path, monkeypatch):
    from openjiuwen.core.sys_operation.local._rw_lock_manager import ReadWriteLockManager
    from openjiuwen.harness.tools.todo_store import _BINDING

    await ReadWriteLockManager.stop()
    monkeypatch.setattr(ReadWriteLockManager, "_lock_dir", tmp_path / "locks")
    token = _BINDING.set(None)
    yield
    _BINDING.reset(token)
    await ReadWriteLockManager.stop()


def _local_reader(tmp_path):
    from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
    from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
    from openjiuwen.harness.tools.todo import TodoModifyTool

    fs = FsOperation("history-todo", OperationMode.LOCAL, "history test", LocalWorkConfig())
    tool = TodoModifyTool(SimpleNamespace(fs=lambda: fs), str(tmp_path / "todo"))

    async def reader(session_id, *, request=None):
        items = await tool.read_todos(session_id)
        return items.snapshot, None
    return reader


@pytest.fixture
def _history(monkeypatch):
    monkeypatch.setattr(
        session_handlers,
        "get_conversation_history",
        lambda session_id, page_idx, sessions_root=None: {
            "messages": [{"role": "user", "content": "hello"}],
            "total_pages": 2,
            "page_idx": page_idx,
        },
    )
    monkeypatch.setattr(
        session_handlers,
        "encode_agent_chunk_for_wire",
        lambda chunk, response_id, sequence: {
            "response_id": response_id,
            "sequence": sequence,
            "payload": chunk.payload,
            "is_complete": chunk.is_complete,
        },
    )


@pytest.mark.asyncio
async def test_history_first_page_emits_todo_snapshot_before_done(monkeypatch, _history):
    captured = {}

    async def _load(_ctx, session_id):
        captured["session_id"] = session_id
        from jiuwenswarm.common.todo_snapshot import FrontendTodos
        return FrontendTodos([{"id": "t1", "status": "pending"}], {"plan_id": "P", "revision": 1})

    monkeypatch.setattr(
        session_handlers,
        "_todo_snapshot_for_history",
        _load,
    )
    ctx, sink = _context(1)

    await session_handlers.handle_history_get_stream(ctx)

    event_types = [item["payload"]["event_type"] for item in sink.sent]
    assert event_types == ["history.message", "todo.updated", "history.message"]
    assert sink.sent[1]["sequence"] == 1
    assert sink.sent[2]["sequence"] == 2
    assert captured == {"session_id": "web_todo_1"}


@pytest.mark.asyncio
async def test_history_later_page_does_not_load_todo(monkeypatch, _history):
    called = False

    async def _load(_ctx, _session_id):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", _load)
    ctx, sink = _context(2)

    await session_handlers.handle_history_get_stream(ctx)

    assert called is False
    assert all(item["payload"]["event_type"] != "todo.updated" for item in sink.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "versioned"])
@pytest.mark.parametrize("empty", [False, True])
async def test_history_projects_real_file_using_the_consumer_mode(tmp_path, monkeypatch, _history, mode, empty):
    path = tmp_path / "todo/web_todo_1/todo.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"plan_id": "P", "revision": 8,
                               "todos": [] if empty else [{"id": "A", "content": "Task", "status": "completed"}]}))

    ctx, sink = _context(1)
    ctx = _with_reader(ctx, sink, _local_reader(tmp_path))
    token = TODO_SNAPSHOT_MODE.set(mode)
    try:
        await session_handlers.handle_history_get_stream(ctx)
    finally:
        TODO_SNAPSHOT_MODE.reset(token)
    updates = [frame["payload"] for frame in sink.sent if frame["payload"]["event_type"] == "todo.updated"]
    assert len(updates) == 1
    assert isinstance(updates[0]["todos"], list)
    if mode == "legacy":
        assert "todo_meta" not in updates[0]
    else:
        assert updates[0]["todo_meta"] == {"plan_id": "P", "revision": 8}
    if empty:
        # Model a consumer that replaces its old list on todo.updated.
        assert sink.consumer_tasks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "versioned"])
@pytest.mark.parametrize("failure", ["missing", "corrupt"])
async def test_history_unavailable_file_does_not_emit_a_fake_clear(tmp_path, monkeypatch, _history, mode, failure):
    path = tmp_path / "todo/web_todo_1/todo.json"
    path.parent.mkdir(parents=True)
    if failure == "corrupt":
        path.write_text("{invalid")

    ctx, sink = _context(1)
    ctx = _with_reader(ctx, sink, _local_reader(tmp_path))
    token = TODO_SNAPSHOT_MODE.set(mode)
    try:
        await session_handlers.handle_history_get_stream(ctx)
    finally:
        TODO_SNAPSHOT_MODE.reset(token)
    assert all(item["payload"]["event_type"] != "todo.updated" for item in sink.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("mode", ["legacy", "versioned"])
async def test_history_reads_owner_backend_without_falling_back_to_host(tmp_path, monkeypatch, _history, mode, failure):
    from unittest.mock import AsyncMock, Mock
    from openjiuwen.harness.tools.todo_store import decode_snapshot

    stale = tmp_path / "todo/web_todo_1/todo.json"
    stale.parent.mkdir(parents=True)
    stale.write_text(json.dumps({"plan_id": "host-old", "revision": 2, "todos": [
        {"id": "old", "content": "Old host task", "status": "pending"},
    ]}))
    host_read = Mock(return_value=stale.read_bytes())
    monkeypatch.setattr(Path, "read_bytes", host_read)
    reader = AsyncMock(side_effect=OSError("remote unavailable")) if failure else AsyncMock(return_value=(decode_snapshot({
        "plan_id": "remote", "revision": 9, "todos": [],
    }), None))
    owner = object()
    manager = SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: owner)
    adapter = SimpleNamespace(read_todo_snapshot=reader)
    ctx, sink = _context(1)
    ctx = RequestContext(ctx.request, sink, "test", SimpleNamespace(
        agent_manager=manager, resolve_adapter=lambda agent: adapter if agent is owner else None,
    ))
    token = TODO_SNAPSHOT_MODE.set(mode)
    try:
        await session_handlers.handle_history_get_stream(ctx)
    finally:
        TODO_SNAPSHOT_MODE.reset(token)
    reader.assert_awaited_once_with("web_todo_1", request=ctx.request)
    host_read.assert_not_called()
    updates = [frame["payload"] for frame in sink.sent if frame["payload"]["event_type"] == "todo.updated"]
    if failure:
        assert updates == []
        assert sink.consumer_tasks == [{"id": "old"}]
    else:
        assert len(updates) == 1 and updates[0]["todos"] == []
        if mode == "versioned":
            assert updates[0]["todo_meta"] == {"plan_id": "remote", "revision": 9}
        else:
            assert "todo_meta" not in updates[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "flash_enabled", "expected"), [
    ({"mode": "agent", "work_mode": "work"}, False, ("agent", None)),
    ({"mode": "agent", "work_mode": "work"}, True, ("flash", None)),
    ({"mode": "agent", "work_mode": "code"}, True, ("code", "normal")),
    ({"mode": "flash", "work_mode": "work"}, False, ("flash", None)),
    ({"adapter_mode": "flash"}, False, ("flash", None)),
    ({"mode": "agent", "work_mode": "work", "adapter_mode": "flash"}, False, ("flash", None)),
    ({"mode": "agent.work.normal", "work_mode": "work", "adapter_mode": "flash"}, False, ("flash", None)),
    ({"mode": "code.normal", "work_mode": "work"}, False, ("code", "normal")),
    ({"mode": "agent.code.normal", "work_mode": "code"}, True, ("code", "normal")),
    ({"mode": "agent.plan", "work_mode": "code", "channel_id": "web"}, True, ("code", "plan")),
    ({"mode": "unknown", "adapter_mode": "flash", "work_mode": "work"}, False, ("flash", None)),
    ({"mode": " UNKNOWN ", "adapter_mode": "code", "work_mode": "work"}, True, ("code", "normal")),
    ({"mode": None, "adapter_mode": "flash"}, False, ("flash", None)),
    ({"mode": "", "adapter_mode": "code"}, False, ("code", "normal")),
    ({"mode": "   ", "adapter_mode": "flash"}, False, ("flash", None)),
    ({"mode": "team", "adapter_mode": "agent", "work_mode": "work"}, True, ("team", None)),
    ({"mode": "team.work.normal", "adapter_mode": "agent", "work_mode": "work"}, True, ("team", None)),
    ({"mode": "code.team", "adapter_mode": "code", "work_mode": "code"}, True, ("code", "team")),
    ({"mode": "agent", "adapter_mode": "agent", "work_mode": "work", "channel_id": "officeclaw"},
     True, ("agent", None)),
    ({"mode": "agent", "adapter_mode": "agent", "work_mode": "work"}, True, ("flash", None)),
    ({"mode": "agent.work.plan", "adapter_mode": "flash", "work_mode": "work", "channel_id": "officeclaw"},
     True, ("agent", "plan")),
    ({"mode": "auto_harness", "adapter_mode": "agent", "work_mode": "work"}, True, ("agent", None)),
    ({"mode": "unknown", "work_mode": "work"}, False, None),
])
async def test_cold_history_resolves_persisted_owner_without_new_request_fields(
    tmp_path, monkeypatch, _history, stored, flash_enabled, expected,
):
    from unittest.mock import AsyncMock
    from openjiuwen.harness.tools.todo_store import decode_snapshot
    from jiuwenswarm.server.handlers import _shared

    monkeypatch.setattr(session_handlers, "_sessions_dir_for_request", lambda _request: tmp_path)
    monkeypatch.setattr(_shared, "get_config", lambda: {"flash": {"enabled": flash_enabled}})
    monkeypatch.setattr(_shared, "_plan_active_sessions", set())
    metadata_path = tmp_path / "web_todo_1/metadata.json"
    metadata_path.parent.mkdir()
    channel = stored.get("channel_id", "original-channel")
    metadata_path.write_text(json.dumps({**stored, "channel_id": channel, "project_dir": "/owned/project"}))
    owner = object()
    create = AsyncMock(return_value=owner)
    manager = SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: None, get_agent=create)
    reader = AsyncMock(return_value=(decode_snapshot({"plan_id": "P", "revision": 4, "todos": []}), None))
    ctx, sink = _context(1)
    ctx = RequestContext(ctx.request, sink, "test", SimpleNamespace(
        agent_manager=manager, resolve_adapter=lambda agent: SimpleNamespace(read_todo_snapshot=reader),
    ))
    original_params = dict(ctx.request.params)
    original_method = ctx.request.req_method
    await session_handlers.handle_history_get_stream(ctx)
    assert ctx.request.params == original_params
    assert ctx.request.req_method == original_method
    assert ctx.request.resolved_adapter_mode is None
    if expected is None:
        create.assert_not_awaited()
        reader.assert_not_awaited()
        assert all(frame["payload"]["event_type"] != "todo.updated" for frame in sink.sent)
        return
    mode, sub_mode = expected
    create.assert_awaited_once_with(channel_id=channel, mode=mode, sub_mode=sub_mode,
                                    project_dir="/owned/project", request=ctx.request)
    reader.assert_awaited_once_with("web_todo_1", request=ctx.request)
    assert any(frame["payload"]["event_type"] == "todo.updated" for frame in sink.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_mode,adapter_mode,chat_mode,expected_mode,expected_sub,channel,flash_enabled", [
    ("agent", "agent", "agent", "agent", None, "web", False),
    ("code", "code", "code", "code", "normal", "web", False),
    ("flash", "flash", "flash", "flash", None, "web", False),
    ("team", "agent", "team", "team", None, "web", False),
    ("agent", "agent", "agent", "agent", None, "officeclaw", True),
    ("flash", "flash", "flash", "flash", None, "officeclaw", True),
    ("agent.work.plan", "flash", "flash", "agent", "plan", "officeclaw", True),
    ("auto_harness", "agent", "auto_harness", "agent", None, "web", True),
])
@pytest.mark.parametrize("project_dir", [None, "/owned/project"])
@pytest.mark.parametrize("consumer_mode", ["legacy", "versioned"])
async def test_cold_history_and_chat_share_owner_and_current_generation(
    monkeypatch, _history, stored_mode, adapter_mode, chat_mode, expected_mode, expected_sub,
    channel, flash_enabled, project_dir, consumer_mode,
):
    import asyncio
    from unittest.mock import AsyncMock
    from openjiuwen.harness.tools.todo_store import decode_snapshot
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.handlers import _default, _shared
    from jiuwenswarm.server.runtime.agent_manager import AgentManager
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(_shared, "get_config", lambda: {"flash": {"enabled": flash_enabled}})
    cold_plan_state = set()
    monkeypatch.setattr(_shared, "_plan_active_sessions", cold_plan_state)
    monkeypatch.setattr(_default, "_plan_active_sessions", cold_plan_state)
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *_args, **_kwargs: {
        "mode": stored_mode, "adapter_mode": adapter_mode,
        "work_mode": "code" if adapter_mode == "code" else "work",
        "channel_id": channel, "project_dir": project_dir,
    })
    manager = object.__new__(AgentManager)
    manager.agents = {}
    manager.wait_for_session_prewarm = AsyncMock()
    monkeypatch.setattr(manager, "_borrow_agent", lambda agent: agent)
    monkeypatch.setattr(manager, "_get_agent_create_lock", lambda *_args: asyncio.Lock())

    async def create(channel, _mode, _config, _sub_mode, *, cache_key):
        adapter = SimpleNamespace(_session_adapters={}, generation="old")

        async def read(session_id, *, request=None):
            adapter._session_adapters.setdefault(session_id, object())
            return decode_snapshot({"plan_id": "P", "revision": 1, "todos": [
                {"id": "old", "content": "Previous task", "status": "pending", "generation_token": "old"},
                {"id": "A", "content": "Current task", "status": "pending", "generation_token": "current"},
            ]}), adapter.generation

        adapter.read_todo_snapshot = read
        agent = SimpleNamespace(_adapter=adapter, manager_mode=_mode)
        manager.agents.setdefault(channel, {})[cache_key] = agent
        return agent

    monkeypatch.setattr(manager, "_create_agent", create)
    ctx, sink = _context(1)
    ctx.request.channel_id = channel
    ctx = RequestContext(ctx.request, sink, "test", SimpleNamespace(
        agent_manager=manager, resolve_adapter=lambda agent: agent._adapter,
        tenant_pool=lambda: SimpleNamespace(get_agent_manager=AsyncMock(return_value=manager)),
    ))
    original_params = dict(ctx.request.params)
    original_method = ctx.request.req_method
    token = TODO_SNAPSHOT_MODE.set(consumer_mode)
    try:
        await session_handlers.handle_history_get_stream(ctx)
        updates = [frame["payload"] for frame in sink.sent if frame["payload"]["event_type"] == "todo.updated"]
        assert len(updates) == 1
        assert [row["id"] for row in updates[0]["todos"]] == (
            ["old"] if consumer_mode == "legacy" else ["old", "A"]
        )
        assert ("todo_meta" in updates[0]) == (consumer_mode == "versioned")
        first_owner = manager.get_agent_for_session_nowait(channel_id=channel, session_id="web_todo_1")
        chat_request = AgentRequest(
            request_id="continue", channel_id=channel, session_id="web_todo_1", req_method=ReqMethod.CHAT_SEND,
            params={"mode": chat_mode, "query": "continue"},
        )
        _, sub_mode, chat_owner = await _default._prepare_code_mode_chat_turn(
            ctx, chat_request, channel, sync_metadata=False,
        )
        assert sub_mode == expected_sub
        assert chat_owner.manager_mode == expected_mode
        assert first_owner is chat_owner
        chat_owner._adapter.generation = "current"
        await session_handlers.handle_history_get_stream(ctx)
    finally:
        TODO_SNAPSHOT_MODE.reset(token)
    assert len(manager.agents[channel]) == 1
    assert [row["id"] for row in sink.consumer_tasks] == (
        ["A"] if consumer_mode == "legacy" else ["old", "A"]
    )
    assert ctx.request.params == original_params
    assert ctx.request.req_method == original_method


@pytest.mark.asyncio
async def test_adapter_history_read_uses_session_owned_tool_path_and_backend(tmp_path):
    import hashlib
    from unittest.mock import AsyncMock
    from openjiuwen.harness.tools.todo import TodoModifyTool
    from openjiuwen.harness.tools.todo_store import _BINDING
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    raw = json.dumps({"plan_id": "remote", "revision": 7, "todos": [
        {"id": "A", "content": "Current remote", "status": "completed"},
    ]})
    read = AsyncMock(return_value=SimpleNamespace(code=0, data=SimpleNamespace(
        content=raw, exists=True, content_sha256=hashlib.sha256(raw.encode()).hexdigest(), backend_id="box-A",
    )))
    fs = SimpleNamespace(mode="sandbox", read_file=read)
    owner_todo_dir = tmp_path / "owned" / "remote" / "todo"
    tool = TodoModifyTool(SimpleNamespace(fs=lambda: fs), str(owner_todo_dir))
    session_adapter = object.__new__(JiuWenSwarmDeepAdapter)
    session_adapter._get_todo_modify_tool = lambda sid: tool
    session_adapter._instance = SimpleNamespace(
        _interaction_session=SimpleNamespace(get_state=lambda _key: "owner-generation"),
    )
    parent = object.__new__(JiuWenSwarmDeepAdapter)
    parent._get_or_create_session_adapter = AsyncMock(return_value=session_adapter)
    parent._evict_idle_session_adapters = AsyncMock()
    token = _BINDING.set(None)
    try:
        snapshot, generation_token = await parent.read_todo_snapshot("s")
    finally:
        _BINDING.reset(token)
    assert snapshot.plan_id == "remote" and snapshot.revision == 7
    assert generation_token == "owner-generation"
    assert snapshot.todos[0]["content"] == "Current remote"
    parent._get_or_create_session_adapter.assert_awaited_once_with("s", request=None)
    parent._evict_idle_session_adapters.assert_awaited_once()
    assert Path(read.call_args.args[0]) == owner_todo_dir / "s" / "todo.json"


@pytest.mark.asyncio
async def test_history_without_owner_does_not_read_host_copy(tmp_path, monkeypatch, _history):
    from unittest.mock import Mock

    path = tmp_path / "todo/web_todo_1/todo.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"plan_id": "old-host", "revision": 1, "todos": []}))
    host_read = Mock(return_value=path.read_bytes())
    monkeypatch.setattr(Path, "read_bytes", host_read)
    ctx, sink = _context(1)
    await session_handlers.handle_history_get_stream(ctx)
    host_read.assert_not_called()
    assert all(frame["payload"]["event_type"] != "todo.updated" for frame in sink.sent)
    assert sink.consumer_tasks == [{"id": "old"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "versioned"])
async def test_history_generation_comes_from_the_same_owner(mode, _history):
    from unittest.mock import AsyncMock
    from openjiuwen.harness.tools.todo_store import decode_snapshot

    snapshot = decode_snapshot({"plan_id": "P", "revision": 8, "todos": [
        {"id": "old", "content": "Old turn", "status": "pending", "generation_token": "old"},
        {"id": "current", "content": "Current turn", "status": "completed", "generation_token": "owner"},
    ]})
    ctx, sink = _context(1)
    ctx = _with_reader(ctx, sink, AsyncMock(return_value=(snapshot, "owner")))
    token = TODO_SNAPSHOT_MODE.set(mode)
    try:
        await session_handlers.handle_history_get_stream(ctx)
    finally:
        TODO_SNAPSHOT_MODE.reset(token)
    payload = next(frame["payload"] for frame in sink.sent if frame["payload"]["event_type"] == "todo.updated")
    assert [row["id"] for row in payload["todos"]] == (["current"] if mode == "legacy" else ["old", "current"])
    assert payload["todos"][-1]["status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,agent_id,service_id,uses_pool", [
    ("officeclaw", "office", "default", True),
    ("web", "office", "default", True),
    ("web", "default", "other", True),
    ("web", "default", "default", False),
])
async def test_history_selects_the_request_manager(_history, channel, agent_id, service_id, uses_pool):
    from unittest.mock import AsyncMock, Mock
    from openjiuwen.harness.tools.todo_store import decode_snapshot
    from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool

    ctx, sink = _context(1)
    ctx.request.channel_id, ctx.request.agent_id, ctx.request.service_id = channel, agent_id, service_id
    owner = object()
    native_lookup, tenant_lookup = Mock(return_value=owner), Mock(return_value=owner)
    pool = SimpleNamespace(get_agent_manager=AsyncMock(return_value=SimpleNamespace(
        get_agent_for_session_nowait=tenant_lookup,
    )))
    pool_accessor = Mock(return_value=pool)
    reader = AsyncMock(return_value=(
        decode_snapshot({"plan_id": "P", "revision": 1, "todos": []}), None,
    ))
    services = AgentServerServices(SimpleNamespace(
        _agent_manager=SimpleNamespace(get_agent_for_session_nowait=native_lookup),
        _tenant_pool=pool_accessor,
        _resolve_adapter=lambda agent: SimpleNamespace(read_todo_snapshot=reader) if agent is owner else None,
    ))
    ctx = RequestContext(ctx.request, sink, "test", services)
    await session_handlers.handle_history_get_stream(ctx)
    selected, unused = (tenant_lookup, native_lookup) if uses_pool else (native_lookup, tenant_lookup)
    selected.assert_called_once_with(channel_id=channel, session_id="web_todo_1")
    unused.assert_not_called()
    if uses_pool:
        pool_accessor.assert_called_once_with()
        pool.get_agent_manager.assert_awaited_once_with(*TenantAgentPool.extract_ids(ctx.request))
    else:
        pool_accessor.assert_not_called()
    reader.assert_awaited_once_with("web_todo_1", request=ctx.request)
    assert any(frame["payload"]["event_type"] == "todo.updated" for frame in sink.sent)


@pytest.mark.asyncio
async def test_history_tenant_failure_keeps_messages_without_using_default_manager(_history):
    from unittest.mock import AsyncMock, Mock

    ctx, sink = _context(1)
    ctx.request.channel_id = "officeclaw"
    native_lookup = Mock()
    services = AgentServerServices(SimpleNamespace(
        _agent_manager=SimpleNamespace(get_agent_for_session_nowait=native_lookup),
        _tenant_pool=lambda: SimpleNamespace(get_agent_manager=AsyncMock(side_effect=OSError("tenant unavailable"))),
    ))
    await session_handlers.handle_history_get_stream(RequestContext(ctx.request, sink, "test", services))
    native_lookup.assert_not_called()
    assert sink.sent and all(frame["payload"]["event_type"] == "history.message" for frame in sink.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,expected", [("officeclaw", "task.update"), ("web", "task.update")])
async def test_flash_history_uses_one_projection_for_each_channel(channel, expected, _history):
    from unittest.mock import AsyncMock

    from openjiuwen.harness.tools.todo_store import TodoSnapshot

    from jiuwenswarm.server.runtime.agent_adapter.interface_flash import JiuwenSwarmFlashAdapter

    ctx, sink = _context(1)
    ctx.request.channel_id = channel
    snapshot = TodoSnapshot([
        {"id": "A", "content": "A", "status": "pending"},
        {"id": "memo", "content": "personal", "status": "pending", "meta_data": {"persistent": True}},
        {"id": "B", "content": "B", "status": "completed"},
        {"id": "C", "content": "C", "status": "cancelled"},
    ], "P", 8)
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    adapter.read_todo_snapshot = AsyncMock(return_value=(snapshot, None))
    manager = SimpleNamespace(get_agent_for_session_nowait=lambda **_: object())
    services = SimpleNamespace(
        agent_manager=manager,
        tenant_pool=lambda: SimpleNamespace(get_agent_manager=AsyncMock(return_value=manager)),
        resolve_adapter=lambda agent: adapter,
    )
    await session_handlers.handle_history_get_stream(RequestContext(ctx.request, sink, "test", services))
    assert [frame["payload"]["event_type"] for frame in sink.sent] == ["history.message", expected, "history.message"]
    payload = sink.sent[1]["payload"]
    rows = payload["tasks"]
    assert [row["status"] for row in rows] == ["pending", "completed", "cancelled"]
    if channel == "officeclaw":
        assert payload["todo_meta"] == {"plan_id": "P", "revision": 8}
        assert payload["cancelled_tasks"] == 1
        assert [row["task_index"] for row in rows] == [0, 1, 2]
    else:
        assert "todo_meta" not in payload


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 2])
@pytest.mark.parametrize("mode", ["versioned", "todo", "legacy"])
async def test_failed_flash_history_send_logs_task_count(monkeypatch, _history, caplog, count, mode):
    from unittest.mock import AsyncMock

    from jiuwenswarm.common.todo_snapshot import FrontendTodos

    ctx, sink = _context(1)
    rows = [{"id": str(i), "status": "pending"} for i in range(count)]
    if mode == "legacy":
        snapshot = FrontendTodos(rows, None)
    elif mode == "todo":
        snapshot = {"event_type": "todo.updated", "todos": rows}
    else:
        snapshot = {"event_type": "task.update", "tasks": [{"task_id": f"todo:{i}"} for i in range(count)],
                    "todo_meta": {"plan_id": "P", "revision": 4}}
    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(sink, "send_wire", AsyncMock(side_effect=[True, False, True]))
    await session_handlers.handle_history_get_stream(ctx)
    assert f"todo_count={count}" in caplog.text


def _unary_wire(monkeypatch):
    monkeypatch.setattr(
        session_handlers,
        "encode_agent_response_for_wire",
        lambda resp, response_id: {"response_id": response_id, "payload": resp.payload, "ok": resp.ok},
    )


@pytest.mark.asyncio
async def test_unary_history_first_page_includes_todo_snapshot(monkeypatch, _history):
    from jiuwenswarm.common.todo_snapshot import FrontendTodos

    captured = {}

    async def _load(_ctx, session_id):
        captured["session_id"] = session_id
        return FrontendTodos([{"id": "t1", "status": "pending"}], {"plan_id": "P", "revision": 1})

    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", _load)
    _unary_wire(monkeypatch)
    ctx, sink = _context(1)

    await session_handlers.handle_history_get(ctx)

    payload = sink.sent[-1]["payload"]
    assert captured == {"session_id": "web_todo_1"}
    assert payload["todos"] == [{"id": "t1", "status": "pending"}]
    assert payload["todo_meta"] == {"plan_id": "P", "revision": 1}
    assert payload["messages"] == [{"role": "user", "content": "hello"}]


@pytest.mark.asyncio
async def test_unary_history_merges_dict_task_update_snapshot(monkeypatch, _history):
    snapshot = {
        "event_type": "task.update",
        "source": "todo",
        "tasks": [{"task_id": "todo:A", "status": "pending"}],
        "todo_meta": {"plan_id": "P", "revision": 2},
    }

    async def _load(_ctx, _session_id):
        return snapshot

    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", _load)
    _unary_wire(monkeypatch)
    ctx, sink = _context(1)

    await session_handlers.handle_history_get(ctx)

    payload = sink.sent[-1]["payload"]
    assert payload["event_type"] == "task.update"
    assert payload["tasks"] == [{"task_id": "todo:A", "status": "pending"}]
    assert payload["todo_meta"] == {"plan_id": "P", "revision": 2}
    assert payload["messages"] == [{"role": "user", "content": "hello"}]


@pytest.mark.asyncio
async def test_unary_history_later_page_does_not_load_todo(monkeypatch, _history):
    called = False

    async def _load(_ctx, _session_id):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", _load)
    _unary_wire(monkeypatch)
    ctx, sink = _context(2)

    await session_handlers.handle_history_get(ctx)

    payload = sink.sent[-1]["payload"]
    assert called is False
    assert "todos" not in payload
    assert payload["page_idx"] == 2


@pytest.mark.asyncio
async def test_unary_history_without_todo_snapshot_omits_fields(monkeypatch, _history):
    async def _load(_ctx, _session_id):
        return None

    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", _load)
    _unary_wire(monkeypatch)
    ctx, sink = _context(1)

    await session_handlers.handle_history_get(ctx)

    payload = sink.sent[-1]["payload"]
    assert payload["messages"] == [{"role": "user", "content": "hello"}]
    assert "todos" not in payload
    assert "todo_meta" not in payload


@pytest.mark.asyncio
async def test_unary_history_real_todo_failure_does_not_break_history(monkeypatch, _history):
    async def _reader(_session_id, *, request=None):
        raise RuntimeError("todo backend unavailable")

    _unary_wire(monkeypatch)
    ctx, sink = _context(1)
    ctx = _with_reader(ctx, sink, _reader)

    await session_handlers.handle_history_get(ctx)

    payload = sink.sent[-1]["payload"]
    assert payload["messages"] == [{"role": "user", "content": "hello"}]
    assert "todos" not in payload


@pytest.mark.asyncio
async def test_unary_history_todo_snapshot_timeout_does_not_break_history(monkeypatch, _history):
    import asyncio

    async def _slow(_ctx, _session_id):
        await asyncio.sleep(10)
        return []

    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", _slow)
    monkeypatch.setattr(session_handlers, "_HISTORY_TODO_SNAPSHOT_TIMEOUT_SECONDS", 0.01)
    _unary_wire(monkeypatch)
    ctx, sink = _context(1)

    await session_handlers.handle_history_get(ctx)

    payload = sink.sent[-1]["payload"]
    assert payload["messages"] == [{"role": "user", "content": "hello"}]
    assert "todos" not in payload

