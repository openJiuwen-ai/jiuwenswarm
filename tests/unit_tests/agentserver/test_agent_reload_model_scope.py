# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""模型配置（reload_scopes 含 "model"）是所有 channel 共享的全局配置段。

web 通道保存模型配置时, reload_options 带 target_channel_id="web" +
reload_scopes=["model"]。若 AgentManager 仍按 target_channel 窄化只 reload
web, IM 长连接通道（xiaoyi 等）的 agent 不会收到热更新, 其 session adapter
继续用旧错误模型, 用户只能 /new_session 才能恢复。

回归: model scope 变更时, 即使带 target_channel_id 也必须 fan-out 到全部
channel 的 agent。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from jiuwenswarm.server.runtime import agent_manager as agent_manager_module


class FakeAgent:
    def __init__(self) -> None:
        self.reload_calls: list[dict] = []

    async def reload_agent_config(self, *args, **kwargs):
        self.reload_calls.append({"args": args, "kwargs": kwargs})


class FakeTeamManager:
    def __init__(self, channel_id, calls):
        self.channel_id = channel_id
        self.calls = calls

    async def update_evolution_config(self, config):
        self.calls.append((self.channel_id, config))


def _build_manager(monkeypatch, *, agents: dict[str, dict[str, FakeAgent]]):
    manager = agent_manager_module.AgentManager()
    manager.agents = agents
    team_updates: list = []
    monkeypatch.setattr(
        agent_manager_module,
        "get_team_manager",
        lambda channel_id: FakeTeamManager(channel_id, team_updates),
    )
    return manager, team_updates


@pytest.mark.asyncio
async def test_model_scope_fans_out_to_all_channels_even_with_target_channel(monkeypatch):
    """target_channel_id='web' + reload_scopes={'model'} → 全 channel 都要 reload."""
    web_agent = FakeAgent()
    xiaoyi_agent = FakeAgent()
    tui_agent = FakeAgent()
    manager, team_updates = _build_manager(
        monkeypatch,
        agents={
            "web": {"agent": web_agent},
            "xiaoyi": {"agent": xiaoyi_agent},
            "tui": {"code": tui_agent},
        },
    )

    config = {"models": {"defaults": [{"model_name": "GLM-5.2"}]}}
    env = {"MODEL_NAME": "GLM-5.2"}
    await manager.reload_agents_config(
        config,
        env,
        target_channel_id="web",
        reload_scopes={"model"},
    )

    # Every channel's agent got reloaded — including xiaoyi (the IM long-conn channel
    # that was previously left stale, forcing users to /new_session to recover).
    assert len(web_agent.reload_calls) == 1
    assert len(xiaoyi_agent.reload_calls) == 1, (
        "xiaoyi agent must be reloaded on model-scope change; leaving it stale is the bug"
    )
    assert len(tui_agent.reload_calls) == 1
    # All fan-out reloads carry the same config + env (no per-session scoping here).
    for agent in (web_agent, xiaoyi_agent, tui_agent):
        call = agent.reload_calls[0]
        assert call["kwargs"]["config_base"] is config
        assert call["kwargs"]["env_overrides"] == env
        assert "target_session_id" not in call["kwargs"]
    # Team evolution config is also refreshed for every channel.
    assert {cid for cid, _ in team_updates} == {"web", "xiaoyi", "tui"}


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["multimodal", "search"])
async def test_global_tool_scope_fans_out_to_all_channels_even_with_target_channel(
    monkeypatch,
    scope,
):
    web_agent = FakeAgent()
    xiaoyi_agent = FakeAgent()
    manager, _ = _build_manager(
        monkeypatch,
        agents={"web": {"agent": web_agent}, "xiaoyi": {"agent": xiaoyi_agent}},
    )

    await manager.reload_agents_config(
        {"models": {"vision": {}}},
        {"VISION_ENABLED": "true"},
        target_channel_id="web",
        reload_scopes={scope},
    )

    assert len(web_agent.reload_calls) == 1
    assert len(xiaoyi_agent.reload_calls) == 1


@pytest.mark.asyncio
async def test_non_model_scope_still_narrows_to_target_channel(monkeypatch):
    """Non-model scopes (e.g. permissions/agent_runtime) keep the old target-channel
    narrowing; only global model and multimodal scopes fan out."""
    web_agent = FakeAgent()
    xiaoyi_agent = FakeAgent()
    manager, _ = _build_manager(
        monkeypatch,
        agents={"web": {"agent": web_agent}, "xiaoyi": {"agent": xiaoyi_agent}},
    )

    config = {"permissions": {"enabled": True}}
    await manager.reload_agents_config(
        config,
        {},
        target_channel_id="web",
        reload_scopes={"permissions"},
    )

    assert len(web_agent.reload_calls) == 1
    assert xiaoyi_agent.reload_calls == [], (
        "non-model scopes must still narrow to target_channel (no regression)"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", [None, {"multimodal"}, {"search"}])
@pytest.mark.parametrize("key", ["first-test-key", ""])
async def test_search_key_changes_refresh_all_sessions_and_mcp_after_env_update(monkeypatch, scopes, key):
    import os
    from jiuwenswarm.agents.harness.common.tools import mcp_toolkits

    monkeypatch.setenv("BOCHA_API_KEY", "old-test-key")
    observed = []
    refresh = MagicMock(side_effect=lambda: observed.append(os.environ.get("BOCHA_API_KEY")))
    monkeypatch.setattr(mcp_toolkits, "refresh_mcp_paid_search_tools", refresh)
    web_agent, im_agent = FakeAgent(), FakeAgent()
    manager, _ = _build_manager(
        monkeypatch, agents={"web": {"agent": web_agent}, "im": {"agent": im_agent}},
    )
    await manager.reload_agents_config(
        {}, {"BOCHA_API_KEY": key}, target_channel_id="web",
        target_session_id="one-session", reload_scopes=scopes,
    )
    assert observed == [key]
    for agent in (web_agent, im_agent):
        assert len(agent.reload_calls) == 1
        kwargs = agent.reload_calls[0]["kwargs"]
        assert "target_session_id" not in kwargs
        assert kwargs.get("reload_scopes") == (scopes | {"search"} if scopes else None)


@pytest.mark.asyncio
async def test_model_scope_dedup_skips_identical_reload(monkeypatch):
    """Same model-scope reload repeated → deduped by fingerprint (no double reload)."""
    web_agent = FakeAgent()
    xiaoyi_agent = FakeAgent()
    manager, _ = _build_manager(
        monkeypatch,
        agents={"web": {"agent": web_agent}, "xiaoyi": {"agent": xiaoyi_agent}},
    )

    config = {"models": {"defaults": [{"model_name": "GLM-5.2"}]}}
    await manager.reload_agents_config(
        config, {}, target_channel_id="web", reload_scopes={"model"},
    )
    # Identical config+env+scopes → deduped, agents not reloaded a second time.
    await manager.reload_agents_config(
        config, {}, target_channel_id="web", reload_scopes={"model"},
    )

    assert len(web_agent.reload_calls) == 1
    assert len(xiaoyi_agent.reload_calls) == 1


@pytest.mark.asyncio
async def test_model_scope_change_is_not_deduped_against_non_model_reload(monkeypatch):
    """A prior non-model reload (target_channel=web) must not dedup a later model
    reload that fans out to all channels — the scope changed the effective topology."""
    web_agent = FakeAgent()
    xiaoyi_agent = FakeAgent()
    manager, _ = _build_manager(
        monkeypatch,
        agents={"web": {"agent": web_agent}, "xiaoyi": {"agent": xiaoyi_agent}},
    )

    same_config = {"models": {"defaults": [{"model_name": "GLM-5.2"}]}}
    # First: non-model reload scoped to web only.
    await manager.reload_agents_config(
        same_config, {}, target_channel_id="web", reload_scopes={"permissions"},
    )
    assert len(web_agent.reload_calls) == 1
    assert xiaoyi_agent.reload_calls == []
    # Second: model reload fans out — must NOT be deduped against the first.
    await manager.reload_agents_config(
        same_config, {}, target_channel_id="web", reload_scopes={"model"},
    )
    assert len(web_agent.reload_calls) == 2
    assert len(xiaoyi_agent.reload_calls) == 1, (
        "model-scope reload must reach xiaoyi even after a prior web-only permissions reload"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes, updates", [
    ({"model"}, True), ({"multimodal"}, True), ({"permissions"}, False),
])
async def test_model_reload_publishes_defaults_to_memory_without_sessions(monkeypatch, scopes, updates):
    from unittest.mock import AsyncMock

    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    manager, _ = _build_manager(monkeypatch, agents={})
    monkeypatch.setattr(manager.warm_pool, "refresh", AsyncMock())
    publish = MagicMock()
    monkeypatch.setattr(managed_memory_http, "schedule_default_model", publish)
    config = {"models": {"defaults": []}}
    await manager.reload_agents_config(config, {}, reload_scopes=scopes)
    if updates:
        publish.assert_called_once_with(config)
    else:
        publish.assert_not_called()


@pytest.mark.asyncio
async def test_memory_schedule_failure_does_not_block_chat_reload(monkeypatch, caplog):
    from unittest.mock import AsyncMock

    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    agent = FakeAgent()
    manager, _ = _build_manager(monkeypatch, agents={"web": {"agent": agent}})
    monkeypatch.setattr(manager.warm_pool, "refresh", AsyncMock())
    schedule = MagicMock(side_effect=RuntimeError("synthetic-private-value"))
    monkeypatch.setattr(managed_memory_http, "schedule_default_model", schedule)
    await manager.reload_agents_config({"models": {"defaults": []}}, {}, reload_scopes={"model"})
    assert len(agent.reload_calls) == 1
    assert "synthetic-private-value" not in caplog.text
