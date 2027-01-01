# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bind each Team member's trusted coordinates to the memory system plugin."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_gateway.common.mode_matrix import is_code_profile_mode
from openjiuwen.agent_teams.harness.manifest import ElementKind, harness_element
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.memory.plugin import external_memory_options
from jiuwenswarm.agents.harness.common.rails.memory_forbidden_rail import MemoryForbiddenRail
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.common.coding_memory_paths import resolve_coding_memory_project_name
from jiuwenswarm.common.memory_config import team_memory_route
from jiuwenswarm.common.team_memory_binding import (
    resolve_expert_memory_subject,
    user_collective_key,
    uses_jiuwen_team_memory,
)

logger = logging.getLogger(__name__)

TEAM_MEMORY = "swarm.team_memory"


def _team_identity(ctx: SwarmBuildContext) -> tuple[str, dict[str, str]]:
    member = ctx.member_name or ""
    role = getattr(ctx, "role", "")
    subject = resolve_expert_memory_subject(
        ctx.memory_group, ctx.memory_experts, member, ctx.extras.get("team.agent_template_ref") or {},
        role=role,
    ) or "main_agent"
    binding = {
        "team": ctx.memory_team,
        "member": member,
        "sidebar": "code" if is_code_profile_mode(ctx.mode) else "work",
    }
    if team_memory_route(ctx.config or {}, ctx.mode) != "external":
        return subject, binding
    if role == "leader" and subject == "main_agent":
        # Collective dimensions lack a user axis. Ordinary Work already has one.
        options = external_memory_options(ctx.config or {})
        project = resolve_coding_memory_project_name(ctx.project_dir)
        if options and ctx.memory_project == user_collective_key(options["user_id"], project):
            binding["ordinary_project"] = project
    return subject, binding


class TeamMemoryMount(DeepAgentRail):
    """Bind trusted member coordinates for the system memory extension."""

    def __init__(self, context: SwarmBuildContext) -> None:
        super().__init__()
        self._context = context

    def init(self, agent: Any) -> None:
        from jiuwenswarm.agents.harness.common.memory.system_plugin import bind_team_memory_agent

        bind_team_memory_agent(agent, self._context)

    def uninit(self, agent: Any) -> None:
        from jiuwenswarm.agents.harness.common.memory.system_plugin import unbind_team_memory_agent

        unbind_team_memory_agent(agent)

    async def before_invoke(self, ctx: Any) -> None:
        from jiuwenswarm.agents.harness.common.memory.system_plugin import begin_team_memory_turn

        active = getattr(ctx.agent, "active_round", None)
        turn = getattr(active, "turn", None)
        native_round = active if turn is not None and active.task is asyncio.current_task() else None
        begin_team_memory_turn(ctx, native_round=native_round)
        if native_round is None:
            return
        from openjiuwen.core.events.builtins.event_types.turn import TURN_START, TurnStartInput

        # NativeHarness drives the task loop directly and skips DeepAgent's turn events.
        # A continuation reuses the original turn and must not recall using its resume payload.
        if native_round.turn_opened:
            await self._notify(ctx, TURN_START, TurnStartInput(turn.turn_id, str(ctx.inputs.query)))

    async def before_task_iteration(self, ctx: Any) -> None:
        from jiuwenswarm.agents.harness.common.memory.system_plugin import begin_team_memory_iteration

        begin_team_memory_iteration(ctx)

    async def after_task_iteration(self, ctx: Any) -> None:
        from jiuwenswarm.agents.harness.common.memory.system_plugin import end_team_memory_iteration

        end_team_memory_iteration(ctx)

    async def after_invoke(self, ctx: Any) -> None:
        from jiuwenswarm.agents.harness.common.memory.system_plugin import end_team_memory_turn

        try:
            active = getattr(ctx.agent, "active_round", None)
            turn = getattr(active, "turn", None)
            if turn is None or active.task is not asyncio.current_task():
                return
            result = getattr(ctx.inputs, "result", None)
            if not isinstance(result, dict) or result.get("result_type") != "answer":
                return
            answer = result.get("output")
            if not isinstance(answer, str) or not answer.strip():
                return
            from openjiuwen.core.events.builtins.event_types.turn import TURN_COMPLETE, TurnCompleteInput

            await self._notify(ctx, TURN_COMPLETE, TurnCompleteInput(turn.turn_id, "completed", answer))
        finally:
            end_team_memory_turn(ctx)

    @staticmethod
    async def _notify(ctx: Any, event_type: str, payload: Any) -> None:
        from openjiuwen.core.events import Event
        from openjiuwen.core.runner import Runner

        bus = Runner.get_extension_bus()
        if bus is not None and ctx.session is not None:
            try:
                await bus.trigger(Event(event_type, payload), ctx.session)
            except Exception:
                logger.exception("[TeamMemory] dispatch failed for %s", event_type)


@harness_element(kind=ElementKind.RAIL, name=TEAM_MEMORY,
                 description="Bind a Team member to the Agent Memory system extension.")
def build_team_memory(_params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    config = ctx.config or {}
    # Provider selection enables Team memory independently of legacy memory gates.
    if not uses_jiuwen_team_memory(config, ctx.mode):
        return None
    if not ctx.memory_team:
        logger.warning(
            "[TeamMemory] missing host-bound team coordinate; memory rail not created"
        )
        return None
    rail = TeamMemoryMount(ctx)
    return [MemoryForbiddenRail(), rail]
