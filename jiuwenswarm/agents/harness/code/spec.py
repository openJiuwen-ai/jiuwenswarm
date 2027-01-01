# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Convert the single-agent code config into a declarative DeepAgentSpec.

The code adapter still owns product runtime concerns (session leases, Goal,
interrupt recovery, request-scoped tools and extension mounting).  This module
owns the conversion boundary: every initialization/reload converts the current
``config.yaml`` snapshot into a ``DeepAgentSpec``. The existing code capability
builders are then invoked through registered providers during
``spec.build(context)``.

The providers are the standard ``DeepAgentSpec`` extension point for
runtime-bound capability objects. Capability selection is frozen in the Spec
parameters during conversion; providers only materialize that selection.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from functools import lru_cache, partial
from typing import Any

from openjiuwen.core.foundation.llm import Model
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.harness.schema.build_context import BuildContext
from openjiuwen.harness.schema.config import SubAgentConfig
from openjiuwen.harness.schema.deep_agent_spec import (
    DeepAgentSpec,
    ProgressiveToolSpec,
    SubAgentSpec,
    SysOperationSpec,
    WorkspaceSpec,
    register_rail_provider,
    register_subagent_provider,
    register_tool_provider,
)

from jiuwenswarm.agents.harness.common.spec import (
    AgentBuildArtifacts, AgentBuildContext, check_rail_tool_names, extension_components, model_spec,
)
from jiuwenswarm.agents.harness.common.subagent_roster import (
    SubagentRoster,
    roster_to_specs,
    supports_subagent_events,
    supports_subagent_output,
)
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    MULTIMODAL_TOOL_NAMES,
)
from jiuwenswarm.common.config import (
    get_progressive_tool_enabled,
    get_skill_evolution_enabled,
    is_subagent_runtime_enabled,
)
from jiuwenswarm.common.eval_mode import is_eval_mode
from jiuwenswarm.common.tool_ownership import register_tool
from jiuwenswarm.common.tool_timeouts import deep_agent_timeout_kwargs

CODE_RAIL_BUNDLE = "jiuwenswarm.code.rail_bundle"
CODE_TOOL_BUNDLE = "jiuwenswarm.code.tool_bundle"
CODE_SUBAGENT_BUNDLE = "jiuwenswarm.code.subagent_bundle"
CODE_SUBAGENT_ITEM = "jiuwenswarm.code.subagent_item"
CODE_SKILL_RETRIEVAL_TOOLKIT = "skill_retrieval"


@lru_cache(maxsize=16)
def compile_code_tool_names(
    configured: tuple[str, ...], include_multimodal: bool, include_skill_retrieval: bool,
) -> tuple[str, ...]:
    """Keep the ordinary tools in config order after separating the two tool bundles."""
    names: list[str] = []
    for name in configured:
        if include_multimodal and name in MULTIMODAL_TOOL_NAMES:
            continue
        if include_skill_retrieval and name == CODE_SKILL_RETRIEVAL_TOOLKIT:
            continue
        names.append(name)
    return tuple(names)


# Preserve the public name for callers constructing an explicit Code context.
CodeBuildArtifacts = AgentBuildArtifacts


@dataclass
class CodeBuildContext(AgentBuildContext):
    """Non-serializable runtime values used while materializing a code spec."""

    mode: str = "code"
    tool_owner_id: str = ""
    spec_mode = "code"
    bundles = {"rails": CODE_RAIL_BUNDLE, "tools": CODE_TOOL_BUNDLE}
    # Preset sub-agents declared at conversion time, one spec each; ``None``
    # when the sub-agents ride the single bundle spec instead.
    subagent_roster: SubagentRoster | None = None
    subagent_config_snapshot: dict[str, Any] | None = None
    product_config_snapshot: bool = False


def extension_tool_names(spec: DeepAgentSpec | None) -> set[str]:
    """Select only the tools contributed by packages, excluding Code's base tools."""
    names: set[str] = set()
    for bundle in getattr(spec, "tools", None) or ():
        if getattr(bundle, "type", None) == CODE_TOOL_BUNDLE:
            names.update(bundle.params.get("extension_names", ()))
    return names


def _require_code_context(context: BuildContext | None) -> CodeBuildContext:
    if not isinstance(context, CodeBuildContext) or context.adapter is None:
        raise TypeError("code capability providers require CodeBuildContext")
    return context


def _build_code_rail_bundle(
    params: dict[str, Any],
    context: BuildContext | None,
) -> list[Any]:
    """Resolve all configured code rails through the adapter's canonical builders."""
    ctx = _require_code_context(context)
    from jiuwenswarm.common.permission_mode import is_auto_permission_enabled

    if (
        is_auto_permission_enabled(ctx.config_base.get("permissions", {}))
        and ctx.adapter._auto_permission_capability_enabled()  # pylint: disable=protected-access
    ):
        from openjiuwen.harness.schema.build_context import parent_sys_operation

        model = ctx.extras.get("_parent_model")
        operation = parent_sys_operation(ctx)
        if model is None or operation is not ctx.adapter._sys_operation:  # pylint: disable=protected-access
            raise RuntimeError("code_permission_spec_handles_mismatch")
        ctx.adapter._adopt_code_spec_model(model)  # pylint: disable=protected-access
    # Product conversion already owns a detached tree. The built-in builders
    # read its nested values; the provider only edits the modes/code branch.
    config_snapshot = dict(ctx.config_base) if ctx.product_config_snapshot else deepcopy(ctx.config_base)
    modes = config_snapshot.get("modes")
    modes = dict(modes) if isinstance(modes, dict) else {}
    mode_config = modes.get("code")
    mode_config = dict(mode_config) if isinstance(mode_config, dict) else {}
    mode_config["rails"] = list(params.get("configured_rails") or [])
    modes["code"] = mode_config
    config_snapshot["modes"] = modes
    with ctx.adapter._code_spec_config_scope(  # pylint: disable=protected-access
        config_snapshot
    ):
        rails = ctx.adapter._build_agent_rails(  # pylint: disable=protected-access
            dict(ctx.react_config),
            config_snapshot,
            mode="ptc" if ctx.mode == "ptc" else "code",
        )
    ctx.artifacts.rails = list(rails or [])
    ctx.artifacts.rails.extend(extension_components(ctx, "rails", params, ctx.artifacts.rails))
    check_rail_tool_names(ctx, ctx.artifacts.rails)
    return ctx.artifacts.rails


def _build_code_tool_bundle(
    params: dict[str, Any],
    context: BuildContext | None,
) -> list[Any]:
    """Resolve configured code tools and return their registered cards."""
    ctx = _require_code_context(context)
    adapter = ctx.adapter
    include_multimodal = bool(params.get("include_multimodal", False))
    include_skill_retrieval = bool(params.get("include_skill_retrieval", False))
    configured = compile_code_tool_names(
        tuple(params.get("configured_tools") or ()), include_multimodal, include_skill_retrieval,
    )
    agent_id = str(ctx.tool_owner_id or adapter._tool_owner_id())  # pylint: disable=protected-access
    tools: list[Any] = []
    with adapter._code_spec_config_scope(  # pylint: disable=protected-access
        ctx.config_base
    ):
        for tool_name in configured:
            result = adapter._get_tool_build_func(  # pylint: disable=protected-access
                tool_name,
                agent_id,
            )
            if result is None:
                continue
            if isinstance(result, list):
                tools.extend(item for item in result if item is not None)
            else:
                tools.append(result)
        if include_skill_retrieval:
            tools.extend(adapter._build_skill_retrieval_toolkit(agent_id) or [])  # pylint: disable=protected-access
    ctx.artifacts.tools = tools
    # DeepAgentSpec currently has no tool_owner_id field. Register configured
    # tool instances with the existing session-qualified owner and let the
    # standard spec carry their cards. Rail-owned tools are registered later,
    # after materialization updates the AbilityManager owner.
    for tool in tools:
        register_tool(tool, agent_id)
    if include_multimodal:
        with adapter._code_spec_config_scope(ctx.config_base):  # pylint: disable=protected-access
            tools.extend(adapter._register_multimodal_tools(  # pylint: disable=protected-access
                agent_id,
                fail_on_error=adapter._instance is not None,  # pylint: disable=protected-access
            ))

    # tool_search: progressive disclosure of explicitly-deferred tools.
    # Gate-driven (not list-driven) and delegated to the adapter — mirror of
    # the deep adapter's ``_get_tool_cards`` tail; extends ``tools`` in place
    # so the card rides the standard spec like every configured tool above.
    adapter._materialize_tool_retrieval_spec_tools(  # pylint: disable=protected-access
        agent_id, tools, ctx.config_base
    )
    # Check names against the complete built-in set, including late providers.
    for tool in extension_components(ctx, "tools", params, tools):
        tools.append(tool)
        register_tool(tool, agent_id)
    return [tool.card for tool in tools if getattr(tool, "card", None) is not None]


def _subagent_config_snapshots(
    react_config: dict[str, Any],
    config_base: dict[str, Any],
    factory_kwargs: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the react/config snapshots the sub-agent builders are resolved against."""
    react_snapshot = dict(react_config)
    react_snapshot["subagents"] = deepcopy(factory_kwargs.get("subagents") or {})
    if "max_iterations" in factory_kwargs:
        raw_max_iterations = factory_kwargs.get("max_iterations")
    else:
        raw_max_iterations = react_snapshot.get("max_iterations")
    coerced_max_iterations = _optional_max_iterations(raw_max_iterations)
    if coerced_max_iterations is None:
        react_snapshot.pop("max_iterations", None)
    else:
        react_snapshot["max_iterations"] = coerced_max_iterations
    config_snapshot = deepcopy(config_base)
    config_snapshot["react"] = react_snapshot
    return react_snapshot, config_snapshot


def _build_code_subagent_bundle(
    factory_kwargs: dict[str, Any],
    context: BuildContext | None,
) -> list[Any]:
    """Resolve the configured code sub-agents using the spec-resolved parent model."""
    ctx = _require_code_context(context)
    parent_model = ctx.extras.get("_parent_model")
    if parent_model is None:
        raise RuntimeError("code sub-agent provider did not receive the parent model")
    react_snapshot, config_snapshot = _subagent_config_snapshots(
        ctx.react_config, ctx.config_base, factory_kwargs
    )
    with ctx.adapter._code_spec_config_scope(  # pylint: disable=protected-access
        config_snapshot
    ):
        subagents, _ = ctx.adapter._build_configured_subagents(  # pylint: disable=protected-access
            parent_model,
            react_snapshot,
            config_snapshot,
        )
    ctx.artifacts.subagents = list(subagents or [])
    return ctx.artifacts.subagents


def _build_code_subagent_item(
    factory_kwargs: dict[str, Any],
    context: BuildContext | None,
) -> Any:
    """Build the one declared code sub-agent this spec names."""
    ctx = _require_code_context(context)
    parent_model = ctx.extras.get("_parent_model")
    if parent_model is None:
        raise RuntimeError("code sub-agent provider did not receive the parent model")
    if ctx.subagent_roster is None or ctx.subagent_config_snapshot is None:
        raise RuntimeError("code sub-agent provider did not receive the declared roster")
    with ctx.adapter._code_spec_config_scope(  # pylint: disable=protected-access
        ctx.subagent_config_snapshot
    ):
        built = ctx.subagent_roster.build(str(factory_kwargs["name"]), parent_model)
    if built is not None:
        # Save the same preset snapshot that the parent will actually dispatch.
        if isinstance(built, SubAgentConfig) and built.origin is None:
            from openjiuwen.harness.subagent_compose import PRESET_ORIGIN

            built = replace(built, origin=PRESET_ORIGIN)
        ctx.artifacts.subagents.append(built)
    return built


def prepare_code_subagent_environment(context: BuildContext | None) -> None:
    """Run the roster's one-time environment sync if no sub-agent build did.

    Other components read that environment too, so it must be in place even
    when extension packages removed every preset sub-agent.
    """
    roster = getattr(context, "subagent_roster", None)
    snapshot = getattr(context, "subagent_config_snapshot", None)
    if roster is None or snapshot is None:
        return
    with context.adapter._code_spec_config_scope(snapshot):  # pylint: disable=protected-access
        roster.prepare()


def _declare_code_subagents(
    context: CodeBuildContext,
    model: Model,
    factory_kwargs: dict[str, Any],
    card_id: str,
) -> list[SubAgentSpec] | None:
    """Expose each preset by name, or return None if the adapter needs the bundle provider."""
    declare = getattr(context.adapter, "_declare_configured_subagents", None)
    if (
        context.extension_bus is None
        or not callable(declare)
        or not supports_subagent_events()
    ):
        return None
    react_snapshot, config_snapshot = _subagent_config_snapshots(
        context.react_config, context.config_base, factory_kwargs
    )
    with context.adapter._code_spec_config_scope(config_snapshot):  # pylint: disable=protected-access
        roster, _ = declare(model, react_snapshot, config_snapshot)
    context.subagent_roster = roster
    context.subagent_config_snapshot = config_snapshot
    return roster_to_specs(roster, factory_name=CODE_SUBAGENT_ITEM, card_id_prefix=card_id)


_PROVIDERS_REGISTERED = False


def _optional_max_iterations(value: Any) -> int | None:
    """Parse an optional inner ReAct cap; missing/blank means unbounded."""
    if value is None or value == "":
        return None
    return int(value)


def register_code_spec_providers() -> None:
    """Register the single-agent code bundle providers once per process."""
    global _PROVIDERS_REGISTERED
    if _PROVIDERS_REGISTERED:
        return
    register_rail_provider(CODE_RAIL_BUNDLE, _build_code_rail_bundle)
    register_tool_provider(CODE_TOOL_BUNDLE, _build_code_tool_bundle)
    register_subagent_provider(CODE_SUBAGENT_BUNDLE, _build_code_subagent_bundle)
    register_subagent_provider(CODE_SUBAGENT_ITEM, _build_code_subagent_item)
    _PROVIDERS_REGISTERED = True


def _sys_operation_spec(
    sys_operation: Any, sys_operation_card: Any
) -> SysOperationSpec:
    """Describe the already-resolved product SysOperation without replacing it."""
    if sys_operation is None or sys_operation_card is None:
        raise RuntimeError("code DeepAgent requires a resolved sys_operation")
    return SysOperationSpec(
        id=str(sys_operation.id),
        mode=sys_operation_card.mode,
        work_config=sys_operation_card.work_config,
        gateway_config=sys_operation_card.gateway_config,
    )


def convert_code_config_to_deep_agent_spec(
    *,
    adapter: Any,
    config_base: dict[str, Any],
    react_config: dict[str, Any],
    model: Model,
    card: AgentCard,
    system_prompt: str,
    workspace_root: str,
    project_dir: str | None,
    sys_operation: Any,
    sys_operation_card: Any,
    language: str,
    context_engine_config: Any,
    kv_cache_affinity_config: Any,
    enable_read_image_multimodal: bool | None,
    completion_timeout: float | None,
    session_id: str = "",
    channel_id: str | None = None,
    mode: str = "code",
    reuse_owned_config: bool = False,
    context: CodeBuildContext | None = None,
) -> tuple[DeepAgentSpec, CodeBuildContext]:
    """Convert one resolved config snapshot into a standard spec.

    The product adapter can reuse the detached tree across its read-only
    providers. Other callers retain separate copies for each provider.
    """
    eval_mode = is_eval_mode()
    register_code_spec_providers()
    config_snapshot = config_base if reuse_owned_config else deepcopy(config_base)
    react_snapshot = deepcopy(react_config)
    config_snapshot["react"] = react_snapshot
    mode_config = config_snapshot.get("modes", {}).get("code", {})
    mode_config = mode_config if isinstance(mode_config, dict) else {}
    configured_rails = () if eval_mode else mode_config.get("rails") or ()
    configured_tools = () if eval_mode else mode_config.get("tools") or ()
    configured_subagents = react_snapshot.get("subagents")
    configured_subagents = (
        deepcopy(configured_subagents) if isinstance(configured_subagents, dict) else {}
    )
    max_iterations = _optional_max_iterations(react_snapshot.get("max_iterations"))
    subagent_factory_kwargs: dict[str, Any] = {"subagents": configured_subagents}
    if max_iterations is not None:
        subagent_factory_kwargs["max_iterations"] = max_iterations
    context = context or CodeBuildContext(
        adapter=adapter,
        mode=mode,
        tool_owner_id=adapter._tool_owner_id(),  # pylint: disable=protected-access
        session_id=session_id,
        channel_id=channel_id,
        language=language,
        project_dir=project_dir,
    )
    context.config_base = config_snapshot
    context.react_config = react_snapshot
    context.product_config_snapshot = reuse_owned_config
    subagent_event_kwargs: dict[str, Any] = {}
    rail_event_kwargs: dict[str, Any] = {}
    subagent_specs = None
    if not eval_mode:
        # Only agent.spec.build can defer presets. Runner may supply a separate registration bus below.
        defer_roster = (
            context.spec_builder is not None
            and context.extension_bus is not None
            and supports_subagent_output()
        )
        try:
            from openjiuwen.core.runner import Runner

            from jiuwenswarm.agents.swarm.registry import (
                EVENT_SUBAGENT_TYPES,
                RAIL_REGISTRATION_MODE,
                SUBAGENT_REGISTRATION_MODE,
                supports_subagent_registration_event,
            )
            from jiuwenswarm.server.runtime.agent_adapter.rail_registration import (
                build_rail_registration_meta,
                resolve_rail_registration_bus,
            )

            extension_bus = Runner.get_extension_bus()
            if supports_subagent_registration_event() and extension_bus is not None:
                context.extension_bus = extension_bus
                subagent_event_kwargs = {
                    "subagent_registration_mode": SUBAGENT_REGISTRATION_MODE,
                    "event_subagent_types": list(EVENT_SUBAGENT_TYPES),
                }
            rail_bus = resolve_rail_registration_bus(eval_mode=eval_mode)
            if rail_bus is not None:
                if context.extension_bus is None:
                    context.extension_bus = rail_bus
                rail_event_kwargs = {
                    "rail_registration_mode": RAIL_REGISTRATION_MODE,
                    "rail_registration_meta": build_rail_registration_meta(
                        mode,
                        is_code_agent=True,
                    ),
                }
        except (AttributeError, ImportError, RuntimeError, TypeError, ValueError):
            # An older local agent-core keeps the existing static subagent/rail paths.
            subagent_event_kwargs = {}
            rail_event_kwargs = {}
        declare = partial(_declare_code_subagents, context, model, subagent_factory_kwargs, str(card.id))
        if defer_roster:
            async def declare_presets() -> list[SubAgentSpec]:
                return declare() or []

            context.declare_subagents = declare_presets
        else:
            subagent_specs = declare()
            if subagent_specs is None:
                subagent_specs = [
                    SubAgentSpec(
                        agent_card=AgentCard(id=f"{card.id}.code-subagents", name="code-subagents"),
                        system_prompt="",
                        factory_name=CODE_SUBAGENT_BUNDLE,
                        factory_kwargs=subagent_factory_kwargs,
                    )
                ]
    spec = DeepAgentSpec(
        model=model_spec(model),
        card=card,
        system_prompt=system_prompt,
        rails=[context.rail_bundle(configured_rails)],
        tools=[] if eval_mode else [
            context.tool_bundle(configured_tools, options={"include_multimodal": True, "include_skill_retrieval": True})
        ],
        # ``None`` rather than an empty list: no sub-agent, no SubagentRail.
        subagents=[] if eval_mode else subagent_specs or None,
        enable_task_loop=(
            bool(react_snapshot.get("enable_task_loop", True))
            or (not eval_mode and get_skill_evolution_enabled(config_snapshot))
        ),
        enable_subagent_runtime=not eval_mode and is_subagent_runtime_enabled(config_snapshot),
        **({
            "enable_security_rail": False,
            "enable_model_anomaly_detection_rail": False,
            "enable_tool_resilience_rail": False,
        } if eval_mode else {}),
        **({"max_iterations": max_iterations} if max_iterations is not None else {}),
        workspace=WorkspaceSpec(root_path=workspace_root or "./", language=language),
        sys_operation=_sys_operation_spec(sys_operation, sys_operation_card),
        language=language,
        enable_read_image_multimodal=enable_read_image_multimodal,
        # Preserve create_deep_agent()'s historical default for code mode.
        restrict_to_sandbox=True,
        context_engine_config=context_engine_config,
        kv_cache_affinity_config=kv_cache_affinity_config,
        auto_create_workspace=False,
        completion_timeout=completion_timeout,
        **deep_agent_timeout_kwargs(react_snapshot),
        progressive_tool=ProgressiveToolSpec(
            enabled=get_progressive_tool_enabled(config_snapshot)
        ),
        **subagent_event_kwargs,
        **rail_event_kwargs,
    )
    return spec, context


__all__ = [
    "CODE_RAIL_BUNDLE",
    "CODE_SKILL_RETRIEVAL_TOOLKIT",
    "CODE_SUBAGENT_BUNDLE",
    "CODE_SUBAGENT_ITEM",
    "CODE_TOOL_BUNDLE",
    "CodeBuildArtifacts",
    "CodeBuildContext",
    "convert_code_config_to_deep_agent_spec",
    "prepare_code_subagent_environment",
    "register_code_spec_providers",
]
