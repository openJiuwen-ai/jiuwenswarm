import asyncio
import contextlib
import json

# TEST ONLY: model URLs use RFC-reserved domains and API-key values are synthetic
# configuration fixtures; all model clients are patched and no network I/O occurs.

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from e2a.wire_codec import parse_agent_server_wire_unary
from jiuwenswarm.server.management import agents as agents_management_module
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server import agent_ws_server as agent_ws_server_module
from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
from jiuwenswarm.server.runtime.agent_adapter.permission_runtime_state import (
    SessionPermissionState,
)


_OJ_MEMORY_MANAGER_MODULE = "openjiuwen.core.memory.lite.manager"


@contextlib.contextmanager
def _maybe_patch_aclose_memory_cache():
    import importlib

    mod = importlib.import_module(_OJ_MEMORY_MANAGER_MODULE)
    if hasattr(mod, "aclose_memory_manager_cache"):
        with patch(
            f"{_OJ_MEMORY_MANAGER_MODULE}.aclose_memory_manager_cache",
            AsyncMock(),
        ):
            yield
    else:
        yield


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


class FakeAgent:
    def __init__(self):
        self.reload_calls = []
        self._instance = None
        self._enable_auto_permission = False
        self._permission_state = SessionPermissionState(
            permission_cleanup_complete=True,
        )

    async def reload_agent_config(self, *args, **kwargs):
        if args:
            self.reload_calls.append({"args": args, "kwargs": kwargs})
        else:
            self.reload_calls.append(kwargs)

    async def start_interaction(self, session_id: str) -> None:
        """Match JiuWenSwarmDeepAdapter.start_interaction for session-pool tests."""
        _ = session_id
        return None

    def _persist_skill_retrieval_session_profile(self) -> None:
        """Match the session adapter's required profile persistence hook."""

    def restore_skill_retrieval_session(self, *args, **kwargs) -> None:
        """Match the child adapter's Skill retrieval restore hook."""

    def configure_initial_execution(self, *, model_name, request=None, can_access=None) -> None:
        """Accept the first-turn context through the child adapter's public API."""
        self._initial_execution_model_name = str(model_name or "").strip()
        self._initial_execution_request = request
        self._model_selection_can_access = can_access

    def persist_skill_retrieval_session_profile(self) -> None:
        """Match the child adapter's public profile persistence hook."""

    def refresh_paid_search_tool_for_runtime(self) -> None:
        """Match the child adapter's public paid-search refresh hook."""

    def _should_defer_permission_reload(
        self,
        _config_base,
        *,
        session_id: str,
        **_kwargs,
    ) -> bool:
        """Model an idle child with no pending permission reload lifecycle."""
        _ = session_id
        return False

    def _has_permission_config_delta(self, *_args, **_kwargs) -> bool:
        return False

    def _uses_smart_permission_lifecycle(self, _config_base=None) -> bool:
        """Keep the ordinary reload fixture outside Smart lifecycle admission."""
        return False

    def _is_session_live(self, session_id: str) -> bool:
        """Model an idle session without an active invocation."""
        return False

    def _has_live_root_permission_owner(self, session_id: str) -> bool:
        """Model an idle session without a suspended permission owner."""
        return False


class FailingReloadAgent(FakeAgent):
    async def reload_agent_config(self, *args, **kwargs):
        await super().reload_agent_config(*args, **kwargs)
        raise RuntimeError("reload failed")


class FakeTeamManager:
    def __init__(self, channel_id, calls):
        self.channel_id = channel_id
        self.calls = calls

    async def update_evolution_config(self, config):
        self.calls.append((self.channel_id, config))


@pytest.mark.asyncio
async def test_permission_rpc_notification_uses_captured_global_reload() -> None:
    manager = agent_manager_module.AgentManager()
    manager.reload_agents_config = AsyncMock()

    manager.schedule_permissions_reload({})
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    manager.reload_agents_config.assert_awaited_once_with(
        {},
        None,
        permission_notification=True,
    )
    assert manager._permissions_reload_tasks == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_finalizer", [False, True])
async def test_cleanup_settles_owned_reload_before_agents(fail_finalizer):
    manager = agent_manager_module.AgentManager()
    entered, finalizing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    events = []

    async def reload(*_args, **_kwargs):
        async with manager._reload_lock:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                finalizing.set()
                await release.wait()
                events.append("reload settled")
                if fail_finalizer:
                    raise RuntimeError("reload cleanup failed")

    async def cleanup_agent():
        assert events == ["reload settled"]
        events.append("agent cleaned")

    manager.reload_agents_config = reload
    manager.agents = {"web": {"agent": SimpleNamespace(cleanup=cleanup_agent)}}
    first = manager.schedule_permissions_reload({})
    await asyncio.wait_for(entered.wait(), 2)
    queued = manager.schedule_permissions_reload({})
    cleanup = asyncio.create_task(manager.cleanup())
    try:
        await asyncio.wait_for(finalizing.wait(), 2)
        assert not cleanup.done()
        assert events == []
        with pytest.raises(RuntimeError, match="owner is closing"):
            manager.schedule_permissions_reload({})
    finally:
        release.set()
        await asyncio.wait_for(cleanup, 2)
    assert first.done() and queued.done()
    assert events == ["reload settled", "agent cleaned"]
    assert not manager._permissions_reload_tasks
    assert manager._permissions_reload_tail is None
    assert manager._permissions_reload_schedule_failure is None
    with pytest.raises(RuntimeError, match="owner is closing"):
        manager.schedule_permissions_reload({})
    await manager.cleanup()
    assert events == ["reload settled", "agent cleaned"]


@pytest.mark.asyncio
async def test_agent_creation_injects_permission_reload_notifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.agent_adapter import interface

    class StubSwarm:
        def __init__(self) -> None:
            self.heartbeat_service = None
            self.notifier = None
            self.fresh_context_builder = None

        def set_heartbeat_service(self, service) -> None:
            self.heartbeat_service = service

        def set_permissions_changed_notifier(self, notifier) -> None:
            self.notifier = notifier

        def set_permissions_external_input_context_builder(self, builder) -> None:
            self.fresh_context_builder = builder

        async def create_instance(self, *_args, **_kwargs) -> None:
            return None

    monkeypatch.setattr(interface, "JiuWenSwarm", StubSwarm)
    manager = agent_manager_module.AgentManager()

    agent = await manager._create_agent("web")

    assert agent.heartbeat_service is None
    assert agent.notifier == manager.schedule_permissions_reload
    assert (
        agent.fresh_context_builder
        == manager.build_permissions_external_input_context
    )


@pytest.mark.asyncio
async def test_permission_reload_waiter_cancellation_does_not_cancel_tail() -> None:
    manager = agent_manager_module.AgentManager()
    reload_started = asyncio.Event()
    reload_release = asyncio.Event()

    async def slow_reload(*_args, **_kwargs):
        reload_started.set()
        await reload_release.wait()

    manager.reload_agents_config = slow_reload
    tail = manager.schedule_permissions_reload({})
    await reload_started.wait()
    waiter = asyncio.create_task(manager.wait_for_permissions_ready())
    await asyncio.sleep(0)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert tail.cancelled() is False

    reload_release.set()
    await tail
    await manager.wait_for_permissions_ready()


@pytest.mark.asyncio
async def test_cancelled_reload_waiting_for_existing_lock_does_not_run() -> None:
    manager = agent_manager_module.AgentManager()
    first_started, first_release = asyncio.Event(), asyncio.Event()
    second_waiting = asyncio.Event()
    calls = 0

    async def serialized_reload(*_args, **_kwargs):
        nonlocal calls
        if manager._reload_lock.locked():
            second_waiting.set()
        async with manager._reload_lock:
            calls += 1
            if calls == 1:
                first_started.set()
                await first_release.wait()

    manager.reload_agents_config = serialized_reload
    first = manager.schedule_permissions_reload({})
    await asyncio.wait_for(first_started.wait(), 2)
    cancelled = manager.schedule_permissions_reload({})
    await asyncio.wait_for(second_waiting.wait(), 2)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert calls == 1
    first_release.set()
    await first
    await manager.schedule_permissions_reload({})
    await manager.wait_for_permissions_ready()
    assert calls == 2


@pytest.mark.asyncio
async def test_later_permission_reload_retries_after_prior_failure() -> None:
    manager = agent_manager_module.AgentManager()
    calls = 0

    async def flaky_reload(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("first reload failed")

    manager.reload_agents_config = flaky_reload
    first = manager.schedule_permissions_reload({})
    with pytest.raises(RuntimeError, match="first reload failed"):
        await first

    second = manager.schedule_permissions_reload({})
    await second
    await manager.wait_for_permissions_ready()
    assert calls == 2


@pytest.mark.asyncio
async def test_schedule_failure_latch_survives_older_tail_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = agent_manager_module.AgentManager()
    reload_started = asyncio.Event()
    reload_release = asyncio.Event()

    async def slow_reload(*_args, **_kwargs):
        reload_started.set()
        await reload_release.wait()

    manager.reload_agents_config = slow_reload
    older_tail = manager.schedule_permissions_reload({})
    await reload_started.wait()
    real_get_running_loop = asyncio.get_running_loop

    def fail_get_running_loop():
        raise RuntimeError("scheduler unavailable")

    monkeypatch.setattr(asyncio, "get_running_loop", fail_get_running_loop)
    with pytest.raises(RuntimeError, match="scheduler unavailable"):
        manager.schedule_permissions_reload({})
    monkeypatch.setattr(asyncio, "get_running_loop", real_get_running_loop)

    reload_release.set()
    await older_tail
    with pytest.raises(RuntimeError, match="permission reload scheduling failed"):
        await manager.wait_for_permissions_ready()

    recovered = manager.schedule_permissions_reload({})
    await recovered
    await manager.wait_for_permissions_ready()


@pytest.mark.asyncio
async def test_reused_schedule_exception_cannot_clear_newer_failure_latch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = agent_manager_module.AgentManager()
    shared_error = RuntimeError("scheduler unavailable")
    reload_started = asyncio.Event()
    reload_release = asyncio.Event()
    real_get_running_loop = asyncio.get_running_loop

    def fail_get_running_loop():
        raise shared_error

    monkeypatch.setattr(asyncio, "get_running_loop", fail_get_running_loop)
    with pytest.raises(RuntimeError, match="scheduler unavailable"):
        manager.schedule_permissions_reload({})
    monkeypatch.setattr(asyncio, "get_running_loop", real_get_running_loop)

    async def slow_reload(*_args, **_kwargs):
        reload_started.set()
        await reload_release.wait()

    manager.reload_agents_config = slow_reload
    recovery = manager.schedule_permissions_reload({})
    await reload_started.wait()

    monkeypatch.setattr(asyncio, "get_running_loop", fail_get_running_loop)
    with pytest.raises(RuntimeError, match="scheduler unavailable"):
        manager.schedule_permissions_reload({})
    monkeypatch.setattr(asyncio, "get_running_loop", real_get_running_loop)

    reload_release.set()
    await recovery
    with pytest.raises(RuntimeError, match="permission reload scheduling failed"):
        await manager.wait_for_permissions_ready()


@pytest.mark.asyncio
async def test_reload_agents_config_limits_reload_to_explicit_channel_and_session(monkeypatch):
    manager = agent_manager_module.AgentManager()
    tui_agent = FakeAgent()
    web_agent = FakeAgent()
    manager.agents = {
        "tui": {"code": tui_agent},
        "web": {"agent": web_agent},
    }
    team_updates = []
    monkeypatch.setattr(
        agent_manager_module,
        "get_team_manager",
        lambda channel_id: FakeTeamManager(channel_id, team_updates),
    )

    config = {"models": {"defaults": []}}
    env = {"MODEL_NAME": "GLM-5"}
    await manager.reload_agents_config(
        config,
        env,
        target_channel_id="tui",
        target_session_id="tui_session_1",
    )

    assert tui_agent.reload_calls == [
        {
            "config_base": config,
            "env_overrides": env,
            "target_session_id": "tui_session_1",
        }
    ]
    assert web_agent.reload_calls == []
    assert team_updates == [("tui", config)]


@pytest.mark.asyncio
async def test_reload_agents_config_skips_duplicate_global_reload(monkeypatch):
    manager = agent_manager_module.AgentManager()
    agent = FakeAgent()
    manager.agents = {"web": {"agent": agent}}
    team_updates = []
    monkeypatch.setattr(
        agent_manager_module,
        "get_team_manager",
        lambda channel_id: FakeTeamManager(channel_id, team_updates),
    )

    config = {"models": {"defaults": [{"model_name": "deepseek"}]}}
    await manager.reload_agents_config(config, {})
    await manager.reload_agents_config({"models": {"defaults": [{"model_name": "deepseek"}]}}, {})

    assert len(agent.reload_calls) == 1
    assert team_updates == [("web", config)]


@pytest.mark.asyncio
async def test_reload_agents_config_retries_same_reload_after_team_update_failure(monkeypatch):
    manager = agent_manager_module.AgentManager()
    agent = FakeAgent()
    manager.agents = {"web": {"agent": agent}}

    class FlakyTeamManager:
        def __init__(self):
            self.calls = []

        async def update_evolution_config(self, config):
            self.calls.append(config)
            if len(self.calls) == 1:
                raise RuntimeError("temporary team update failure")

    team_manager = FlakyTeamManager()
    monkeypatch.setattr(
        agent_manager_module,
        "get_team_manager",
        lambda channel_id: team_manager,
    )

    config = {"models": {"defaults": [{"model_name": "deepseek"}]}}
    await manager.reload_agents_config(config, {})
    await manager.reload_agents_config({"models": {"defaults": [{"model_name": "deepseek"}]}}, {})

    assert len(agent.reload_calls) == 2
    assert team_manager.calls == [config, config]


@pytest.mark.asyncio
async def test_reload_agents_config_reloads_when_agent_set_changes(monkeypatch):
    manager = agent_manager_module.AgentManager()
    first_agent = FakeAgent()
    second_agent = FakeAgent()
    manager.agents = {"web": {"first": first_agent}}
    team_updates = []
    monkeypatch.setattr(
        agent_manager_module,
        "get_team_manager",
        lambda channel_id: FakeTeamManager(channel_id, team_updates),
    )

    config = {"models": {"defaults": [{"model_name": "deepseek"}]}}
    await manager.reload_agents_config(config, {})
    manager.agents["web"]["second"] = second_agent
    await manager.reload_agents_config({"models": {"defaults": [{"model_name": "deepseek"}]}}, {})

    assert len(first_agent.reload_calls) == 2
    assert len(second_agent.reload_calls) == 1
    assert team_updates == [("web", config), ("web", config)]


@pytest.mark.asyncio
async def test_reload_agents_config_reloads_when_agent_instance_changes(monkeypatch):
    manager = agent_manager_module.AgentManager()
    old_agent = FakeAgent()
    new_agent = FakeAgent()
    manager.agents = {"web": {"agent": old_agent}}
    team_updates = []
    monkeypatch.setattr(
        agent_manager_module,
        "get_team_manager",
        lambda channel_id: FakeTeamManager(channel_id, team_updates),
    )

    config = {"models": {"defaults": [{"model_name": "deepseek"}]}}
    await manager.reload_agents_config(config, {})
    manager.agents["web"]["agent"] = new_agent
    await manager.reload_agents_config({"models": {"defaults": [{"model_name": "deepseek"}]}}, {})

    assert len(old_agent.reload_calls) == 1
    assert len(new_agent.reload_calls) == 1
    assert team_updates == [("web", config), ("web", config)]


@pytest.mark.asyncio
async def test_reload_agents_config_resolves_config_once_when_config_none(monkeypatch):
    manager = agent_manager_module.AgentManager()
    agent = FakeAgent()
    manager.agents = {"web": {"agent": agent}}
    team_updates = []
    config = {"models": {"defaults": [{"model_name": "from-file"}]}}
    get_config_calls = []
    monkeypatch.setattr(
        agent_manager_module,
        "get_config",
        lambda: get_config_calls.append(True) or config,
    )
    monkeypatch.setattr(
        agent_manager_module,
        "get_team_manager",
        lambda channel_id: FakeTeamManager(channel_id, team_updates),
    )

    await manager.reload_agents_config(None, {})

    assert get_config_calls == [True]
    assert agent.reload_calls == [{"config_base": config, "env_overrides": {}}]
    assert team_updates == [("web", config)]


@pytest.mark.asyncio
async def test_agent_reload_config_handler_passes_explicit_scope(monkeypatch):
    from jiuwenswarm.agents.harness import team as team_harness_module

    server = agent_ws_server_module.AgentWebSocketServer()
    calls = []
    stop_paused = AsyncMock(return_value=2)

    async def fake_reload(config, env, **kwargs):
        calls.append((config, env, kwargs))

    monkeypatch.setattr(server._agent_manager, "reload_agents_config", fake_reload)
    monkeypatch.setattr(
        team_harness_module,
        "stop_all_paused_team_session_runtimes_across_managers",
        stop_paused,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.transports.ws_sink.encode_agent_response_for_wire",
        lambda resp, response_id: {
            "response_id": response_id,
            "ok": resp.ok,
            "payload": resp.payload,
        },
    )
    # model scope 会调度 Zen 免费模型缓存 warm（后台任务），patch 掉防止真实网络请求
    from jiuwenswarm.server.runtime import opencode_zen as _opencode_zen

    monkeypatch.setattr(_opencode_zen, "warm_zen_free_models", AsyncMock())

    request = AgentRequest(
        request_id="reload-1",
        channel_id="cli",
        req_method=ReqMethod.AGENT_RELOAD_CONFIG,
        params={
            "config": {"models": {"defaults": []}},
            "env": {},
            "target_channel_id": "tui",
            "target_session_id": "tui_session_1",
        },
    )

    ws = FakeWebSocket()
    from jiuwenswarm.server.context import build_ws_request_context
    from jiuwenswarm.server.handlers.ops import handle_agent_reload_config

    await handle_agent_reload_config(
        build_ws_request_context(server, ws, request, asyncio.Lock())
    )

    assert calls == [
        (
            {"models": {"defaults": []}},
            {},
            {
                "target_channel_id": "tui",
                "target_session_id": "tui_session_1",
            },
        )
    ]
    stop_paused.assert_awaited_once_with(reason="agent.reload_config: ")


@pytest.mark.asyncio
async def test_agent_reload_config_preserves_agent_owned_a4p_config(monkeypatch):
    from jiuwenswarm.agents.harness.common.a4p import runtime as a4p_runtime

    server = agent_ws_server_module.AgentWebSocketServer()
    order = []

    reconfigure = AsyncMock()
    monkeypatch.setattr(a4p_runtime, "get_a4p_config", lambda: {"enabled": True})

    async def fake_reload(config, env, **kwargs):
        assert config == {"a4p": {"enabled": True}}
        order.append("reload")

    monkeypatch.setattr(
        a4p_runtime,
        "reconfigure_a4p_runtime",
        reconfigure,
    )
    monkeypatch.setattr(server._agent_manager, "reload_agents_config", fake_reload)
    from jiuwenswarm.server.runtime import opencode_zen as _opencode_zen

    monkeypatch.setattr(_opencode_zen, "warm_zen_free_models", AsyncMock())

    request = AgentRequest(
        request_id="reload-disable-a4p",
        channel_id="web",
        req_method=ReqMethod.AGENT_RELOAD_CONFIG,
        params={
            "config": {"a4p": {"enabled": False}},
            "env": {},
        },
    )

    ws = FakeWebSocket()
    from jiuwenswarm.server.context import build_ws_request_context
    from jiuwenswarm.server.handlers.ops import handle_agent_reload_config

    await handle_agent_reload_config(
        build_ws_request_context(server, ws, request, asyncio.Lock())
    )

    assert order == ["reload"]
    reconfigure.assert_not_awaited()
    assert request.params["config"] == {"a4p": {"enabled": False}}
    assert parse_agent_server_wire_unary(json.loads(ws.sent[-1])).ok is True


@pytest.mark.asyncio
async def test_agent_reload_config_handler_skips_agent_manager_for_web_ui_scope(monkeypatch):
    from jiuwenswarm.agents.harness import team as team_harness_module

    server = agent_ws_server_module.AgentWebSocketServer()
    reload_agents = AsyncMock()
    stop_paused = AsyncMock(return_value=0)
    monkeypatch.setattr(server._agent_manager, "reload_agents_config", reload_agents)
    monkeypatch.setattr(
        team_harness_module,
        "stop_all_paused_team_session_runtimes_across_managers",
        stop_paused,
    )

    request = AgentRequest(
        request_id="reload-ui",
        channel_id="web",
        req_method=ReqMethod.AGENT_RELOAD_CONFIG,
        params={
            "config": {"a2ui": {"enabled": True}},
            "env": {},
            "reload_scopes": ["web_ui"],
        },
    )

    ws = FakeWebSocket()
    from jiuwenswarm.server.context import build_ws_request_context
    from jiuwenswarm.server.handlers.ops import handle_agent_reload_config

    await handle_agent_reload_config(
        build_ws_request_context(server, ws, request, asyncio.Lock())
    )

    reload_agents.assert_not_awaited()
    stop_paused.assert_not_awaited()
    assert parse_agent_server_wire_unary(json.loads(ws.sent[-1])).ok is True


@pytest.mark.asyncio
async def test_agent_reload_config_handler_warms_zen_cache_on_model_scope(monkeypatch):
    """model scope（或全量 reload）须调度本进程 Zen 免费模型缓存 warm。

    Gateway/AgentServer 缓存独立：AgentServer 启动时开关关闭、后台重试循环已退出，
    之后经 web 打开开关，若 reload 不刷新本进程缓存，免费模型解析会静默回退默认
    模型。这里只断言 warm 被调度（后台任务），不阻塞 reload 响应。
    """
    from jiuwenswarm.agents.harness import team as team_harness_module
    from jiuwenswarm.server.runtime import image_modality_warmup, opencode_zen

    server = agent_ws_server_module.AgentWebSocketServer()
    reload_agents = AsyncMock()
    stop_paused = AsyncMock(return_value=0)
    warm = AsyncMock()

    monkeypatch.setattr(server._agent_manager, "reload_agents_config", reload_agents)
    monkeypatch.setattr(
        team_harness_module,
        "stop_all_paused_team_session_runtimes_across_managers",
        stop_paused,
    )
    monkeypatch.setattr(opencode_zen, "warm_zen_free_models", warm)
    monkeypatch.setattr(
        image_modality_warmup,
        "refresh_image_modality_cache",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.transports.ws_sink.encode_agent_response_for_wire",
        lambda resp, response_id: {
            "response_id": response_id,
            "ok": resp.ok,
            "payload": resp.payload,
        },
    )

    request = AgentRequest(
        request_id="reload-zen",
        channel_id="web",
        req_method=ReqMethod.AGENT_RELOAD_CONFIG,
        params={
            "config": {"models": {"enable_free_models": True}},
            "env": {},
        },
    )

    ws = FakeWebSocket()
    from jiuwenswarm.server.context import build_ws_request_context
    from jiuwenswarm.server.handlers.ops import handle_agent_reload_config

    await handle_agent_reload_config(
        build_ws_request_context(server, ws, request, asyncio.Lock())
    )
    # create_task 调度的 warm 需要让出控制权后才会执行
    await asyncio.sleep(0)

    warm.assert_awaited_once_with(reason="agent.reload_config")


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["multimodal", "search"])
async def test_tool_reload_refreshes_agents_without_model_probes(monkeypatch, scope):
    from jiuwenswarm.agents.harness import team as team_harness_module
    from jiuwenswarm.server.runtime import image_modality_warmup, opencode_zen

    server = agent_ws_server_module.AgentWebSocketServer()
    reload_agents = AsyncMock()
    stop_paused = AsyncMock(return_value=0)
    refresh_image_modality = AsyncMock()
    warm_zen = AsyncMock()

    monkeypatch.setattr(server._agent_manager, "reload_agents_config", reload_agents)
    monkeypatch.setattr(
        team_harness_module,
        "stop_all_paused_team_session_runtimes_across_managers",
        stop_paused,
    )
    monkeypatch.setattr(
        image_modality_warmup,
        "refresh_image_modality_cache",
        refresh_image_modality,
    )
    monkeypatch.setattr(opencode_zen, "warm_zen_free_models", warm_zen)
    monkeypatch.setattr(
        "jiuwenswarm.server.transports.ws_sink.encode_agent_response_for_wire",
        lambda resp, response_id: {
            "response_id": response_id,
            "ok": resp.ok,
            "payload": resp.payload,
        },
    )

    request = AgentRequest(
        request_id="reload-multimodal",
        channel_id="web",
        req_method=ReqMethod.AGENT_RELOAD_CONFIG,
        params={
            "config": {"models": {"vision": {}}},
            "env": {"VISION_ENABLED": "true"},
            "target_channel_id": "web",
            "reload_scopes": [scope],
        },
    )

    ws = FakeWebSocket()
    from jiuwenswarm.server.context import build_ws_request_context
    from jiuwenswarm.server.handlers.ops import handle_agent_reload_config

    await handle_agent_reload_config(
        build_ws_request_context(server, ws, request, asyncio.Lock())
    )
    await asyncio.sleep(0)

    reload_agents.assert_awaited_once_with(
        {"models": {"vision": {}}},
        {"VISION_ENABLED": "true"},
        target_channel_id="web",
        reload_scopes={scope},
    )
    refresh_image_modality.assert_not_awaited()
    warm_zen.assert_not_awaited()


def test_deep_adapter_reload_session_scope_selects_only_target_session():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    session_a = object()
    session_b = object()
    adapter._session_adapters = {
        "tui_session_a": session_a,
        "tui_session_b": session_b,
    }

    assert list(adapter._iter_session_adapters_for_reload("tui_session_b")) == [
        ("tui_session_b", session_b)
    ]
    assert list(adapter._iter_session_adapters_for_reload(None)) == [
        ("tui_session_a", session_a),
        ("tui_session_b", session_b),
    ]


@pytest.mark.asyncio
async def test_deep_adapter_global_reload_marks_sessions_stale_without_fanout(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_module
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    parent = JiuWenSwarmDeepAdapter()
    # Preserve the SDK's async initialization and rail registration contract.
    parent._instance = MagicMock(spec=interface_module.DeepAgent)
    parent._instance.react_agent = SimpleNamespace(register_callback=AsyncMock())
    session_a = FakeAgent()
    session_b = FakeAgent()
    parent._session_adapters = {
        "session-a": session_a,
        "session-b": session_b,
    }

    async def _async_noop(*args, **kwargs):
        return None

    with (
        patch.object(interface_module, "clear_config_cache", MagicMock()),
        _maybe_patch_aclose_memory_cache(),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_handle_memory_rail_by_config", AsyncMock()),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_refresh_multimodal_configs", MagicMock()),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_create_model", MagicMock(return_value=object())),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_sync_multimodal_tools_for_runtime", MagicMock()),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_sync_paid_search_tool_for_runtime", MagicMock()),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_sync_symphony_tools_for_runtime", MagicMock()),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_sync_skill_retrieval_tools_for_runtime", MagicMock()),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_sync_skill_retrieval_prompt_rail_for_runtime",
            AsyncMock(),
        ),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_filesystem_rail_enabled_for_profile", MagicMock(return_value=True)),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "load_user_rails", AsyncMock()),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_get_current_agent_rails", MagicMock(return_value=[])),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_make_deep_agent_config",
            MagicMock(
                return_value=SimpleNamespace(
                    rails=[],
                    permissions=None,
                    model=None,
                    system_prompt=None,
                )
            ),
        ),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_sync_active_evolution_review_agent_after_reload", MagicMock()),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_sync_mcp_servers_for_runtime", _async_noop),
    ):
        await parent.reload_agent_config(
            {"react": {"agent_name": "main_agent"}, "browser": {"headless": True}},
            {},
        )

    assert session_a.reload_calls == []
    assert session_b.reload_calls == []
    parent._instance.react_agent.register_callback.assert_awaited_once()


def _fake_deep_reload_model():
    return SimpleNamespace(
        model_client_config={
            "api_base": "https://example.test/v1",
            "api_key": "TEST_ONLY_API_KEY",
        },
        model_config={"model_name": "glm-5", "temperature": 0.95},
    )


def _real_deep_reload_model(api_base: str, model_name: str):
    from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig

    return Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="secret",
            api_base=api_base,
            verify_ssl=False,
        ),
        model_config=ModelRequestConfig(model_name=model_name),
    )


async def _reload_deep_adapter_config_for_test(
    previous_config, deep_config_factory, agent_definition=None, *, live_reload=None,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_module
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    def _create_model(self, config_base):
        return _fake_deep_reload_model()

    async def _async_noop(*args, **kwargs):
        return None

    def _make_config(self, *, model, config, config_base, agent_card, tool_cards, rails):
        return deep_config_factory(model, agent_card, tool_cards, rails)

    configured_fields = []
    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_agent_definition = agent_definition
    adapter._instance = MagicMock(spec=interface_module.DeepAgent)
    adapter._instance.react_agent = SimpleNamespace(register_callback=AsyncMock())
    adapter._instance._deep_config = previous_config

    def _configure(cfg):
        configured_fields.append((cfg.model, cfg.system_prompt))
        adapter._instance._deep_config = cfg

    adapter._instance.configure = MagicMock(side_effect=_configure)

    with (
        patch.object(interface_module, "clear_config_cache", MagicMock()),
        _maybe_patch_aclose_memory_cache(),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_handle_memory_rail_by_config", AsyncMock()),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_refresh_multimodal_configs",
            MagicMock(),
        ),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_create_model", _create_model),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_sync_multimodal_tools_for_runtime",
            MagicMock(),
        ),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_sync_paid_search_tool_for_runtime",
            MagicMock(),
        ),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_sync_symphony_tools_for_runtime",
            MagicMock(),
        ),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_sync_skill_retrieval_tools_for_runtime",
            MagicMock(),
        ),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_sync_skill_retrieval_prompt_rail_for_runtime",
            AsyncMock(),
        ),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_filesystem_rail_enabled_for_profile",
            MagicMock(return_value=True),
        ),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "load_user_rails", AsyncMock()),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_get_current_agent_rails",
            MagicMock(return_value=[]),
        ),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_make_deep_agent_config", _make_config),
        patch.object(
            interface_module.JiuWenSwarmDeepAdapter,
            "_sync_active_evolution_review_agent_after_reload",
            MagicMock(),
        ),
        patch.object(interface_module.JiuWenSwarmDeepAdapter, "_sync_mcp_servers_for_runtime", _async_noop),
    ):
        config = {"react": {"agent_name": "main_agent"}, "browser": {"headless": True}}
        if live_reload is None:
            await adapter.reload_agent_config(config, {})
        else:
            sid = "session-a"
            adapter._is_session_scoped_adapter = True
            adapter._parent_session_id = sid
            adapter._active_request_model = previous_config.model
            parent = JiuWenSwarmDeepAdapter()
            parent._session_adapters[sid] = adapter
            adapter._mark_session_active(sid)
            try:
                with patch.object(adapter, "_try_init_a2x_client", AsyncMock()):
                    if live_reload == "targeted":
                        await parent._reload_target_session_adapter(config, {}, target_session_id=sid)
                    else:
                        config["permissions"] = {"enabled": False}
                        parent._mark_session_adapters_stale_for_reload(
                            config, {"FREE_SEARCH_BING_ENABLED": "true"}
                        )
                        await parent._reload_session_adapter_if_stale(sid, adapter)
            finally:
                adapter._unmark_session_active(sid)


    adapter._instance.react_agent.register_callback.assert_awaited_once()
    return adapter, configured_fields


def test_deep_adapter_rejects_invalid_default_model_even_when_other_cached_model_is_valid(
    monkeypatch: pytest.MonkeyPatch,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    monkeypatch.setattr(
        interface_deep,
        "is_placeholder_api_base",
        lambda value: value == "https://api.example.invalid/v1",
    )
    JiuWenSwarmDeepAdapter = interface_deep.JiuWenSwarmDeepAdapter

    adapter = JiuWenSwarmDeepAdapter()
    invalid_default = _real_deep_reload_model("https://api.example.invalid/v1", "bad-default")
    valid_other = _real_deep_reload_model("https://real.provider.test/v1", "good-model")
    adapter._model = invalid_default
    adapter._model_cache = {
        "bad-default#0": invalid_default,
        "good-model#0": valid_other,
    }
    adapter._model_name_to_keys = {
        "bad-default": ["bad-default#0"],
        "good-model": ["good-model#0"],
    }

    assert adapter._has_valid_model_config("") is False


def test_deep_adapter_resolve_model_for_request_fails_when_no_model_is_available():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        AgentRequest,
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    request = AgentRequest(
        request_id="req-no-model",
        channel_id="test",
        params={"model_name": "missing"},
    )

    with pytest.raises(RuntimeError, match="No model configured"):
        adapter._resolve_model_for_request(request)


def test_deep_adapter_resolve_model_for_request_falls_back_to_session_metadata():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        AgentRequest,
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    default_model = _real_deep_reload_model("https://api.example.invalid/v1", "default-model")
    session_model = _real_deep_reload_model("https://real.provider.test/v1", "session-model")
    adapter._model = default_model
    adapter._model_cache = {
        "default-model#0": default_model,
        "session-model#0": session_model,
    }
    adapter._model_name_to_keys = {
        "default-model": ["default-model#0"],
        "session-model": ["session-model#0"],
    }
    request = AgentRequest(
        request_id="req-goal",
        channel_id="test",
        session_id="sid-goal",
        params={},
    )

    # #6645（!11999）：会话里存的若是「创建时从默认抄下来的」继承名，不得再把它
    # 钉死——回落当前全局默认，后续默认模型变更才能生效。
    with patch(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        return_value={"model": "session-model"},
    ):
        inherited = adapter._resolve_model_for_request(request)

    assert inherited is default_model

    # 只有显式绑定（model_source=explicit）才继续命中会话里记的模型。
    with patch(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        return_value={"model": "session-model", "model_source": "explicit"},
    ):
        explicit = adapter._resolve_model_for_request(request)

    assert explicit is session_model


def test_deep_adapter_persisted_selection_overrides_last_resolved_model():
    from agent_gateway.common.model_selection import ModelSelection
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        AgentRequest,
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._last_resolved_model = object()
    request = AgentRequest(
        request_id="req-switch",
        channel_id="test",
        session_id="sid-switch",
        params={},
    )

    with patch(
        "jiuwenswarm.server.runtime.session.model_selection_store.get_session_model_selection",
        return_value=ModelSelection(type="model_group", id="mgp_new"),
    ), patch(
        "jiuwenswarm.common.model_catalog.get_config",
        return_value={"models": {"groups": [{"model_group_id": "mgp_new", "routes": []}]}},
    ):
        requested = adapter._requested_model_name(request)

    assert requested == "model_group:mgp_new"


def test_deep_adapter_passes_request_to_model_access_checker(monkeypatch):
    from jiuwenswarm.common.model_errors import MODEL_SELECTION_FORBIDDEN, ModelSelectionError
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        AgentRequest,
        JiuWenSwarmDeepAdapter,
    )
    from jiuwenswarm.server.runtime import model_routing_registry

    request = AgentRequest(
        request_id="req-forbidden",
        channel_id="web",
        params={"model_selection": {"type": "model", "id": "mdl_private"}},
    )
    adapter = JiuWenSwarmDeepAdapter()
    adapter._model_selection_can_access = lambda seen, kind, resource_id: (
        seen is request and kind == "model" and resource_id != "mdl_private"
    )

    class FakeResolver:
        def resolve(self, selection, context):
            if context.can_access and not context.can_access(selection.type, selection.id):
                raise ModelSelectionError(MODEL_SELECTION_FORBIDDEN, "forbidden")
            raise AssertionError("access checker unexpectedly allowed the model")

    monkeypatch.setattr(model_routing_registry, "ModelSelectionResolver", FakeResolver)

    with pytest.raises(ModelSelectionError) as caught:
        adapter._resolve_model_for_request(request)

    assert caught.value.code == MODEL_SELECTION_FORBIDDEN


def test_deep_adapter_apply_model_updates_deep_config_for_goal_assessor():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    default_model = _real_deep_reload_model("https://api.example.invalid/v1", "default-model")
    session_model = _real_deep_reload_model("https://real.provider.test/v1", "session-model")
    react_config = SimpleNamespace(
        model_name="default-model",
        model_client_config=None,
        model_config_obj=None,
    )
    react_agent = SimpleNamespace(set_llm=MagicMock(), _config=react_config)
    deep_config = SimpleNamespace(model=default_model)
    adapter._instance = SimpleNamespace(
        _react_agent=react_agent,
        deep_config=deep_config,
    )

    adapter._apply_model_to_react_agent(session_model)

    react_agent.set_llm.assert_called_once_with(session_model)
    assert deep_config.model is session_model
    assert adapter._model_client_config is session_model.model_client_config
    assert adapter._model_request_config is session_model.model_config
    assert adapter._last_resolved_model is session_model
    assert adapter._active_request_model is session_model


def test_deep_adapter_model_config_fingerprint_includes_legacy_react_model_fields():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    old_config = {
        "react": {
            "model_client_config": {
                "api_base": "https://real.provider.test/v1",
                "api_key": "TEST_ONLY_API_KEY",
            },
            "model_name": "old-model",
            "model_config_obj": {"temperature": 0.1},
        }
    }
    new_config = {
        "react": {
            "model_client_config": {
                "api_base": "https://real.provider.test/v1",
                "api_key": "TEST_ONLY_API_KEY",
            },
            "model_name": "new-model",
            "model_config_obj": {"temperature": 0.9},
        }
    }

    assert (
        JiuWenSwarmDeepAdapter._models_config_fingerprint(old_config)
        != JiuWenSwarmDeepAdapter._models_config_fingerprint(new_config)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("live_reload", ["targeted", "mixed"])
async def test_live_reload_preserves_selected_model(live_reload):
    from openjiuwen.harness import DeepAgentConfig

    active_model = _real_deep_reload_model("https://active.example.test/v1", "GLM-5.2")

    def _new_config(model, agent_card, tool_cards, rails):
        return DeepAgentConfig(
            model=model, card=agent_card, system_prompt="updated", tools=tool_cards, rails=rails
        )

    adapter, configured_fields = await _reload_deep_adapter_config_for_test(
        DeepAgentConfig(model=active_model, system_prompt="previous"),
        _new_config,
        live_reload=live_reload,
    )

    assert configured_fields == [(None, "updated")]
    assert adapter._instance._deep_config.model is active_model
    assert adapter._model_client_config is active_model.model_client_config
    assert adapter._model_request_config is active_model.model_config


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_name", [None, "custom-agent"])
async def test_deep_adapter_reload_omits_unchanged_model_and_system_prompt(agent_name):
    from openjiuwen.harness import DeepAgentConfig

    def _new_config(model, agent_card, tool_cards, rails):
        return DeepAgentConfig(
            model=model,
            card=agent_card,
            system_prompt="identity prompt",
            tools=tool_cards,
            rails=rails,
        )

    adapter, configured_fields = await _reload_deep_adapter_config_for_test(
        DeepAgentConfig(
            model=_fake_deep_reload_model(),
            system_prompt="identity prompt",
        ),
        _new_config,
        agent_definition={"name": agent_name} if agent_name else None,
    )

    assert configured_fields == [(None, None)]
    assert adapter._instance._deep_config.model is not None
    assert adapter._instance._deep_config.system_prompt == "identity prompt"

    assert adapter._agent_name == (agent_name or "main_agent")
    assert adapter._instance._deep_config.card.name == adapter._agent_name


@pytest.mark.asyncio
async def test_deep_adapter_reload_restores_omitted_fields_to_stored_config_object():
    from openjiuwen.harness import DeepAgentConfig

    def _new_config(model, agent_card, tool_cards, rails):
        return DeepAgentConfig(
            model=model,
            card=agent_card,
            system_prompt="identity prompt",
            tools=tool_cards,
            rails=rails,
        )

    previous_config = DeepAgentConfig(
        model=_fake_deep_reload_model(),
        system_prompt="identity prompt",
    )
    adapter, configured_fields = await _reload_deep_adapter_config_for_test(
        previous_config,
        _new_config,
    )

    assert configured_fields == [(None, None)]
    assert adapter._instance._deep_config.model is not None
    assert adapter._instance._deep_config.system_prompt == "identity prompt"


@pytest.mark.asyncio
async def test_deep_adapter_reload_keeps_fields_when_dependent_reload_inputs_change():
    from openjiuwen.harness import DeepAgentConfig

    def _new_config(model, agent_card, tool_cards, rails):
        return DeepAgentConfig(
            model=model,
            card=agent_card,
            system_prompt="identity prompt",
            context_engine_config={"changed": True},
            max_iterations=20,
            language="en",
            prompt_mode="code",
            tools=tool_cards,
            rails=rails,
        )

    _, configured_fields = await _reload_deep_adapter_config_for_test(
        DeepAgentConfig(
            model=_fake_deep_reload_model(),
            system_prompt="identity prompt",
            context_engine_config={"changed": False},
            max_iterations=15,
            language="cn",
            prompt_mode=None,
        ),
        _new_config,
    )

    assert len(configured_fields) == 1
    assert configured_fields[0][0] is not None
    assert configured_fields[0][1] == "identity prompt"


@pytest.mark.asyncio
async def test_deep_adapter_existing_session_lazy_reload_once(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    parent = JiuWenSwarmDeepAdapter()
    parent._instance = MagicMock()
    session = FakeAgent()
    parent._session_adapters = {"session-a": session}
    pending_config = {"react": {"agent_name": "main_agent"}, "browser": {"headless": True}}
    parent._mark_session_adapters_stale_for_reload(pending_config, {"MODEL_NAME": "new-model"})

    first_lookup = await parent._get_or_create_session_adapter("session-a")
    second_lookup = await parent._get_or_create_session_adapter("session-a")

    assert first_lookup is session
    assert second_lookup is session
    assert len(session.reload_calls) == 1
    call = session.reload_calls[0]
    assert call["args"][0] == pending_config
    assert call["args"][1] == {"MODEL_NAME": "new-model"}
    assert call["kwargs"]["target_session_id"] == "session-a"
    assert parent._session_adapter_versions["session-a"] == 1


@pytest.mark.asyncio
async def test_goal_get_does_not_apply_pending_session_reload(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    parent = JiuWenSwarmDeepAdapter()
    child = JiuWenSwarmDeepAdapter()
    child._is_session_scoped_adapter = True
    child._parent_session_id = "session-a"
    child._instance = MagicMock()
    goal_manager = MagicMock()
    goal_manager.peek.return_value = None
    monkeypatch.setattr(child, "_get_goal_manager", lambda: goal_manager)
    monkeypatch.setattr(child, "reload_agent_config", AsyncMock())
    monkeypatch.setattr(parent, "_schedule_idle_session_eviction", MagicMock())
    parent._session_adapters["session-a"] = child
    parent._mark_session_adapters_stale_for_reload({}, {"FREE_SEARCH_BING_ENABLED": "true"})

    result = await parent.dispatch_goal_control(action="get", session_id="session-a")

    assert result["result_type"] == "goal_control"
    goal_manager.peek.assert_called_once_with()
    child.reload_agent_config.assert_not_awaited()
    assert parent._session_adapter_versions.get("session-a", 0) == 0


@pytest.mark.asyncio
async def test_goal_get_checks_cleanup_for_permission_isolated_session(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    parent = JiuWenSwarmDeepAdapter()
    child = JiuWenSwarmDeepAdapter()
    child._is_session_scoped_adapter = True
    child._parent_session_id = "session-a"
    child._permission_state.permission_isolated = True
    child._permission_state.permission_cleanup_complete = False
    cleanup = AsyncMock()
    get_goal_manager = MagicMock()
    monkeypatch.setattr(child, "_isolate_permission_instance", cleanup)
    monkeypatch.setattr(child, "_get_goal_manager", get_goal_manager)
    parent._session_adapters["session-a"] = child

    with pytest.raises(RuntimeError, match="permission_session_cleanup_pending"):
        await parent.dispatch_goal_control(action="get", session_id="session-a")

    cleanup.assert_awaited_once()
    get_goal_manager.assert_not_called()


@pytest.mark.asyncio
async def test_lazy_reload_waits_until_running_session_settles(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    parent = JiuWenSwarmDeepAdapter()
    child = JiuWenSwarmDeepAdapter()
    child._is_session_scoped_adapter = True
    child._parent_session_id = "session-a"
    monkeypatch.setattr(child, "reload_agent_config", AsyncMock())
    parent._session_adapters["session-a"] = child
    env_delta = {"FREE_SEARCH_BING_ENABLED": "true"}
    parent._mark_session_adapters_stale_for_reload({}, env_delta)

    child._mark_session_active("session-a")
    try:
        assert await parent._get_or_create_session_adapter("session-a") is child
        child.reload_agent_config.assert_not_awaited()
        assert parent._session_adapter_versions.get("session-a", 0) == 0
    finally:
        child._unmark_session_active("session-a")

    assert await parent._get_or_create_session_adapter("session-a") is child
    child.reload_agent_config.assert_awaited_once_with(
        {}, env_delta, target_session_id="session-a", reload_scopes=None
    )
    assert parent._session_adapter_versions["session-a"] == 1


@pytest.mark.asyncio
async def test_session_admission_reservation_does_not_double_active_count():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    parent = JiuWenSwarmDeepAdapter()
    child = JiuWenSwarmDeepAdapter()
    child._is_session_scoped_adapter = True
    child._parent_session_id = "session-a"
    parent._session_adapters = {"session-a": child}

    resolved = await parent._get_or_create_session_adapter(
        "session-a",
        reserve_activity=True,
    )
    assert resolved is child
    assert child._active_session_ids.get("session-a", 0) == 0
    assert child._is_session_active("session-a") is True

    child._mark_session_active("session-a")
    try:
        assert child._active_session_ids["session-a"] == 1
        assert child._should_defer_goal_objective_history("session-a") is False
    finally:
        child._unmark_session_active("session-a")
        child._unregister_session_agent_task("session-a")

    assert child._active_session_ids.get("session-a", 0) == 0
    assert child._is_session_active("session-a") is False


@pytest.mark.asyncio
async def test_smart_admission_does_not_conflict_with_own_equipment_change(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    child = interface_deep.JiuWenSwarmDeepAdapter()
    child._is_session_scoped_adapter = True
    child._parent_session_id = "session-a"
    child._enable_auto_permission = True
    monkeypatch.setattr(interface_deep, "get_config", lambda: {})
    monkeypatch.setattr(child, "_uses_smart_permission_lifecycle", lambda config: True)
    monkeypatch.setattr(child, "_validate_auto_permission_workspace_request", MagicMock())
    monkeypatch.setattr(
        child, "_capture_permission_version", lambda: (child._permission_state.permission_epoch, {}, {})
    )
    request = AgentRequest(
        request_id="first-with-expert", channel_id="web", req_method=ReqMethod.CHAT_SEND,
        session_id="session-a", params={"agent_template_name": "hive"},
    )

    async def peer_observes_conflict():
        return child._has_conflicting_inflight_turn("session-a")

    async with child._permission_request_admission(request, {}):
        assert child._is_session_active("session-a")
        assert not child._has_conflicting_inflight_turn("session-a")
        assert await asyncio.create_task(peer_observes_conflict())
        child._mark_session_active("session-a")
        try:
            assert child._has_conflicting_inflight_turn("session-a")
        finally:
            child._unmark_session_active("session-a")

    assert not child._is_session_active("session-a")
    assert not child._has_conflicting_inflight_turn("session-a")
    assert not child._permission_admission_reservations


@pytest.mark.asyncio
async def test_deep_adapter_failed_lazy_reload_is_not_retried_immediately(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    parent = JiuWenSwarmDeepAdapter()
    parent._instance = MagicMock()
    session = FailingReloadAgent()
    parent._session_adapters = {"session-a": session}
    pending_config = {"react": {"agent_name": "main_agent"}, "browser": {"headless": True}}
    parent._mark_session_adapters_stale_for_reload(pending_config, {})

    await parent._get_or_create_session_adapter("session-a")
    await parent._get_or_create_session_adapter("session-a")

    assert len(session.reload_calls) == 1
    assert parent._session_adapter_versions.get("session-a", 0) == 0


@pytest.mark.asyncio
async def test_deep_adapter_new_session_applies_pending_reload(monkeypatch):
    """A session adapter created after a global reload must reflect the pending config.

    The new adapter is built from ``_session_instance_config`` (which may predate the
    reload), so ``_get_or_create_session_adapter`` must apply the pending
    ``config_base`` once before returning it.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_module
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    async def _async_noop(*args, **kwargs):
        return None

    parent = JiuWenSwarmDeepAdapter()
    parent._instance = MagicMock()
    # Simulate a prior global reload that left a pending config_base (version=1).
    pending_config = {"react": {"agent_name": "main_agent"}, "browser": {"headless": True}}
    parent._mark_session_adapters_stale_for_reload(pending_config, {"MODEL_NAME": "new-model"})
    pending_config["react"]["agent_name"] = "mutated_after_mark"
    assert parent._session_adapter_config_version == 1

    new_session = FakeAgent()
    new_session.create_instance = _async_noop

    with patch.object(
        interface_module.JiuWenSwarmDeepAdapter,
        "_new_session_scoped_adapter",
        MagicMock(return_value=new_session),
    ):
        adapter = await parent._get_or_create_session_adapter("session-new")

    assert adapter is new_session
    # The pending reload was applied exactly once to the freshly created adapter.
    assert len(new_session.reload_calls) == 1
    call = new_session.reload_calls[0]
    # FakeAgent packs positional args into {"args": ..., "kwargs": ...}.
    args = call.get("args", ())
    assert args[0] == {"react": {"agent_name": "main_agent"}, "browser": {"headless": True}}
    assert args[1] == {"MODEL_NAME": "new-model"}
    assert call["kwargs"]["target_session_id"] == "session-new"
    # Version is caught up so the next lookup does not reload again.
    assert parent._session_adapter_versions["session-new"] == 1


@pytest.mark.asyncio
async def test_deep_adapter_new_session_skips_reload_when_no_pending(monkeypatch):
    """Without a pending global reload, creating a new session adapter does not reload."""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_module
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    async def _async_noop(*args, **kwargs):
        return None

    parent = JiuWenSwarmDeepAdapter()
    parent._instance = MagicMock()
    # No global reload ever happened: version is 0, pending config_base is None.
    assert parent._session_adapter_config_version == 0
    assert parent._pending_session_reload_config_base is None

    new_session = FakeAgent()
    new_session.create_instance = _async_noop

    with patch.object(
        interface_module.JiuWenSwarmDeepAdapter,
        "_new_session_scoped_adapter",
        MagicMock(return_value=new_session),
    ):
        adapter = await parent._get_or_create_session_adapter("session-fresh")

    assert adapter is new_session
    assert new_session.reload_calls == []
    # No version entry is recorded at version 0 (``_reload_session_adapter_if_stale``
    # short-circuits on ``0 >= 0``); the next global reload bumps the version and the
    # missing entry (defaulting to 0) will correctly trigger a lazy reload then.
    assert "session-fresh" not in parent._session_adapter_versions


@pytest.mark.asyncio
async def test_discovery_toggle_hot_reloads_tools_and_capture_without_resetting_direct_route(monkeypatch, caplog):
    """Exercise the Host reload and real SDK registration, without model I/O."""
    from copy import deepcopy

    from openjiuwen.core.single_agent import AgentCard
    from openjiuwen.core.single_agent.rail.base import AgentRail
    from openjiuwen.harness import DeepAgent, DeepAgentConfig

    from jiuwenswarm.agents.harness.common.rails.symphony.orchestration_rail import (
        _InvokeScope,
        _SymphonyInvokeState,
    )
    from jiuwenswarm.agents.harness.common.rails.symphony.skillpack_route import (
        DirectRouteToken,
        PackRoute,
        direct_route_mode,
    )
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    class CaptureRail(AgentRail):
        pass

    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    config = {"symphony": {"orchestration": {"enabled": True, "experience": {"enabled": False}}}}
    monkeypatch.setattr(interface_deep, "get_config", lambda: deepcopy(config))
    adapter._config_base_cache = deepcopy(config)
    orchestration = adapter._build_symphony_orchestration_rail()
    adapter._symphony_orchestration_rail = orchestration
    instance = DeepAgent(AgentCard(id="skillpack-toggle-reload", name="skillpack-toggle-reload"))
    instance.configure(DeepAgentConfig(
        rails=[orchestration], auto_create_workspace=False, progressive_tool_enabled=False,
    ))
    await instance.ensure_initialized()
    adapter._instance = instance
    adapter._sync_symphony_tools_for_runtime(config)
    existing_tools = {tool.card.name: tool for tool in adapter._symphony_tools}
    assert "symphony_compose_graph" in existing_tools
    assert "skillpack_distill" not in existing_tools

    async def snapshot(candidate, _env):
        adapter._config_base_cache = deepcopy(candidate)
        adapter._config_cache = deepcopy(candidate.get("react", {}))
        return candidate

    monkeypatch.setattr(adapter, "_apply_reload_config_snapshot", snapshot)
    monkeypatch.setattr(adapter, "_create_model", lambda _: None)
    monkeypatch.setattr(adapter, "_get_current_agent_rails", lambda *_: [])
    monkeypatch.setattr(adapter, "_make_deep_agent_config", lambda **kw: DeepAgentConfig(
        rails=kw["rails"], tools=kw["tool_cards"], auto_create_workspace=False,
        progressive_tool_enabled=False,
    ))
    capture = MagicMock(side_effect=CaptureRail)
    monkeypatch.setattr(adapter, "_build_symphony_graph_evolution_rail", capture)
    for name in (
        "_cancel_skill_retrieval_build_after_reload", "_sync_skill_retrieval_prompt_rail_for_runtime",
        "_sync_tool_retrieval_prompt_rail_for_runtime", "load_user_rails", "_sync_mcp_servers_for_runtime",
        "_load_active_packages", "_load_rsi_active_harness", "_handle_memory_rail_by_config",
        "_ensure_permission_rail_live_registered", "install_session_input_guard",
        "_fan_out_reload_to_session_adapters",
    ):
        monkeypatch.setattr(adapter, name, AsyncMock())
    for name in (
        "_sync_multimodal_tools_for_runtime", "_sync_paid_search_tool_for_runtime",
        "_sync_skill_retrieval_tools_for_runtime", "_sync_tool_retrieval_tools_for_runtime",
        "_sync_active_evolution_review_agent_after_reload",
    ):
        monkeypatch.setattr(adapter, name, MagicMock())

    try:
        config["symphony"]["orchestration"]["experience"]["enabled"] = True
        assert direct_route_mode(adapter._config_base_cache) == "off"
        assert orchestration._direct_route_mode() == "confirm"
        await adapter.reload_agent_config(config, {})
        discovered_tools = {tool.card.name: tool for tool in adapter._symphony_tools}
        assert "skillpack_distill" in discovered_tools
        assert all(discovered_tools[name] is tool for name, tool in existing_tools.items())
        assert "skillpack_distill" in {card.name for card in instance.ability_manager.list()}
        first_capture = adapter._symphony_graph_evolution_rail
        assert instance.is_registered_rail(first_capture)
        assert direct_route_mode(orchestration._resolve_config_base()) == "confirm"

        token = DirectRouteToken("installed-pack", ("member-a", "member-b"), "revision-1", "explicit_picker")
        scope = _InvokeScope("toggle-session", "agent", instance.card.id)
        state = _SymphonyInvokeState(
            scope, "run installed pack", route_token="request-1", pack_route_checked=True,
            pack_route=PackRoute(token=token, root_loaded=True, member_started=True),
        )
        orchestration._active_states[scope] = state
        orchestration._active_route_states[state.route_token] = state

        await adapter.reload_agent_config(config, {})
        assert adapter._symphony_graph_evolution_rail is first_capture
        assert capture.call_count == 1
        assert adapter._symphony_orchestration_rail is orchestration
        assert orchestration._active_states[scope] is state

        config["symphony"]["orchestration"]["experience"]["enabled"] = False
        assert direct_route_mode(adapter._config_base_cache) == "confirm"
        assert orchestration._direct_route_mode() == "off"
        await adapter.reload_agent_config(config, {})
        assert adapter._symphony_graph_evolution_rail is None
        assert not instance.is_registered_rail(first_capture)
        assert "skillpack_distill" not in {tool.card.name for tool in adapter._symphony_tools}
        assert "skillpack_distill" not in {card.name for card in instance.ability_manager.list()}
        assert instance.is_registered_rail(orchestration)
        assert orchestration._active_states[scope] is state
        assert state.valid and state.pack_route.token is token and state.pack_route.member_started
        assert direct_route_mode(orchestration._resolve_config_base()) == "off"

        config["symphony"]["orchestration"]["experience"]["enabled"] = True
        await adapter.reload_agent_config(config, {})
        assert capture.call_count == 2
        assert instance.is_registered_rail(adapter._symphony_graph_evolution_rail)
        names = [card.name for card in adapter._tool_cards]
        assert names.count("skillpack_distill") == 1
        assert names.count("symphony_compose_graph") == 1

        active_capture = adapter._symphony_graph_evolution_rail
        adapter._sync_mcp_servers_for_runtime.reset_mock()
        adapter._load_active_packages.reset_mock()
        adapter.install_session_input_guard.reset_mock()

        def invalid_config(_config):
            raise ValueError("invalid Symphony config")

        monkeypatch.setattr(interface_deep, "load_symphony_config", invalid_config)
        with caplog.at_level("WARNING", logger=interface_deep.logger.name):
            await adapter.reload_agent_config(config, {})

        assert adapter._symphony_graph_evolution_rail is None
        assert not instance.is_registered_rail(active_capture)
        assert capture.call_count == 2
        assert orchestration._active_states[scope] is state
        assert state.pack_route.token is token
        adapter.install_session_input_guard.assert_awaited_once()
        adapter._sync_mcp_servers_for_runtime.assert_awaited_once()
        adapter._load_active_packages.assert_awaited_once()
        assert any("SymphonyGraphEvolutionRail config reload failed" in record.message for record in caplog.records)
    finally:
        adapter._remove_registered_tools(adapter._symphony_tools)
        for rail in list(instance.configured_rails()):
            await instance.unregister_rail(rail)
        await instance._agent_callback_manager.clear()
        if instance.react_agent is not None:
            await instance.react_agent.agent_callback_manager.clear()
        instance.ability_manager.teardown_tools()
