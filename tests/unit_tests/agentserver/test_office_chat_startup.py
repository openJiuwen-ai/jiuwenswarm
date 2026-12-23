# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""OfficeClaw cold chat, real JSONL and isolated remote services."""

import asyncio
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.config.base import Config
from openjiuwen.core.session.internal.agent import AgentSession

from jiuwenswarm.common import mcp_config
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.loader import ExtensionLoader
from jiuwenswarm.server import pipeline
from jiuwenswarm.server.runtime import chat_startup
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db


def chat(**kwargs):
    args = dict(request_id="r", channel_id="officeclaw", req_method=ReqMethod.CHAT_SEND,
                session_id="session_default", is_stream=True, params={"query": "hello"})
    return AgentRequest(**{**args, **kwargs})


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_first", [False, True])
async def test_todo_write_overlaps_registration_and_is_durable_before_stream(monkeypatch, tmp_path, fail_first):
    from openjiuwen.core.session.checkpointer.jsonl import JsonlCheckpointer, JsonlCheckpointerOptions
    from openjiuwen.core.single_agent import AgentCard, create_agent_session
    from jiuwenswarm.agents.harness.common.tools.todo_resume import get_todo_generation_token
    from jiuwenswarm.common.schema.agent import AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter import stale_todo_cleanup_helpers as todo

    monkeypatch.delenv("JIUWENCLAW_ADAPTER_CKPT_LIGHT", raising=False)
    req = chat()
    card = AgentCard(id="agent", name="agent")
    cp = JsonlCheckpointer(JsonlCheckpointerOptions(root=tmp_path))
    started, release = asyncio.Event(), asyncio.Event()
    write = cp._post_agent_locked
    attempts = []

    async def delayed(*args):
        attempts.append(True)
        started.set()
        await asyncio.wait_for(release.wait(), 5)
        if fail_first and len(attempts) == 1:
            raise OSError("first write failed")
        return await write(*args)

    async def register(request):
        await asyncio.wait_for(started.wait(), 5)
        release.set()

    async def stream(request, inputs):
        assert "todo" not in owner
        yield AgentResponseChunk(request_id=request.request_id, channel_id=request.channel_id, payload={})

    monkeypatch.setattr(cp, "_post_agent_locked", delayed)
    parent = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    parent._is_session_scoped_adapter = False
    parent._evict_idle_session_adapters = AsyncMock()
    child = SimpleNamespace(register_request_scoped_office_claw_mcp=register,
                            cleanup_request_scoped_office_claw_mcp=AsyncMock(), process_message_stream_impl=stream)
    parent._get_or_create_session_adapter = AsyncMock(return_value=child)
    with CheckpointerFactory.use_checkpointer(cp):
        runtime = create_agent_session(session_id=req.session_id, card=card)
        async with chat_startup.cold_chat(req) as owner:
            owner["checkpointer"] = cp
            assert await todo.prepare_stale_todo_cleanup_for_request(
                req, agent_card=card, runtime_session=runtime, allow_overlap=True,
            )
            token = get_todo_generation_token(runtime)
            assert token
            assert [x async for x in parent.process_message_stream_impl(req, {})]
            assert len(attempts) == (2 if fail_first or not hasattr(cp, "try_commit_agent") else 1)
    await cp.close()
    reopened = JsonlCheckpointer(JsonlCheckpointerOptions(root=tmp_path))
    with CheckpointerFactory.use_checkpointer(reopened):
        restored = create_agent_session(session_id=req.session_id, card=card)
        await restored.pre_run(inputs=None)
        assert get_todo_generation_token(restored) == token
        await restored.close_stream()
    await reopened.close()


@pytest.mark.asyncio
async def test_cancelled_join_retains_writer_until_scope_exit():
    req = chat()
    started, release, done = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def work():
        started.set()
        await asyncio.wait_for(release.wait(), 5)
        done.set()

    async with chat_startup.cold_chat(req) as owner:
        assert not chat_startup.start_todo_commit(req, work)
        owner["checkpointer"] = CheckpointerFactory.get_checkpointer()
        assert not chat_startup.start_todo_commit(chat(), work)
        assert chat_startup.start_todo_commit(req, work)
        await asyncio.wait_for(started.wait(), 5)
        waiter = asyncio.create_task(chat_startup.join_todo_commit(req))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release.set()
    assert done.is_set()


def test_extension_discovery_preserves_distinct_roots(tmp_path):
    loader = ExtensionLoader(Mock())
    for name in ("one", "two", "one"):
        path = tmp_path / name / "pptx"
        path.mkdir(parents=True, exist_ok=True)
        (path / "extension.py").touch()
        loader.add_search_path(path.parent)
    assert loader.discover_extension_roots() == [tmp_path / name / "pptx" for name in ("one", "two")]


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_recovery_dispatched_before_synchronous_routing(monkeypatch, tmp_path, existing):
    from openjiuwen.core.session.checkpointer.jsonl import JsonlCheckpointerOptions, SingleSessionJsonlEngine

    base = tmp_path / ".checkpoint"
    if existing:
        base.mkdir()
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: base)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(checkpoint_db, "_JSONL_CHECKPOINTER_BY_ROOT", {})
    checked, reading, release = Event(), Event(), Event()
    validate = JsonlCheckpointerOptions.from_conf
    recover = SingleSessionJsonlEngine._recover_sync
    calls = []

    def options(conf):
        calls.append(conf["root"])
        result = validate(conf)
        checked.set()
        return result

    async def hook(request):
        assert checked.wait(5)
        assert base.exists() == existing
        assert not reading.is_set()

    def read(engine):
        reading.set()
        assert release.wait(5)
        return recover(engine)

    monkeypatch.setattr(JsonlCheckpointerOptions, "from_conf", staticmethod(options))
    monkeypatch.setattr(SingleSessionJsonlEngine, "_recover_sync", read)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", hook)
    req = chat()
    async with pipeline._chat_scope(req):
        cp = CheckpointerFactory.get_checkpointer()
        try:
            if hasattr(cp, "preload_session"):
                # A synchronous extension may block this loop immediately after the hook.
                assert reading.wait(5)
                release.set()
                await cp.preload_session(req.session_id)
            else:
                # Older Core opens the session on the first pre_run.
                assert not reading.is_set()
                release.set()
                session = AgentSession(session_id=req.session_id, config=Config())
                session.agent_id = Mock(return_value="flash")
                await cp.pre_agent_execute(session, None)
                assert reading.is_set()
            assert calls == [str(base.resolve())]
            assert cp._pool[req.session_id].loaded
        finally:
            release.set()
            await cp.close()


@pytest.mark.asyncio
async def test_hook_overlaps_setup_and_session_uses_request_loop(monkeypatch, tmp_path):
    tmp_path = tmp_path / ".checkpoint"
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)
    monkeypatch.setattr(interface_deep, "get_checkpoint_dir", lambda: tmp_path)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    previous = CheckpointerFactory.get_checkpointer()
    foreign = asyncio.new_event_loop()
    cache = {str(tmp_path.resolve()): (foreign, previous, {})}
    monkeypatch.setattr(checkpoint_db, "_JSONL_CHECKPOINTER_BY_ROOT", cache)
    setup = checkpoint_db.prepare_default_jsonl
    inspect = checkpoint_db.inspect_default_jsonl
    started = Event()
    release = Event()

    def prepare(base):
        started.set()
        assert release.wait(5)
        return inspect(base)

    async def hook(_request):
        # No event loop yield before the synchronous part of the hook finishes.
        assert started.wait(5)
        release.set()

    monkeypatch.setattr(checkpoint_db, "inspect_default_jsonl", prepare)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", hook)
    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    adapter._user_workspace_dir = tmp_path.parent
    adapter._env_service_id = adapter._env_agent_id = "default"
    adapter._checkpointer = None
    adapter._checkpoint_init_lock = asyncio.Lock()
    adapter._stream_event_rail = SimpleNamespace(set_checkpointer=Mock())
    try:
        async with pipeline._chat_scope(chat()):
            cp = CheckpointerFactory.get_checkpointer()
            assert cp is not previous
            await adapter.set_checkpoint()
            assert adapter._checkpointer is cp
            adapter._stream_event_rail.set_checkpointer.assert_called_with(cp)
            session = AgentSession(session_id="session_default", config=Config())
            session.agent_id = Mock(return_value="flash")
            await cp.pre_agent_execute(session, None)
            for turn in range(14):
                session.state().update({"turn": turn})
                await adapter._checkpointer.post_agent_execute(session)
            assert len(cp._pool) == 1
        assert CheckpointerFactory.get_checkpointer() is previous
        await cp.close()
        checkpoint_db._JSONL_CHECKPOINTER_BY_ROOT.clear()
        reopened = await setup()
        try:
            restored = AgentSession(session_id="session_default", config=Config())
            restored.agent_id = Mock(return_value="flash")
            await reopened.pre_agent_execute(restored, None)
            assert restored.state().get("turn") == 13
        finally:
            await reopened.close()
    finally:
        foreign.close()
        if adapter._checkpointer is not None:
            await adapter._checkpointer.close()


@pytest.mark.parametrize("kwargs", [
    {"channel_id": "web"}, {"is_stream": False}, {"session_id": "cron_x"},
    {"workspace_key": "named"}, {"req_method": ReqMethod.CHAT_RESUME},
    {"params": {"query": "hello", "mode": "team"}},
    {"params": {"query": "hello", "mode": "team.plan"}},
    {"params": {"query": "hello", "mode": "code.team"}},
    {"params": {"query": "hello", "team_name": "research"}},
    {"params": {"query": "/stop"}},
    {"params": {"query": "hello", "source": "heartbeat"}},
    {"metadata": {"mode": "team"}},
    {"metadata": {"source": "heartbeat"}},
    {"params": {"source": "ask_user_interrupt", "answers": [], "request_id": "earlier"}},
])
@pytest.mark.asyncio
async def test_no_speculation_outside_default_chat(monkeypatch, kwargs):
    hook = AsyncMock()
    setup = AsyncMock()
    inspect = Mock()
    discover = Mock()
    monkeypatch.setattr(checkpoint_db, "inspect_default_jsonl", inspect)
    monkeypatch.setattr(mcp_config, "start_request_mcp_discovery", discover)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", hook)
    monkeypatch.setattr(checkpoint_db, "prepare_default_jsonl", setup)
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    async with pipeline._chat_scope(chat(**kwargs)):
        assert chat_startup._cold_start.get() is None
    hook.assert_awaited_once()
    setup.assert_not_awaited()
    inspect.assert_not_called()
    discover.assert_not_called()


@pytest.mark.asyncio
async def test_implicit_team_mode_skips_remote_and_checkpoint_setup(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import session_metadata

    discover = Mock()
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path / "cp")
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    monkeypatch.setattr(session_metadata, "get_session_metadata", Mock(return_value={"mode": "team"}))
    monkeypatch.setattr(mcp_config, "start_request_mcp_discovery", discover)
    async with pipeline._chat_scope(chat()):
        assert chat_startup._cold_start.get() is None
    discover.assert_not_called()
    assert not (tmp_path / "cp").exists()


@pytest.mark.asyncio
async def test_hook_switching_to_team_does_not_start_discovery_or_preload(monkeypatch, tmp_path):
    async def switch(request):
        request.params["mode"] = "team"

    discover = Mock()
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path / "cp")
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", switch)
    monkeypatch.setattr(mcp_config, "start_request_mcp_discovery", discover)
    async with pipeline._chat_scope(chat()):
        assert chat_startup._cold_start.get() is None
    discover.assert_not_called()
    assert not (tmp_path / "cp").exists()


@pytest.mark.asyncio
async def test_mcp_consumed_once_or_cancelled_on_scope_exit(monkeypatch):
    remote = {"type": "streamable-http", "url": "https://example.invalid/mcp"}
    servers = {"pptx": remote, "other": remote, "stdio": {"command": "python"}, "office-claw": remote}
    req = chat(params={"request_mcp_servers": {"mcpServers": servers}})
    seen = []
    stopped = asyncio.Event()

    async def discover(name, config, *, _worker):
        seen.append(name)
        if name == "other":
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        return ["ping"], config

    monkeypatch.setattr(mcp_config, "list_request_mcp_server_tools", discover)
    take = mcp_config.take_request_mcp_discovery
    async with mcp_config.prefetch_request_mcp_tools(req):
        await asyncio.sleep(0)
        assert set(seen) == {"pptx", "other"}
        assert take("another", "pptx", remote) is None
        assert take("r", "pptx", {**remote, "auth_headers": {"x": "changed"}}) is None
        assert await take("r", "pptx", remote) == (["ping"], remote)
        assert take("r", "pptx", remote) is None
    assert stopped.is_set()
    assert take("r", "other", remote) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [False, True])
async def test_unconsumed_memory_released_even_on_cancel(monkeypatch, registered):
    from jiuwenswarm.agents.harness.common.memory import external_memory_config as cfg

    monkeypatch.setattr(cfg, "is_cloud_deployment", lambda: True)
    monkeypatch.setattr(cfg, "is_external_memory_enabled", lambda _: True)
    monkeypatch.setattr(cfg, "get_external_memory_config", lambda _: {"provider": "officeace_cloud"})
    req = chat()
    rail = SimpleNamespace(prepare_recall=Mock(), discard_prepared_recall=AsyncMock())
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped(req.session_id)
    monkeypatch.setattr(adapter, "_build_external_memory_rail", Mock(return_value=rail))
    with pytest.raises(asyncio.CancelledError):
        async with chat_startup.cold_chat(req):
            chat_startup.prepare_cloud_recall(adapter, chat())
            rail.prepare_recall.assert_not_called()
            chat_startup.prepare_cloud_recall(adapter, req)
            assert adapter._external_memory_rail is rail
            rail.prepare_recall.assert_called_once_with("r", "hello")
            adapter._external_memory_rail_registered = registered
            raise asyncio.CancelledError
    rail.discard_prepared_recall.assert_awaited_once_with("r")
    assert adapter._external_memory_rail is (rail if registered else None)


@pytest.mark.asyncio
async def test_rejected_hook_does_not_open_or_create_storage(monkeypatch, tmp_path):
    root = tmp_path / "rejected"
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: root)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock(side_effect=ValueError("denied")))
    with pytest.raises(ValueError, match="denied"):
        async with pipeline._chat_scope(chat()):
            pytest.fail("rejected request reached dispatch")
    assert not root.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["directory", "inspect", "prepare"])
async def test_optional_jsonl_failure_keeps_normal_dispatch(monkeypatch, tmp_path, stage):
    hook = AsyncMock()
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", hook)
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)
    target = {"directory": "get_checkpoint_dir", "inspect": "inspect_default_jsonl",
              "prepare": "prepare_default_jsonl"}[stage]
    failure = AsyncMock() if stage == "prepare" else Mock()
    failure.side_effect = RuntimeError("optional probe failed")
    monkeypatch.setattr(checkpoint_db, target, failure)
    previous = CheckpointerFactory.get_checkpointer()
    req = chat(params={"mode": "flash", "query": "hello"})
    with pytest.raises(RuntimeError, match="normal restore failed"):
        async with pipeline._chat_scope(req):
            assert CheckpointerFactory.get_checkpointer() is previous
            assert chat_startup.prepared_checkpointer(tmp_path, ("default", "default")) is None
            raise RuntimeError("normal restore failed")
    hook.assert_awaited_once_with(req)
    failure.assert_called_once()
    assert chat_startup._cold_start.get() is None


@pytest.mark.asyncio
async def test_cancelled_jsonl_preparation_stops_dispatch(monkeypatch, tmp_path):
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    setup = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(checkpoint_db, "prepare_default_jsonl", setup)
    with pytest.raises(asyncio.CancelledError):
        async with pipeline._chat_scope(chat(params={"mode": "flash", "query": "hello"})):
            pytest.fail("cancellation must propagate before dispatch")
    setup.assert_awaited_once()
    assert chat_startup._cold_start.get() is None


@pytest.mark.asyncio
async def test_hook_changing_storage_never_adopts_speculative_root(monkeypatch, tmp_path):
    initial = tmp_path / "first"
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: initial)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)

    async def hook(_request):
        monkeypatch.setenv("CHECKPOINT_JSONL_ROOT", str(tmp_path / "second"))

    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", hook)
    previous = CheckpointerFactory.get_checkpointer()
    async with pipeline._chat_scope(chat()):
        assert CheckpointerFactory.get_checkpointer() is previous
    assert not initial.exists()
    assert not (tmp_path / "second").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [True, False])
async def test_plan_warmup_never_reuses_stale_pause_state(tmp_path, initial, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import plan_pause_helpers as plan

    req = chat()
    cp = object()
    sid = req.session_id
    if initial:
        plan.write_plan_pause_to_file(tmp_path, sid, {"old": True})
    events = []
    monkeypatch.setattr("jiuwenswarm.perf.timing_log.emit_timing", lambda event, **kw: events.append(event))
    async with chat_startup.cold_chat(req) as owner:
        owner.update(checkpointer=cp, tasks=[])
        chat_startup.warm_plan_pause_path(chat(), sid, tmp_path, cp)
        chat_startup.warm_plan_pause_path(req, "another", tmp_path, cp)
        chat_startup.warm_plan_pause_path(req, sid, tmp_path, object())
        assert not owner["tasks"]
        chat_startup.warm_plan_pause_path(req, sid, tmp_path, cp)
        await asyncio.gather(*owner["tasks"])
        assert events == ["plan_pause_probe_start", "plan_pause_probe_end"]
        if initial:
            (tmp_path / "context" / sid / "recovery" / "plan_pause.json").unlink()
            assert plan.read_plan_pause_from_file(tmp_path, sid) == (False, None)
        else:
            assert not (tmp_path / "context").exists()
            plan.write_plan_pause_to_file(tmp_path, sid, {"new": True})
            assert plan.read_plan_pause_from_file(tmp_path, sid) == (True, {"new": True})


@pytest.mark.asyncio
async def test_plan_read_off_loop_and_no_file_access_for_invalid_probe(tmp_path, monkeypatch):
    import threading

    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    adapter._instance = Mock(_interaction_session=None)
    adapter._workspace_dir = tmp_path
    adapter._checkpointer = object()
    bad = chat(session_id="../escape")
    async with chat_startup.cold_chat(bad) as owner:
        owner.update(checkpointer=adapter._checkpointer, tasks=[])
        chat_startup.warm_plan_pause_path(bad, bad.session_id, tmp_path, adapter._checkpointer)
        assert not owner["tasks"]
    threads, events = [], []

    def read(*args):
        threads.append(threading.get_ident())
        return False, None

    monkeypatch.setattr(interface_deep, "adapter_ckpt_light_enabled", lambda: True)
    monkeypatch.setattr(interface_deep, "read_plan_pause_from_file", read)
    monkeypatch.setattr(interface_deep, "emit_timing", lambda event, **kw: events.append(event))
    await adapter.prepare_plan_pause_for_request(chat())
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    assert events == ["plan_pause_read_start", "plan_pause_read_end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("paused", [False, True])
async def test_plan_probe_skips_only_readonly_jsonl_writes(monkeypatch, tmp_path, paused):
    from openjiuwen.core.session import agent as agent_module

    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    adapter._instance = Mock()
    adapter._workspace_dir = tmp_path
    adapter._checkpointer = Mock(spec=interface_deep.JsonlCheckpointer)
    adapter._resolve_runtime_language = Mock(return_value="en")
    session = AsyncMock()
    monkeypatch.setattr(agent_module, "create_agent_session", Mock(return_value=session))
    monkeypatch.setattr(interface_deep, "adapter_ckpt_light_enabled", lambda: False)
    monkeypatch.setattr(interface_deep, "is_interrupt_recovery_injected", lambda _: False)
    monkeypatch.setattr(interface_deep, "read_plan_pause_from_session", lambda _: (paused, {}))
    monkeypatch.setattr(interface_deep, "read_plan_pause_from_file", lambda *_: (False, None))
    monkeypatch.setattr(interface_deep, "clear_task_plan_on_state", lambda _: False)
    monkeypatch.setattr(
        interface_deep, "build_paused_plan_decision_prompt_from_session_snapshot", Mock(return_value="ok"),
    )
    monkeypatch.setattr(interface_deep, "clear_plan_pause_on_session", Mock())
    monkeypatch.setattr(interface_deep, "mark_interrupt_recovery_injected", Mock())
    save = AsyncMock()
    monkeypatch.setattr(interface_deep, "post_agent_execute_for_session", save)
    await adapter.prepare_plan_pause_for_request(chat())
    assert save.await_count == session.post_run.await_count == int(paused)
    assert session.close_stream.await_count == int(not paused)


@pytest.mark.asyncio
async def test_real_flash_recall_overlaps_recovery_and_reaches_first_prompt(tmp_path, monkeypatch):
    """Use the real interaction supervisor and cloud provider, replacing only external I/O."""
    import tiktoken
    from openjiuwen.core.foundation.llm import AssistantMessageChunk
    from openjiuwen.core.memory.external.office_ace_memory_cloud_provider import OfficeAceMemoryCloudProvider
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.session.checkpointer.jsonl import JsonlCheckpointer
    from openjiuwen.core.session.checkpointer.jsonl.engine import SingleSessionJsonlEngine
    from openjiuwen.core.single_agent import AgentCard
    from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperationCard
    from openjiuwen.harness.deep_agent import DeepAgent
    from openjiuwen.harness.rails.memory.external_memory_rail import ExternalMemoryRail
    from openjiuwen.harness.schema.config import DeepAgentConfig
    from openjiuwen.harness.schema.interaction import SendInputRequest
    from openjiuwen.harness.workspace.workspace import Workspace
    from jiuwenswarm.agents.harness.common.memory import external_memory_config as cfg
    from jiuwenswarm.agents.harness.common.memory import external_memory_builder as builder
    from jiuwenswarm.server.runtime.agent_adapter.interface_flash import JiuwenSwarmFlashAdapter

    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(tiktoken, "get_encoding", lambda _: SimpleNamespace(encode=lambda *a, **kw: [1]))
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path / "cp")
    monkeypatch.setattr(interface_deep, "get_checkpoint_dir", lambda: tmp_path / "cp")
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(checkpoint_db, "_JSONL_CHECKPOINTER_BY_ROOT", {})
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    monkeypatch.setattr(cfg, "is_cloud_deployment", lambda: True)
    monkeypatch.setattr(builder, "is_cloud_deployment", lambda: True)
    monkeypatch.setattr(cfg, "is_external_memory_enabled", lambda _: True)
    external = {"provider": "officeace_cloud", "user_id": "user", "scope_id": "scope"}
    monkeypatch.setattr(cfg, "get_external_memory_config", lambda _: external)
    monkeypatch.setattr(builder, "get_external_memory_config", lambda _: external)
    monkeypatch.setattr(OfficeAceMemoryCloudProvider, "_ensure_memory_session", AsyncMock())
    req = chat(params={"query": "hello", "mode": "flash"})
    reading = asyncio.Event()
    searching = Event()
    loop = asyncio.get_running_loop()
    read = SingleSessionJsonlEngine._recover_sync
    calls = []
    prompts = []
    preload = hasattr(JsonlCheckpointer, "preload_session")
    early_recall = hasattr(ExternalMemoryRail, "prepare_recall")

    def restore(engine):
        loop.call_soon_threadsafe(reading.set)
        if preload and early_recall:
            assert searching.wait(5)
        return read(engine)

    async def search(provider, query, args):
        assert provider._session_id == req.session_id
        assert args["user_id"] == "user" and args["scope_id"] == "scope"
        calls.append(query)
        searching.set()
        return [{"memory": "COLD_RECALL_MARKER"}]

    async def model(*, messages, **kwargs):
        prompts.append(str(messages))
        yield AssistantMessageChunk(content="ok")

    monkeypatch.setattr(SingleSessionJsonlEngine, "_recover_sync", restore)
    monkeypatch.setattr(OfficeAceMemoryCloudProvider, "_search", search)
    root = str(tmp_path)
    adapter = JiuwenSwarmFlashAdapter(workspace_dir=root)
    adapter.mark_as_session_scoped(req.session_id)
    agent = DeepAgent(AgentCard(id="cold-test", name="flash"))
    card = SysOperationCard(id="cold-test-local", mode=OperationMode.LOCAL, work_config=LocalWorkConfig(work_dir=root))
    await Runner.start()
    try:
        Runner.resource_mgr.add_sys_operation(card)
        agent.configure(DeepAgentConfig(
            rails=[], workspace=Workspace(root_path=root), sys_operation=Runner.resource_mgr.get_sys_operation(card.id),
            system_prompt="Synthetic test", enable_task_loop=False, enable_read_image_multimodal=False,
            max_iterations=2,
        ))
        await agent.ensure_initialized()
        adapter._instance = agent
        monkeypatch.setattr(agent._react_agent, "_get_llm", lambda: SimpleNamespace(stream=model))
        async with pipeline._chat_scope(req):
            await adapter.set_checkpoint()
            if preload:
                await asyncio.wait_for(reading.wait(), 5)
            chat_startup.prepare_cloud_recall(adapter, req)
            await adapter.start_interaction(req.session_id)
            if preload and early_recall:
                assert searching.is_set()
            elif not early_recall:
                assert not searching.is_set()
            await adapter._handle_external_memory_rail_by_config()
            stream = await agent.attach_output()
            try:
                inputs = {"query": "wrapped", "raw_query": "hello", "conversation_id": req.session_id}
                interface_deep._inject_request_id_into_inputs(req, inputs)
                await agent.send_input(SendInputRequest(request_id=req.request_id, inputs=inputs))
                async with asyncio.timeout(15):
                    async for _ in stream:
                        pass
            finally:
                await stream.close(abort_active_round=False)
            assert calls == ["hello"]
            assert reading.is_set()
            assert "COLD_RECALL_MARKER" in prompts[0]
    finally:
        await agent.stop()
        await agent.aclose()
        if adapter._checkpointer is not None:
            await adapter._checkpointer.close()
        Runner.resource_mgr.remove_sys_operation(card.id)
        await Runner.stop()
