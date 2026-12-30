# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json

# TEST ONLY: URL literals use reserved domains or mocked loopback endpoints;
# these tests do not open sockets or contact running services.

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from jiuwenswarm.server import agent_ws_server as agent_ws_server_module
from jiuwenswarm.server.runtime.mcp import state_store as state_store_mod
from jiuwenswarm.server.runtime.mcp import registry as registry_mod
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod

from jiuwenswarm.server.management import authorization as owner_authorization
from jiuwenswarm.server.management import commands as owner_commands
from jiuwenswarm.server.handlers import mcp as owner_mcp
from jiuwenswarm.server.worker import execution_host as owner_execution_host


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(json.loads(payload))


class AgentWebSocketServerHarness(agent_ws_server_module.AgentWebSocketServer):
    async def handle_browser_runtime_restart_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.context import build_ws_request_context
        from jiuwenswarm.server.handlers.ops import handle_browser_runtime_restart

        await handle_browser_runtime_restart(
            build_ws_request_context(self, ws, request, send_lock)
        )

    async def _call_command(self, handler, ws, request, send_lock):
        from jiuwenswarm.server.context import build_ws_request_context

        await handler(build_ws_request_context(self, ws, request, send_lock))

    async def handle_command_add_dir_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_add_dir

        await self._call_command(handle_command_add_dir, ws, request, send_lock)

    async def handle_command_compact_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_compact

        await self._call_command(handle_command_compact, ws, request, send_lock)

    async def handle_command_compact_status_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_compact_status

        await self._call_command(handle_command_compact_status, ws, request, send_lock)

    async def handle_command_diff_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_diff

        await self._call_command(handle_command_diff, ws, request, send_lock)

    async def handle_command_simplify_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_simplify

        await self._call_command(handle_command_simplify, ws, request, send_lock)

    async def handle_command_model_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_model

        await self._call_command(handle_command_model, ws, request, send_lock)

    async def handle_command_mcp_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.mcp import handle_command_mcp

        await self._call_command(handle_command_mcp, ws, request, send_lock)

    async def handle_command_resume_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_resume

        await self._call_command(handle_command_resume, ws, request, send_lock)

    async def handle_command_session_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.handlers.commands import handle_command_session

        await self._call_command(handle_command_session, ws, request, send_lock)

    async def handle_permissions_config_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.context import build_ws_request_context
        from jiuwenswarm.server.handlers.permissions import handle_permissions_config

        await handle_permissions_config(
            build_ws_request_context(self, ws, request, send_lock)
        )

    def get_agent_manager_for_test(self):
        return self._agent_manager


def fake_encode_agent_response_for_wire(resp, response_id):
    return {
        "response_id": response_id,
        "payload": resp.payload,
        "ok": resp.ok,
    }


@pytest.fixture
def server():
    return AgentWebSocketServerHarness()


@pytest.fixture
def fake_ws():
    return FakeWebSocket()


@pytest.fixture(autouse=True)
def patch_wire_encoder(monkeypatch):
    monkeypatch.setattr(
        agent_ws_server_module,
        "encode_agent_response_for_wire",
        fake_encode_agent_response_for_wire,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.transports.ws_sink.encode_agent_response_for_wire",
        fake_encode_agent_response_for_wire,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("setup_exit", [0, 1])
async def test_windows_sandbox_enable_prepares_environment_before_serving(
    server, fake_ws, monkeypatch, tmp_path, setup_exit,
):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.server.sandbox import jiuwenbox_runner as runner_module

    policy = tmp_path / "Windows policy.yaml"
    policy.write_text("version: 1\n", encoding="utf-8")
    config_path = config_module.get_config_file()
    config_path.write_text(json.dumps({"sandbox": {
        "enabled": False,
        "startup_mode": "internal",
        "type": "jiuwenbox",
        "policy_file": str(policy),
        "use_random_token": True,
    }}), encoding="utf-8")
    monkeypatch.setattr(runner_module.sys, "platform", "win32")
    monkeypatch.setattr(runner_module.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(runner_module.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setenv(config_module.JIUWENBOX_API_TOKEN_ENV, "previous-test-token")
    monkeypatch.setattr(server, "_allocate_internal_jiuwenbox_port", lambda *_args: 8431)
    recreate_agent = AsyncMock()
    monkeypatch.setattr(server._agent_manager, "recreate_agent", recreate_agent)
    runner = runner_module.JiuwenBoxRunner()
    server._jiuwenbox_runner = runner
    monkeypatch.setattr(runner, "_register_atexit_once", lambda: None)
    monkeypatch.setattr(runner, "_wait_until_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "fetch_health", AsyncMock(return_value={}))
    setup = SimpleNamespace(
        returncode=setup_exit,
        communicate=AsyncMock(return_value=(b"Windows setup diagnostic", None)),
    )
    service = SimpleNamespace(returncode=None, stdout=None, stderr=None)
    spawn = AsyncMock(side_effect=[setup, service])
    monkeypatch.setattr(runner_module.asyncio, "create_subprocess_exec", spawn)

    request = AgentRequest(
        request_id="req-sandbox-enable",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_SANDBOX,
        params={"sub": "enable"},
    )
    await server._handle_command_sandbox(fake_ws, request, asyncio.Lock())

    setup_call = spawn.await_args_list[0]
    assert setup_call.args[1:] == (
        "-I", "-X", "utf8", "-m", "jiuwenbox.supervisor.win_setup", "ensure", "--policy-path", str(policy),
    )
    assert config_module.JIUWENBOX_API_TOKEN_ENV not in setup_call.kwargs["env"]
    assert fake_ws.sent[0]["ok"] is (setup_exit == 0)
    assert config_module.load_yaml_round_trip(config_path)["sandbox"]["enabled"] is (setup_exit == 0)
    if setup_exit:
        assert spawn.await_count == 1
        assert "Windows setup diagnostic" in fake_ws.sent[0]["payload"]["error"]
        recreate_agent.assert_not_awaited()
    else:
        assert spawn.await_count == 2
        service_call = spawn.await_args_list[1]
        assert "jiuwenswarm.server.sandbox.jiuwenbox_server" in service_call.args
        assert service_call.kwargs["env"]["JIUWENBOX_POLICY_PATH"] == str(policy)
        assert fake_ws.sent[0]["payload"]["jiuwenbox"]["host"] == "127.0.0.1"
        assert fake_ws.sent[0]["payload"]["jiuwenbox"]["port"] == 8431
        recreate_agent.assert_awaited_once_with("tui", immediate=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True, None])
@pytest.mark.parametrize("outcome", ["started", "windows", "start_failed", "write_failed", "external", "darwin"])
async def test_internal_jiuwenbox_bootstrap_persists_enabled(
    server,
    monkeypatch,
    tmp_path,
    enabled,
    outcome,
):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text("version: 1\n", encoding="utf-8")
    endpoint_updates = []
    runtime_updates = []
    sandbox = {
        "type": "jiuwenbox",
        "url": "http://sandbox.invalid:8321",
        "startup_mode": "external" if outcome == "external" else "internal",
    }
    if enabled is not None:
        sandbox["enabled"] = enabled

    def persist_runtime(patch):
        runtime_updates.append(patch)
        if outcome == "write_failed":
            raise OSError("test persistence failure")
        sandbox.update(patch)

    class Runner:
        def is_owned_listener(self, _host, _port):
            return False

        async def ensure_running(self, **_kwargs):
            return outcome != "start_failed"

        def get_stderr_tail(self, _lines):
            return "test startup failure"

    platform = {"darwin": "darwin", "windows": "win32"}.get(outcome, "linux")
    monkeypatch.setattr(agent_ws_server_module.sys, "platform", platform)
    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: {"sandbox": sandbox},
    )
    monkeypatch.setattr(
        owner_execution_host,
        "get_sandbox_endpoint",
        lambda: {
            "url": "http://sandbox.invalid:8321",
            "type": "jiuwenbox",
            "policy_file": "policy.yaml",
        },
    )
    monkeypatch.setattr(
        owner_execution_host,
        "resolve_sandbox_policy_path",
        lambda _path: policy_path,
    )
    monkeypatch.setattr(
        owner_execution_host,
        "update_sandbox_endpoint",
        lambda *args, **kwargs: endpoint_updates.append((args, kwargs)),
    )
    monkeypatch.setattr(
        owner_execution_host,
        "update_sandbox_runtime",
        persist_runtime,
    )
    monkeypatch.setattr(
        server,
        "_parse_sandbox_host_port",
        lambda _url: ("127.0.0.1", 8321),
    )
    bindable = MagicMock(return_value=True)
    monkeypatch.setattr(server, "_is_tcp_port_bindable", bindable)
    server._jiuwenbox_runner = Runner()

    await server._bootstrap_internal_jiuwenbox()

    should_attempt = enabled is not False and outcome not in {"external", "darwin"}
    started = should_attempt and outcome != "start_failed"
    if should_attempt:
        bindable.assert_called_once_with("127.0.0.1", 8321)
    else:
        bindable.assert_not_called()
    assert runtime_updates == ([{"enabled": True}] if started else [])
    assert endpoint_updates == ([
        (
            ("http://sandbox.invalid:8321", "jiuwenbox"),
            {
                "startup_mode": "internal",
                "policy_file": "policy.yaml",
            },
        )
    ] if started else [])

    # Verify the production provider-selection branch without registering tools
    # or opening a connection to the reserved test endpoint.
    read_config = MagicMock(return_value={"sandbox": sandbox})
    monkeypatch.setattr(interface_deep, "get_config", read_config)
    monkeypatch.setattr(interface_deep, "get_sandbox_endpoint", config_module.get_sandbox_endpoint)
    monkeypatch.setattr(interface_deep, "get_sandbox_runtime", config_module.get_sandbox_runtime)
    local = MagicMock(return_value=None)
    monkeypatch.setattr(interface_deep, "create_local_sysop_card", local)
    for smart in (False, True):
        adapter = interface_deep.JiuWenSwarmDeepAdapter()
        adapter._enable_auto_permission = smart
        remote = MagicMock(return_value=None)
        monkeypatch.setattr(adapter, "_create_sandbox_sys_operation", remote)
        monkeypatch.setattr(adapter, "_resolve_project_dir_for_sandbox", lambda: None)
        local.reset_mock()
        read_config.reset_mock()
        adapter._resolve_sys_operation()
        read_config.assert_called_once_with()
        expected_remote = enabled is True or (started and outcome != "write_failed")
        assert remote.called is expected_remote
        assert local.called is not expected_remote


@pytest.mark.asyncio
async def test_browser_runtime_restart_resets_active_agent_runtimes(
    server,
    fake_ws,
    monkeypatch,
):
    from openjiuwen.harness.tools import browser_move

    async def fake_reset_active_browser_runtimes():
        return 2

    monkeypatch.setattr(
        browser_move,
        "reset_active_browser_runtimes",
        fake_reset_active_browser_runtimes,
        raising=False,
    )
    monkeypatch.setattr(
        browser_move,
        "restart_local_browser_runtime_server",
        lambda: {"status": "restarted"},
    )
    request = AgentRequest(
        request_id="req-browser-restart",
        channel_id="web",
        req_method=ReqMethod.BROWSER_RUNTIME_RESTART,
    )

    await server.handle_browser_runtime_restart_for_test(
        fake_ws,
        request,
        asyncio.Lock(),
    )

    assert fake_ws.sent == [
        {
            "response_id": "req-browser-restart",
            "payload": {
                "result": {"status": "restarted"},
                "reset_runtimes": 2,
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_browser_runtime_restart_supports_sdk_without_runtime_reset():
    from jiuwenswarm.server.handlers.ops import _reset_active_browser_runtimes_if_available

    reset_runtimes = await _reset_active_browser_runtimes_if_available(SimpleNamespace())

    assert reset_runtimes == 0


@pytest.mark.asyncio
async def test_browser_runtime_restart_uses_identity_scoped_sdk_reset():
    calls = []

    async def reset_managed_browser_runtime(**kwargs):
        calls.append(kwargs)
        return 1

    from jiuwenswarm.server.handlers.ops import _reset_requested_browser_runtime_if_available

    reset_runtimes = await _reset_requested_browser_runtime_if_available(
        SimpleNamespace(
            reset_managed_browser_runtime=reset_managed_browser_runtime,
        ),
        {
            "browser_key": "",
            "profile_name": "jiuwenclaw",
            "display_mode": "headed",
            "browser_binary": "C:\\Chrome\\chrome.exe",
        },
    )

    assert reset_runtimes == 1
    assert calls == [
        {
            "browser_key": "",
            "profile_name": "jiuwenclaw",
            "display_mode": "headed",
            "browser_binary": "C:\\Chrome\\chrome.exe",
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("smart", [False, True])
async def test_handle_command_add_dir_returns_path_and_remember(
    server, fake_ws, monkeypatch, smart
):
    monkeypatch.setattr(server.get_agent_manager(), "has_smart_permission_lifecycle", lambda _: smart)
    persist_stub = {
        "ok": True,
        "normalized": "/tmp/demo",
        "path_pattern": "re:^/tmp/demo(?:$|/)",
        "shell_pattern": "re:.*/tmp/demo.*",
        "tiered_overrides": True,
    }
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist.persist_cli_trusted_directory",
        lambda _raw: persist_stub,
    )
    reload_notify = MagicMock()
    monkeypatch.setattr(
        server.get_agent_manager(),
        "schedule_permissions_reload",
        reload_notify,
    )
    request = AgentRequest(
        request_id="req-add-dir",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_ADD_DIR,
        params={"path": "/tmp/demo", "remember": True},
    )

    await server.handle_command_add_dir_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-add-dir",
            "payload": {
                "path": "/tmp/demo",
                "remember": True,
                "persist": persist_stub,
            },
            "ok": True,
        }
    ]
    assert reload_notify.call_args_list == ([call()] if smart else [])


@pytest.mark.asyncio
async def test_handle_command_add_dir_reports_reload_schedule_failure(
    server, fake_ws, monkeypatch
):
    monkeypatch.setattr(server.get_agent_manager(), "has_smart_permission_lifecycle", lambda _: True)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist.persist_cli_trusted_directory",
        lambda _raw: {"ok": True, "normalized": "/tmp/demo"},
    )
    monkeypatch.setattr(
        server.get_agent_manager(),
        "schedule_permissions_reload",
        MagicMock(side_effect=RuntimeError("scheduler unavailable")),
    )
    request = AgentRequest(
        request_id="req-add-dir-schedule-failed",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_ADD_DIR,
        params={"path": "/tmp/demo"},
    )

    await server.handle_command_add_dir_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-add-dir-schedule-failed",
            "payload": {
                "error": "scheduler unavailable",
                "code": "SESSION_CREATE_FAILED",
            },
            "ok": False,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_add_dir_sends_no_target_dirty_signal_without_waiting(
    server, fake_ws, monkeypatch
):
    persist_stub = {
        "ok": True,
        "normalized": "/tmp/demo",
    }
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist.persist_cli_trusted_directory",
        lambda _raw: persist_stub,
    )
    reload_started = asyncio.Event()
    reload_release = asyncio.Event()
    reload_calls = []

    async def _blocking_reload(_config, **kwargs):
        reload_calls.append(kwargs)
        reload_started.set()
        await reload_release.wait()

    manager = server.get_agent_manager()
    manager.agents = {"tui": {"agent": SimpleNamespace(
        has_smart_permission_lifecycle=lambda _: True,
        reload_permissions_config=_blocking_reload,
    )}}
    full_reload = AsyncMock(side_effect=AssertionError("add-dir must not dirty ordinary owners"))
    monkeypatch.setattr(manager, "reload_agents_config", full_reload)
    request = AgentRequest(
        request_id="req-add-dir-no-reload-wait",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_ADD_DIR,
        params={"path": "/tmp/demo", "remember": True},
    )

    await asyncio.wait_for(
        server.handle_command_add_dir_for_test(fake_ws, request, asyncio.Lock()),
        timeout=0.5,
    )

    await asyncio.wait_for(reload_started.wait(), timeout=0.5)
    assert reload_calls == [
        {"include_legacy": False},
    ]
    assert fake_ws.sent == [
        {
            "response_id": "req-add-dir-no-reload-wait",
            "payload": {
                "path": "/tmp/demo",
                "remember": True,
                "persist": persist_stub,
            },
            "ok": True,
        }
    ]
    reload_release.set()
    await manager.wait_for_permissions_ready()
    full_reload.assert_not_awaited()


@pytest.mark.asyncio
async def test_handle_command_compact_keeps_original_path_while_extension_is_deferred(server, fake_ws, monkeypatch):
    request = AgentRequest(
        request_id="req-compact",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"instructions": "focus on architecture"},
    )
    captured = {}

    class MockAgent:
        async def ensure_instance(self):
            # /compact 同 /btw：server 会先 ensure_instance 懒构建根 DeepAgent。
            return None
        async def compress_context(self, session_id, *, return_state=False, processor_types=None, request=None):
            captured["processor_types"] = processor_types
            return {
                "result": "compressed",
                "stats": {
                    "raw_total_tokens": 1000,
                    "total_tokens": 300,
                },
            }

    mock_agent = MockAgent()

    async def mock_get_agent(channel_id, mode, project_dir=None, sub_mode=None, request=None):
        return mock_agent

    async def mock_send_push(msg):
        pass

    monkeypatch.setattr(
        server.get_agent_manager_for_test(),
        "get_agent",
        mock_get_agent,
    )
    monkeypatch.setattr(
        server,
        "send_push",
        mock_send_push,
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-compact",
            "payload": {
                "result": "compressed",
                "stats": {
                    "raw_total_tokens": 1000,
                    "total_tokens": 300,
                },
            },
            "ok": True,
        }
    ]
    assert captured["processor_types"] == [
        "MessageSummaryOffloader",
        "RoundLevelCompressor",
    ]


@pytest.mark.parametrize("use_dispatch_handler", [True, False])
@pytest.mark.asyncio
async def test_handle_command_compact_forwards_request_to_cold_started_agent(
    server, fake_ws, monkeypatch, use_dispatch_handler,
):
    request = AgentRequest(
        request_id="req-compact-cold",
        channel_id="web",
        session_id="session-compact-cold",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "agent"},
    )
    captured: dict = {}

    class MockAgent:
        ensure_instance = AsyncMock(side_effect=AssertionError("/compact must not build the root DeepAgent"))

        async def compress_context(self, session_id, *, return_state=False, processor_types=None, request=None):
            captured["compress_request"] = request
            return {"result": "noop", "stats": None}

    mock_agent = MockAgent()

    async def mock_get_agent(**kwargs):
        captured["get_agent"] = kwargs
        return mock_agent

    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: None)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent", mock_get_agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    handler = server.handle_command_compact_for_test if use_dispatch_handler else server._handle_command_compact

    await handler(fake_ws, request, asyncio.Lock())

    assert captured["get_agent"]["request"] is request
    assert captured["compress_request"] is request
    assert fake_ws.sent[-1]["ok"] is True


@pytest.mark.asyncio
async def test_handle_command_compact_pushes_current_compression_state_event(server, fake_ws, monkeypatch):
    request = AgentRequest(
        request_id="req-compact",
        channel_id="tui",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "agent.plan"},
    )

    class MockAgent:
        async def ensure_instance(self):
            # /compact 同 /btw：server 会先 ensure_instance 懒构建根 DeepAgent。
            return None
        async def compress_context(self, session_id, *, return_state=False, processor_types=None, request=None):
            return {
                "result": "compressed",
                "stats": {
                    "raw_total_tokens": 1000,
                    "total_tokens": 300,
                },
                "state": {
                    "status": "completed",
                    "phase": "active_compress",
                    "compact_summary": "manual compact summary",
                },
                "compact_summary": "manual compact summary",
            }

    pushed = []

    async def mock_get_agent(channel_id, mode, project_dir=None, sub_mode=None, request=None):
        return MockAgent()

    async def mock_send_push(msg):
        pushed.append(msg)

    monkeypatch.setattr(
        server.get_agent_manager_for_test(),
        "get_agent",
        mock_get_agent,
    )
    monkeypatch.setattr(server, "send_push", mock_send_push)

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    compression_state_pushes = [
        item for item in pushed
        if item.get("payload", {}).get("event_type") == "context.compression_state"
    ]
    assert len(compression_state_pushes) == 1
    assert compression_state_pushes[0]["session_id"] == "session-1"
    assert compression_state_pushes[0]["payload"]["compact_summary"] == "manual compact summary"


@pytest.mark.parametrize("use_dispatch_handler", [True, False])
@pytest.mark.parametrize("has_core_stats", [False, True])
@pytest.mark.asyncio
async def test_handle_command_compact_records_success_without_token_stats(
    server, fake_ws, monkeypatch, use_dispatch_handler, has_core_stats,
):
    from jiuwenswarm.server.runtime.session import session_history

    session_id = f"compact-no-stats-{use_dispatch_handler}-{has_core_stats}"
    request = AgentRequest(
        request_id="compact-without-stats", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )
    core_stats = {"before": {"tokens": 1000}, "after": {"tokens": 300}, "saved": {"tokens": 700}}
    agent = SimpleNamespace(
        ensure_instance=AsyncMock(),
        compress_context=AsyncMock(return_value={
            "result": "compressed",
            "stats": None,
            "summary": "saved summary",
            "state": core_stats if has_core_stats else {},
        }),
    )
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    pushed = AsyncMock()
    monkeypatch.setattr(server, "send_push", pushed)
    handler = server.handle_command_compact_for_test if use_dispatch_handler else server._handle_command_compact

    await handler(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent[-1]["ok"] is True
    assert fake_ws.sent[-1]["payload"] == {
        "result": "compressed", "stats": None, "summary": "saved summary", "compact_summary": "saved summary",
    }
    session_history.flush_history_writes()
    assert session_history.get_read_history_path(session_id).is_file()
    records = session_history.read_session_history_records(session_id)
    assert [record["event_type"] for record in records] == [
        "context.compact_boundary", "context.compact_summary",
    ]
    assert records[1]["content"] == "saved summary"
    assert records[1]["compact_metadata"] == {"trigger": "manual"}
    pushed.assert_awaited_once()
    payload = pushed.await_args.args[0]["payload"]
    assert payload["status"] == "completed"
    assert payload["compact_summary"] == "saved summary"
    assert payload["summary"] == "✓ Context compacted"
    assert {name: payload[name] for name in core_stats if name in payload} == (
        core_stats if has_core_stats else {}
    )


@pytest.mark.asyncio
async def test_handle_command_compact_pushes_and_persists_usage_event(server, fake_ws, monkeypatch):
    request = AgentRequest(
        request_id="req-compact-usage",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "agent"},
    )

    usage_payload = {
        "event_type": "context.usage",
        "schema_version": "context-usage.v1",
        "phase": "post_compact",
        "request_id": "req-compact-usage",
        "product_session_id": "session-1",
        "role": None,
        "depth": 0,
        "team_id": None,
        "member_name": None,
        "context_window": {
            "limit_tokens": 1_000,
            "input_tokens": 300,
            "occupancy_rate": 0.3,
        },
        "parts": {
            "system_prompt": {
                "category": "system_prompt",
                "tokens": 100,
                "percentage_of_window": 0.1,
            },
            "skills": {"category": "skills", "tokens": 0, "percentage_of_window": 0.0},
            "tools": {"category": "tools", "tokens": 50, "percentage_of_window": 0.05},
            "messages": {"category": "messages", "tokens": 150, "percentage_of_window": 0.15},
        },
        "session_kv_cache_hit_rate": None,
    }

    class MockAgent:
        async def ensure_instance(self):
            return None

        async def compress_context(self, session_id, *, return_state=False, processor_types=None, request=None):
            return {
                "result": "compressed",
                "stats": {"raw_total_tokens": 1_000, "total_tokens": 300},
            }

        async def get_context_usage_event(self, session_id, *, request_id):
            assert session_id == "session-1"
            assert request_id == "req-compact-usage"
            return usage_payload

    pushed = []
    persisted = []

    async def mock_get_agent(channel_id, mode, project_dir=None, sub_mode=None, request=None):
        return MockAgent()

    async def mock_send_push(msg):
        pushed.append(msg)

    monkeypatch.setattr(
        server.get_agent_manager_for_test(),
        "get_agent",
        mock_get_agent,
    )
    monkeypatch.setattr(server, "send_push", mock_send_push)
    monkeypatch.setattr(
        "jiuwenswarm.server.handlers.commands.append_history_record",
        lambda **kwargs: persisted.append(kwargs),
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    usage_pushes = [
        item for item in pushed
        if item.get("payload", {}).get("event_type") == "context.usage"
    ]
    assert usage_pushes == [{
        "channel_id": "web",
        "session_id": "session-1",
        "payload": usage_payload,
    }]
    assert len(persisted) == 1
    record = persisted[0]
    assert record["session_id"] == "session-1"
    assert record["request_id"] == "req-compact-usage"
    assert record["channel_id"] == "web"
    assert record["role"] == "assistant"
    assert record["event_type"] == "context.usage"
    assert record["content"] == ""
    assert isinstance(record["timestamp"], float)
    assert record["extra"] == {
        key: value for key, value in usage_payload.items() if key != "event_type"
    }
    assert record["mode"] == "agent"


@pytest.mark.asyncio
async def test_handle_command_compact_attributes_team_work_to_live_leader(server, fake_ws, monkeypatch):
    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability
    from jiuwenswarm.agents.harness import team as team_package

    request = AgentRequest(
        request_id="req-team-compact",
        channel_id="web",
        session_id="session-team",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "team.work.normal"},
    )

    class MockAgent:
        async def ensure_instance(self):
            return None

        async def compress_context(self, session_id, *, return_state=False, processor_types=None, request=None):
            return {"result": "noop", "stats": None}
    subject = SimpleNamespace(
        subject_id="team-member:session-team:demo:leader",
        display_name="Leader",
        kind="team_leader",
        parent_subject_id="",
        session_id="session-team",
    )
    leader = SimpleNamespace(observability_execution_subject=lambda session_id: subject)
    team_manager = SimpleNamespace(get_team_agent=lambda session_id: leader)
    captured = {}

    monkeypatch.setattr(
        server.get_agent_manager_for_test(),
        "get_agent_for_session_nowait",
        lambda channel_id, session_id: MockAgent(),
    )
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: team_manager)
    monkeypatch.setattr(agent_observability, "sync_agent_observability", lambda: None)
    monkeypatch.setattr(
        harness_observability,
        "open_agent_run_span",
        lambda **kwargs: captured.update(kwargs) or SimpleNamespace(),
    )
    monkeypatch.setattr(harness_observability, "close_agent_run_span", lambda *args, **kwargs: None)

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    assert captured["execution_subject"] is subject
    assert captured["mode"] == "team.work.normal"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_mode", "expected_trajectory_mode"),
    [
        ("agent", "agent.work.normal"),
        ("agent.plan", "agent.work.plan"),
        ("agent.work.normal", "agent.work.normal"),
    ],
)
async def test_handle_command_compact_opens_run_span_with_canonical_mode(
    server,
    fake_ws,
    monkeypatch,
    request_mode,
    expected_trajectory_mode,
):
    # The trajectory store only serves traces stamped with a canonical mode;
    # a legacy ``agent`` on the manual /compact run span hid the whole
    # compaction trace from the viewer.
    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability

    request = AgentRequest(
        request_id="req-compact-mode",
        channel_id="web",
        session_id="session-compact-mode",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": request_mode},
    )

    class MockAgent:
        async def ensure_instance(self):
            return None

        async def compress_context(self, session_id, *, return_state=False, request=None):
            return {"result": "noop", "stats": None}
    captured = {}

    monkeypatch.setattr(
        server.get_agent_manager_for_test(),
        "get_agent_for_session_nowait",
        lambda channel_id, session_id: MockAgent(),
    )
    monkeypatch.setattr(agent_observability, "sync_agent_observability", lambda: None)
    monkeypatch.setattr(
        harness_observability,
        "open_agent_run_span",
        lambda **kwargs: captured.update(kwargs) or SimpleNamespace(),
    )
    monkeypatch.setattr(harness_observability, "close_agent_run_span", lambda *args, **kwargs: None)

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    assert captured["mode"] == expected_trajectory_mode
    # A manual compaction runs outside every turn and names none; the viewer
    # shows it between the turns it happened between.
    assert "turn_id" not in captured
    assert "turn_number" not in captured


@pytest.mark.asyncio
async def test_handle_command_diff_returns_summary_payload(server, fake_ws):
    request = AgentRequest(
        request_id="req-diff",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_DIFF,
        params={},
    )

    await server.handle_command_diff_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-diff",
            "payload": {
                "type": "list",
                "turns": [],
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_diff_includes_session_extra_history_roots(
    server, fake_ws, monkeypatch
):
    captured = {}

    class FakeDiffService:
        def get_turn_diffs(self, session_id, project_dir, **kwargs):
            captured["turns"] = {
                "session_id": session_id,
                "project_dir": project_dir,
                "kwargs": kwargs,
            }
            return []

        def get_git_diff(self, project_dir):
            captured["git_diff_project_dir"] = project_dir
            return None

    monkeypatch.setattr(
        "jiuwenswarm.server.utils.diff_service.get_diff_service",
        lambda: FakeDiffService(),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.git_diff_status.get_session_extra_history_roots",
        lambda session_id: [f"/history/{session_id}/worktrees"],
    )
    request = AgentRequest(
        request_id="req-diff-extra-roots",
        channel_id="tui",
        session_id="sess-1",
        req_method=ReqMethod.COMMAND_DIFF,
        params={"project_dir": "/repo"},
    )

    await server.handle_command_diff_for_test(fake_ws, request, asyncio.Lock())

    assert captured["turns"] == {
        "session_id": "sess-1",
        "project_dir": "/repo",
        "kwargs": {
            "extra_history_roots": ["/history/sess-1/worktrees"],
        },
    }
    assert captured["git_diff_project_dir"] == "/repo"
    assert fake_ws.sent == [
        {
            "response_id": "req-diff-extra-roots",
            "payload": {
                "type": "list",
                "turns": [],
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_simplify_returns_prompt(server, fake_ws):
    """ /simplify 无 target 时返回包含三阶段审查结构的 prompt。"""
    request = AgentRequest(
        request_id="req-simplify",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_SIMPLIFY,
        params={},
    )

    await server.handle_command_simplify_for_test(fake_ws, request, asyncio.Lock())

    assert len(fake_ws.sent) == 1
    msg = fake_ws.sent[0]
    assert msg["response_id"] == "req-simplify"
    assert msg["ok"] is True
    prompt = msg["payload"]["prompt"]
    # prompt should contain three-phase structure keywords (English)
    assert "Phase 1" in prompt
    assert "Phase 2" in prompt
    assert "Phase 3" in prompt
    # All three review dimensions should be present
    assert "Code Reuse Review" in prompt
    assert "Code Quality Review" in prompt
    assert "Efficiency Review" in prompt
    # Parallel sub-agent review should be optional, not mandatory
    assert "task_tool" in prompt or "Agent tool" in prompt
    assert "perform all three reviews yourself directly" in prompt
    # No Additional Focus section when no target is given
    assert "Additional Focus" not in prompt
    # Security is explicitly out of scope — must point to /security-review
    assert "security" in prompt.lower()
    assert "/security-review" in prompt


@pytest.mark.asyncio
async def test_handle_command_simplify_with_target_appends_focus(server, fake_ws):
    """/simplify 带 target 时将关注点追加到 prompt 末尾。"""
    request = AgentRequest(
        request_id="req-simplify-target",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_SIMPLIFY,
        params={"target": "src/auth/ 模块的错误处理"},
    )

    await server.handle_command_simplify_for_test(fake_ws, request, asyncio.Lock())

    msg = fake_ws.sent[0]
    assert msg["ok"] is True
    prompt = msg["payload"]["prompt"]
    assert "Additional Focus" in prompt
    assert "src/auth/ 模块的错误处理" in prompt


@pytest.mark.asyncio
async def test_handle_command_model_no_action_shows_current(
    server, fake_ws, monkeypatch
):
    """No action → returns current model from os.environ and available list."""
    monkeypatch.setenv("MODEL_NAME", "test-model")
    request = AgentRequest(
        request_id="req-model",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MODEL,
        params={},
    )

    await server.handle_command_model_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-model",
            "payload": {
                "current": "test-model",
                "available": ["default-model"],
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_model_add_model(server, fake_ws):
    """action=add_model → returns model_added confirmation."""
    request = AgentRequest(
        request_id="req-add",
        channel_id="cli",
        req_method=ReqMethod.COMMAND_MODEL,
        params={"action": "add_model", "target": "my-model", "config": {}},
    )

    await server.handle_command_model_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-add",
            "payload": {"type": "model_added", "name": "my-model"},
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_list(server, fake_ws, monkeypatch):
    monkeypatch.setattr(
        owner_mcp,
        "get_mcp_servers",
        lambda: [{"name": "demo", "transport": "stdio", "enabled": True, "env": {"TOKEN": "abc"}}],
    )
    request = AgentRequest(
        request_id="req-mcp-list",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "list"},
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-list",
            "payload": {
                "type": "list",
                "items": [{"name": "demo", "transport": "stdio", "enabled": True, "env": {"TOKEN": "***"}}],
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_add_triggers_reload(server, fake_ws, monkeypatch):
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (payload, True),
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    # Mock pre-check so it does not attempt a real MCP connection.
    async def _pre_check_ok(_payload):
        return True, "pre-check ok"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_server", _pre_check_ok)

    # Mock the live-connect probe: success → record is flipped to connected
    # and reload runs (this is the path that was missing before the fix; an
    # unreachable MCP would otherwise be persisted as "connected").
    state_flips = []

    async def _probe_ok(_name):
        return True, ""

    monkeypatch.setattr(server.get_agent_manager(), "probe_mcp_live_connection", _probe_ok)

    def _set_state(name, *, state):
        state_flips.append((name, state))

    monkeypatch.setattr(state_store_mod, "set_mcp_state", _set_state)

    called = {"reload": 0}

    async def _reload(_config, _env):
        called["reload"] += 1

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)
    request = AgentRequest(
        request_id="req-mcp-add",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "demo",
            "transport": "stdio",
            "command": "python",
            "args": ["server.py"],
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert called["reload"] == 1
    assert state_flips == [("demo", "connected")], "probe success must flip to connected"
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-add",
            "payload": {"type": "added", "name": "demo", "applied": True},
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_add_probe_fails_rolls_back(server, fake_ws, monkeypatch):
    """add with a failing live-probe must roll back to "registered" and NOT
    reload — an unreachable MCP must never be persisted as "connected"."""
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (payload, True),
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    async def _pre_check_ok(_payload):
        return True, "pre-check ok"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_server", _pre_check_ok)

    async def _probe_fail(_name):
        return False, "stdio spawn failed: handshake timeout"

    monkeypatch.setattr(server.get_agent_manager(), "probe_mcp_live_connection", _probe_fail)

    rolled_back = {"name": None}

    def _rollback(name, **_kwargs):
        rolled_back["name"] = name

    monkeypatch.setattr(registry_mod, "rollback_failed_connect", _rollback)

    called = {"reload": 0}

    async def _reload(_config, _env):
        called["reload"] += 1

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)
    request = AgentRequest(
        request_id="req-mcp-add-fail",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "demo",
            "transport": "stdio",
            "command": "python",
            "args": ["server.py"],
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert rolled_back["name"] == "demo", "probe failure must roll back the record"
    assert called["reload"] == 0, "reload must not run when probe fails"
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-add-fail",
            "payload": {
                "type": "add_failed",
                "name": "demo",
                "error": "Connect timed out; check the server",
                "code": "MCP_CONNECT_TIMEOUT",
            },
            "ok": False,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_add_unchanged_skips_probe(server, fake_ws, monkeypatch):
    """Re-adding an identical MCP (config unchanged) must NOT downgrade it to
    "connecting" or run the live probe — the record keeps "connected" and no
    reload/probe runs."""
    monkeypatch.setattr(
        owner_mcp,
        "get_mcp_server_config",
        # old_item carries internal fields (server_id_scope) that
        # _normalize_mcp_payload never emits — the diff must strip them,
        # else a state.json MCP always looks "changed" and gets probed.
        lambda name: {
            "name": name, "enabled": True, "transport": "sse",
            "url": "http://127.0.0.1:9000/sse",
            "server_id_scope": "mcp:demo",
        },
    )
    upsert_calls = []

    def _upsert(payload, *, state="connected"):
        upsert_calls.append((payload.get("name"), state))
        return payload, False

    monkeypatch.setattr(owner_mcp, "upsert_mcp_server", _upsert)
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    # Bypass the real HTTP pre-check so the unchanged-re-add path is reached.
    async def _pre_check_ok(_payload):
        return True, "pre-check ok"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_http_auth", _pre_check_ok)

    probe_called = {"n": 0}

    async def _probe(_name):
        probe_called["n"] += 1
        return True, ""

    monkeypatch.setattr(server.get_agent_manager(), "probe_mcp_live_connection", _probe)
    monkeypatch.setattr(
        server.get_agent_manager(), "reload_agents_config", lambda _c, _e: None
    )
    request = AgentRequest(
        request_id="req-mcp-add-unchanged",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "demo",
            "transport": "sse",
            "url": "http://127.0.0.1:9000/sse",
            "enabled": True,
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert upsert_calls == [("demo", "connected")], "unchanged re-add must persist connected, not connecting"
    assert probe_called["n"] == 0, "unchanged re-add must not run the live probe"
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-add-unchanged",
            "payload": {"type": "updated", "name": "demo", "applied": True},
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_update_config_yaml_skips_probe(server, fake_ws, monkeypatch):
    """A config.yaml legacy-stock MCP has no connection_state, so the probe
    (and its state.json-only rollback) must be skipped — else a probe failure
    rolls back to nothing and leaves the broken config.yaml entry in place."""
    monkeypatch.setattr(
        owner_mcp,
        "get_mcp_server_config",
        lambda name: {"name": name, "enabled": True, "transport": "sse", "url": "http://old:9000/sse"},
    )
    # Pretend the MCP is legacy stock living in config.yaml.
    monkeypatch.setattr(
        owner_mcp,
        "get_config_yaml_mcp_servers",
        lambda: [{"name": "demo", "enabled": True, "transport": "sse", "url": "http://old:9000/sse"}],
    )
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (payload, False),
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    async def _pre_check_ok(_payload):
        return True, "pre-check ok"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_http_auth", _pre_check_ok)

    probe_called = {"n": 0}

    async def _probe(_name):
        probe_called["n"] += 1
        return True, ""

    monkeypatch.setattr(server.get_agent_manager(), "probe_mcp_live_connection", _probe)

    async def _reload(_config, _env):
        return None

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)
    request = AgentRequest(
        request_id="req-mcp-update-yaml",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "update", "name": "demo", "url": "http://new:9000/sse"},
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert probe_called["n"] == 0, "config.yaml legacy stock must skip the live probe"
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-update-yaml",
            "payload": {
                "type": "updated",
                "name": "demo",
                "applied": True,
                "item": {"name": "demo", "enabled": True, "transport": "sse", "url": "http://new:9000/sse"},
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_enable_not_found(server, fake_ws, monkeypatch):
    def _raise_not_found(_name, _enabled):
        raise KeyError("MCP server 'demo' not found")

    monkeypatch.setattr(owner_mcp, "set_mcp_server_enabled", _raise_not_found)
    request = AgentRequest(
        request_id="req-mcp-enable",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "enable", "name": "demo"},
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-enable",
            "payload": {"error": "\"MCP server 'demo' not found\"", "code": "MCP_NOT_FOUND"},
            "ok": False,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_remove(server, fake_ws, monkeypatch):
    monkeypatch.setattr(
        owner_mcp,
        "remove_mcp_server",
        lambda name: {"name": name, "enabled": True, "transport": "sse", "url": "http://127.0.0.1:9000/sse"},
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    async def _reload(_config, _env):
        return None

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)
    request = AgentRequest(
        request_id="req-mcp-remove",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "remove", "name": "demo"},
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-remove",
            "payload": {
                "type": "removed",
                "name": "demo",
                "applied": True,
                "item": {"name": "demo", "enabled": True, "transport": "sse", "url": "http://127.0.0.1:9000/sse"},
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_update(server, fake_ws, monkeypatch):
    monkeypatch.setattr(
        owner_mcp,
        "get_mcp_server_config",
        lambda name: {"name": name, "enabled": True, "transport": "sse", "url": "http://127.0.0.1:9000/sse"},
    )
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (payload, False),
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    # update branch also runs the live-connect probe before flipping to
    # connected — mock it as success so reload runs and "updated" is returned.
    async def _probe_ok(_name):
        return True, ""

    monkeypatch.setattr(server.get_agent_manager(), "probe_mcp_live_connection", _probe_ok)
    monkeypatch.setattr(state_store_mod, "set_mcp_state", lambda name, *, state: None)

    async def _reload(_config, _env):
        return None

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)
    request = AgentRequest(
        request_id="req-mcp-update",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "update", "name": "demo", "enabled": False, "url": "http://127.0.0.1:9010/sse"},
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-update",
            "payload": {
                "type": "updated",
                "name": "demo",
                "applied": True,
                "item": {
                    "name": "demo",
                    "enabled": False,
                    "transport": "sse",
                    "url": "http://127.0.0.1:9010/sse",
                },
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_add_http_auth_rejected(server, fake_ws, monkeypatch):
    """HTTP add with rejected auth (401) must not persist config.yaml."""
    upsert_calls = []
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (upsert_calls.append(payload), (payload, True))[1],
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    async def _pre_check_fail(_payload):
        return False, "github (streamable-http) pre-check failed: auth rejected (HTTP 401)"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_http_auth", _pre_check_fail)

    called = {"reload": 0}

    async def _reload(_config, _env):
        called["reload"] += 1

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)
    request = AgentRequest(
        request_id="req-mcp-add-http-401",
        channel_id="web",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "github",
            "transport": "streamable-http",
            "url": "https://api.githubcopilot.com/mcp",
            "headers": {"Authorization": "Bearer bad_token"},
            "timeout_s": 30,
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert upsert_calls == [], "config.yaml must not be written when pre-check fails"
    assert called["reload"] == 0, "reload must not run when pre-check fails"
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-add-http-401",
            "payload": {
                "type": "add_failed",
                "name": "github",
                "error": "github (streamable-http) pre-check failed: auth rejected (HTTP 401)",
            },
            "ok": False,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_add_http_timeout(server, fake_ws, monkeypatch):
    """HTTP add against a non-responding server must not persist config.yaml."""
    upsert_calls = []
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (upsert_calls.append(payload), (payload, True))[1],
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    async def _pre_check_timeout(_payload):
        return False, "stuck (streamable-http) pre-check failed: timed out after 10s (server not responding): TimeoutException"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_http_auth", _pre_check_timeout)

    monkeypatch.setattr(
        server.get_agent_manager(), "reload_agents_config", lambda _c, _e: None
    )
    request = AgentRequest(
        request_id="req-mcp-add-http-timeout",
        channel_id="web",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "stuck",
            "transport": "http",
            "url": "http://10.255.255.1/mcp",
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert upsert_calls == []
    assert fake_ws.sent[0]["ok"] is False
    assert "timed out" in fake_ws.sent[0]["payload"]["error"]


@pytest.mark.asyncio
async def test_handle_command_mcp_add_http_passed(server, fake_ws, monkeypatch):
    """HTTP add that passes pre-check persists config and triggers reload."""
    upsert_calls = []
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (upsert_calls.append(payload), (payload, True))[1],
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    async def _pre_check_ok(_payload):
        return True, "github (streamable-http) pre-check passed (http 200)"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_http_auth", _pre_check_ok)

    # pre-check passes → add branch runs the live probe before flipping to
    # connected; mock probe success so reload runs and "added" is returned.
    async def _probe_ok(_name):
        return True, ""

    monkeypatch.setattr(server.get_agent_manager(), "probe_mcp_live_connection", _probe_ok)
    monkeypatch.setattr(state_store_mod, "set_mcp_state", lambda name, *, state: None)

    called = {"reload": 0}

    async def _reload(_config, _env):
        called["reload"] += 1

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)
    request = AgentRequest(
        request_id="req-mcp-add-http-ok",
        channel_id="web",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "github",
            "transport": "streamable-http",
            "url": "https://api.githubcopilot.com/mcp",
            "headers": {"Authorization": "Bearer good_token"},
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert len(upsert_calls) == 1, "config.yaml must be written when pre-check passes"
    assert called["reload"] == 1
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-add-http-ok",
            "payload": {"type": "added", "name": "github", "applied": True},
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_add_stdio_command_not_found(server, fake_ws, monkeypatch):
    """stdio add with a non-existent command must be rejected at config time."""
    upsert_calls = []
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (upsert_calls.append(payload), (payload, True))[1],
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    # Do NOT mock _pre_check_mcp_server — exercise the real static check
    # (shutil.which returns None for a clearly-bogus command).
    monkeypatch.setattr(
        server.get_agent_manager(), "reload_agents_config", lambda _c, _e: None
    )
    request = AgentRequest(
        request_id="req-mcp-add-stdio-badcmd",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "broken",
            "transport": "stdio",
            "command": "nonexistent_cmd_xyz_jws",
            "args": [],
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert upsert_calls == [], "config.yaml must not be written when command is missing"
    assert fake_ws.sent[0]["ok"] is False
    assert fake_ws.sent[0]["payload"]["type"] == "add_failed"
    assert "command not found" in fake_ws.sent[0]["payload"]["error"]


@pytest.mark.asyncio
async def test_handle_command_mcp_update_http_auth_rejected(server, fake_ws, monkeypatch):
    """HTTP update with rejected auth (401) must not overwrite config.yaml."""
    monkeypatch.setattr(
        owner_mcp,
        "get_mcp_server_config",
        lambda name: {
            "name": name,
            "enabled": True,
            "transport": "streamable-http",
            "url": "https://api.githubcopilot.com/mcp",
            "headers": {"Authorization": "Bearer old_token"},
        },
    )
    upsert_calls = []
    monkeypatch.setattr(
        owner_mcp,
        "upsert_mcp_server",
        lambda payload, **kw: (upsert_calls.append(payload), (payload, False))[1],
    )
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": []}})

    async def _pre_check_fail(_payload):
        return False, "github (streamable-http) pre-check failed: auth rejected (HTTP 401)"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_http_auth", _pre_check_fail)

    monkeypatch.setattr(
        server.get_agent_manager(), "reload_agents_config", lambda _c, _e: None
    )
    request = AgentRequest(
        request_id="req-mcp-update-http-401",
        channel_id="web",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "update",
            "name": "github",
            "headers": {"Authorization": "Bearer bad_token"},
        },
    )

    await server.handle_command_mcp_for_test(fake_ws, request, asyncio.Lock())
    assert upsert_calls == [], "config.yaml must not be overwritten when pre-check fails"
    assert fake_ws.sent == [
        {
            "response_id": "req-mcp-update-http-401",
            "payload": {
                "type": "update_failed",
                "name": "github",
                "error": "github (streamable-http) pre-check failed: auth rejected (HTTP 401)",
            },
            "ok": False,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_mcp_minimal_flow_add_list_disable(server, fake_ws, monkeypatch):
    state = {"servers": []}

    def _upsert(payload, **kw):
        state["servers"] = [item for item in state["servers"] if item.get("name") != payload.get("name")]
        state["servers"].append(dict(payload))
        return payload, True

    def _get_servers():
        return [dict(item) for item in state["servers"]]

    def _set_enabled(name, enabled):
        for item in state["servers"]:
            if item.get("name") == name:
                item["enabled"] = bool(enabled)
                return dict(item)
        raise KeyError(f"MCP server '{name}' not found")

    monkeypatch.setattr(owner_mcp, "upsert_mcp_server", _upsert)
    monkeypatch.setattr(owner_mcp, "get_mcp_servers", _get_servers)
    monkeypatch.setattr(owner_mcp, "set_mcp_server_enabled", _set_enabled)
    monkeypatch.setattr(owner_mcp, "get_config", lambda: {"mcp": {"servers": _get_servers()}})

    # This flow test exercises add→list→disable, not real connectivity. Mock
    # the HTTP pre-check to pass so a mock SSE endpoint (502) doesn't abort add.
    async def _pre_check_ok(_payload):
        return True, "pre-check ok (mock)"

    monkeypatch.setattr("jiuwenswarm.server.handlers.mcp._pre_check_mcp_http_auth", _pre_check_ok)

    # add branch runs the live probe before flipping to connected — mock
    # success so the flow (add→list→disable) proceeds without real I/O.
    async def _probe_ok(_name):
        return True, ""

    monkeypatch.setattr(server.get_agent_manager(), "probe_mcp_live_connection", _probe_ok)
    monkeypatch.setattr(state_store_mod, "set_mcp_state", lambda name, *, state: None)

    async def _reload(_config, _env):
        return None

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _reload)

    add_req = AgentRequest(
        request_id="req-flow-add",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={
            "action": "add",
            "name": "flow-demo",
            "transport": "sse",
            "url": "http://127.0.0.1:9000/sse",
        },
    )
    await server.handle_command_mcp_for_test(fake_ws, add_req, asyncio.Lock())

    list_req = AgentRequest(
        request_id="req-flow-list",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "list"},
    )
    await server.handle_command_mcp_for_test(fake_ws, list_req, asyncio.Lock())

    disable_req = AgentRequest(
        request_id="req-flow-disable",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "disable", "name": "flow-demo"},
    )
    await server.handle_command_mcp_for_test(fake_ws, disable_req, asyncio.Lock())

    assert fake_ws.sent[0]["payload"]["type"] == "added"
    assert fake_ws.sent[1]["payload"]["items"][0]["name"] == "flow-demo"
    assert fake_ws.sent[2]["payload"]["type"] == "disabled"
    assert fake_ws.sent[2]["payload"]["item"]["enabled"] is False


@pytest.mark.asyncio
async def test_handle_command_resume_returns_mock_session(server, fake_ws):
    request = AgentRequest(
        request_id="req-resume",
        channel_id="tui",
        req_method=ReqMethod.COMMAND_RESUME,
        params={"query": "sess_123"},
    )

    await server.handle_command_resume_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-resume",
            "payload": {
                "session_id": "sess_123",
                "query": "sess_123",
                "resumed": True,
                "preview": "Mock resumed conversation",
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_command_session_returns_remote_handoff(server, fake_ws):
    request = AgentRequest(
        request_id="req-session",
        channel_id="tui",
        session_id="sess_demo",
        req_method=ReqMethod.COMMAND_SESSION,
        params={},
    )

    await server.handle_command_session_for_test(fake_ws, request, asyncio.Lock())

    assert fake_ws.sent == [
        {
            "response_id": "req-session",
            "payload": {
                "session_id": "sess_demo",
                # Reserved test-only host: this URL cannot resolve publicly.
                "remote_url": "https://example.invalid/session/sess_demo",
                "qr_text": "session:sess_demo",
            },
            "ok": True,
        }
    ]


@pytest.mark.asyncio
async def test_handle_permissions_config_does_not_block_on_slow_reload(server, fake_ws, monkeypatch):
    """权限 RPC 必须 fire-and-forget 重载: 即使 reload 很慢, RPC 也应立即回包,
    不再 await reload(否则会触发 AgentServer request timed out)。"""
    import time as _time

    # dispatch 直接返回 ok, 不真写盘
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_config_rpc as _rpc_mod

    class _Resp:
        ok = True
        payload = {"ok": True}
        request_id = "req-perm-update"

    monkeypatch.setattr(_rpc_mod, "dispatch_permissions_config_request", lambda _req: _Resp())
    # dispatch 在 _handle_permissions_config 内部是延迟 import 取的符号, 需同时 patch 该符号
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc.dispatch_permissions_config_request",
        lambda _req: _Resp(),
        raising=True,
    )
    reload_calls = []
    captured = {"models": {"default": "captured"}}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: captured)

    async def _slow_reload(_config, _env, **kwargs):
        reload_calls.append((_config, _env, kwargs))
        await asyncio.sleep(0.2)  # 模拟慢 reload

    monkeypatch.setattr(server.get_agent_manager(), "reload_agents_config", _slow_reload)

    request = AgentRequest(
        request_id="req-perm-update",
        channel_id="tui",
        session_id="sess_demo",
        req_method=ReqMethod.PERMISSIONS_TOOLS_UPDATE,
        params={"tool": "bash", "level": "deny"},
    )

    t0 = _time.monotonic()
    await server.handle_permissions_config_for_test(fake_ws, request, asyncio.Lock())
    elapsed = _time.monotonic() - t0

    # RPC 立即回包: 远小于 reload 的 0.2s
    assert fake_ws.sent and fake_ws.sent[0]["ok"] is True
    assert fake_ws.sent[0]["response_id"] == "req-perm-update"
    assert elapsed < 0.2, f"RPC 被 reload 阻塞了 {elapsed:.3f}s, 期望 fire-and-forget"

    # reload 在后台被调度: 等它跑完确认调用过一次
    await asyncio.sleep(0.3)
    assert reload_calls == [
        (captured, None, {"permission_notification": True}),
    ]


@pytest.mark.asyncio
async def test_handle_permissions_config_reports_reload_schedule_failure(
    server, fake_ws, monkeypatch
):
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_config_rpc as _rpc_mod

    response = SimpleNamespace(ok=True, payload={"ok": True})
    monkeypatch.setattr(
        _rpc_mod,
        "dispatch_permissions_config_request",
        lambda _request: response,
    )
    monkeypatch.setattr(
        server.get_agent_manager(),
        "schedule_permissions_reload",
        MagicMock(side_effect=RuntimeError("scheduler unavailable")),
    )
    request = AgentRequest(
        request_id="req-perm-schedule-failed",
        channel_id="tui",
        session_id="sess_demo",
        req_method=ReqMethod.PERMISSIONS_TOOLS_UPDATE,
        params={"tool": "bash", "level": "deny"},
    )

    # As in develop, the enclosing WebSocket dispatcher owns RPC exceptions.
    with pytest.raises(RuntimeError, match="scheduler unavailable"):
        await server.handle_permissions_config_for_test(fake_ws, request, asyncio.Lock())
    assert fake_ws.sent == []


# ── 企业版 web /compact 异步任务（批次一） ─────────────────────────


@pytest.fixture
def compact_operations_clean():
    from jiuwenswarm.server.handlers import commands as command_handlers

    command_handlers._COMPACT_OPERATIONS.clear()
    yield command_handlers._COMPACT_OPERATIONS
    command_handlers._COMPACT_OPERATIONS.clear()


async def _wait_compact_operation(session_id, *, operation_id=None, timeout=5.0):
    from jiuwenswarm.server.handlers import commands as command_handlers

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        for operation in command_handlers._COMPACT_OPERATIONS.values():
            if operation.session_id != session_id:
                continue
            if operation_id is not None and operation.operation_id != operation_id:
                continue
            if operation.status in {"succeeded", "failed"}:
                # 终态先登记内存、再由后台任务异步落盘终态历史；等任务完全结束
                # （含终态写入）才返回，调用方随后即可从历史读到终态记录。
                if all(task.done() for task in command_handlers._COMPACT_TASKS):
                    return operation
        await asyncio.sleep(0.01)
    raise AssertionError(f"compact operation for {session_id} did not finish in {timeout}s")


def _compact_task_records(session_id):
    from jiuwenswarm.server.runtime.session import session_history

    session_history.flush_history_writes()
    records = session_history.read_session_history_records(session_id)
    return [record for record in records if record.get("event_type") == "context.compact_task"]


@pytest.mark.asyncio
async def test_enterprise_web_compact_submits_async_and_records_task_states(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    from jiuwenswarm.server.runtime.session import session_history

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-async-submit"
    stats = {"raw_total_tokens": 1000, "total_tokens": 300}
    compress = AsyncMock(return_value={
        "result": "compressed", "stats": stats, "summary": "async summary",
    })
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-async", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    submitted = fake_ws.sent[-1]
    assert submitted["ok"] is True
    assert submitted["payload"]["status"] == "accepted"
    operation_id = submitted["payload"]["operation_id"]
    assert operation_id.startswith("cmp_")

    operation = await _wait_compact_operation(session_id)
    assert operation.status == "succeeded"
    assert operation.result == "compressed"
    assert operation.stats == stats
    compress.assert_awaited_once()
    assert compress.await_args.kwargs.get("request") is request
    agent.ensure_instance.assert_not_awaited()

    status_request = AgentRequest(
        request_id="req-compact-status", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT_STATUS, params={"operation_id": operation_id},
    )
    await server.handle_command_compact_status_for_test(fake_ws, status_request, asyncio.Lock())
    assert fake_ws.sent[-1]["payload"] == {
        "operation_id": operation_id, "status": "succeeded", "result": "compressed", "stats": stats,
    }

    task_records = _compact_task_records(session_id)
    assert [record["status"] for record in task_records] == ["running", "succeeded"]
    assert task_records[0]["operation_id"] == operation_id
    assert task_records[1]["operation_id"] == operation_id
    assert task_records[1]["result"] == "compressed"
    assert task_records[1]["stats"] == stats
    # 压缩边界/摘要写入保留在完成路径（与同步路径一致）。
    session_history.flush_history_writes()
    event_types = [record.get("event_type") for record in session_history.read_session_history_records(session_id)]
    assert "context.compact_boundary" in event_types
    assert "context.compact_summary" in event_types


@pytest.mark.asyncio
async def test_enterprise_web_compact_repeat_submit_is_idempotent(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-async-idempotent"
    entered = asyncio.Event()
    release = asyncio.Event()

    async def gated_compress(**kwargs):
        entered.set()
        await release.wait()
        return {"result": "compressed", "stats": None, "summary": "done"}

    compress = AsyncMock(side_effect=gated_compress)
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-first", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())
    first_id = fake_ws.sent[-1]["payload"]["operation_id"]
    await asyncio.wait_for(entered.wait(), timeout=5)  # 让后台任务进入 running

    repeat = AgentRequest(
        request_id="req-compact-repeat", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )
    await server.handle_command_compact_for_test(fake_ws, repeat, asyncio.Lock())
    assert fake_ws.sent[-1]["payload"] == {"operation_id": first_id, "status": "accepted"}
    compress.assert_awaited_once()

    release.set()
    operation = await _wait_compact_operation(session_id)
    assert operation.status == "succeeded"
    compress.assert_awaited_once()
    # 重复提交不追加新的进行中记录。
    assert [record["status"] for record in _compact_task_records(session_id)] == ["running", "succeeded"]


@pytest.mark.asyncio
async def test_enterprise_web_compact_operations_are_isolated_by_tenant(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-async-shared-session"
    release = asyncio.Event()

    async def gated_compress(**kwargs):
        await release.wait()
        return {"result": "noop", "stats": None}

    compress = AsyncMock(side_effect=gated_compress)
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())

    def tenant_request(request_id, user_id, group_id, bot_id):
        return AgentRequest(
            request_id=request_id,
            channel_id="web",
            session_id=session_id,
            user_id=user_id,
            metadata={"routing": {"group_id": group_id, "bot_id": bot_id}},
            req_method=ReqMethod.COMMAND_COMPACT,
            params={"mode": "agent"},
        )

    request_a = tenant_request("req-tenant-a", "user-a", "group-a", "bot-a")
    request_b = tenant_request("req-tenant-b", "user-b", "group-b", "bot-b")
    await server.handle_command_compact_for_test(fake_ws, request_a, asyncio.Lock())
    operation_a = fake_ws.sent[-1]["payload"]["operation_id"]
    await server.handle_command_compact_for_test(fake_ws, request_b, asyncio.Lock())
    operation_b = fake_ws.sent[-1]["payload"]["operation_id"]
    assert operation_a != operation_b
    assert len(compact_operations_clean) == 2

    # B 租户拿 A 的 operation_id 查询不能读到 A 的任务。
    status_request_b = AgentRequest(
        request_id="req-tenant-b-status-a",
        channel_id="web",
        session_id=session_id,
        user_id="user-b",
        metadata={"routing": {"group_id": "group-b", "bot_id": "bot-b"}},
        req_method=ReqMethod.COMMAND_COMPACT_STATUS,
        params={"operation_id": operation_a},
    )
    await server.handle_command_compact_status_for_test(fake_ws, status_request_b, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["reason"] == "lost"

    release.set()
    await _wait_compact_operation(session_id, operation_id=operation_a)
    await _wait_compact_operation(session_id, operation_id=operation_b)
    assert compress.await_count == 2


@pytest.mark.asyncio
async def test_enterprise_web_compact_operations_evict_oldest_terminal(
    compact_operations_clean, monkeypatch,
):
    from jiuwenswarm.server.handlers import commands as command_handlers

    monkeypatch.setattr(command_handlers, "_COMPACT_OPERATIONS_MAX_ENTRIES", 3)
    for index, status in enumerate(["succeeded", "running", "failed"]):
        command_handlers._store_compact_operation(
            ("tenant", f"s{index}"),
            command_handlers._CompactOperation(
                operation_id=f"cmp_{index}", session_id=f"s{index}", status=status,
            ),
        )
    new_operation = command_handlers._CompactOperation(
        operation_id="cmp_new", session_id="s-new",
    )
    command_handlers._store_compact_operation(("tenant", "s-new"), new_operation)

    assert len(compact_operations_clean) == 3
    assert ("tenant", "s0") not in compact_operations_clean  # 最早终态被淘汰
    assert ("tenant", "s1") in compact_operations_clean  # 进行中任务不淘汰
    assert ("tenant", "s2") in compact_operations_clean
    assert compact_operations_clean[("tenant", "s-new")] is new_operation


@pytest.mark.asyncio
async def test_enterprise_web_compact_cancel_writes_failed_terminal(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    from jiuwenswarm.server.handlers import commands as command_handlers

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-async-cancelled"
    entered = asyncio.Event()

    async def hang_compress(**kwargs):
        entered.set()
        await asyncio.Event().wait()

    compress = AsyncMock(side_effect=hang_compress)
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-cancel", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )
    tasks_before = set(command_handlers._COMPACT_TASKS)

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())
    await asyncio.wait_for(entered.wait(), timeout=5)
    new_tasks = [task for task in command_handlers._COMPACT_TASKS - tasks_before if not task.done()]
    assert len(new_tasks) == 1
    new_tasks[0].cancel()

    operation = await _wait_compact_operation(session_id)
    assert operation.status == "failed"
    assert operation.error == "compaction cancelled"
    await asyncio.gather(*new_tasks, return_exceptions=True)
    await asyncio.sleep(0)
    assert not (command_handlers._COMPACT_TASKS & set(new_tasks))

    task_records = _compact_task_records(session_id)
    assert [record["status"] for record in task_records] == ["running", "failed"]
    assert task_records[-1]["error"] == {
        "code": "INTERNAL_ERROR", "message": "compaction cancelled",
    }


@pytest.mark.asyncio
async def test_enterprise_web_compact_failure_reports_internal_error(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-async-failed"
    compress = AsyncMock(side_effect=RuntimeError("boom"))
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-fail", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())
    operation_id = fake_ws.sent[-1]["payload"]["operation_id"]
    operation = await _wait_compact_operation(session_id)
    assert operation.status == "failed"

    status_request = AgentRequest(
        request_id="req-compact-fail-status", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT_STATUS, params={"operation_id": operation_id},
    )
    await server.handle_command_compact_status_for_test(fake_ws, status_request, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["error"]["code"] == "INTERNAL_ERROR"
    assert payload["error"]["message"] == "boom"

    task_records = _compact_task_records(session_id)
    assert [record["status"] for record in task_records] == ["running", "failed"]
    assert task_records[1]["error"]["code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_enterprise_web_compact_reports_failed_state_error(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-async-failed-state"
    compress = AsyncMock(return_value={
        "result": "noop",
        "stats": None,
        "state": {
            "status": "failed",
            "reason": "processor_error",
            "error": "openAI API async invoke error: APITimeoutError: Request timed out.",
        },
    })
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-failed-state", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())
    operation_id = fake_ws.sent[-1]["payload"]["operation_id"]
    operation = await _wait_compact_operation(session_id)
    assert operation.status == "failed"
    expected_error = "openAI API async invoke error: APITimeoutError: Request timed out."
    assert operation.error == expected_error

    status_request = AgentRequest(
        request_id="req-compact-failed-state-status", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT_STATUS, params={"operation_id": operation_id},
    )
    await server.handle_command_compact_status_for_test(fake_ws, status_request, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["error"]["code"] == "INTERNAL_ERROR"
    assert payload["error"]["message"] == expected_error

    task_records = _compact_task_records(session_id)
    assert [record["status"] for record in task_records] == ["running", "failed"]
    assert task_records[1]["error"] == {"code": "INTERNAL_ERROR", "message": expected_error}


@pytest.mark.asyncio
async def test_compact_status_unknown_or_restarted_operation_uses_history_terminal(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-async-lost"
    compress = AsyncMock(return_value={"result": "noop", "stats": None})
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-lost", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())
    operation_id = fake_ws.sent[-1]["payload"]["operation_id"]
    await _wait_compact_operation(session_id)

    # 未知 operation_id 历史中也没有终态，仍返回 lost。
    unknown = AgentRequest(
        request_id="req-compact-unknown", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT_STATUS, params={"operation_id": "cmp_unknown"},
    )
    await server.handle_command_compact_status_for_test(fake_ws, unknown, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["reason"] == "lost"
    assert payload["error"]["code"] == "INTERNAL_ERROR"

    # 模拟 Worker 内存登记丢失：按同一会话历史返回同一 operation 的终态。
    compact_operations_clean.clear()
    restarted = AgentRequest(
        request_id="req-compact-restarted", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT_STATUS, params={"operation_id": operation_id},
    )
    await server.handle_command_compact_status_for_test(fake_ws, restarted, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload == {
        "operation_id": operation_id,
        "status": "succeeded",
        "result": "noop",
        "stats": None,
    }

    # 跨租户不能读取其他租户同 session 的终态记录。
    other_tenant = AgentRequest(
        request_id="req-compact-restarted-other-tenant",
        channel_id="web",
        session_id=session_id,
        user_id="user-b",
        metadata={"routing": {"group_id": "group-b", "bot_id": "bot-b"}},
        req_method=ReqMethod.COMMAND_COMPACT_STATUS,
        params={"operation_id": operation_id},
    )
    await server.handle_command_compact_status_for_test(fake_ws, other_tenant, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["reason"] == "lost"
    assert payload["error"]["code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_compact_status_history_returns_latest_failed_terminal(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-history-failed"
    compress = AsyncMock(side_effect=RuntimeError("history boom"))
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-history-failed", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())
    operation_id = fake_ws.sent[-1]["payload"]["operation_id"]
    await _wait_compact_operation(session_id)

    compact_operations_clean.clear()
    status_request = AgentRequest(
        request_id="req-compact-history-failed-status",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT_STATUS,
        params={"operation_id": operation_id},
    )
    await server.handle_command_compact_status_for_test(fake_ws, status_request, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload == {
        "operation_id": operation_id,
        "status": "failed",
        "error": {"code": "INTERNAL_ERROR", "message": "history boom"},
    }


@pytest.mark.asyncio
async def test_compact_status_history_requires_same_operation_and_tenant(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    from jiuwenswarm.enterprise.tenant.tenant_identity import (
        bind_control_tenant,
        extract_tenant_key,
    )
    from jiuwenswarm.server.runtime.session import session_history

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-history-tenant-and-operation"
    operation_id = "cmp_history_owned"
    append_record = session_history.append_history_record

    def status_request(operation, *, user_id="user-a", group_id="group-a", bot_id="bot-a"):
        return AgentRequest(
            request_id=f"req-status-{operation}",
            channel_id="web",
            session_id=session_id,
            user_id=user_id,
            metadata={"routing": {"group_id": group_id, "bot_id": bot_id}},
            req_method=ReqMethod.COMMAND_COMPACT_STATUS,
            params={"operation_id": operation},
        )

    tenant_a = extract_tenant_key(status_request(operation_id))
    records = [
        # 旧记录缺少 tenant_key：不能匹配任何租户。
        {
            "operation_id": "cmp_legacy_only",
            "status": "succeeded",
            "result": "legacy",
        },
        # 同一 operation 的 running 记录不能遮挡更早的终态。
        {
            "operation_id": operation_id,
            "status": "running",
            "tenant_key": tenant_a,
        },
        {
            "operation_id": operation_id,
            "status": "succeeded",
            "result": "compressed",
            "stats": {"total_tokens": 7},
            "tenant_key": tenant_a,
        },
        {
            "operation_id": "cmp_other_operation",
            "status": "failed",
            "error": {"code": "INTERNAL_ERROR", "message": "other"},
            "tenant_key": tenant_a,
        },
    ]
    with bind_control_tenant(status_request(operation_id)):
        for record in records:
            append_record(
                session_id=session_id,
                request_id="req-history-fixture",
                channel_id="web",
                role="assistant",
                event_type="context.compact_task",
                content="",
                timestamp=1.0,
                extra=record,
                mode="agent",
                wait_for_write=True,
            )
    session_history.flush_history_writes()

    await server.handle_command_compact_status_for_test(
        fake_ws, status_request(operation_id), asyncio.Lock(),
    )
    assert fake_ws.sent[-1]["payload"] == {
        "operation_id": operation_id,
        "status": "succeeded",
        "result": "compressed",
        "stats": {"total_tokens": 7},
    }

    await server.handle_command_compact_status_for_test(
        fake_ws,
        status_request(operation_id, user_id="user-b", group_id="group-b", bot_id="bot-b"),
        asyncio.Lock(),
    )
    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["reason"] == "lost"
    assert payload["error"]["code"] == "INTERNAL_ERROR"

    # 同租户但不同 operation_id 的记录不能匹配当前查询。
    await server.handle_command_compact_status_for_test(
        fake_ws, status_request("cmp_missing_operation"), asyncio.Lock(),
    )
    assert fake_ws.sent[-1]["payload"]["reason"] == "lost"

    # 缺少 tenant_key 的旧记录即使 operation_id 相同也不能匹配。
    await server.handle_command_compact_status_for_test(
        fake_ws, status_request("cmp_legacy_only"), asyncio.Lock(),
    )
    assert fake_ws.sent[-1]["payload"]["reason"] == "lost"


@pytest.mark.asyncio
async def test_compact_status_history_read_failure_degrades_to_lost(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    from jiuwenswarm.server.runtime.session import session_history

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        session_history,
        "read_session_history_records",
        lambda session_id: (_ for _ in ()).throw(OSError("history unreadable")),
    )
    request = AgentRequest(
        request_id="req-compact-history-error",
        channel_id="web",
        session_id="compact-history-error",
        req_method=ReqMethod.COMMAND_COMPACT_STATUS,
        params={"operation_id": "cmp_history_error"},
    )

    await server.handle_command_compact_status_for_test(fake_ws, request, asyncio.Lock())
    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["reason"] == "lost"
    assert payload["error"]["code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_compact_task_records_include_tenant_and_wait_for_write(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    from jiuwenswarm.server.handlers import commands as command_handlers

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = "compact-wait-for-write"
    compress = AsyncMock(return_value={"result": "noop", "stats": None})
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    real_append = command_handlers.append_history_record
    captured = []

    def _record_append(**kwargs):
        captured.append(kwargs)
        return real_append(**kwargs)

    monkeypatch.setattr(command_handlers, "append_history_record", _record_append)
    request = AgentRequest(
        request_id="req-compact-wait-for-write",
        channel_id="web",
        session_id=session_id,
        user_id="user-a",
        metadata={"routing": {"group_id": "group-a", "bot_id": "bot-a"}},
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())
    await _wait_compact_operation(session_id)

    from jiuwenswarm.enterprise.tenant.tenant_identity import extract_tenant_key

    expected_tenant = extract_tenant_key(request)
    task_writes = [
        call for call in captured if call.get("event_type") == "context.compact_task"
    ]
    assert [call["extra"]["status"] for call in task_writes] == ["running", "succeeded"]
    assert all(call["wait_for_write"] is True for call in task_writes)
    assert all(
        call["extra"]["tenant_key"] == expected_tenant
        for call in task_writes
    )


@pytest.mark.parametrize("use_dispatch_handler", [True, False])
@pytest.mark.asyncio
async def test_handle_command_compact_restores_team_runtime_and_refreshes_subject(
    server, fake_ws, monkeypatch, use_dispatch_handler,
):
    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability
    from jiuwenswarm.agents.harness import team as team_package
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    request = AgentRequest(
        request_id="req-team-compact-restore",
        channel_id="web",
        session_id="session-team-restore",
        req_method=ReqMethod.COMMAND_COMPACT,
        params={"mode": "team.work.normal"},
    )

    class MockAgent:
        def _resolve_team_leader_context(self, session_id):
            assert session_id == "session-team-restore"
            return None, "team_agent_unavailable"

        async def ensure_instance(self):
            return None

        async def compress_context(
            self, session_id, *, return_state=False, processor_types=None, request=None,
        ):
            return {"result": "noop", "stats": None}

    subject = SimpleNamespace(
        subject_id="team-member:session-team-restore:demo:leader",
        display_name="Leader",
        kind="team_leader",
        parent_subject_id="",
        session_id="session-team-restore",
    )
    restored_leader = SimpleNamespace(
        observability_execution_subject=lambda session_id: subject,
    )
    restore = AsyncMock(return_value=restored_leader)
    team_manager = SimpleNamespace(get_team_agent=lambda session_id: None)
    captured = {}

    monkeypatch.setattr(
        server.get_agent_manager_for_test(),
        "get_agent_for_session_nowait",
        lambda channel_id, session_id: MockAgent(),
    )
    monkeypatch.setattr(team_package, "get_team_manager", lambda channel_id: team_manager)
    monkeypatch.setattr(team_helpers, "restore_team_runtime_silently", restore)
    monkeypatch.setattr(agent_observability, "sync_agent_observability", lambda: None)
    monkeypatch.setattr(
        harness_observability,
        "open_agent_run_span",
        lambda **kwargs: captured.update(kwargs) or SimpleNamespace(),
    )
    monkeypatch.setattr(harness_observability, "close_agent_run_span", lambda *args, **kwargs: None)
    handler = server.handle_command_compact_for_test if use_dispatch_handler else server._handle_command_compact

    await handler(fake_ws, request, asyncio.Lock())

    restore.assert_awaited_once_with(
        "session-team-restore",
        channel_id="web",
        mode="team.work.normal",
        request_id="req-team-compact-restore",
        request=request,
    )
    assert captured["execution_subject"] is subject
    assert fake_ws.sent[-1]["ok"] is True


@pytest.mark.parametrize("channel_id", ["tui", "gateway"])
@pytest.mark.asyncio
async def test_enterprise_non_web_channels_keep_sync_compact(
    server, fake_ws, monkeypatch, compact_operations_clean, channel_id,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    session_id = f"compact-sync-{channel_id}"
    compress = AsyncMock(return_value={"result": "noop", "stats": None})
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-sync", channel_id=channel_id, session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    payload = fake_ws.sent[-1]["payload"]
    assert payload["result"] == "noop"
    assert "operation_id" not in payload
    assert compact_operations_clean == {}
    assert _compact_task_records(session_id) == []


@pytest.mark.asyncio
async def test_personal_web_compact_keeps_sync(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    session_id = "compact-personal-sync"
    compress = AsyncMock(return_value={
        "result": "compressed", "stats": {"raw_total_tokens": 100, "total_tokens": 40}, "summary": "s",
    })
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-personal", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server.handle_command_compact_for_test(fake_ws, request, asyncio.Lock())

    payload = fake_ws.sent[-1]["payload"]
    assert payload["result"] == "compressed"
    assert "operation_id" not in payload
    assert compact_operations_clean == {}
    assert _compact_task_records(session_id) == []


@pytest.mark.asyncio
async def test_enterprise_web_management_ws_path_uses_async_task(
    server, fake_ws, monkeypatch, compact_operations_clean,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    # try_dispatch 经 bind_request_tenant 解析 runtime；测试用轻量桩（同 dispatch 测试）。
    monkeypatch.setattr(
        server, "_execution_runtime",
        lambda: SimpleNamespace(tenant_strategy=None, resolve_manager=None),
    )
    session_id = "compact-async-management"
    compress = AsyncMock(return_value={"result": "noop", "stats": None})
    agent = SimpleNamespace(ensure_instance=AsyncMock(), compress_context=compress)
    monkeypatch.setattr(server.get_agent_manager_for_test(), "get_agent_for_session_nowait", lambda **_: agent)
    monkeypatch.setattr(server, "send_push", AsyncMock())
    request = AgentRequest(
        request_id="req-compact-mgmt", channel_id="web", session_id=session_id,
        req_method=ReqMethod.COMMAND_COMPACT, params={"mode": "agent"},
    )

    await server._handle_command_compact(fake_ws, request, asyncio.Lock())

    payload = fake_ws.sent[-1]["payload"]
    assert payload["status"] == "accepted"
    assert payload["operation_id"].startswith("cmp_")
    operation = await _wait_compact_operation(session_id)
    assert operation.status == "succeeded"
    assert operation.result == "noop"
