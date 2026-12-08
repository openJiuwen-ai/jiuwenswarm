# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prepare the optional Skill catalogue only for an admitted Skill tool call."""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
from openjiuwen.harness.rails.base import DeepAgentRail


class MinimalSkillPreparationRail(DeepAgentRail):
    """Keep synchronous Skill discovery off the Runtime event loop."""

    priority = 0

    def __init__(self, prepare: Callable[[], Awaitable[None]]) -> None:
        super().__init__()
        self._prepare = prepare

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        if ctx.extra.get("_skip_tool"):
            return
        if isinstance(inputs, ToolCallInputs) and getattr(inputs.tool_call, "name", None) == "skill_tool":
            try:
                await self._prepare()
            except Exception as exc:
                # Ordinary callback errors are logged and skipped by the SDK.
                # Stop this tool before its synchronous catalogue access.
                raise AbortError(reason="minimal_skill_preparation_failed", cause=exc) from exc
