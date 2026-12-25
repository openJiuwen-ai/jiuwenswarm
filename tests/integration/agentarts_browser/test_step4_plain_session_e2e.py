# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""M5 Step 4 cross-repo E2E test: minimal plain-session closed loop.

Exercises the REAL M1 + M2 + M3 + M4 stack together (no FakeProvider):
- M1: SessionRuntimeResourceRegistry + RuntimeResourceLease
- M2: BrowserAgentRuntime + BrowserService + derive_scoped_mcp_ids
- M3: runtime_resource_lifecycle (startup / build / disconnect / delete / shutdown)
- M4: ExtensionLoader + AgentArtsSessionManager + ControlledTempConfigManager
Only the Huawei Cloud REST transport and remote stdio MCP process are mocked.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from openjiuwen.core.foundation.runtime_resource import (
    SessionRuntimeResourceRegistry,
)
from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.core.runner.callback.framework import AsyncCallbackFramework
from openjiuwen.harness.tools.browser_move.playwright_runtime.config import (
    BrowserRunGuardrails,
    derive_scoped_mcp_ids,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.runtime import (
    BrowserAgentRuntime,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.service_registry import (
    BROWSER_SERVICE_REGISTRY,
)

from jiuwenswarm.extensions.agentarts_browser.client import (
    CloudSessionInfo,
    CloudSessionStatus,
)
from jiuwenswarm.extensions.agentarts_browser.config import PROVIDER_NAME
from jiuwenswarm.extensions.agentarts_browser.manager import AgentArtsSessionManager
from jiuwenswarm.extensions.loader import ExtensionLoader
from jiuwenswarm.extensions.registry import ExtensionRegistry
from jiuwenswarm.server.runtime import runtime_resource_lifecycle as rrl

_EXT_ROOT = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm"
    / "extensions"
    / "agentarts_browser"
)


class MockCloudRestClient:
    """In-memory stand-in for AgentArtsClient REST endpoints (zero WS/CDP)."""

    def __init__(self) -> None:
        self._seq = 0
        self.live: dict[str, CloudSessionStatus] = {}
        self.events: list[tuple[str, str]] = []
        self.start_count = 0
        self.get_count = 0
        self.stop_count = 0

    async def start_session(
        self, name: str, session_timeout: int = 900, *, timeout_s: float | None = None
    ) -> CloudSessionInfo:
        del name, session_timeout, timeout_s
        self._seq += 1
        self.start_count += 1
        sid = f"b{self._seq + 6}-1111-2222-3333-444444444444"
        ep = "wss://api.agentarts.test/v1/browsers/demo/automation"
        self.live[sid] = CloudSessionStatus(
            session_id=sid, status="RUNNING", stream_endpoint=ep
        )
        self.events.append(("sessions-start", sid))
        return CloudSessionInfo(session_id=sid, stream_endpoint=ep)

    async def show_session(
        self, session_id: str, *, timeout_s: float | None = None
    ) -> CloudSessionStatus | None:
        del timeout_s
        self.get_count += 1
        self.events.append(("sessions-get", session_id))
        return self.live.get(session_id)

    async def stop_session(
        self, session_id: str, *, timeout_s: float | None = None
    ) -> bool:
        del timeout_s
        self.stop_count += 1
        self.events.append(("sessions-stop", session_id))
        self.live.pop(session_id, None)
        return True

    @staticmethod
    async def aclose() -> None:
        return None


def _make_fake_mcp_tool(responses: dict[str, Any]):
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


def _healthy_page_responses(url: str = "https://portal.test/form") -> dict[str, Any]:
    return {
        "browser_tabs": {
            "result": f"- 0: (current) [Form]({url})",
            "is_error": False,
        },
        "browser_snapshot": {
            "result": "- document\n  - textbox 'Amount'",
            "is_error": False,
        },
        "browser_run_code_unsafe": {
            "result": json.dumps(
                {"ok": True, "url": url, "tabs": [{"url": url, "title": "Form"}]}
            ),
            "is_error": False,
        },
    }


def _build_runtime_for_session(
    session_id: str, config_base: dict[str, Any], tmp_cwd: Path
) -> BrowserAgentRuntime:
    instance = rrl.build_configured_browser_instance(
        config_base,
        parent_session_id=session_id,
        slot_key=session_id,
    )
    assert instance is not None
    _, server_id, server_name = derive_scoped_mcp_ids(session_id, revision=0)
    mcp_cfg = McpServerConfig(
        server_id=server_id,
        server_name=server_name,
        server_path="stdio://playwright",
        client_type="stdio",
        params={
            "command": "npx",
            "args": ["@playwright/mcp", "--caps=vision"],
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


@pytest.fixture(autouse=True)
async def _clean_global_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BROWSER_RESOURCE_PROVIDER", raising=False)
    for k in (
        "AGENTARTS_BROWSER_ENDPOINT",
        "AGENTARTS_BROWSER_NAME",
        "AGENTARTS_BROWSER_API_KEY",
        "AGENTARTS_BROWSER_PREWARM_COUNT",
        "AGENTARTS_BROWSER_MAX_SESSIONS",
    ):
        monkeypatch.delenv(k, raising=False)
    BROWSER_SERVICE_REGISTRY.clear()
    SessionRuntimeResourceRegistry.clear()
    rrl._STARTED_PROVIDERS.clear()
    yield
    await rrl.shutdown_runtime_resources()
    BROWSER_SERVICE_REGISTRY.clear()
    SessionRuntimeResourceRegistry.clear()


async def test_step4_plain_session_five_stage_closed_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M5 Step 4 ①~⑤: real M1+M2+M3+M4 plain-session E2E lifecycle."""
    monkeypatch.setattr(rrl, "is_enterprise", lambda: False)
    before_env = dict(os.environ)

    # Load real extension via ExtensionLoader to prove discovery & lazy registration.
    registry = ExtensionRegistry(
        AsyncCallbackFramework(), {}, logging.getLogger("test.step4")
    )
    loaded = await ExtensionLoader(registry).load_extension(_EXT_ROOT)
    assert loaded is not None
    assert PROVIDER_NAME in SessionRuntimeResourceRegistry.list_names()

    # Replace registered manager with same real AgentArtsSessionManager class,
    # injecting only mock REST client and tmp_path temp_root.
    rest_client = MockCloudRestClient()
    start_calls = 0
    manager = AgentArtsSessionManager(
        client_factory=lambda _cfg: rest_client,
        reaper_interval_s=0,
        temp_root=tmp_path / "agentarts_tmp",
    )
    orig_start = manager.start

    async def _counted_start(cfg=None) -> None:
        nonlocal start_calls
        start_calls += 1
        await orig_start(cfg)

    manager.start = _counted_start  # type: ignore[method-assign]
    SessionRuntimeResourceRegistry.register(PROVIDER_NAME, manager, overwrite=True)

    config_base = {
        "browser": {
            "resource_provider": "agentarts",
            "agentarts": {
                "endpoint": "api.agentarts.test",
                "browser_name": "demo",
                "api_key": "ak-step4-secret",
                "prewarm_count": 0,
                "max_sessions": 2,
            },
        }
    }

    added_mcp_configs: list[McpServerConfig] = []
    removed_server_ids: list[str] = []

    async def _fake_add_mcp(cfg: McpServerConfig, **_kwargs: Any) -> Any:
        added_mcp_configs.append(cfg)
        return SimpleNamespace(is_ok=lambda: True)

    async def _fake_remove_mcp(server_id: str, **_kwargs: Any) -> Any:
        removed_server_ids.append(server_id)
        return SimpleNamespace(is_ok=lambda: True)

    # ① Startup once + idempotency; plain sessions A & B without browser -> 0 creates.
    assert await rrl.start_configured_runtime_resources(config_base) is True
    assert await rrl.start_configured_runtime_resources(config_base) is True
    assert start_calls == 1
    assert rest_client.start_count == 0

    rt_a = _build_runtime_for_session("sess-A", config_base, tmp_path)
    rt_b = _build_runtime_for_session("sess-B", config_base, tmp_path)
    assert rest_client.start_count == 0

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
            side_effect=_fake_add_mcp,
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "service.Runner.resource_mgr.remove_mcp_server",
            side_effect=_fake_remove_mcp,
        ),
        patch(
            "openjiuwen.harness.tools.browser_move.playwright_runtime."
            "runtime.Runner.resource_mgr.get_mcp_tool",
            side_effect=_make_fake_mcp_tool(_healthy_page_responses()),
        ),
    ):
        # ② Session A round 1: creates B7, verifies page, marks ready, cleans temp file.
        await rt_a.acquire_task_resources()
        lease_a1 = rt_a.service._active_lease
        assert lease_a1 is not None
        tmp_a1 = Path(lease_a1.extra_args[1])
        assert tmp_a1.exists()
        await rt_a.ensure_runtime_ready()
        assert manager.store.bindings["sess-A"].delivered is True
        await rt_a.release_task_resources()

        assert rest_client.start_count == 1
        assert rest_client.stop_count == 0
        assert not tmp_a1.exists()
        assert "sess-A" in manager.store.bindings
        b7_id = lease_a1.lease_id

        # ③ Session A round 2: sessions-get(B7) alive -> reuses B7 with new use_id.
        await rt_a.acquire_task_resources()
        lease_a2 = rt_a.service._active_lease
        assert lease_a2 is not None
        assert lease_a2.lease_id == b7_id
        assert lease_a2.use_id != lease_a1.use_id
        await rt_a.ensure_runtime_ready()
        await rt_a.release_task_resources()

        assert rest_client.start_count == 1
        assert rest_client.get_count >= 1
        assert rest_client.stop_count == 0

        # ④ Session B creates B8 (distinct server_id & server_name vs A).
        await rt_b.acquire_task_resources()
        lease_b1 = rt_b.service._active_lease
        assert lease_b1 is not None
        b8_id = lease_b1.lease_id
        assert b8_id != b7_id
        await rt_b.ensure_runtime_ready()
        cfg_a = added_mcp_configs[0]
        cfg_b = added_mcp_configs[-1]
        assert cfg_a.server_id != cfg_b.server_id
        assert cfg_a.server_name != cfg_b.server_name
        await rt_b.release_task_resources()
        assert rest_client.start_count == 2

        # Disconnect on A closes ONLY local MCP, never stops B7 or removes binding.
        await rrl.close_local_runtime_resources_for_session("sess-A")
        assert rest_client.stop_count == 0
        assert "sess-A" in manager.store.bindings

        # ⑤ Explicit delete A stops ONLY B7; B continues using B8; delete B stops B8.
        await rrl.release_runtime_resources_for_session("sess-A")
        assert rest_client.stop_count == 1
        assert ("sessions-stop", b7_id) in rest_client.events
        assert b8_id in rest_client.live
        assert "sess-A" not in manager.store.bindings

        await rt_b.acquire_task_resources()
        lease_b2 = rt_b.service._active_lease
        assert lease_b2 is not None and lease_b2.lease_id == b8_id
        await rt_b.ensure_runtime_ready()
        await rt_b.release_task_resources()

        await rrl.release_runtime_resources_for_session("sess-B")
        assert rest_client.stop_count == 2
        assert ("sessions-stop", b8_id) in rest_client.events
        assert len(rest_client.live) == 0

    # Zero leftover temp config files & zero os.environ mutation.
    proc_dir = manager.temp_manager.process_dir
    assert proc_dir is not None
    assert list(proc_dir.glob("cfg-*.json")) == []
    assert dict(os.environ) == before_env
