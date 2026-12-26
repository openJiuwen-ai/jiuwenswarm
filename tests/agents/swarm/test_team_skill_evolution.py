# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest
from openjiuwen.agent_evolving.trajectory.processor import TrajectorySpanProcessor
from openjiuwen.harness.rails import TeamMemberSkillEvolutionRail

from jiuwenswarm.agents.harness.team import team_runtime_inheritance
from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.config_specs import build_member_capability_specs
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.agents.swarm.providers import evolution_rails


@pytest.mark.parametrize("reload", [False, True])
def test_member_evolution_mount_uses_core_member_rail(tmp_path, monkeypatch, reload):
    def build_model(config):
        return object(), "mock-model"

    config = {"react": {"evolution": {"skill_evolution": True}}}
    processor = TrajectorySpanProcessor()
    if reload:
        monkeypatch.setattr(team_runtime_inheritance, "build_evolution_llm", build_model)
        rail = team_runtime_inheritance.build_skill_evolution_rail(
            str(tmp_path), config, processor, language="en",
        )
    else:
        monkeypatch.setattr(evolution_rails, "_build_evolution_llm_from", build_model)
        registry.register_swarm_providers()
        specs, _ = build_member_capability_specs(config, "team", "teammate")
        member_spec, = (spec for spec in specs if spec.type == registry.MEMBER_SKILL_EVOLUTION)
        rail, = member_spec.build(language="en", context=SwarmBuildContext(
            config=config, role="teammate", language="en", team_id="test-team",
            session_id="test-session", global_skills_dir=str(tmp_path),
            trajectory_span_processor=processor,
        ))

    assert isinstance(rail, TeamMemberSkillEvolutionRail)
    assert rail.trajectory_span_processor is processor
