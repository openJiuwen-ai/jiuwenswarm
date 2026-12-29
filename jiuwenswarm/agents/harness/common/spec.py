# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Build and reload DeepAgent specs for Work and Code."""

from __future__ import annotations

import inspect
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from openjiuwen.core.foundation.tool import Tool
from openjiuwen.core.single_agent.rail.base import AgentRail
from openjiuwen.harness.rails import SkillUseRail, SubagentRail, TaskPlanningRail
from openjiuwen.harness.schema.build_context import BuildContext, SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY
from openjiuwen.harness.schema.deep_agent_spec import BuiltinToolSpec, DeepAgentSpec, ModelSpec, RailSpec, SubAgentSpec

from jiuwenswarm.extensions_v2.event_types.agent_spec_build import (
    AgentSpecBuildOutput, dispatch_agent_spec_build,
)
from jiuwenswarm.server.runtime.agent_adapter import mounted_workspace

if TYPE_CHECKING:
    from openjiuwen.core.foundation.llm import Model
    from openjiuwen.harness.deep_agent import DeepAgent
    from openjiuwen.harness.factory import DeepAgentParts


@dataclass
class AgentBuildArtifacts:
    """The effective spec and components built for this session or reload."""

    rails: list[Any] = field(default_factory=list)
    tools: list[Any] = field(default_factory=list)
    subagents: list[Any] = field(default_factory=list)
    effective_spec: DeepAgentSpec | None = None
    changed_fields: frozenset[str] = frozenset()


@dataclass
class AgentBuildContext(BuildContext):
    """Session inputs and temporary factories for one build."""

    spec_mode: ClassVar[str]
    bundles: ClassVar[dict[str, str]]
    adapter: Any = field(default=None, repr=False)
    mode: str = ""
    config_base: dict[str, Any] = field(default_factory=dict, repr=False)
    react_config: dict[str, Any] = field(default_factory=dict, repr=False)
    session_id: str = ""
    channel_id: str | None = None
    artifacts: AgentBuildArtifacts = field(default_factory=AgentBuildArtifacts)
    factories: dict[tuple[str, str], Callable] = field(default_factory=dict)
    spec_builder: Callable[[Any], DeepAgentSpec] | None = None
    run_build: Callable[[Any], Awaitable[DeepAgent]] | None = None
    output: AgentSpecBuildOutput | None = None
    declare_subagents: Callable[[], Awaitable[list[SubAgentSpec]]] | None = field(default=None, repr=False)
    subagents_disabled: bool = False
    subagents_composed: bool = False

    async def compose_subagents(self, spec: DeepAgentSpec) -> None:
        """Run the roster events inside agent.spec.build, before exposing the default spec."""
        if self.subagents_disabled:
            spec.subagents = []
            self.subagents_composed = True
            return
        if self.declare_subagents is None:
            return
        from openjiuwen.harness.prompts import resolve_language
        from openjiuwen.harness.subagent_compose import compose_subagent_specs

        late: list[SubAgentSpec] = []
        reserved: list[str] = []

        async def load_initial() -> list[SubAgentSpec]:
            items = await self.declare_subagents()
            late.extend(self.late_subagents())
            reserved.extend(item.agent_card.name for item in late)
            return items

        items = await compose_subagent_specs(
            spec.subagents, bus=self.extension_bus, language=resolve_language(spec.language or self.language),
            load_initial=load_initial, reserved_names=reserved,
        )
        spec.subagents = [*late, *items]
        self.subagents_composed = True

    def late_subagents(self) -> list[SubAgentSpec]:
        """Names reserved during registration for children requiring parent components."""
        return []

    def rail_bundle(self, names: Iterable[str]) -> RailSpec:
        """Copy the configured rail names into the spec."""
        return RailSpec(type=self.bundles["rails"], params={"configured_rails": list(names)})

    def tool_bundle(self, names: Iterable[str], *, options: dict[str, bool] | None = None) -> BuiltinToolSpec:
        """Copy the tool names and mode options into the spec."""
        return BuiltinToolSpec(
            type=self.bundles["tools"], params={"configured_tools": list(names), **(options or {})},
        )

    def bind_runtime(self, spec: DeepAgentSpec) -> tuple[DeepAgentSpec, AgentBuildContext]:
        """Work overrides this to bind existing session resources."""
        return spec, self


def model_spec(model: Model) -> ModelSpec:
    """Build a spec from the model's client and request settings."""
    return ModelSpec(model_client_config=model.model_client_config, model_request_config=model.model_config)


def spec_event_bus() -> Any:
    """Only the AgentServer assembly owns this event. Evaluation stays isolated."""
    from jiuwenswarm.common.eval_mode import is_eval_mode
    from jiuwenswarm.extensions_v2.assembly import get_extension_bus

    return None if is_eval_mode() else get_extension_bus()


def validate_and_bind(
    ctx: AgentBuildContext, original: DeepAgentSpec, output: AgentSpecBuildOutput,
) -> DeepAgentSpec:
    """Validate extension changes and bind factories to this build."""
    candidate = output.spec
    # Revalidate nested edits while preserving the SDK objects in unchanged fields.
    defaults = dict(original)
    try:
        changed = frozenset(
            name for name, value in candidate
            if type(value) is not type(defaults[name]) or value != defaults[name]
        )
        values = candidate.model_dump(include=changed, round_trip=True, warnings="error")
        checked = DeepAgentSpec.model_validate({**defaults, **values}, strict=True)
    except (ValueError, TypeError):
        raise ValueError("Invalid agent.spec.build declaration") from None
    if ctx.subagents_disabled and checked.subagents:
        raise ValueError("Subagents are disabled for this agent")
    names = [child.agent_card.name for child in checked.subagents or ()]
    if len(set(names)) != len(names) or any(not name.strip() for name in names):
        raise ValueError("Invalid or duplicate subagent name")
    if checked.max_iterations is not None and checked.max_iterations <= 0:
        raise ValueError("max_iterations must be positive")
    timeout = checked.completion_timeout
    if timeout is not None and (timeout <= 0 or not math.isfinite(timeout)):
        raise ValueError("completion_timeout must be finite and positive")
    if checked.language not in (None, "cn", "en"):
        raise ValueError("Unsupported agent language")
    # The SDK skips prompt updates on None. Restore the mode default instead.
    if checked.system_prompt is None:
        checked.system_prompt = original.system_prompt

    factories = {}
    for kind, table in (("rails", output.rail_factories), ("tools", output.tool_factories)):
        entries = getattr(checked, kind) or []
        bundles = [item for item in entries if getattr(item, "type", None) == ctx.bundles[kind]]
        if len(bundles) > 1:
            raise ValueError(f"Duplicate {kind} bundle")
        bundle = bundles[0] if bundles else None
        if bundle is not None:
            configured = bundle.params.get(f"configured_{kind}", [])
            if not isinstance(configured, list) or not all(isinstance(name, str) for name in configured):
                raise ValueError(f"configured_{kind} must be a list of names")
            if bundle.params.get("extension_names"):
                raise ValueError(f"Declare {kind} factories through the event output")
        if not table:
            continue
        if bundle is None:
            bundle = ctx.rail_bundle(()) if kind == "rails" else ctx.tool_bundle(())
            setattr(checked, kind, [*entries, bundle])
        elif kind not in changed:
            # Validation copied the list but may have retained the original bundle.
            index = entries.index(bundle)
            bundle = bundle.model_copy(deep=True)
            entries[index] = bundle
        for name, factory in table.items():
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name):
                raise ValueError("Invalid extension factory name")
            if inspect.iscoroutinefunction(factory) or inspect.isasyncgenfunction(factory):
                raise ValueError("Extension factories must be synchronous")
            try:
                inspect.signature(factory).bind()
            except (TypeError, ValueError):
                raise ValueError("Extension factories must accept a zero-argument call") from None
            if name in bundle.params.get(f"configured_{kind}", ()):
                raise ValueError(f"{kind} uses a reserved factory name")
            factories[kind, name] = factory
        bundle.params["extension_names"] = list(table)

    ctx.artifacts.changed_fields = changed
    ctx.factories = factories
    return checked


ComposeSpec = Callable[[DeepAgentSpec], Awaitable[DeepAgentSpec]]


@asynccontextmanager
async def _prepared_spec(ctx: AgentBuildContext, compose_spec: ComposeSpec | None) -> AsyncIterator[DeepAgentSpec]:
    """Release factories after the SDK finishes building or resolving components."""
    try:
        spec = await prepare_build(ctx)
        if compose_spec is not None:
            spec = await compose_spec(spec)
        yield spec
    finally:
        ctx.run_build = None
        ctx.factories.clear()


async def build_deepagent(ctx: AgentBuildContext, *, compose_spec: ComposeSpec | None = None) -> DeepAgent:
    """Build the agent on the thread selected by its adapter."""
    async with _prepared_spec(ctx, compose_spec) as spec:
        if ctx.run_build is not None:
            return await ctx.run_build(ctx)
        runtime_spec, runtime = ctx.bind_runtime(spec)
        return runtime_spec.build(runtime)


async def resolve_reload_parts(
    ctx: AgentBuildContext, *, compose_spec: ComposeSpec | None = None,
) -> DeepAgentParts:
    """Resolve parts for the existing agent. Code providers may register tools here."""
    async with _prepared_spec(ctx, compose_spec) as spec:
        runtime_spec, runtime = ctx.bind_runtime(spec)
        return runtime_spec.resolve_parts(runtime)


async def prepare_build(ctx: AgentBuildContext) -> DeepAgentSpec:
    """Reuse a supplied spec or build the default and apply extensions."""
    if ctx.artifacts.effective_spec is not None:
        return ctx.artifacts.effective_spec
    builder = ctx.spec_builder
    if builder is None:
        raise ValueError("Missing DeepAgentSpec builder")
    if ctx.extension_bus is None:
        ctx.spec_builder = None
        spec = builder(ctx)
    else:
        original = None

        def declare(context: Any) -> DeepAgentSpec:
            nonlocal original
            original = builder(context)
            return original

        ctx.spec_builder = declare
        try:
            output = await dispatch_agent_spec_build(ctx)
            spec = validate_and_bind(ctx, original, output)
            if spec.system_prompt != original.system_prompt:
                ctx.extras.pop(SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY, None)
        except BaseException:
            ctx.factories.clear()
            raise
        finally:
            ctx.spec_builder = None
            ctx.declare_subagents = None
    ctx.artifacts.effective_spec = spec
    return spec


def check_rail_tool_names(ctx: AgentBuildContext, rails: list[AgentRail], *, planner_selected: bool = False) -> None:
    """Reserve tools that are installed late or skipped when a name is already in use."""
    names = {name for kind, name in ctx.factories if kind == "tools"}
    if not names:
        return
    # DeepAgent.start() binds both goal tools even when the task loop was
    # disabled at build time. They are not visible in the startup registry.
    reserved = {"get_current_goal", "submit_goal_report"}
    if planner_selected:
        reserved.add("todo_write")
    if "skill_complete" in names:
        from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import SkillAuthorizationRail

        if any(isinstance(rail, SkillAuthorizationRail) and rail.feature_enabled() for rail in rails):
            reserved.add("skill_complete")
    for rail in rails:
        if isinstance(rail, TaskPlanningRail):
            reserved.add("todo_write")
        elif isinstance(rail, SubagentRail) and rail.enable_subagent_runtime:
            # Runtime tools may first be registered when a delegate is added later.
            reserved.update((
                "subagent_spawn", "subagent_wait", "subagent_list",
                "subagent_send_input", "subagent_close", "subagent_resume",
            ))
        elif isinstance(rail, SkillUseRail):
            reserved.add("skill_tool")
            if rail.skill_mode == rail.SKILL_MODE_AUTO_LIST:
                reserved.add("list_skill")
            if rail.include_tools:
                reserved.update(("read_file", "bash"))
    if names & reserved:
        raise ValueError("Tool uses a reserved factory name")


def validate_tool_ownership(agent: DeepAgent, names: Iterable[str]) -> None:
    """Only the configured cards may be replaced, even when two owners share a tool ID."""
    managed = {card.name: card for card in agent.deep_config.tools or ()}
    for name in names:
        current = agent.ability_manager.get(name)
        if current is not None and current is not managed.get(name):
            raise ValueError("Tool uses a reserved factory name")


def refresh_extension_tool_cards(agent: DeepAgent, tools: Iterable[Tool]) -> None:
    """Refresh model-facing metadata for tools retained by ID during configure()."""
    for tool in tools:
        card = tool.card
        current = agent.ability_manager.get(card.name)
        if current is not None and current.id == card.id and current is not card:
            agent.ability_manager.add(card)


_WORKSPACE_RAIL_TYPES = {
    mounted_workspace.SkillUseRail: SkillUseRail,
    mounted_workspace.TaskPlanningRail: TaskPlanningRail,
    mounted_workspace.ContextAssembleRail: mounted_workspace.CoreContextRail,
}


def rail_type_key(rail_type: type[AgentRail]) -> type[AgentRail]:
    """Count each mounted workspace rail and its SDK counterpart as one built-in."""
    return _WORKSPACE_RAIL_TYPES.get(rail_type, rail_type)


def extension_components(ctx: Any, kind: str, params: dict, existing: list) -> list:
    """Materialize only factories selected by this build's validated bundle."""
    components = []
    for name in params.get("extension_names", ()):
        item = ctx.factories[kind, name]()
        if kind == "tools":
            if not isinstance(item, Tool) or item.card.name != name or item.card.stateless:
                raise ValueError("Expected an agent-owned tool matching its declared name")
            if any(getattr(getattr(t, "card", t), "name", None) == name for t in existing):
                raise ValueError("Duplicate tool name")
        elif not isinstance(item, AgentRail) or any(
            rail_type_key(type(rail)) is rail_type_key(type(item)) for rail in (*existing, *components)
        ):
            raise ValueError("Invalid or duplicate extension rail")
        components.append(item)
    return components
