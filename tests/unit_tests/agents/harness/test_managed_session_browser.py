# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the wheel's session binding against the actual SDK contracts."""

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.harness.tools.browser_move.playwright_runtime.config import (
    BrowserInstanceConfig, BrowserRunGuardrails, RuntimeSettings, build_playwright_mcp_config,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.runtime import BrowserAgentRuntime

from jiuwenswarm.agents.harness.common import session_browser
from jiuwenswarm.agents.harness.common.rails.permissions.tool_capabilities import classify_tool


@pytest.fixture
def settings(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith(("PLAYWRIGHT_", "BROWSER_", "JIUWENSWARM_ELECTRON", "JIUWENSWARM_BROWSER_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("BROWSER_DRIVER", "managed")
    monkeypatch.setattr(session_browser, "get_workspace_root_dir", lambda: tmp_path)
    return RuntimeSettings("test", "", "", "test", build_playwright_mcp_config(), BrowserRunGuardrails())


def _runtime(settings):
    return BrowserAgentRuntime(
        settings.provider, settings.api_key, settings.api_base, settings.model_name,
        settings.mcp_cfg, settings.guardrails, instance=settings.instance,
    )


def test_conversation_owns_profile_mcp_and_tracking_files(settings, tmp_path, monkeypatch):
    a = session_browser.apply_session_browser_settings(settings, "../a/b")
    again = session_browser.apply_session_browser_settings(settings, "../a/b")
    b = session_browser.apply_session_browser_settings(settings, "../a-b")
    assert a == again
    assert a.instance != b.instance
    assert a.mcp_cfg.server_name != b.mcp_cfg.server_name
    assert a.mcp_cfg.server_id != b.mcp_cfg.server_id
    assert settings.instance is None
    assert a.guardrails is settings.guardrails and a.decision is settings.decision
    assert a.mcp_cfg.params["args"] == settings.mcp_cfg.params["args"]
    assert a.instance.managed_port == 0
    for scoped in (a, b):
        home = tmp_path / ".browser-sessions" / scoped.instance.key
        assert Path(scoped.instance.user_data_dir) == home / "chrome"
        assert Path(scoped.mcp_cfg.params["cwd"]) == home / "runtime"
        assert not home.exists()  # building a non-browser chat launches and creates nothing
        qualified = f"mcp_{scoped.mcp_cfg.server_name}_browser_click"
        assert classify_tool(qualified).category == classify_tool("mcp_playwright-official_browser_click").category
        assert classify_tool(f"{qualified}_other").category != "browser"
    monkeypatch.setattr(session_browser, "get_workspace_root_dir", lambda: tmp_path / "other-tenant")
    assert session_browser.apply_session_browser_settings(settings, "../a/b").instance.key != a.instance.key


@pytest.mark.asyncio
async def test_distinct_chat_enters_while_same_chat_waits(settings):
    a, again, b = [
        _runtime(session_browser.apply_session_browser_settings(settings, sid)) for sid in ("a", "a", "b")
    ]
    await a.acquire_task_resources()
    queued = asyncio.create_task(again.acquire_task_resources())
    try:
        await asyncio.wait_for(b.acquire_task_resources(), timeout=2)
        await asyncio.sleep(0)
        assert not queued.done()
        await a.release_task_resources()
        await asyncio.wait_for(queued, timeout=2)
    finally:
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        for runtime in (a, again, b):
            if runtime.task_resources_acquired:
                await runtime.release_task_resources()


@pytest.mark.parametrize("driver", ["remote", "extension"])
def test_explicit_drivers_keep_their_backend(settings, monkeypatch, driver):
    monkeypatch.setenv("BROWSER_DRIVER", driver)
    assert session_browser.apply_session_browser_settings(settings, "a") is settings


@pytest.mark.parametrize("args", [["--cdp-endpoint", "http://localhost:9222"], ["--extension"]])
def test_command_override_preserves_the_explicit_connection(settings, args):
    cfg = settings.mcp_cfg.model_copy(update={"params": {"args": args}})
    supplied = replace(settings, mcp_cfg=cfg)
    assert session_browser.apply_session_browser_settings(supplied, "chat") is supplied


@pytest.mark.parametrize("mode", ["deep", "code"])
@pytest.mark.parametrize("global_store", [False, True])
def test_single_agent_assembles_the_session_browser(settings, monkeypatch, mode, global_store):
    from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    model = Model(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="offline", api_base="http://127.0.0.1:1"),
        model_config=ModelRequestConfig(model="offline"),
    )
    adapter = (JiuwenSwarmCodeAdapter if mode == "code" else JiuWenSwarmDeepAdapter)()
    adapter.mark_as_session_scoped("example")
    monkeypatch.setattr(adapter, "_browser_runtime_enabled", lambda: True)
    monkeypatch.setattr(adapter, "_sync_browser_runtime_environment", lambda *args, **kwargs: None)
    monkeypatch.setattr(adapter, "_sync_mcp_credentials_environment", lambda: None)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")
    config = {"subagents": {name: {"enabled": False} for name in ("statusline-setup", "explore_agent", "plan_agent")}}
    if global_store:
        monkeypatch.setenv("BROWSER_PROFILE_STORE_PATH", "shared-store.json")
    specs, _ = adapter._build_configured_subagents(model, config, {})
    browsers = [spec for spec in specs or [] if spec.agent_card.name == "browser_agent"]
    if global_store:
        assert not browsers
        assert adapter._browser_runtime_settings is None
    else:
        (browser,) = browsers
        expected = session_browser.apply_session_browser_settings(settings, "example")
        assert browser.factory_kwargs["settings"].instance == expected.instance
        if mode == "code":
            assert browser.factory_kwargs["auto_create_workspace"] is False


def test_electron_remote_extension_and_existing_instance_are_not_rebound(settings, monkeypatch):
    assert session_browser.apply_session_browser_settings(settings, "") is settings
    member = replace(settings, instance=BrowserInstanceConfig(key="swarm-member"))
    assert session_browser.apply_session_browser_settings(member, "chat") is member
    for env in ({"PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://127.0.0.1:9222"}, {"PLAYWRIGHT_MCP_EXTENSION": "true"}):
        external = replace(settings, mcp_cfg=settings.mcp_cfg.model_copy(update={"params": {"env": env}}))
        assert session_browser.apply_session_browser_settings(external, "a") is external
    monkeypatch.setenv("BROWSER_DRIVER", "remote")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://127.0.0.1:4511")
    bound = session_browser.apply_session_browser_settings(settings, "chat")
    assert bound.instance is None
    assert bound.mcp_cfg.params["env"]["PLAYWRIGHT_MCP_SESSION_ID"] == "chat"
    assert bound.mcp_cfg.server_name == "playwright-official"


@pytest.mark.asyncio
async def test_settings_restart_matches_only_owned_chat_keys(settings, tmp_path):
    from jiuwenswarm.server.handlers.ops import _reset_requested_browser_runtime_if_available

    owned = session_browser.apply_session_browser_settings(settings, "a").instance
    Path(owned.user_data_dir).mkdir(parents=True)
    (tmp_path / ".browser-sessions" / "swarm_member").mkdir()
    reset = AsyncMock(return_value=1)
    browser_move = SimpleNamespace(reset_managed_browser_runtime=reset)
    old = {"display_mode": "headed", "browser_binary": "previous/chrome"}
    params = dict(old, profile_name="jiuwenclaw", browser_key="")
    assert await _reset_requested_browser_runtime_if_available(browser_move, params) == 2
    assert [c.kwargs for c in reset.await_args_list] == [params, dict(old, profile_name=owned.key, browser_key=owned.key)]
    reset.reset_mock()
    member = dict(old, profile_name="member", browser_key="member")
    assert await _reset_requested_browser_runtime_if_available(browser_move, member) == 1
    reset.assert_awaited_once_with(**member)
