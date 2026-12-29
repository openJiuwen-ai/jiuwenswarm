# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServer's per-build declaration event. Only CORE sees the build context."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from openjiuwen.core.events import (
    Event, EventHandlerOps, EventNext, ExtensionEventBus, SessionContext,
)

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

if TYPE_CHECKING:
    from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec


AGENT_SPEC_BUILD = "agent.spec.build"
_current: ContextVar[Any] = ContextVar("agent_spec_build", default=None)


@dataclass(frozen=True, slots=True, eq=False)
class AgentSpecBuildOutput:
    """One writable declaration per build, shared as the handlers unwind."""

    spec: DeepAgentSpec
    rail_factories: dict[str, Callable] = field(default_factory=dict)
    tool_factories: dict[str, Callable] = field(default_factory=dict)


async def agent_spec_build_core(event: Event, ops: EventHandlerOps, next_handler: EventNext) -> AgentSpecBuildOutput:
    ctx = ops.trigger_context
    if ctx is None or ctx is not _current.get() or ctx.output is not None:
        raise ValueError("Invalid or repeated agent.spec.build")
    spec = ctx.spec_builder(ctx)
    await ctx.compose_subagents(spec)
    # prepare_build compares the final edits with the composed declaration.
    ctx.output = AgentSpecBuildOutput(spec.model_copy(deep=True))
    return ctx.output


def _valid_input(value: object) -> bool:
    ctx = _current.get()
    return ctx is not None and isinstance(value, Mapping) and value == {"mode": ctx.spec_mode}


def _valid_output(value: object) -> bool:
    ctx = _current.get()
    return ctx is not None and value is not None and value is ctx.output


def register_agent_spec_build(bus: ExtensionEventBus) -> None:
    bus.register_event_type(
        AGENT_SPEC_BUILD, match_pattern_subset, agent_spec_build_core,
        input_validator=_valid_input, output_validator=_valid_output,
    )


async def dispatch_agent_spec_build(ctx: Any) -> AgentSpecBuildOutput:
    token = _current.set(ctx)
    try:
        output = await ctx.extension_bus.trigger(
            Event(AGENT_SPEC_BUILD, MappingProxyType({"mode": ctx.spec_mode})),
            session=SessionContext(session_id=ctx.session_id, cwd=ctx.project_dir) if ctx.session_id else None,
            trigger_context=ctx,
        )
        if not _valid_output(output):
            raise ValueError("Invalid agent.spec.build output")
        return output
    finally:
        ctx.output = None
        _current.reset(token)
