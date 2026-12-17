# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for M3 host runtime resource configuration, assembly and lifecycle."""

from __future__ import annotations

import asyncio
import copy
import inspect
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openjiuwen.core.foundation.llm.schema.config import ModelRequestConfig
from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceError,
    RuntimeResourceLease,
    RuntimeResourceScope,
    SessionRuntimeResourceRegistry,
)

from jiuwenswarm.agents.harness.common import browser_env
from jiuwenswarm.agents.harness.common.browser_env import (
    resolve_browser_resource_provider,
    resolve_browser_resource_provider_config,
    sync_browser_runtime_environment,
)
from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.agents.swarm.providers.code_subagents import (
    _PARENT_MODEL_EXTRAS_KEY,
    build_swarm_browser_agent,
)
from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
from jiuwenswarm.server.handlers.session import (
    get_conversation_history,
    handle_session_delete,
)
from jiuwenswarm.server.handlers.team import handle_team_delete
from jiuwenswarm.server.runtime import runtime_resource_lifecycle as lifecycle
from jiuwenswarm.server.runtime.agent_adapter.deep.adapter_statics import (
    _browser_runtime_enabled,
)
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.runtime_resource_lifecycle import (
    _HostRuntimeResourceNoticeEmitter,
    build_configured_browser_instance,
    build_session_resource_owner_scope,
    parse_owner_scope_session_id,
    resolve_tenant_scope_namespace,
    shutdown_runtime_resources,
    start_configured_runtime_resources,
)
from jiuwenswarm.server.runtime.session import session_history
from jiuwenswarm.server.runtime.tenant_context import (
    bind_tenant_workspace_dirs,
    bind_workspace_key,
    clear_tenant_bindings,
    reset_tenant_workspace_dirs,
    reset_workspace_key,
)


class _StubProvider:
    """Minimal in-memory SessionRuntimeResourceProvider for host tests."""

    def __init__(
        self, name: str = "fake", *, start_error: Exception | None = None
    ) -> None:
        self.name = name
        self.start_error = start_error
        self.start_calls: list[dict[str, Any]] = []
        self.release_calls: list[tuple[str, str]] = []
        self.shutdown_calls = 0
        self.events: list[str] = []

    async def start(self, config: dict[str, Any] | None = None) -> None:
        self.start_calls.append(dict(config or {}))
        self.events.append("start")
        if self.start_error is not None:
            raise self.start_error

    async def acquire(
        self,
        scope: RuntimeResourceScope,
        *,
        context: dict[str, Any] | None = None,
    ) -> RuntimeResourceLease:
        del context
        return RuntimeResourceLease(
            lease_id=f"lease-{scope.slot_key}",
            use_id="use-1",
            owner_scope=scope.owner_scope,
            slot_key=scope.slot_key,
            provider_name=self.name,
        )

    async def mark_ready(self, slot_key: str, use_id: str) -> None:
        del slot_key, use_id

    async def finish_use(self, slot_key: str, use_id: str, *, reason: str = "") -> None:
        del slot_key, use_id, reason

    async def invalidate(
        self,
        slot_key: str,
        *,
        lease_id: str | None = None,
        use_id: str | None = None,
        reason: str = "",
    ) -> None:
        del slot_key, lease_id, use_id, reason

    async def release_owner_scope(
        self,
        owner_scope: str,
        *,
        reason: str = "",
        on_close_local: Any = None,
    ) -> None:
        self.events.append(f"closing:{owner_scope}")
        if on_close_local is not None:
            await on_close_local()
        self.release_calls.append((owner_scope, reason))
        self.events.append(f"stopped:{owner_scope}")

    async def shutdown(self) -> None:
        self.shutdown_calls += 1
        self.events.append("shutdown")


@pytest.fixture(autouse=True)
def _isolate_host_state():
    clear_tenant_bindings()
    SessionRuntimeResourceRegistry.clear()
    lifecycle._STARTED_PROVIDERS.clear()
    lifecycle._HOST_NOTICE_EMITTER = None
    AgentWebSocketServer.reset_instance()
    yield
    clear_tenant_bindings()
    SessionRuntimeResourceRegistry.clear()
    lifecycle._STARTED_PROVIDERS.clear()
    lifecycle._HOST_NOTICE_EMITTER = None
    AgentWebSocketServer.reset_instance()


def _fake_model() -> SimpleNamespace:
    return SimpleNamespace(
        model_client_config=SimpleNamespace(
            client_provider="openai",
            api_key="k",
            api_base="https://api.example.invalid/v1",
        ),
        model_config=ModelRequestConfig(model="test-model"),
    )


# ---------------------------------------------------------------------------
# 1. Config resolution & sync_browser_runtime_environment guard (T01 / T12)
# ---------------------------------------------------------------------------
class TestBrowserEnvExternalProvider:
    def test_provider_resolution_precedence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg = {"browser": {"resource_provider": "from_yaml"}}

        monkeypatch.delenv("BROWSER_RESOURCE_PROVIDER", raising=False)
        with patch.object(browser_env, "read_env_if_set", return_value=None):
            assert resolve_browser_resource_provider(cfg) == "from_yaml"
            assert resolve_browser_resource_provider({}) == ""

        monkeypatch.setenv("BROWSER_RESOURCE_PROVIDER", "from_os_env")
        with patch.object(browser_env, "read_env_if_set", return_value=None):
            assert resolve_browser_resource_provider(cfg) == "from_os_env"

        with patch.object(browser_env, "read_env_if_set", return_value="from_tip"):
            assert resolve_browser_resource_provider(cfg) == "from_tip"

    def test_opaque_provider_config_merges_browser_over_extensions_as_copy(
        self,
    ) -> None:
        cfg = {
            "extensions": {"fake": {"a": 1, "shared": "from_ext", "nested": {"x": 1}}},
            "browser": {"fake": {"b": 2, "shared": "from_browser"}},
        }
        snapshot = copy.deepcopy(cfg)

        resolved = resolve_browser_resource_provider_config("fake", cfg)
        assert resolved == {
            "a": 1,
            "b": 2,
            "shared": "from_browser",
            "nested": {"x": 1},
        }

        resolved["nested"]["x"] = 999
        assert cfg == snapshot
        assert resolve_browser_resource_provider_config("", cfg) == {}

    def test_sync_env_skips_local_driver_mutations_when_external_provider_enabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BROWSER_DRIVER", "remote")
        monkeypatch.setenv("PLAYWRIGHT_CDP_URL", "http://127.0.0.1:9222")
        monkeypatch.setenv("PLAYWRIGHT_MCP_ARGS", "@playwright/mcp")
        monkeypatch.delenv("BROWSER_MANAGED_ARGS", raising=False)
        env_before = dict(os.environ)

        with patch.object(browser_env, "read_env_if_set", return_value=None):
            result = sync_browser_runtime_environment(
                {"browser": {"resource_provider": "fake", "headless": True}}
            )

        assert result == "provider:fake"
        assert dict(os.environ) == env_before

    def test_browser_runtime_enabled_activates_when_external_provider_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("PLAYWRIGHT_RUNTIME_MCP_ENABLED", raising=False)
        monkeypatch.delenv("BROWSER_RUNTIME_MCP_ENABLED", raising=False)
        monkeypatch.setenv("BROWSER_RESOURCE_PROVIDER", "fake")
        with (
            patch(
                "jiuwenswarm.server.runtime.agent_adapter.deep.adapter_statics.read_env",
                return_value="",
            ),
            patch.object(browser_env, "read_env_if_set", return_value=None),
        ):
            assert _browser_runtime_enabled() is True


# ---------------------------------------------------------------------------
# 2. Multi-tenant namespace & Deep/Code/Team assembly (T04)
# ---------------------------------------------------------------------------
class TestMultiTenantNamespaceAndAssembly:
    def test_single_tenant_and_multi_tenant_namespace_derivation(
        self, tmp_path: Path
    ) -> None:
        with patch.object(lifecycle, "is_enterprise", return_value=False):
            assert resolve_tenant_scope_namespace() == ""
            assert build_session_resource_owner_scope("s1", scope_namespace="") == "s1"
            assert parse_owner_scope_session_id("s1") == ("", "s1")

        t1 = tmp_path / "tenant_one"
        t2 = tmp_path / "tenant_two"
        t1.mkdir()
        t2.mkdir()

        with patch.object(lifecycle, "is_enterprise", return_value=True):
            # Missing tenant_root in enterprise mode fails closed.
            with pytest.raises(RuntimeResourceError, match="tenant_root"):
                resolve_tenant_scope_namespace(require_if_enterprise=True)

            tok1 = bind_tenant_workspace_dirs(
                jiuwenclaw_workspace=str(t1 / "agent" / "jiuwenclaw_workspace"),
                agent_root=str(t1 / "agent"),
                tenant_root=str(t1),
            )
            ws1 = bind_workspace_key("projA")
            try:
                ns1 = resolve_tenant_scope_namespace()
                owner1 = build_session_resource_owner_scope("s1", scope_namespace=ns1)
                assert parse_owner_scope_session_id(owner1) == (ns1, "s1")
            finally:
                reset_workspace_key(ws1)
                reset_tenant_workspace_dirs(tok1)

            tok2 = bind_tenant_workspace_dirs(
                jiuwenclaw_workspace=str(t2 / "agent" / "jiuwenclaw_workspace"),
                agent_root=str(t2 / "agent"),
                tenant_root=str(t2),
            )
            ws2 = bind_workspace_key("projA")
            try:
                ns2 = resolve_tenant_scope_namespace()
                owner2 = build_session_resource_owner_scope("s1", scope_namespace=ns2)
            finally:
                reset_workspace_key(ws2)
                reset_tenant_workspace_dirs(tok2)

            assert ns1 != ns2
            assert owner1 != owner2

            # R1: deleting from <root>/workspace_review/agent/sessions without
            # bound ContextVars recovers the exact ws:review namespace, isolated
            # from ws:default for the same session_id.
            ws_review = tmp_path / "workspace_review"
            ws_default = tmp_path / "workspace_default"
            (ws_review / "agent" / "sessions").mkdir(parents=True)
            (ws_default / "agent" / "sessions").mkdir(parents=True)
            tok_r = bind_tenant_workspace_dirs(
                jiuwenclaw_workspace=str(ws_review / "agent" / "jiuwenclaw_workspace"),
                agent_root=str(ws_review / "agent"),
                tenant_root=str(ws_review),
            )
            wk_r = bind_workspace_key("review")
            try:
                ns_bound = resolve_tenant_scope_namespace()
            finally:
                reset_workspace_key(wk_r)
                reset_tenant_workspace_dirs(tok_r)
            ns_inferred = resolve_tenant_scope_namespace(
                sessions_root=ws_review / "agent" / "sessions",
                require_if_enterprise=False,
            )
            ns_default = resolve_tenant_scope_namespace(
                sessions_root=ws_default / "agent" / "sessions",
                require_if_enterprise=False,
            )
            assert ns_inferred == ns_bound
            assert ns_inferred != ns_default

    def test_prewarm_instance_retains_namespace_for_late_parent_session_binding(
        self, tmp_path: Path
    ) -> None:
        t1 = tmp_path / "tenant_prewarm"
        t1.mkdir()
        tok = bind_tenant_workspace_dirs(
            jiuwenclaw_workspace=str(t1 / "agent" / "jiuwenclaw_workspace"),
            agent_root=str(t1 / "agent"),
            tenant_root=str(t1),
        )
        try:
            with patch.object(browser_env, "read_env_if_set", return_value=None):
                inst = build_configured_browser_instance(
                    {"browser": {"resource_provider": "fake"}},
                    parent_session_id="",
                )
            assert inst is not None
            assert inst.resource_provider == "fake"
            assert inst.scope_namespace.startswith("tenant:")
            assert inst.owner_scope == ""
        finally:
            reset_tenant_workspace_dirs(tok)

    def test_code_adapter_preserves_settings_in_browser_spec_factory_kwargs(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("BROWSER_RESOURCE_PROVIDER", "fake")
        adapter = object.__new__(JiuwenSwarmCodeAdapter)
        adapter._parent_session_id = "sess-code-1"
        adapter._workspace_dir = str(tmp_path)
        adapter._sys_operation = MagicMock()
        adapter._resolve_runtime_language = lambda: "cn"
        adapter._is_subagent_default_enabled = lambda cfg: False
        adapter._build_subagent_rails = lambda *a, **kw: []
        adapter._browser_runtime_enabled = lambda: True
        adapter._sync_browser_runtime_environment = MagicMock()

        captured: list[dict[str, Any]] = []

        def _fake_build_browser(model: Any, **kwargs: Any):
            del model
            captured.append(kwargs)
            return SimpleNamespace(factory_kwargs={"settings": "preserved-settings"})

        cfg_base = {"browser": {"resource_provider": "fake"}}
        react_cfg = {"subagents": {"browser_agent": {"max_iterations": 12}}}
        with (
            patch.object(browser_env, "read_env_if_set", return_value=None),
            patch.object(lifecycle, "is_enterprise", return_value=False),
            patch(
                "jiuwenswarm.server.runtime.agent_adapter.interface_code.build_browser_agent_config",
                side_effect=_fake_build_browser,
            ),
            patch(
                "jiuwenswarm.server.runtime.agent_adapter.interface_code.build_explore_agent_config",
                return_value=SimpleNamespace(factory_kwargs={}),
            ),
            patch(
                "jiuwenswarm.server.runtime.agent_adapter.interface_code.build_plan_agent_config",
                return_value=SimpleNamespace(factory_kwargs={}),
            ),
            patch(
                "jiuwenswarm.server.runtime.agent_adapter.interface_code.build_code_agent_config",
                return_value=SimpleNamespace(factory_kwargs={}),
            ),
        ):
            subagents, _ = adapter._build_configured_subagents(
                _fake_model(),
                react_cfg,
                config_base=cfg_base,
            )

        assert captured
        inst = captured[0]["browser_instance"]
        assert inst.resource_provider == "fake"
        assert inst.owner_scope == "sess-code-1"
        assert subagents is not None
        browser_spec = subagents[-1]
        assert browser_spec.factory_kwargs["settings"] == "preserved-settings"
        assert browser_spec.factory_kwargs["auto_create_workspace"] is False

    def test_deep_adapter_passes_browser_instance_for_external_provider(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("BROWSER_RESOURCE_PROVIDER", "fake")
        adapter = object.__new__(JiuWenSwarmDeepAdapter)
        adapter._parent_session_id = "sess-deep-1"
        adapter._workspace_dir = str(tmp_path)
        adapter._sys_operation = MagicMock()
        adapter._model_cache = None
        adapter._resolve_runtime_language = lambda: "cn"
        adapter._is_subagent_default_enabled = lambda cfg: False
        adapter._build_subagent_rails = lambda *a, **kw: []
        adapter._browser_runtime_enabled = lambda: True
        adapter._sync_browser_runtime_environment = MagicMock()

        captured: list[dict[str, Any]] = []

        def _fake_build_browser(model: Any, **kwargs: Any):
            del model
            captured.append(kwargs)
            return SimpleNamespace(factory_kwargs={"settings": "deep-settings"})

        cfg_base = {"browser": {"resource_provider": "fake"}}
        react_cfg = {"subagents": {"browser_agent": {"max_iterations": 10}}}
        with (
            patch.object(browser_env, "read_env_if_set", return_value=None),
            patch.object(lifecycle, "is_enterprise", return_value=False),
            patch(
                "jiuwenswarm.server.runtime.agent_adapter.interface_deep.build_browser_agent_config",
                side_effect=_fake_build_browser,
            ),
            patch(
                "jiuwenswarm.server.runtime.agent_adapter.interface_deep._load_custom_subagents",
                return_value=[],
            ),
        ):
            adapter._build_configured_subagents(
                _fake_model(),
                react_cfg,
                config_base=cfg_base,
            )

        assert captured
        inst = captured[0]["browser_instance"]
        assert inst.resource_provider == "fake"
        assert inst.owner_scope == "sess-deep-1"

    def test_team_browser_assembly_member_isolation_and_unnamed_fail_closed(
        self,
    ) -> None:
        cfg = {"browser": {"resource_provider": "fake"}}

        def _ctx(
            member_name: str, role: str, session_id: str = "team-s1"
        ) -> SwarmBuildContext:
            return SwarmBuildContext(
                config=cfg,
                member_name=member_name,
                role=role,
                session_id=session_id,
                extras={_PARENT_MODEL_EXTRAS_KEY: _fake_model()},
            )

        with (
            patch.object(browser_env, "read_env_if_set", return_value=None),
            patch.object(lifecycle, "is_enterprise", return_value=False),
        ):
            spec_alice = build_swarm_browser_agent({}, _ctx("alice", "teammate"))
            spec_bob = build_swarm_browser_agent({}, _ctx("bob", "teammate"))
            spec_leader = build_swarm_browser_agent({}, _ctx("", "leader"))

            inst_alice = spec_alice.factory_kwargs["settings"].instance
            inst_bob = spec_bob.factory_kwargs["settings"].instance
            inst_leader = spec_leader.factory_kwargs["settings"].instance

            assert inst_alice.owner_scope == "team-s1"
            assert inst_alice.key == "team-s1::alice"
            assert inst_bob.owner_scope == "team-s1"
            assert inst_bob.key == "team-s1::bob"
            assert inst_leader.owner_scope == "team-s1"
            assert inst_leader.key == "team-s1::leader"
            assert spec_alice.factory_kwargs["auto_create_workspace"] is False

            # Unnamed non-leader teammate or empty role must fail closed.
            with pytest.raises(RuntimeResourceError, match="member_name"):
                build_swarm_browser_agent({}, _ctx("", "teammate"))
            with pytest.raises(RuntimeResourceError, match="member_name"):
                build_swarm_browser_agent({}, _ctx("", ""))
            with pytest.raises(RuntimeResourceError, match="session_id"):
                build_swarm_browser_agent({}, _ctx("alice", "teammate", session_id=""))


# ---------------------------------------------------------------------------
# 3. Startup anti-reentry & four lifecycle hooks (T02 / T09 / T10)
# ---------------------------------------------------------------------------
class TestStartupAndFourLifecycleHooks:
    @pytest.mark.asyncio
    async def test_startup_idempotent_registration_not_activation_and_non_blocking(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("BROWSER_RESOURCE_PROVIDER", raising=False)
        provider = _StubProvider("fake")
        SessionRuntimeResourceRegistry.register("fake", provider)

        with patch.object(browser_env, "read_env_if_set", return_value=None):
            # Registered but not enabled -> start NOT called.
            assert (
                await start_configured_runtime_resources(
                    {"browser": {"resource_provider": ""}}
                )
                is False
            )
            assert len(provider.start_calls) == 0

            # Enabled -> called once even across repeated invocations (e.g. reconnects).
            cfg = {
                "browser": {"resource_provider": "fake", "fake": {"prewarm_count": 2}}
            }
            assert await start_configured_runtime_resources(cfg) is True
            assert await start_configured_runtime_resources(cfg) is True
            assert len(provider.start_calls) == 1
            assert provider.start_calls[0] == {"prewarm_count": 2}

            # Unregistered provider -> returns False without raising.
            assert (
                await start_configured_runtime_resources(
                    {"browser": {"resource_provider": "missing"}}
                )
                is False
            )

            # Start failure returns False without blocking AgentServer startup.
            broken = _StubProvider("broken", start_error=RuntimeError("bad key"))
            SessionRuntimeResourceRegistry.register("broken", broken)
            assert (
                await start_configured_runtime_resources(
                    {"browser": {"resource_provider": "broken"}}
                )
                is False
            )

    @pytest.mark.asyncio
    async def test_disconnect_closes_only_local_mcp_and_never_releases_remote(
        self,
    ) -> None:
        provider = _StubProvider("fake")
        SessionRuntimeResourceRegistry.register("fake", provider)

        close_local_mock = AsyncMock(return_value=1)
        swarm = JiuWenSwarm()
        adapter = object.__new__(JiuWenSwarmDeepAdapter)
        adapter._is_session_scoped_adapter = True
        adapter._parent_session_id = "sess-A"
        adapter.is_session_active = lambda sid: False
        adapter.is_deep_agent_executing_for_session = lambda sid: False
        adapter.release_subagent_runtime_for_session = AsyncMock()
        adapter.cleanup = AsyncMock()
        swarm._adapter = adapter

        with (
            patch.object(lifecycle, "is_enterprise", return_value=False),
            patch.object(
                lifecycle.BrowserService,
                "close_mcp_bindings_for_owner",
                close_local_mock,
            ),
        ):
            await swarm.cleanup_session_runtime("sess-A")

        assert close_local_mock.await_count >= 1
        close_local_mock.assert_any_await("sess-A")
        assert provider.release_calls == []

    @pytest.mark.asyncio
    async def test_plain_session_delete_releases_target_only_in_three_step_order(
        self, tmp_path: Path
    ) -> None:
        provider = _StubProvider("fake")
        SessionRuntimeResourceRegistry.register("fake", provider)
        sessions_root = tmp_path / "sessions"
        (sessions_root / "sess-A").mkdir(parents=True)
        (sessions_root / "sess-B").mkdir(parents=True)

        async def _close_local(owner: str) -> int:
            provider.events.append(f"local_closed:{owner}")
            return 1

        sink = SimpleNamespace(send_unary=AsyncMock(), send_wire=AsyncMock())
        request = SimpleNamespace(
            request_id="req-del-1",
            channel_id="web",
            session_id="sess-A",
            params={"session_id": "sess-A"},
            metadata={},
        )
        ctx = SimpleNamespace(
            request=request,
            sink=sink,
            services=SimpleNamespace(
                agent_manager=MagicMock(),
                ensure_persistent_checkpointer_response=AsyncMock(return_value=None),
            ),
        )

        with (
            patch.object(lifecycle, "is_enterprise", return_value=False),
            patch.object(
                lifecycle.BrowserService,
                "close_mcp_bindings_for_owner",
                side_effect=_close_local,
            ),
            patch(
                "jiuwenswarm.server.handlers.session._sessions_dir_for_request",
                return_value=sessions_root,
            ),
            patch(
                "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
                return_value={"mode": "agent"},
            ),
            patch(
                "jiuwenswarm.server.runtime.session.session_metadata.remove_session_metadata_cache"
            ),
            patch(
                "jiuwenswarm.server.handlers.session._tenant_checkpoint_for_migration",
                AsyncMock(return_value=None),
            ),
            patch(
                "jiuwenswarm.server.runtime.session.kv_cache_product_hooks.evict_plan_session",
                AsyncMock(),
            ),
            patch("openjiuwen.core.runner.Runner.release", AsyncMock()),
        ):
            await handle_session_delete(ctx)

        assert provider.events == [
            "closing:sess-A",
            "local_closed:sess-A",
            "stopped:sess-A",
        ]
        assert provider.release_calls == [("sess-A", "session_delete")]
        assert (sessions_root / "sess-B").exists()

    @pytest.mark.asyncio
    async def test_team_session_delete_reclaims_owner_scope_and_shutdown_is_idempotent(
        self, tmp_path: Path
    ) -> None:
        provider = _StubProvider("fake")
        SessionRuntimeResourceRegistry.register("fake", provider)
        manager = TeamManager.__new__(TeamManager)
        manager._resolve_delete_session_team_name = MagicMock(return_value="team-1")
        manager.stop_session_runtime = AsyncMock()

        with (
            patch.object(lifecycle, "is_enterprise", return_value=False),
            patch.object(
                lifecycle.BrowserService,
                "close_mcp_bindings_for_owner",
                AsyncMock(return_value=2),
            ),
            patch(
                "jiuwenswarm.agents.harness.team.team_manager.kv_cache_hooks.stop_runtime_before_terminal_delete",
                AsyncMock(),
            ),
            patch(
                "jiuwenswarm.agents.harness.team.team_manager.Runner.delete_agent_team",
                AsyncMock(return_value=True),
            ),
        ):
            deleted = await manager.delete_session_runtime(
                "sess-team",
                reason="session.delete: ",
                sessions_root=tmp_path,
            )

        assert deleted is True
        assert provider.release_calls == [("sess-team", "team_session_delete")]

        # Graceful shutdown is idempotent and clears emitter & started set.
        lifecycle._STARTED_PROVIDERS.add("fake")
        SessionRuntimeResourceRegistry.register_notice_emitter(
            lifecycle.get_host_runtime_resource_notice_emitter()
        )
        await shutdown_runtime_resources()
        await shutdown_runtime_resources()
        assert provider.shutdown_calls == 2
        assert lifecycle._STARTED_PROVIDERS == set()
        assert SessionRuntimeResourceRegistry.get_notice_emitter() is None

    @pytest.mark.asyncio
    async def test_lifecycle_hooks_enforce_timeout_budget_on_hanging_provider(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.delenv("BROWSER_RESOURCE_PROVIDER", raising=False)
        monkeypatch.setattr(lifecycle, "_LIFECYCLE_TIMEOUT_SEC", 0.05)

        class _HangingProvider(_StubProvider):
            async def start(self, config: dict[str, Any] | None = None) -> None:
                del config
                await asyncio.Event().wait()

            async def release_owner_scope(
                self,
                owner_scope: str,
                *,
                reason: str = "",
                on_close_local: Any = None,
            ) -> None:
                del owner_scope, reason, on_close_local
                await asyncio.Event().wait()

            async def shutdown(self) -> None:
                await asyncio.Event().wait()

        provider = _HangingProvider("hanging")
        SessionRuntimeResourceRegistry.register("hanging", provider)

        with patch.object(browser_env, "read_env_if_set", return_value=None):
            t0 = time.monotonic()
            started = await start_configured_runtime_resources(
                {"browser": {"resource_provider": "hanging"}}
            )
            start_elapsed = time.monotonic() - t0

        assert started is False
        assert "hanging" not in lifecycle._STARTED_PROVIDERS
        assert start_elapsed < 1.0

        sessions_root = tmp_path / "sessions"
        (sessions_root / "sess-hang").mkdir(parents=True)
        runner_release = AsyncMock()
        sink = SimpleNamespace(send_unary=AsyncMock(), send_wire=AsyncMock())
        request = SimpleNamespace(
            request_id="req-del-hang",
            channel_id="web",
            session_id="sess-hang",
            params={"session_id": "sess-hang"},
            metadata={},
        )
        ctx = SimpleNamespace(
            request=request,
            sink=sink,
            services=SimpleNamespace(
                agent_manager=MagicMock(),
                ensure_persistent_checkpointer_response=AsyncMock(return_value=None),
            ),
        )

        with (
            patch.object(lifecycle, "is_enterprise", return_value=False),
            patch(
                "jiuwenswarm.server.handlers.session._sessions_dir_for_request",
                return_value=sessions_root,
            ),
            patch(
                "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
                return_value={"mode": "agent"},
            ),
            patch(
                "jiuwenswarm.server.runtime.session.session_metadata.remove_session_metadata_cache"
            ),
            patch(
                "jiuwenswarm.server.handlers.session._tenant_checkpoint_for_migration",
                AsyncMock(return_value=None),
            ),
            patch(
                "jiuwenswarm.server.runtime.session.kv_cache_product_hooks.evict_plan_session",
                AsyncMock(),
            ),
            patch("openjiuwen.core.runner.Runner.release", runner_release),
        ):
            t1 = time.monotonic()
            await handle_session_delete(ctx)
            release_elapsed = time.monotonic() - t1

        assert release_elapsed < 1.0
        assert runner_release.await_count == 1

        lifecycle._STARTED_PROVIDERS.add("hanging")
        SessionRuntimeResourceRegistry.register_notice_emitter(
            lifecycle.get_host_runtime_resource_notice_emitter()
        )
        t2 = time.monotonic()
        await shutdown_runtime_resources()
        shutdown_elapsed = time.monotonic() - t2

        assert shutdown_elapsed < 1.0
        assert lifecycle._STARTED_PROVIDERS == set()
        assert SessionRuntimeResourceRegistry.get_notice_emitter() is None

    @pytest.mark.asyncio
    async def test_team_delete_releases_all_team_sessions_before_rmtree(
        self, tmp_path: Path
    ) -> None:
        provider = _StubProvider("fake")
        SessionRuntimeResourceRegistry.register("fake", provider)
        sessions_root = tmp_path / "sessions"
        for sid in ("sess-t1", "sess-t2"):
            (sessions_root / sid).mkdir(parents=True)

        order: list[str] = []
        orig_release = provider.release_owner_scope

        async def _tracked_release(
            owner_scope: str,
            *,
            reason: str = "",
            on_close_local: Any = None,
        ) -> None:
            order.append(f"release:{owner_scope}")
            await orig_release(
                owner_scope, reason=reason, on_close_local=on_close_local
            )

        provider.release_owner_scope = _tracked_release  # type: ignore[method-assign]

        def _tracked_rmtree(path: Any) -> None:
            order.append(f"rmtree:{Path(path).name}")

        binding_store = SimpleNamespace(
            get=MagicMock(return_value=None),
            unbind_session=MagicMock(),
            delete=MagicMock(),
        )
        entity_store = SimpleNamespace(exists=MagicMock(return_value=True))
        sink = SimpleNamespace(send_unary=AsyncMock(), send_wire=AsyncMock())
        request = SimpleNamespace(
            request_id="req-team-del-1",
            channel_id="web",
            session_id="sess-t1",
            params={"team_name": "team-alpha", "mode": "team"},
            metadata={},
        )
        ctx = SimpleNamespace(
            request=request,
            sink=sink,
            services=SimpleNamespace(
                ensure_persistent_checkpointer_response=AsyncMock(return_value=None),
            ),
        )

        with (
            patch.object(lifecycle, "is_enterprise", return_value=False),
            patch.object(
                lifecycle.BrowserService,
                "close_mcp_bindings_for_owner",
                AsyncMock(return_value=1),
            ),
            patch(
                "jiuwenswarm.server.handlers.team._sessions_dir_for_request",
                return_value=sessions_root,
            ),
            patch(
                "jiuwenswarm.server.handlers.team._find_team_session_ids",
                AsyncMock(return_value=["sess-t1", "sess-t2"]),
            ),
            patch(
                "jiuwenswarm.server.handlers.team._request_user_id",
                return_value=None,
            ),
            patch(
                "jiuwenswarm.server.handlers.team.shared_team_memory_lifecycle",
                return_value=MagicMock(
                    __enter__=MagicMock(return_value=None),
                    __exit__=MagicMock(return_value=False),
                ),
            ),
            patch(
                "jiuwenswarm.server.handlers.team.delete_shared_team_memory_dir",
                AsyncMock(return_value="deleted"),
            ),
            patch(
                "jiuwenswarm.server.handlers.team._finish_team_catalog_delete",
            ),
            patch(
                "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
                return_value=binding_store,
            ),
            patch(
                "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store",
                return_value=entity_store,
            ),
            patch(
                "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
                return_value={"team_name": "team-alpha"},
            ),
            patch(
                "jiuwenswarm.server.runtime.session.session_metadata.resolve_session_runtime_team_name",
                return_value="team-alpha",
            ),
            patch(
                "jiuwenswarm.server.runtime.session.session_metadata.remove_session_metadata_cache",
            ),
            patch(
                "jiuwenswarm.agents.harness.team.kv_cache_hooks.stop_runtime_before_terminal_delete",
                AsyncMock(),
            ),
            patch(
                "openjiuwen.core.runner.Runner.delete_agent_team",
                AsyncMock(return_value=True),
            ),
            patch(
                "jiuwenswarm.server.handlers.team.shutil.rmtree",
                side_effect=_tracked_rmtree,
            ),
        ):
            await handle_team_delete(ctx)

        assert provider.release_calls == [
            ("sess-t1", "team_delete"),
            ("sess-t2", "team_delete"),
        ]
        assert order == [
            "release:sess-t1",
            "release:sess-t2",
            "rmtree:sess-t1",
            "rmtree:sess-t2",
        ]


# ---------------------------------------------------------------------------
# 4. Host RuntimeResourceNoticeEmitter (T06) & zero vendor check (T12)
# ---------------------------------------------------------------------------
class TestHostNoticeEmitterAndBoundaries:
    @pytest.mark.asyncio
    async def test_emit_notice_persists_dedups_pushes_and_supports_team_history(
        self, tmp_path: Path
    ) -> None:
        sessions_root = tmp_path / "sessions"
        (sessions_root / "sess-plain").mkdir(parents=True)
        (sessions_root / "sess-team").mkdir(parents=True)

        fake_server = SimpleNamespace(send_push=AsyncMock(return_value=1))
        AgentWebSocketServer._instance = fake_server  # type: ignore[assignment]
        emitter = _HostRuntimeResourceNoticeEmitter(sessions_root=sessions_root)

        with patch.object(lifecycle, "is_enterprise", return_value=False):
            ok1 = await emitter.emit_notice(
                "sess-plain", "sess-plain", "n-1", "Cloud browser recreated."
            )
            ok2 = await emitter.emit_notice(
                "sess-plain", "sess-plain", "n-1", "Cloud browser recreated."
            )

        assert ok1 is True
        assert ok2 is True
        assert fake_server.send_push.await_count == 1
        push_msg = fake_server.send_push.await_args.args[0]
        assert push_msg["payload"]["event_type"] == "chat.system_notice"
        assert push_msg["payload"]["notice_id"] == "n-1"

        plain_records = session_history.load_history_records(
            "sess-plain", sessions_root=str(sessions_root)
        )
        notice_records = [
            r for r in plain_records if r.get("event_type") == "chat.system_notice"
        ]
        assert len(notice_records) == 1
        assert notice_records[0]["content"] == "Cloud browser recreated."

        page = get_conversation_history(
            "sess-plain", 1, sessions_root=str(sessions_root)
        )
        assert page is not None
        assert page["total_pages"] == 1
        restored_notices = [
            m for m in page["messages"] if m.get("event_type") == "chat.system_notice"
        ]
        assert len(restored_notices) == 1
        assert restored_notices[0]["content"] == "Cloud browser recreated."

        # Team notice carries [alice] and is visible to team & alice, not bob.
        with patch.object(lifecycle, "is_enterprise", return_value=False):
            ok_team = await emitter.emit_notice(
                "sess-team",
                "sess-team::alice",
                "n-team-1",
                "Cloud browser recreated.",
            )
        assert ok_team is True

        with patch.object(
            session_history, "get_agent_sessions_dir", return_value=sessions_root
        ):
            team_records = session_history.read_team_history_records("sess-team")
            alice_records = session_history.read_member_history_records(
                "sess-team", "alice"
            )
            bob_records = session_history.read_member_history_records(
                "sess-team", "bob"
            )

        assert any(
            r.get("event_type") == "chat.system_notice"
            and "[alice]" in str(r.get("content"))
            for r in team_records
        )
        assert len(alice_records) == 1
        assert bob_records == []

    @pytest.mark.asyncio
    async def test_emit_notice_fails_on_invalid_or_write_error_and_retries(
        self, tmp_path: Path
    ) -> None:
        sessions_root = tmp_path / "sessions"
        (sessions_root / "sess-ok").mkdir(parents=True)
        emitter = _HostRuntimeResourceNoticeEmitter(sessions_root=sessions_root)

        with patch.object(lifecycle, "is_enterprise", return_value=False):
            # Missing session dir -> False
            assert (
                await emitter.emit_notice(
                    "sess-missing", "sess-missing", "n-miss", "msg"
                )
                is False
            )

            # Cross-tenant namespace mismatch -> False
            assert (
                await emitter.emit_notice(
                    "tenant:abc:ws:default::sess-ok",
                    "tenant:abc:ws:default::sess-ok",
                    "n-x",
                    "msg",
                )
                is False
            )

            # Disk write failure -> False, does NOT mark dedup set.
            with patch.object(
                session_history,
                "append_history_record",
                side_effect=OSError("disk full"),
            ):
                assert (
                    await emitter.emit_notice("sess-ok", "sess-ok", "n-retry", "msg")
                    is False
                )

            # Recovery retry with same notice_id succeeds!
            assert (
                await emitter.emit_notice("sess-ok", "sess-ok", "n-retry", "msg")
                is True
            )

            # R8: a fresh emitter (or post-cancel retry) deduplicates against
            # persisted history so the notice is not duplicated on disk.
            fresh_emitter = _HostRuntimeResourceNoticeEmitter(
                sessions_root=sessions_root
            )
            assert (
                await fresh_emitter.emit_notice("sess-ok", "sess-ok", "n-retry", "msg")
                is True
            )
            rows = [
                r
                for r in session_history.load_history_records(
                    "sess-ok", sessions_root=str(sessions_root)
                )
                if r.get("event_type") == "chat.system_notice"
            ]
            assert len(rows) == 1

    def test_m3_host_modules_contain_zero_vendor_or_cdp_tokens(self) -> None:
        for mod in (browser_env, lifecycle):
            text = Path(inspect.getfile(mod)).read_text(encoding="utf-8").lower()
            for token in (
                "agentarts",
                "huaweicloud",
                "automation_stream",
                "cdp_headers",
            ):
                assert token not in text, (
                    f"Forbidden token {token!r} found in {mod.__name__}"
                )
