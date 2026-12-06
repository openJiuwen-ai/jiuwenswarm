# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise fresh fallback and the original-owner pause/recovery boundary."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.agent_teams.runtime.gate import InteractGate
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle

from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import TeamSmartPermissionSession
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import HOST_USER_ORIGIN_EXTERNAL
from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn
from jiuwenswarm.server.runtime.agent_adapter import team_permission_recovery


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["enable_hitt", "enable_bridge", "external_cli_agents"])
@pytest.mark.parametrize("bound", [False, True])
async def test_manager_falls_back_only_for_uninstalled_candidate(monkeypatch, capability, bound):
    import jiuwenswarm.agents.harness.team.team_manager as module

    config = {"permissions": {"enabled": True, "mode": "auto"}}
    monkeypatch.setattr("jiuwenswarm.agents.swarm.config.resolve_team_config", AsyncMock(return_value=config))
    monkeypatch.setattr(module, "get_session_metadata", lambda *_args, **_kw: {})
    manager = TeamManager()
    manager.bind_generation("compat", 1)
    manager.begin_request("compat", "first", generation=1)
    turn = UserTurn("Start mixed team", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
    state = manager.accept_smart_permission_turn("compat", "first", turn, permissions=config["permissions"])
    state.runtime = object()  # Real admission sets this service before assembly.
    spec = SimpleNamespace(team_name="mixed", leader=SimpleNamespace(goal=None, cli_agent=None),
                           dispatch_mode="autonomous", spawn_mode="inprocess", transport=None,
                           enable_hitt=False, enable_bridge=False, external_cli_agents=[],
                           predefined_members=[], metadata={}, bootstrap_mode="leader",
                           build_context=SimpleNamespace(extras={}))
    setattr(spec, capability, [{"cli_agent": "codex"}] if capability == "external_cli_agents" else True)
    original = getattr(spec, capability)
    monkeypatch.setattr(manager, "_ensure_postgresql_for_leader", AsyncMock())
    monkeypatch.setattr(manager, "_load_session_team_spec", lambda *_a, **_kw: (spec, bound))
    monkeypatch.setattr(manager, "_apply_session_scoped_team_name", lambda *_a, **_kw: None)
    monkeypatch.setattr("jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm", lambda *_a, **_kw: None)
    monkeypatch.setattr("jiuwenswarm.agents.harness.common.memory.team_memory_members.prepare_team_memory", AsyncMock())
    monkeypatch.setattr(module, "_runner_team_runtime_manager",
                        lambda _: SimpleNamespace(pool=SimpleNamespace(get=AsyncMock(return_value=None))))
    async with manager.get_startup_lock("compat"):
        if bound:
            with pytest.raises(ValueError, match="execution_shape_unsupported"):
                await manager.get_swarm_enriched_team_spec("compat", mode="team", config_base=config)
            assert manager.get_smart_permission_session("compat") is state
        else:
            result = await manager.get_swarm_enriched_team_spec("compat", mode="team", config_base=config)
            assert result is spec
            assert result.metadata["team_smart_permission_fallback"] is True
            assert manager.get_smart_permission_session("compat") is None
    assert getattr(spec, capability) == original
    assert config["permissions"]["mode"] == "auto"
