# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Long Horizon Coding stage-scope rail provider (Team Code members).

``swarm.long_horizon_stage_scope`` is declared first in the Team Code member
rails. It builds a rail only while a Long Horizon workflow is building one of
its own SwarmFlow workers (an LH stage scope is active in the building task);
for every other build it returns ``None``. Being first, it can re-root the
derived build context (project dir and trusted dirs) before the runtime-prompt,
project-instruction and permission providers read it.
"""

from __future__ import annotations

from typing import Any

from openjiuwen.agent_teams.harness.manifest import (
    ElementKind,
    harness_element,
)

from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.long_horizon.host.scope_rail import StageScopeRail, build_stage_scope_rail

LONG_HORIZON_STAGE_SCOPE = "swarm.long_horizon_stage_scope"


@harness_element(
    kind=ElementKind.RAIL,
    name=LONG_HORIZON_STAGE_SCOPE,
    description="Long Horizon Coding stage scope: re-roots a SwarmFlow worker "
    "built for an LH stage at the stage directory, keeps only the stage tools "
    "and records tool evidence; a no-op for every other build.",
)
def _build_long_horizon_stage_scope_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> StageScopeRail | None:
    _ = params
    return build_stage_scope_rail(context)


__all__ = ["LONG_HORIZON_STAGE_SCOPE"]
