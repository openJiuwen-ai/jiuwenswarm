# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Work declarations, lazy component providers and session runtime bindings."""

from __future__ import annotations

import logging
from asyncio import CancelledError
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from openjiuwen.core.foundation.tool.timeout import SubagentTimeouts, ToolCallTimeouts
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.core.single_agent.rail.base import AgentRail
from openjiuwen.harness.schema.build_context import SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY
from openjiuwen.harness.schema.deep_agent_spec import (
    AudioModelSpec, DeepAgentSpec, ModelSpec, ProgressiveToolSpec, SubAgentSpec,
    SysOperationSpec, VisionModelSpec, WorkspaceSpec, register_rail_provider, register_subagent_provider,
    register_tool_provider,
)

from jiuwenswarm.agents.harness.common.spec import (
    AgentBuildArtifacts, AgentBuildContext, check_rail_tool_names, extension_components, model_spec,
    refresh_extension_tool_cards, validate_tool_ownership,
)
from jiuwenswarm.agents.harness.common.subagent_roster import ROSTER_EXTRAS_KEY
from jiuwenswarm.common.tool_ownership import register_tool, unregister_tool

if TYPE_CHECKING:
    from asyncio import AbstractEventLoop

    from openjiuwen.core.foundation.llm import Model
    from openjiuwen.core.sys_operation import SysOperation
    from openjiuwen.harness import AudioModelConfig, DeepAgent, VisionModelConfig, Workspace

    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.agent_adapter.subagent_registration import SubagentRegistrationPlan


logger = logging.getLogger(__name__)

WORK_RAIL_BUNDLE = "jiuwenswarm.work.rail_bundle"
WORK_TOOL_BUNDLE = "jiuwenswarm.work.tool_bundle"
WORK_SUBAGENT_BUNDLE = "jiuwenswarm.work.subagent_bundle"


WORK_EVENT_SUBAGENTS = frozenset({"statusline-setup", "general-purpose", "browser_agent"})


# Older templates used null for both fields. An explicit [] disables the group.
WORK_RAILS = ("SkillUseRail", "TaskPlanningRail")
WORK_TOOLS = (
    "read_pdf", "read_docx", "read_spreadsheet", "read_pptx", "inspect_archive", "extract_archive", "diff_files",
    "web_paid_search", "web_free_search", "web_fetch_webpage", "skill_toolkit",
)


def configured_components(config_base: dict[str, Any], kind: Literal["rails", "tools"]) -> tuple[str, ...]:
    """Read dynamic Work components from the current build's config snapshot."""
    modes = config_base.get("modes") or {}
    agent = modes.get("agent") if isinstance(modes, dict) else None
    names = agent.get(kind) if isinstance(agent, dict) else None
    defaults = WORK_RAILS if kind == "rails" else WORK_TOOLS
    if names is None:
        return defaults
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError(f"modes.agent.{kind} must be a list of names")
    # Preserve the existing registration order, including paid search priority.
    return tuple(name for name in defaults if name in names)


@dataclass
class WorkBuildContext(AgentBuildContext):
    """Work builds use the adapter on startup and reuse rails and tool cards on reload."""

    spec_mode = "work"
    bundles = {"rails": WORK_RAIL_BUNDLE, "tools": WORK_TOOL_BUNDLE}
    section_prompt: str | None = None
    adapter: JiuWenSwarmDeepAdapter | None = field(default=None, repr=False)
    mode: str = "agent"
    composition_scope: str = "single_agent"
    event_loop: AbstractEventLoop | None = field(default=None, repr=False)
    build_subagents: Callable | None = field(default=None, repr=False)
    base_rails: list[Any] = field(default_factory=list)
    tool_cards: list[Any] | None = None
    model: Model | None = field(default=None, repr=False)
    sys_operation: SysOperation | None = field(default=None, repr=False)
    vision_model_config: VisionModelConfig | None = field(default=None, repr=False)
    audio_model_config: AudioModelConfig | None = field(default=None, repr=False)
    subagent_plan: SubagentRegistrationPlan | None = field(default=None, repr=False)
    subagent_timeouts: dict[str, SubagentTimeouts] = field(default_factory=dict)
    # Track startup registrations for rollback. Reloads register tools in apply_work_reload.
    registered_tools: list[Any] | None = None

    def late_subagents(self) -> list[SubAgentSpec]:
        if self.build_subagents is None:
            return []
        return [SubAgentSpec(
            agent_card=AgentCard(id="general-purpose", name="general-purpose"),
            system_prompt="", factory_name=WORK_SUBAGENT_BUNDLE, origin="preset",
        )]

    def finalize_subagent_configs(self, configs: list[Any]) -> None:
        if self.subagents_composed and self.channel_id == "ag-ui":
            from jiuwenswarm.runtime.client_tools import ApplicationInteractionRail

            for child in configs:
                if child.agent_card.name != "general-purpose":
                    child.rails = [*(child.rails or []), ApplicationInteractionRail()]

    def bind_runtime(self, spec: DeepAgentSpec) -> tuple[DeepAgentSpec, WorkBuildContext]:
        """Keep the SDK registration bus separate from the AgentServer declaration bus."""
        roster = self.extras.get(ROSTER_EXTRAS_KEY)
        if roster is not None:
            roster.prepare()
        runtime = self.derive(extension_bus=self.subagent_plan.extension_bus, run_build=None)
        return bind_work_runtime(spec, runtime), runtime

    def release_build_inputs(self) -> None:
        """Drop the adapter and its config references once the SDK has consumed them."""
        self.adapter = self.event_loop = self.build_subagents = None
        self.declare_subagents = None
        self.extras.pop(ROSTER_EXTRAS_KEY, None)
        self.config_base = {}
        self.react_config = {}

    def release_runtime_inputs(self) -> None:
        """Release transient session bindings after SDK creation or reload resolution."""
        self.release_build_inputs()
        self.base_rails = []
        self.tool_cards = None
        self.registered_tools = None
        self.subagent_plan = None
        self.model = self.sys_operation = None
        self.vision_model_config = self.audio_model_config = None
        self.extras.pop(SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY, None)


def _build_work_rail_bundle(params: dict, ctx: WorkBuildContext) -> list:
    selected = tuple(params.get("configured_rails") or ())
    if ctx.adapter is not None:
        ctx.base_rails = ctx.adapter._build_agent_rails(
            ctx.react_config, ctx.config_base, mode=ctx.mode, composition_scope=ctx.composition_scope,
            event_loop=ctx.event_loop, selected=selected,
        )
        ctx.adapter._work_rail_keys = selected
    rails = ctx.base_rails
    # Fixed and environment rails do not appear in the dynamic config list.
    names = params.get("extension_names")
    if names and any(type(rail).__name__ in names for rail in rails):
        raise ValueError("Rail uses a reserved factory name")
    ctx.artifacts.rails = extension_components(ctx, "rails", params, rails)
    combined = [*rails, *ctx.artifacts.rails]
    check_rail_tool_names(ctx, combined, planner_selected="TaskPlanningRail" in selected)
    return combined


def _base_tool_cards(ctx: WorkBuildContext, params: dict) -> list[Any]:
    """Share one result, including an empty list, with the general-purpose child."""
    if ctx.tool_cards is None:
        if ctx.adapter is None:
            return []
        selected = tuple(params["configured_tools"])
        ctx.tool_cards = ctx.adapter._get_tool_cards_sync(
            ctx.tool_owner_id, selected=selected, registered=ctx.registered_tools,
        )
        ctx.adapter._tool_cards = ctx.tool_cards
        ctx.adapter._work_tool_keys = selected
    return ctx.tool_cards


def _build_work_tool_bundle(params: dict, ctx: WorkBuildContext) -> list:
    cards = _base_tool_cards(ctx, params)
    # Config keys may resolve to differently named tools or a whole toolkit.
    names = params.get("extension_names")
    if names and any(card.name in names for card in cards):
        raise ValueError("Tool uses a reserved factory name")
    ctx.artifacts.tools = extension_components(ctx, "tools", params, cards)
    if ctx.registered_tools is not None:
        for tool in ctx.artifacts.tools:
            ctx.registered_tools.append(tool)
            register_tool(tool, ctx.tool_owner_id)
    return [*cards, *(tool.card for tool in ctx.artifacts.tools)]


def bundle_params(spec: DeepAgentSpec, kind: Literal["rails", "tools"]) -> dict[str, Any]:
    """Find the Work bundle even when a handler removes or reorders entries."""
    for item in getattr(spec, kind) or ():
        if getattr(item, "type", None) == WorkBuildContext.bundles[kind]:
            return item.params
    return {}


def _build_work_subagent_bundle(_params: dict, ctx: WorkBuildContext) -> list:
    """Preserve the adapter's roster and keep parent extensions out of children."""
    if ctx.build_subagents is not None:
        params = bundle_params(ctx.artifacts.effective_spec, "tools")
        return ctx.build_subagents(
            rails=ctx.base_rails,
            tools=lambda: _base_tool_cards(ctx, params) if params else [],
        ) or []
    plan = ctx.subagent_plan
    return [*(plan.static_subagents or ()), *plan.event_subagents]


def register_work_spec_providers() -> None:
    """Register the Work bundle providers when the module is imported."""
    register_rail_provider(WORK_RAIL_BUNDLE, _build_work_rail_bundle)
    register_tool_provider(WORK_TOOL_BUNDLE, _build_work_tool_bundle)
    register_subagent_provider(WORK_SUBAGENT_BUNDLE, _build_work_subagent_bundle)


register_work_spec_providers()


def build_work_spec(
    ctx: WorkBuildContext,
    *,
    card: AgentCard,
    system_prompt: str | None,
    skills: list[str] | None,
    max_iterations: int | None,
    completion_timeout: float | None,
    enable_task_loop: bool,
    enable_subagent_runtime: bool,
    progressive_tool_enabled: bool,
    tool_call_timeouts: ToolCallTimeouts,
    enable_read_image_multimodal: bool | None,
    context_engine_config: Any,
    kv_cache_affinity_config: Any,
    rail_registration_meta: dict[str, str] | None = None,
    enable_model_anomaly_detection_rail: bool = False,
    prompt_mode: str | None = None,
    tool_search_limit: int = 5,
) -> DeepAgentSpec:
    """Declare Work rails and tools by their config keys."""
    return DeepAgentSpec(
        model=model_spec(ctx.model) if ctx.extension_bus is not None else None,
        card=card, language=ctx.language, prompt_mode=prompt_mode,
        system_prompt=ctx.section_prompt if ctx.section_prompt is not None else system_prompt,
        skills=skills, max_iterations=max_iterations, completion_timeout=completion_timeout,
        enable_task_loop=enable_task_loop, tool_call_timeouts=tool_call_timeouts,
        progressive_tool=ProgressiveToolSpec(enabled=progressive_tool_enabled, search_limit=tool_search_limit),
        workspace=WorkspaceSpec(root_path=str(ctx.workspace.root_path), language=ctx.language) if ctx.workspace else None,
        auto_create_workspace=False,
        restrict_to_sandbox=True,
        rail_registration_mode="event" if rail_registration_meta is not None else "legacy",
        rail_registration_meta=rail_registration_meta,
        rails=[ctx.rail_bundle(configured_components(ctx.config_base, "rails"))],
        tools=[ctx.tool_bundle(configured_components(ctx.config_base, "tools"))],
        enable_model_anomaly_detection_rail=enable_model_anomaly_detection_rail,
        enable_subagent_runtime=enable_subagent_runtime,
        enable_read_image_multimodal=enable_read_image_multimodal,
        context_engine_config=context_engine_config,
        kv_cache_affinity_config=kv_cache_affinity_config,
    )


# Only the SDK copy holds live session resources.
class _SessionModel(ModelSpec):
    handle: Any = Field(exclude=True, repr=False)

    def build(self) -> Model:
        return self.handle


class _SessionWorkspace(WorkspaceSpec):
    handle: Any = Field(exclude=True, repr=False)

    def build(self) -> Workspace:
        return self.handle


class _SessionOperation(SysOperationSpec):
    handle: Any = Field(exclude=True, repr=False)

    def resolve(self) -> SysOperation:
        return self.handle


def bind_work_runtime(spec: DeepAgentSpec, ctx: WorkBuildContext) -> DeepAgentSpec:
    """Bind the session's model, workspace, operations and subagents to the SDK copy."""
    plan = ctx.subagent_plan
    operation = ctx.sys_operation
    updates = {
        "model": _SessionModel(
            handle=ctx.model, model_client_config=ctx.model.model_client_config,
            model_request_config=ctx.model.model_config,
        ),
        "workspace": _SessionWorkspace(
            handle=ctx.workspace, root_path=str(ctx.workspace.root_path), language=ctx.workspace.language,
        ),
        "sys_operation": _SessionOperation(handle=operation, id=operation.id, mode=operation.mode),
        "subagent_timeouts": ctx.subagent_timeouts,
        "subagent_registration_mode": plan.mode,
        # The SDK splits the resolved configs by name after calling our provider.
        "event_subagent_types": sorted(WORK_EVENT_SUBAGENTS) if ctx.adapter is not None or ctx.subagents_composed else [
            sub.agent_card.name for sub in plan.event_subagents
        ],
    }
    if not ctx.subagents_composed and (ctx.build_subagents is not None or plan.static_subagents or plan.event_subagents):
        updates["subagents"] = [
            SubAgentSpec(agent_card=spec.card, system_prompt="", factory_name=WORK_SUBAGENT_BUNDLE)
        ]
    if ctx.vision_model_config is not None:
        updates["vision_model"] = VisionModelSpec.model_validate(ctx.vision_model_config, from_attributes=True)
    if ctx.audio_model_config is not None:
        updates["audio_model"] = AudioModelSpec.model_validate(ctx.audio_model_config, from_attributes=True)
    # Reuse session handles only for declarations the extension left unchanged.
    for name in ctx.artifacts.changed_fields:
        updates.pop(name, None)
    if SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY in ctx.extras:
        updates["system_prompt"] = None
    return spec.model_copy(update=updates)


def build_work_agent(ctx: WorkBuildContext) -> DeepAgent:
    """Build on the history worker. Roll back registrations if SDK setup fails."""
    registered: list[Any] = []
    runtime = None
    try:
        spec, runtime = ctx.bind_runtime(ctx.artifacts.effective_spec)
        runtime.registered_tools = registered
        instance = spec.build(runtime)
        # general-purpose may first be enabled on reload.
        adapter = runtime.adapter
        if (
            runtime.subagents_composed
            and not runtime.subagents_disabled
            and adapter is not None
            and not adapter._general_purpose_rail_snapshot
        ):
            adapter._update_general_purpose_rail_snapshot(runtime.base_rails, runtime.config_base, reload=False)
        return instance
    except BaseException:
        for tool in reversed(registered):
            unregister_tool(tool)
        raise
    finally:
        # The SDK retains the runtime context. Release references to startup extensions.
        registered.clear()
        ctx.release_runtime_inputs()
        if runtime is not None:
            runtime.artifacts = AgentBuildArtifacts()
            runtime.moa = None
            runtime.release_runtime_inputs()


@contextmanager
def _rollback_step(action: str) -> Iterator[None]:
    """Keep the original reload error and continue restoring independent resources."""
    try:
        yield
    except (Exception, CancelledError) as exc:
        logger.warning("Work reload rollback failed to %s (%s)", action, type(exc).__name__)


def _restore_work_config(agent: DeepAgent, previous: Any, config: Any, original_rails: list[AgentRail]) -> None:
    rollback = copy(previous)
    # None skips tool reconciliation but retires every rail. Restore just
    # the base rails cycled by the failed attempt and clear new cards.
    if rollback.tools is None:
        rollback.tools = []
    replacing_types = {type(rail) for rail in config.rails or ()}
    rollback.rails = [rail for rail in original_rails if type(rail) in replacing_types]
    with _rollback_step("restore config"):
        agent.configure(rollback)

    # Both configure calls also queue SDK rails outside config.rails. Drop
    # only new instances, preserving pre-existing pending and live rails.
    retained = {id(rail) for rail in original_rails}
    for rail in agent.find_pending_rails_by_type(AgentRail):
        if id(rail) not in retained:
            with _rollback_step("discard pending rail"):
                agent.remove_pending_rail(rail)


async def apply_work_reload(
    agent: Any, config: Any, old: WorkBuildContext | None, ctx: WorkBuildContext | None,
    pending: list[Any] | None = None, obsolete: list[Any] | None = None,
) -> None:
    """Apply Work tools and rails, restoring the previous configuration on failure."""
    previous = agent.deep_config
    previous_rails = old.artifacts.rails if old else []
    # Built-in and extension tools can replace each other under the same session ID.
    previous_tools = [*(obsolete or ()), *(old.artifacts.tools if old else ())]
    next_tools = [*(pending or ()), *(ctx.artifacts.tools if ctx else ())]
    if ctx and ctx.artifacts.tools:
        validate_tool_ownership(agent, (tool.card.name for tool in ctx.artifacts.tools))
    removed, mounted, registered = [], [], []
    original_rails = None
    try:
        for tool in next_tools:
            registered.append(tool)
            register_tool(tool, config.tool_owner_id)
        for rail in previous_rails:
            # The SDK detaches the rail before calling its uninit hook.
            removed.append(rail)
            await agent.unregister_rail(rail)
        original_rails = agent.configured_rails()
        agent.configure(config)
        refresh_extension_tool_cards(agent, next_tools)
        if ctx:
            for rail in ctx.artifacts.rails:
                mounted.append(rail)
                await agent.register_rail(rail)
    except BaseException:
        for rail in reversed(mounted):
            with _rollback_step("detach candidate rail"):
                await agent.unregister_rail(rail)
        for tool in registered:
            with _rollback_step("unregister candidate tool"):
                unregister_tool(tool)
        for tool in previous_tools:
            with _rollback_step("restore previous tool"):
                register_tool(tool, previous.tool_owner_id)
        if original_rails is not None and agent.deep_config is not previous:
            _restore_work_config(agent, previous, config, original_rails)
            with _rollback_step("restore tool cards"):
                refresh_extension_tool_cards(agent, previous_tools)
        for rail in removed:
            if not any(current is rail for current in agent.configured_rails()):
                with _rollback_step("restore previous rail"):
                    await agent.register_rail(rail)
        raise
    retained = {tool.card.id for tool in next_tools}
    for tool in previous_tools:
        if tool.card.id not in retained and Runner.resource_mgr.get_tool(tool.card.id) is tool:
            unregister_tool(tool)
