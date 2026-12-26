# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Assembly guards for ContentModerationCommitRail across all profiles."""

from __future__ import annotations

from unittest.mock import MagicMock

import openjiuwen.agent_evolving.trajectory as _traj_mod

if not hasattr(_traj_mod, "InMemoryTrajectoryRegistry"):
    _traj_mod.InMemoryTrajectoryRegistry = MagicMock

from openjiuwen.agent_teams.schema.blueprint import LeaderSpec, TeamAgentSpec
from openjiuwen.agent_teams.schema.deep_agent_spec import DeepAgentSpec, RailSpec

from jiuwenswarm.agents.harness.common.rails.content_moderation_commit_rail import (
    ContentModerationCommitRail,
)
from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.assembly import enrich_team_spec_for_swarm
from jiuwenswarm.agents.swarm.config_specs import build_member_capability_specs
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
    JiuwenSwarmFlashAdapter,
)


def _capture_deep_rail_infos(monkeypatch, adapter) -> list:
    captured: list = []
    monkeypatch.setattr(
        adapter,
        "_instantiate_rails",
        lambda infos, _config_base: captured.extend(infos) or [],
    )
    return captured


def test_flash_rail_keep_has_content_moderation_rail():
    assert "_content_moderation_commit_rail" in JiuwenSwarmFlashAdapter._FLASH_RAIL_KEEP


def test_code_fixed_rails_and_build_list_have_content_moderation_rail(monkeypatch):
    assert "ContentModerationCommitRail" in JiuwenSwarmCodeAdapter._FIXED_RAIL_NAMES
    adapter = JiuwenSwarmCodeAdapter()
    captured: list = []
    monkeypatch.setattr(
        adapter,
        "_instantiate_rails",
        lambda rail_infos, config_base, *a, **k: captured.extend(rail_infos) or [],
    )
    adapter._build_agent_rails(config={}, config_base={}, mode="code")
    assert "_content_moderation_commit_rail" in [info.attr_name for info in captured]


def test_deep_build_agent_rails_mounts_content_moderation_rail(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    captured = _capture_deep_rail_infos(monkeypatch, adapter)
    adapter._build_agent_rails({}, {"models": {}}, mode="agent")
    assert "_content_moderation_commit_rail" in [info.attr_name for info in captured]


def test_swarm_member_specs_include_moderation_for_team_and_code_profiles():
    config = {
        "react": {
            "context_engine_config": {"enabled": False},
            "disabled_tools": [],
        },
        "agents": {"leader": {"skills": ["alpha"]}, "teammate": {"skills": ["beta"]}},
    }
    for mode in ("team", "code.team"):
        for role in ("leader", "teammate"):
            rails, _ = build_member_capability_specs(config, mode, role)
            names = {spec.type for spec in rails}
            assert registry.CONTENT_MODERATION in names, (mode, role)


def test_swarm_moderation_provider_builds_rail():
    registry.register_swarm_providers()
    rail = RailSpec(type=registry.CONTENT_MODERATION).build(
        language="cn",
        context=SwarmBuildContext(language="cn", channel="web"),
    )
    assert isinstance(rail, ContentModerationCommitRail)


def test_enrich_team_spec_mounts_moderation_for_all_profiles():
    config = {
        "react": {
            "context_engine_config": {"enabled": False},
            "disabled_tools": [],
        },
        "agents": {
            "leader": {"skills": ["alpha"]},
            "teammate": {"skills": ["beta"]},
        },
    }
    for mode in ("team", "code.team", "team.plan"):
        for role in ("leader", "teammate"):
            spec = TeamAgentSpec(
                agents={"leader": DeepAgentSpec(), "teammate": DeepAgentSpec()},
                team_name="unit_team",
                leader=LeaderSpec(member_name="team_leader"),
            )
            enrich_team_spec_for_swarm(
                spec,
                session_id="s-team",
                mode=mode,
                channel_id="web",
                config_base=config,
            )
            rail_names = {rail.type for rail in (spec.agents[role].rails or [])}
            assert registry.CONTEXT_OVERFLOW_RECOVERY in rail_names, (mode, role)
            assert registry.CONTENT_MODERATION in rail_names, (mode, role)
