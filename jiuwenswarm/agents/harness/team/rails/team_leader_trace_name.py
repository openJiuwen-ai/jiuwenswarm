# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Add the request's authorized display name to Team leader telemetry."""

from collections.abc import Mapping
from dataclasses import replace

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.extensions.observability.semconv import AT_AGENT_ROLE, GEN_AI_AGENT_NAME
from openjiuwen.harness.observability.rail import AgentSpanDecoration
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.common.request_ext import TRACE_AGENT_NAME_KEY


class TeamLeaderTraceNameRail(DeepAgentRail):
    """Extend the SDK team decoration before the agent rail opens its span."""

    priority = 11  # TeamObservabilityRail (12) -> display name -> AgentObservabilityRail (10).

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        self._decorate(ctx)

    async def before_task_iteration(self, ctx: AgentCallbackContext) -> None:
        self._decorate(ctx)

    @staticmethod
    def _decorate(ctx: AgentCallbackContext) -> None:
        decoration = AgentSpanDecoration.collect(ctx)
        if decoration.attributes.get(AT_AGENT_ROLE) != "leader":
            return
        inputs = ctx.inputs
        run = inputs.get("run_context") if isinstance(inputs, Mapping) else getattr(inputs, "run_context", None)
        if run is None:
            run = ctx.extra.get("run_context")
        extra = run.get("extra") if isinstance(run, Mapping) else getattr(run, "extra", None)
        name = extra.get(TRACE_AGENT_NAME_KEY) if isinstance(extra, Mapping) else None
        if isinstance(name, str) and name:
            replace(decoration, attributes={**decoration.attributes, GEN_AI_AGENT_NAME: name}).park(ctx)
