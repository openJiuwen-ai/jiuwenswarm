# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""M5 Step 5 cross-repo integration & fault-injection drills (T01~T12)."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceError,
    RuntimeResourceNonRetryableError,
    SessionRuntimeResourceRegistry,
)
from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.harness.tools.browser_move.clients.stdio_client import (
    BrowserMoveStdioClient,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.config import (
    BROWSER_MCP_RETRY_POLICY_PARAM,
    BrowserInstanceConfig,
    BrowserRunGuardrails,
    derive_scoped_mcp_ids,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.runtime import (
    BrowserAgentRuntime,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.service_registry import (
    BROWSER_SERVICE_REGISTRY,
)

from jiuwenswarm.agents.swarm.providers.code_subagents import (
    build_swarm_browser_agent,
)
from jiuwenswarm.extensions.agentarts_browser.client import (
    AgentArtsAuthError,
    AgentArtsCreateTimeoutError,
    CloudSessionInfo,
    CloudSessionStatus,
)
from jiuwenswarm.extensions.agentarts_browser.config import PROVIDER_NAME
from jiuwenswarm.extensions.agentarts_browser.manager import AgentArtsSessionManager
from jiuwenswarm.server.runtime import runtime_resource_lifecycle as rrl
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from jiuwenswarm.server.runtime.session.session_history import (
    load_history_records,
    resolve_session_dir,
)
from jiuwenswarm.server.runtime.tenant_context import (
    bind_tenant_workspace_dirs,
    bind_workspace_key,
    reset_tenant_workspace_dirs,
    reset_workspace_key,
)


class FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FaultableCloudClient:
    def __init__(self) -> None:
        self._seq = 0
        self.live: dict[str, CloudSessionStatus] = {}
        self.stopped: list[str] = []
        self.start_hook: Any = None
        self.show_hook: Any = None

    async def start_session(
        self, name: str, session_timeout: int = 900, *, timeout_s: float | None = None
    ) -> CloudSessionInfo:
        del name, session_timeout, timeout_s
        if self.start_hook is not None:
            res = self.start_hook()
            if asyncio.iscoroutine(res):
                return await res
            return res
        self._seq += 1
        sid = f"cloud-{self._seq:04d}-aaaa-bbbb-cccc"
        ep = "wss://api.agentarts.test/v1/browsers/demo/automation"
        self.live[sid] = CloudSessionStatus(
            session_id=sid, status="RUNNING", stream_endpoint=ep
        )
        return CloudSessionInfo(session_id=sid, stream_endpoint=ep)

    async def show_session(
        self, session_id: str, *, timeout_s: float | None = None
    ) -> CloudSessionStatus | None:
        del timeout_s
        if self.show_hook is not None:
            return self.show_hook(session_id)
        return self.live.get(session_id)

    async def stop_session(
        self, session_id: str, *, timeout_s: float | None = None
    ) -> bool:
        del timeout_s
        self.stopped.append(session_id)
        self.live.pop(session_id, None)
        return True

    @staticmethod
    async def aclose() -> None:
        return None


def _make_runtime(
    instance: BrowserInstanceConfig, tmp_cwd: Path
) -> BrowserAgentRuntime:
    slot = instance.key or instance.owner_scope
    _, server_id, server_name = derive_scoped_mcp_ids(slot, revision=0)
    mcp_cfg = McpServerConfig(
        server_id=server_id,
        server_name=server_name,
        server_path="stdio://playwright",
        client_type="stdio",
        params={
            "command": "npx",
            "args": ["@playwright/mcp"],
            "cwd": str(tmp_cwd),
        },
    )
    return BrowserAgentRuntime(
        provider="openai",
        api_key="test-key",
        api_base="https://api.example.invalid/v1",
        model_name="test-model",
        mcp_cfg=mcp_cfg,
        guardrails=BrowserRunGuardrails(retry_once=True),
        instance=instance,
    )


def _fake_mcp_tool(responses: dict[str, Any]):
    async def _getter(*args: Any, **kwargs: Any):
        tool_name = kwargs.get("name") or (args[1] if len(args) > 1 else "")
        spec = responses.get(str(tool_name))
        if spec is None:
            return None

        async def _invoke(inputs: dict[str, Any]) -> Any:
            if callable(spec):
                return await spec(inputs)
            return spec

        return SimpleNamespace(invoke=_invoke)

    return _getter


def _ok_page(url: str = "https://app.test/home") -> dict[str, Any]:
    return {
        "browser_tabs": {"result": f"- 0: (current) [Home]({url})", "is_error": False},
        "browser_snapshot": {"result": "- document", "is_error": False},
        "browser_run_code_unsafe": {
            "result": json.dumps({"ok": True, "url": url, "tabs": [{"url": url}]}),
            "is_error": False,
        },
    }


@pytest.fixture(autouse=True)
async def _reset_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BROWSER_RESOURCE_PROVIDER", raising=False)
    BROWSER_SERVICE_REGISTRY.clear()
    SessionRuntimeResourceRegistry.clear()
    rrl._STARTED_PROVIDERS.clear()
    yield
    await rrl.shutdown_runtime_resources()
    BROWSER_SERVICE_REGISTRY.clear()
    SessionRuntimeResourceRegistry.clear()


# ---------------------------------------------------------------------------
# Drill A: Code / Team / Multi-Tenant Isolation (T04 / T10)
# ---------------------------------------------------------------------------
async def test_drill_a_code_team_and_multitenant_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T04/T10: Code reuse, Team Alice/Bob parallel + delete, multi-tenant isolation."""
    client = FaultableCloudClient()
    manager = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        temp_root=tmp_path / "tmp_a",
    )
    SessionRuntimeResourceRegistry.register(PROVIDER_NAME, manager, overwrite=True)
    cfg = {
        "browser": {
            "resource_provider": "agentarts",
            "agentarts": {
                "endpoint": "api.agentarts.test",
                "browser_name": "demo",
                "api_key": "ak-drill-a",
                "prewarm_count": 0,
                "max_sessions": -1,
            },
        }
    }
    assert await rrl.start_configured_runtime_resources(cfg) is True

    # 1. Verify Code adapter preserves settings in factory_kwargs (interface_code fix).
    code_adapter = object.__new__(JiuwenSwarmCodeAdapter)
    code_adapter._parent_session_id = "code-sess-1"
    code_adapter._workspace_dir = str(tmp_path)
    code_adapter._sys_operation = SimpleNamespace()
    code_adapter._resolve_runtime_language = lambda: "cn"
    code_adapter._is_subagent_default_enabled = lambda _c: False
    code_adapter._build_subagent_rails = lambda *a, **kw: []
    code_adapter._browser_runtime_enabled = lambda: True
    code_adapter._sync_browser_runtime_environment = lambda *_a, **_kw: None
    monkeypatch.setattr(rrl, "is_enterprise", lambda: False)
    with (
        patch(
            "jiuwenswarm.agents.harness.common.browser_env.read_env_if_set",
            return_value=None,
        ),
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_code."
            "build_browser_agent_config",
            side_effect=lambda *_a, **kw: SimpleNamespace(
                agent_card=SimpleNamespace(name="browser_agent"),
                factory_kwargs={"settings": kw.get("browser_instance")},
            ),
        ),
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_code."
            "build_explore_agent_config",
            return_value=SimpleNamespace(
                agent_card=SimpleNamespace(name="explore"), factory_kwargs={}
            ),
        ),
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_code."
            "build_plan_agent_config",
            return_value=SimpleNamespace(
                agent_card=SimpleNamespace(name="plan"), factory_kwargs={}
            ),
        ),
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_code."
            "build_code_agent_config",
            return_value=SimpleNamespace(
                agent_card=SimpleNamespace(name="code"), factory_kwargs={}
            ),
        ),
    ):
        specs, _ = code_adapter._build_configured_subagents(
            SimpleNamespace(),
            {"subagents": {"browser_agent": {"max_iterations": 12}}},
            config_base=cfg,
        )
    browser_specs = [
        s for s in specs if getattr(s.agent_card, "name", "") == "browser_agent"
    ]
    assert len(browser_specs) == 1
    assert browser_specs[0].factory_kwargs.get("settings") is not None

    # 2. Team Alice & Bob parallel isolation + exited member reclaimed on delete.
    captured_instances: dict[str, BrowserInstanceConfig] = {}

    def _capture_browser_spec(*_args: Any, **kwargs: Any) -> Any:
        inst = kwargs["browser_instance"]
        captured_instances[inst.key] = inst
        return SimpleNamespace(instance=inst, factory_kwargs={})

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.browser_env."
        "resolve_browser_resource_provider",
        lambda _c=None: "agentarts",
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.swarm.providers.code_subagents."
        "sync_browser_runtime_environment",
        lambda _c=None: "provider:agentarts",
    )
    with patch(
        "jiuwenswarm.agents.swarm.providers.code_subagents.build_browser_agent_config",
        side_effect=_capture_browser_spec,
    ):
        for member in ("alice", "bob"):
            ctx = SimpleNamespace(
                session_id="team-root-1",
                member_name=member,
                role="teammate",
                mode="team",
                language="cn",
                extras={"_parent_model": SimpleNamespace()},
                workspace=None,
                sys_operation=None,
                config=cfg,
            )
            build_swarm_browser_agent({}, ctx)

        # Unnamed teammate must fail closed.
        unnamed_ctx = SimpleNamespace(
            session_id="team-root-1",
            member_name="",
            role="teammate",
            mode="team",
            language="cn",
            extras={"_parent_model": SimpleNamespace()},
            workspace=None,
            sys_operation=None,
            config=cfg,
        )
        with pytest.raises(RuntimeResourceError):
            build_swarm_browser_agent({}, unnamed_ctx)

    inst_alice = captured_instances["team-root-1::alice"]
    inst_bob = captured_instances["team-root-1::bob"]
    rt_alice = _make_runtime(inst_alice, tmp_path)
    rt_bob = _make_runtime(inst_bob, tmp_path)

    with (
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.shutil.which",
            return_value="/usr/bin/npx",
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.Runner.start",
            AsyncMock(),
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.Runner.resource_mgr.add_mcp_server",
            AsyncMock(return_value=SimpleNamespace(is_ok=lambda: True)),
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.Runner.resource_mgr.remove_mcp_server",
            AsyncMock(),
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "runtime.Runner.resource_mgr.get_mcp_tool",
            side_effect=_fake_mcp_tool(_ok_page()),
        ),
    ):
        await asyncio.gather(
            rt_alice.acquire_task_resources(),
            rt_bob.acquire_task_resources(),
        )
        la = rt_alice.service._active_lease
        lb = rt_bob.service._active_lease
        assert la is not None and lb is not None
        assert la.lease_id != lb.lease_id
        await asyncio.gather(
            rt_alice.ensure_runtime_ready(),
            rt_bob.ensure_runtime_ready(),
        )
        # Alice finishes and exits; Bob finishes.
        await rt_alice.release_task_resources()
        await rt_bob.release_task_resources()

        # Deleting Team root session stops BOTH Alice & Bob cloud sessions.
        await rrl.release_runtime_resources_for_session("team-root-1")
        assert la.lease_id in client.stopped
        assert lb.lease_id in client.stopped

        # 3. Enterprise multi-tenant identical session_id="same" -> distinct instances.
        monkeypatch.setattr(rrl, "is_enterprise", lambda: True)
        t1_root = tmp_path / "tenant_1"
        t2_root = tmp_path / "tenant_2"
        t1_root.mkdir()
        t2_root.mkdir()

        tok_r1 = bind_tenant_workspace_dirs(
            jiuwenclaw_workspace=str(t1_root / "agent" / "ws"),
            agent_root=str(t1_root / "agent"),
            tenant_root=str(t1_root),
        )
        tok_w1 = bind_workspace_key("ws1")
        try:
            inst_t1 = rrl.build_configured_browser_instance(
                cfg, parent_session_id="same", slot_key="same"
            )
        finally:
            reset_workspace_key(tok_w1)
            reset_tenant_workspace_dirs(tok_r1)

        tok_r2 = bind_tenant_workspace_dirs(
            jiuwenclaw_workspace=str(t2_root / "agent" / "ws"),
            agent_root=str(t2_root / "agent"),
            tenant_root=str(t2_root),
        )
        tok_w2 = bind_workspace_key("ws2")
        try:
            inst_t2 = rrl.build_configured_browser_instance(
                cfg, parent_session_id="same", slot_key="same"
            )
        finally:
            reset_workspace_key(tok_w2)
            reset_tenant_workspace_dirs(tok_r2)

        assert inst_t1 is not None and inst_t2 is not None
        assert inst_t1.owner_scope != inst_t2.owner_scope
        rt_t1 = _make_runtime(inst_t1, tmp_path)
        rt_t2 = _make_runtime(inst_t2, tmp_path)
        await asyncio.gather(
            rt_t1.acquire_task_resources(),
            rt_t2.acquire_task_resources(),
        )
        l_t1 = rt_t1.service._active_lease
        l_t2 = rt_t2.service._active_lease
        assert l_t1 is not None and l_t2 is not None
        assert l_t1.lease_id != l_t2.lease_id
        await rt_t1.release_task_resources()
        await rt_t2.release_task_resources()


# ---------------------------------------------------------------------------
# Drill C: Expiry Notice Across All 4 Injected Failures + Team Member (T06/T07)
# ---------------------------------------------------------------------------
async def test_drill_c_expiry_notice_durability_and_t07_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T06/T07: 4 failure injections keep notice intact; 5th emits once to history."""
    monkeypatch.setattr(rrl, "is_enterprise", lambda: False)
    sessions_root = tmp_path / "sessions"
    sessions_root.mkdir()
    session_id = "team-notice-s1"
    sdir, err = resolve_session_dir(
        session_id, create=True, sessions_root=sessions_root
    )
    assert err is None and sdir is not None

    emitter = rrl._HostRuntimeResourceNoticeEmitter(sessions_root=sessions_root)
    monkeypatch.setattr(
        rrl, "get_host_runtime_resource_notice_emitter", lambda: emitter
    )
    pushed: list[dict[str, Any]] = []
    fake_ws = SimpleNamespace(
        send_push=AsyncMock(side_effect=lambda msg: pushed.append(msg))
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.agent_ws_server.AgentWebSocketServer.current_instance",
        classmethod(lambda cls: fake_ws),
    )

    clock = FakeClock(initial=1000.0)
    client = FaultableCloudClient()
    manager = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        clock=clock,
        reaper_interval_s=0,
        temp_root=tmp_path / "tmp_c",
    )
    SessionRuntimeResourceRegistry.register(PROVIDER_NAME, manager, overwrite=True)
    cfg = {
        "browser": {
            "resource_provider": "agentarts",
            "agentarts": {
                "endpoint": "api.agentarts.test",
                "browser_name": "demo",
                "api_key": "ak-drill-c-secret",
                "prewarm_count": 0,
                "max_sessions": -1,
            },
        }
    }
    assert await rrl.start_configured_runtime_resources(cfg) is True

    inst = BrowserInstanceConfig(
        key=f"{session_id}::alice",
        resource_provider="agentarts",
        owner_scope=session_id,
    )
    rt = _make_runtime(inst, tmp_path)

    page_state: dict[str, Any] = {"responses": _ok_page()}

    async def _dynamic_get_mcp_tool(*args: Any, **kwargs: Any) -> Any:
        return await _fake_mcp_tool(page_state["responses"])(*args, **kwargs)

    with (
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.shutil.which",
            return_value="/usr/bin/npx",
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.Runner.start",
            AsyncMock(),
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.Runner.resource_mgr.add_mcp_server",
            AsyncMock(return_value=SimpleNamespace(is_ok=lambda: True)),
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.Runner.resource_mgr.remove_mcp_server",
            AsyncMock(),
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "runtime.Runner.resource_mgr.get_mcp_tool",
            side_effect=_dynamic_get_mcp_tool,
        ),
    ):
        # Round 1: initial healthy delivery -> mark_ready sets delivered=True.
        await rt.acquire_task_resources()
        l1 = rt.service._active_lease
        assert l1 is not None
        await rt.ensure_runtime_ready()
        await rt.release_task_resources()
        assert manager.store.bindings[inst.key].delivered is True

        # Expire on cloud & discover via 60s reaper.
        client.live.pop(l1.lease_id, None)
        await manager.reap_once()
        pending = manager.store.peek_expired_flag(inst.key)
        assert pending is not None
        original_notice_id = pending.notice_id

        # Injected failure #1: rebuild times out -> notice preserved.
        client.start_hook = lambda: (_ for _ in ()).throw(
            AgentArtsCreateTimeoutError("timeout")
        )
        with pytest.raises(RuntimeResourceError):
            await rt.acquire_task_resources()
        assert manager.store.peek_expired_flag(inst.key) == pending

        # Injected failure #2: task cancelled before readiness -> notice preserved.
        client.start_hook = None
        await rt.acquire_task_resources()
        l_cancel = rt.service._active_lease
        assert l_cancel is not None
        await rt.release_task_resources()
        assert manager.store.peek_expired_flag(inst.key) == pending

        # Injected failure #3: new instance page check fails (isError=True) -> no ready.
        page_state["responses"] = {
            "browser_tabs": {"result": "CDP error", "is_error": True}
        }
        await rt.acquire_task_resources()
        with pytest.raises(RuntimeError):
            await rt.ensure_runtime_ready()
        await rt.release_task_resources()
        still = manager.store.peek_expired_flag(inst.key)
        assert still is not None and still.notice_id == original_notice_id

        # Injected failure #4: host emit_notice returns False -> no mark_ready.
        page_state["responses"] = _ok_page()
        orig_emit = emitter.emit_notice
        emitter.emit_notice = AsyncMock(return_value=False)  # type: ignore[method-assign]
        await rt.acquire_task_resources()
        with pytest.raises(RuntimeError):
            await rt.ensure_runtime_ready()
        await rt.release_task_resources()
        still2 = manager.store.peek_expired_flag(inst.key)
        assert still2 is not None and still2.notice_id == original_notice_id

        # Attempt #5 succeeds -> emits ONCE to history & push with [alice], clears flag.
        emitter.emit_notice = orig_emit  # type: ignore[method-assign]
        await rt.acquire_task_resources()
        l_ok = rt.service._active_lease
        assert l_ok is not None
        assert l_ok.metadata["notice_id"] == original_notice_id
        await rt.ensure_runtime_ready()
        await rt.release_task_resources()
        assert manager.store.peek_expired_flag(inst.key) is None

        # Round #6 reuses cleanly with NO duplicate notice.
        await rt.acquire_task_resources()
        l_next = rt.service._active_lease
        assert l_next is not None and l_next.recreated_notice == ""
        await rt.ensure_runtime_ready()
        await rt.release_task_resources()

    records = load_history_records(session_id, sessions_root=str(sessions_root))
    notice_records = [r for r in records if r.get("event_type") == "chat.system_notice"]
    assert len(notice_records) == 1
    assert notice_records[0]["content"].startswith("[alice] ")
    assert "ak-drill-c-secret" not in json.dumps(records, ensure_ascii=False)
    assert len(pushed) == 1


# ---------------------------------------------------------------------------
# Drill D: Write No-Retry + Mixed Local/Cloud Client + Fail-Closed + T12 (T01/T08/T12)
# ---------------------------------------------------------------------------
async def test_drill_d_mixed_clients_write_no_retry_and_fail_closed(
    tmp_path: Path,
) -> None:
    """T01/T08/T10: mixed local/cloud retry isolation & auth fail-closed."""

    def _make_client(is_cloud: bool) -> tuple[BrowserMoveStdioClient, dict[str, int]]:
        counts: dict[str, int] = {}
        params: dict[str, Any] = {"command": "npx", "args": ["@playwright/mcp"]}
        if is_cloud:
            params[BROWSER_MCP_RETRY_POLICY_PARAM] = "read_only_once"
        cfg = McpServerConfig(
            server_id="cloud-srv" if is_cloud else "local-srv",
            server_name="cloud-srv" if is_cloud else "local-srv",
            server_path="stdio://playwright",
            client_type="stdio",
            params=params,
        )
        client = BrowserMoveStdioClient(cfg)

        async def _fake_call(tool_name: str, arguments: dict[str, Any]) -> Any:
            key = f"{tool_name}:{arguments.get('action', '')}"
            counts[key] = counts.get(key, 0) + 1
            raise TimeoutError("remote response lost after execution")

        fake_session = SimpleNamespace(call_tool=AsyncMock(side_effect=_fake_call))
        client._session = fake_session
        client._is_disconnected = False
        client.disconnect = AsyncMock()  # type: ignore[method-assign]
        client.connect = AsyncMock(return_value=True)  # type: ignore[method-assign]
        return client, counts

    # Test both construction orders: local->cloud and cloud->local.
    for order in ((False, True), (True, False)):
        clients = [_make_client(flag) for flag in order]
        for is_cloud, (cli, counts) in zip(order, clients, strict=True):
            # browser_tabs(list) retries once in both modes -> 2 attempts.
            with pytest.raises(RuntimeError, match="timed out"):
                await cli.call_tool_with_meta("browser_tabs", {"action": "list"})
            assert counts["browser_tabs:list"] == 2

            # Write tools & non-list browser_tabs: cloud strictly 1; local retries -> 2.
            expected_writes = 1 if is_cloud else 2
            for tname, targs in (
                ("browser_tabs", {"action": "close", "index": 0}),
                ("browser_tabs", {"action": "new"}),
                ("browser_tabs", {"action": "select", "index": 1}),
                ("browser_tabs", {}),
                ("browser_click", {"ref": "btn-1"}),
                ("browser_fill_form", {"fields": []}),
                ("browser_type", {"text": "500"}),
                ("browser_press_key", {"key": "Enter"}),
                ("browser_run_code_unsafe", {"code": "() => 1"}),
            ):
                with pytest.raises(RuntimeError, match="timed out"):
                    await cli.call_tool_with_meta(tname, targs)
                key = f"{tname}:{targs.get('action', '')}"
                assert counts[key] == expected_writes, (
                    f"order={order} is_cloud={is_cloud} tool={key} got={counts[key]}"
                )

    # Auth failure fails closed without falling back to local Chrome.
    bad_client = FaultableCloudClient()
    bad_client.start_hook = lambda: (_ for _ in ()).throw(
        AgentArtsAuthError("401 unauthorized", status_code=401)
    )
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: bad_client,
        reaper_interval_s=0,
        temp_root=tmp_path / "tmp_d",
    )
    SessionRuntimeResourceRegistry.register(PROVIDER_NAME, mgr, overwrite=True)
    await mgr.start(
        {
            "endpoint": "api.agentarts.test",
            "browser_name": "demo",
            "api_key": "ak-invalid",
        }
    )
    rt = _make_runtime(
        BrowserInstanceConfig(
            key="fail-s1", resource_provider="agentarts", owner_scope="fail-s1"
        ),
        tmp_path,
    )
    with pytest.raises(RuntimeResourceNonRetryableError):
        await rt.acquire_task_resources()


def test_t12_static_boundary_zero_vendor_or_cdp_tokens_in_base_layers() -> None:
    """T12: M1/M2/M3 base modules contain zero vendor or new CDP field tokens."""
    forbidden = re.compile(
        r"agentarts|huaweicloud|cdp_headers|automation_stream|X-Hw-Agentarts",
        re.IGNORECASE,
    )
    jws_root = Path(__file__).resolve().parents[3]
    base_files = [
        jws_root / "jiuwenswarm/server/runtime/runtime_resource_lifecycle.py",
        jws_root / "jiuwenswarm/agents/harness/common/browser_env.py",
        jws_root / "jiuwenswarm/extensions/loader.py",
    ]
    for path in base_files:
        text = path.read_text(encoding="utf-8")
        assert forbidden.search(text) is None, f"Vendor token leaked in {path}"
