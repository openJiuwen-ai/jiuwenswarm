# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Swarm member rail providers (config-sourced, per-member).

Each provider is a factory ``factory(params, context) -> rail | list | None``
invoked by openjiuwen at build time with the per-member ``SwarmBuildContext``.
Returning ``None`` / ``[]`` means "skip this rail for this member" (config gate).
Providers take precedence over same-named class registrations.

Mirrors the legacy ``build_member_rails`` runtime-prompt / report-path /
context-processor segments and the team manager plugin-rails segment, but driven
by the build context instead of imperatively threaded dataclasses.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from openjiuwen.agent_teams.harness.manifest import (
    ConstructionInput,
    context_field,
    ElementKind,
    harness_element,
    param_field,
)
from openjiuwen.agent_teams.rails.team_context import (
    get_messager,
    get_permissions_override,
    get_team_backend,
)

from openjiuwen.harness.rails.personal_context import PersonalContextRail

from jiuwenswarm.agents.harness.common.plugins.rail_manager import get_rail_manager
from jiuwenswarm.common.utils import get_user_workspace_dir
from jiuwenswarm.server.runtime.runtime_scope import RuntimeScopeKey
from jiuwenswarm.agents.harness.common.rails.model_routing.model_routing_rail import (
    ModelRoutingRail,
    model_routing_enabled,
)
from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import (
    RuntimePromptRail,
)
from jiuwenswarm.agents.harness.common.rails.disabled_tools_rail import (
    DisabledToolsRail,
)
from jiuwenswarm.agents.harness.common.rails.a2a_outbound_toolkit_rail import (
    A2AOutboundToolkitRail,
)
from jiuwenswarm.agents.harness.common.rails.skill_retrieval_prompt_rail import (
    SkillRetrievalPromptRail,
)
from jiuwenswarm.agents.harness.common.rails.symphony import (
    SymphonyOrchestrationRail,
)
from jiuwenswarm.agents.harness.team.rails.team_skill_storage_policy_rail import (
    TeamSkillStoragePolicyRail,
)
from jiuwenswarm.agents.harness.team.rails.team_skill_library_reload_rail import (
    TeamSkillLibraryReloadRail,
)
from jiuwenswarm.agents.harness.team.rails.team_workspace_report_path_rail import (
    TeamWorkspaceReportPathRail,
)
from jiuwenswarm.agents.harness.team.rails.request_scoped_mcp_tools_rail import (
    RequestScopedMcpToolsRail,
)
from jiuwenswarm.agents.harness.team.rails.team_admission_rail import (
    build_team_admission_rail,
)
from jiuwenswarm.agents.harness.team.team_runtime_inheritance import (
    _build_context_overflow_recovery_rail,
    _build_context_processor_rail,
)

from jiuwenswarm.agents.swarm.context import SwarmBuildContext

logger = logging.getLogger(__name__)

PERSONAL_CONTEXT = "swarm.personal_context"
# OfficeAce cloud/PC user-profile overview; same session-level identity rail
# family as PERSONAL_CONTEXT. Config-gated (returns None when disabled).
OFFICE_ACE_USER_PROFILE = "swarm.office_ace_user_profile"
RUNTIME_PROMPT = "swarm.runtime_prompt"
TEAM_SKILL_STORAGE_POLICY = "swarm.team_skill_storage_policy"
TEAM_SKILL_LIBRARY_RELOAD = "swarm.team_skill_library_reload"
# Pre-1.8.1 checkpoints persist this name; keep as alias of TEAM_SKILL_LIBRARY_RELOAD
# so recover_from_session does not raise Unknown rail type after upgrade.
LEGACY_TEAM_SHARED_SKILL_LINK_REFRESH = "swarm.team_shared_skill_link_refresh"
TEAM_WORKSPACE_REPORT_PATH = "swarm.team_workspace_report_path"
CONTEXT_PROCESSOR = "swarm.context_processor"
CONTEXT_OVERFLOW_RECOVERY = "swarm.context_overflow_recovery"
TEAM_ADMISSION = "swarm.team_admission"
PLUGIN_RAILS = "swarm.plugin_rails"
SKILL_RETRIEVAL_PROMPT = "swarm.skill_retrieval_prompt"
SYMPHONY_ORCHESTRATION_PROMPT = "swarm.symphony_orchestration_prompt"
A2A_OUTBOUND_TOOLKIT = "swarm.a2a_outbound_toolkit"
TEAM_PERMISSION_POLICY = "swarm.team_permission_policy"
DISABLED_TOOLS = "swarm.disabled_tools"
REQUEST_SCOPED_MCP_TOOLS = "swarm.request_scoped_mcp_tools"
MODEL_ROUTING = "swarm.model_routing"


@harness_element(
    kind=ElementKind.RAIL,
    name=MODEL_ROUTING,
    description="auto gear: each member scores its own task and may switch its own model.",
)
def _build_model_routing_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> ModelRoutingRail | None:
    """auto 档路由 rail —— **成员级**，每个成员各自跑分类器。

    开关不走 ``run_context``（成员拿不到）：relay 在 chat.send ``params.enable_routing``
    上下发，``team_helpers`` 写进 ``request_metadata``，随 ``build_context_seed`` 还原到
    成员自身的 ``BuildContext``；rail 侧 ``_resolve_request_routing_enabled`` 走该兜底分支。

    能力表留空：切换用的 cap 由 ``_build_switch_cap`` 从**当前成员模型**的 client config
    克隆（只换 model_name，api_base / api_key / 鉴权头逐字保留），能力表仅在该 config
    取不到时才兜底。故成员 rail 不需要 adapter 注入任何构造器。
    """
    del params
    if not model_routing_enabled(getattr(context, "config", None)):
        return None
    try:
        rail = ModelRoutingRail(apply_routing=True)
    except Exception as exc:  # noqa: BLE001 - 可选 Rail，构造失败只降级
        logger.warning(
            "[swarm.model_routing] Rail construction failed (%s)",
            type(exc).__name__,
        )
        return None
    # 与 interface_deep 的单 agent 构建日志同形，便于确认成员确实挂上了 rail
    # （成功路径否则完全静默，日志里分不清「没挂」和「挂了但没触发」）。
    logger.info(
        "[swarm.model_routing] ModelRoutingRail mounted (team=%s member=%s role=%s)",
        getattr(context, "team_id", "") or "?",
        getattr(context, "member_name", None) or "?",
        getattr(context, "role", None) or "?",
    )
    return rail


@harness_element(
    kind=ElementKind.RAIL,
    name=PERSONAL_CONTEXT,
    description="Personal context shared with work/code, gated by the fixed-home Agent-use switch on each model call.",
)
def _build_personal_context_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> PersonalContextRail | None:
    """Mount even when disabled so live members observe subsequent switch changes."""
    del params, context
    try:
        return PersonalContextRail(get_user_workspace_dir() / ".personal_context")
    except Exception as exc:
        logger.warning(
            "[swarm.personal_context] optional Rail construction failed (%s)",
            type(exc).__name__,
        )
        return None


@harness_element(
    kind=ElementKind.RAIL,
    name=OFFICE_ACE_USER_PROFILE,
    description=(
        "OfficeAce user-profile overview injected into each member system prompt; "
        "gated by external memory + officeace_cloud credentials."
    ),
)
def _build_office_ace_user_profile_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> Any | None:
    """Build OfficeAceUserProfileRail for team members, or None when disabled.

    Mirrors single-agent adapters (deep/code/flash): enable only when
    ``get_office_ace_user_profile_config`` reports enabled. Disabled → None
    (zero residual), unlike PersonalContext which stays mounted for live switch.
    """
    del params, context
    try:
        from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
            get_office_ace_user_profile_config,
        )
        from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile import (
            OfficeAceUserProfileRail,
            UserProfileConfig,
        )
        from jiuwenswarm.common.config import get_config

        cfg = get_office_ace_user_profile_config(get_config())
        if not cfg["enabled"]:
            return None
        return OfficeAceUserProfileRail(UserProfileConfig(**cfg))
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[swarm.office_ace_user_profile] optional Rail construction failed (%s)",
            type(exc).__name__,
        )
        return None


def _workspace_root(ctx: SwarmBuildContext) -> str | None:
    """Resolve the member workspace root path."""
    workspace = getattr(ctx, "workspace", None)
    return getattr(workspace, "root_path", None) if workspace else None


def _runtime_scope_from_context(ctx: SwarmBuildContext) -> RuntimeScopeKey:
    """Prefer bound agent env ns; else request metadata; else default/default."""
    from jiuwenswarm.common.local_env_config import get_bound_agent_env_ns

    bound = get_bound_agent_env_ns()
    if bound is not None:
        return RuntimeScopeKey.from_ids(bound[0], bound[1], getattr(ctx, "session_id", None))
    meta = getattr(ctx, "request_metadata", None)
    if isinstance(meta, dict) and (
        meta.get("service_id") is not None or meta.get("agent_id") is not None
    ):
        return RuntimeScopeKey.from_ids(
            meta.get("service_id"),
            meta.get("agent_id"),
            getattr(ctx, "session_id", None),
        )
    return RuntimeScopeKey.from_ids(session_id=getattr(ctx, "session_id", None))


class RequestScopedMcpToolsInput(ConstructionInput):
    """Stable session key used to resolve the current in-process registration."""

    session_id: str = context_field(
        attr="session_id",
        default="",
        description="Originating Team session id.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=REQUEST_SCOPED_MCP_TOOLS,
    description="Mounts the current request's MCP tools on one in-process Team member.",
    input_model=RequestScopedMcpToolsInput,
)
def _build_request_scoped_mcp_tools_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> RequestScopedMcpToolsRail | None:
    inp = RequestScopedMcpToolsInput.resolve(params, context)
    session_id = str(inp.session_id or "").strip()
    if not session_id:
        return None
    return RequestScopedMcpToolsRail(session_id)


class SkillRetrievalPromptInput(ConstructionInput):
    """Construction inputs for the agentic skill retrieval prompt rail."""

    global_skills_dir: str | None = context_field(
        attr="global_skills_dir",
        description="Global installed skills source directory.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=SKILL_RETRIEVAL_PROMPT,
    description="Lightweight prompt guidance for agentic installed-skill tree retrieval.",
    input_model=SkillRetrievalPromptInput,
)
def _build_skill_retrieval_prompt_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> SkillRetrievalPromptRail | None:
    """Build the skill retrieval prompt rail when the feature is enabled."""
    from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
        is_skill_retrieval_enabled,
    )
    from jiuwenswarm.agents.swarm.providers.tools import visible_skill_names_for_list_skill
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    if not is_skill_retrieval_enabled():
        return None
    SkillRetrievalPromptInput.resolve(params, context)
    manager = SkillManager()
    return SkillRetrievalPromptRail(
        manager=manager,
        visible_skill_names=lambda: visible_skill_names_for_list_skill(context),
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=SYMPHONY_ORCHESTRATION_PROMPT,
    description="Leader-only prompt guidance for Symphony orchestration.",
)
def _build_symphony_orchestration_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> SymphonyOrchestrationRail | None:
    """Build the Symphony orchestration prompt rail for the team leader."""
    _ = params
    if getattr(context, "role", "") != "leader":
        return None
    return SymphonyOrchestrationRail()


class A2AOutboundToolkitInput(ConstructionInput):
    """Stable Gateway route for a Team member's outbound A2A calls."""

    session_id: str = context_field(
        attr="session_id",
        default="",
        description="Originating Team session id.",
    )
    channel: str = context_field(
        attr="channel",
        default="default",
        description="Resolved Gateway channel key.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=A2A_OUTBOUND_TOOLKIT,
    description="Exposes the registered external A2A Agent toolkit to Team members.",
    input_model=A2AOutboundToolkitInput,
)
def _build_a2a_outbound_toolkit_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> A2AOutboundToolkitRail | None:
    """Build the shared A2A rail with a route stable across member tasks."""
    inp = A2AOutboundToolkitInput.resolve(params, context)
    session_id = str(inp.session_id or "").strip()
    channel = str(inp.channel or "default").strip() or "default"
    from jiuwenswarm.common.request_identity import web_routing_identity

    resource_id = str(web_routing_identity(context.request_metadata).get("bot_id") or "").strip()

    def _runtime_route() -> tuple[str, str]:
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            get_runtime_tool_channel_id,
            get_runtime_tool_session_id,
        )

        live_session = str(get_runtime_tool_session_id() or "").strip()
        if live_session:
            live_channel = str(get_runtime_tool_channel_id() or "").strip()
            return live_session, live_channel or channel
        return session_id, channel

    def _runtime_resource_id() -> str:
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            get_runtime_tool_resource_id,
            get_runtime_tool_session_id,
        )

        if str(get_runtime_tool_session_id() or "").strip():
            return str(get_runtime_tool_resource_id() or "").strip()
        return resource_id

    return A2AOutboundToolkitRail(
        runtime_route=_runtime_route, runtime_resource_id=_runtime_resource_id
    )


class DisabledToolsInput(ConstructionInput):
    """Configured tool names hidden from this swarm member."""

    disabled_tools: list[str] = param_field(
        default_factory=list,
        description="Model-facing tool names disabled for the member.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=DISABLED_TOOLS,
    description="Per-member filter for react.disabled_tools.",
    input_model=DisabledToolsInput,
)
def _build_disabled_tools_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> DisabledToolsRail | None:
    """Apply the unified disabled-tools policy to one team member."""
    inp = DisabledToolsInput.resolve(params, context)
    if not inp.disabled_tools:
        return None
    return DisabledToolsRail(disabled_tools=inp.disabled_tools)


class RuntimePromptInput(ConstructionInput):
    """Construction inputs for the member runtime prompt rail."""

    language: str = context_field(
        attr="language",
        default="cn",
        description="Resolved member language code.",
    )
    channel: str = context_field(
        attr="channel",
        default="default",
        description="Resolved channel key.",
    )
    project_dir: str | None = context_field(
        attr="project_dir",
        description="Resolved user project directory (seeds the TUI cwd policy).",
    )
    member_workspace_root: str | None = context_field(
        resolver=_workspace_root,
        description="Current member workspace root (cwd fallback without a project).",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=RUNTIME_PROMPT,
    description="Per-member runtime prompt rail bound to the member's language and channel.",
    input_model=RuntimePromptInput,
)
def _build_runtime_prompt_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> RuntimePromptRail:
    """Build the runtime prompt rail for a member.

    Args:
        params: Spec params (unused; kept for the provider contract).
        context: Per-member build context.

    Returns:
        A ``RuntimePromptRail`` bound to the member's language and channel.
    """
    inp = RuntimePromptInput.resolve(params, context)
    rail = RuntimePromptRail(language=inp.language, channel=inp.channel)
    # Team members use their own RuntimePromptRail instance. Bind it to the
    # originating request so runtime state is read from the active session
    # instead of the process-wide ``default`` state file.
    rail.set_mode(context.mode)
    rail.set_session_id(context.session_id)
    # Report the member's real working directory. cwd and workspace are
    # separate layers (see openjiuwen.core.sys_operation.cwd): with a project
    # the member runs in the project dir, without one it runs in its own
    # workspace. Reporting anything else makes the model resolve relative
    # paths against a directory the tools never use.
    rail.set_runtime_paths(
        cwd=inp.project_dir or inp.member_workspace_root,
        project_dir=inp.project_dir,
        workspace_dir=inp.member_workspace_root,
    )
    return rail


class TeamSkillStoragePolicyInput(ConstructionInput):
    """Construction inputs for the team skill storage policy rail.

    Team-level paths only: the member's own workspace is per-member and the
    team rail tells the member about it as part of its identity.
    """

    global_skills_dir: str | None = context_field(
        attr="global_skills_dir",
        description="Global shared skills source directory.",
    )
    team_ws_root: str | None = context_field(
        attr="team_ws_root",
        description="Team shared workspace root.",
    )
    team_skill_visibility_path: str | None = context_field(
        attr="team_skill_visibility_path",
        description="Team skills-visibility.json path (declares visibility, "
        "never a Skill source).",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_SKILL_STORAGE_POLICY,
    description="Team-only policy that stores all skill authoring outputs in "
    "the global shared skills source directory.",
    input_model=TeamSkillStoragePolicyInput,
)
def _build_team_skill_storage_policy_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> TeamSkillStoragePolicyRail | None:
    """Build the team skill storage policy rail when the global skill root exists.

    Args:
        params: Spec params (unused; kept for the provider contract).
        context: Per-member build context.

    Returns:
        A ``TeamSkillStoragePolicyRail`` or ``None`` when no global skills
        directory is available.
    """
    inp = TeamSkillStoragePolicyInput.resolve(params, context)
    if not inp.global_skills_dir:
        return None
    return TeamSkillStoragePolicyRail(
        global_skills_dir=inp.global_skills_dir,
        team_workspace_root=inp.team_ws_root,
        team_skill_visibility_file=inp.team_skill_visibility_path,
    )


class TeamSkillLibraryReloadInput(ConstructionInput):
    """Construction inputs for reloading member Skill views after library writes."""

    global_skills_dir: str | None = context_field(
        attr="global_skills_dir",
        description="The one physical Skill library.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_SKILL_LIBRARY_RELOAD,
    description="Reload member Skill views after tools write into the "
    "global Skill library.",
    input_model=TeamSkillLibraryReloadInput,
)
def _build_team_skill_library_reload_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> TeamSkillLibraryReloadRail | None:
    """Build the rail that reloads Skill views after library writes.

    Args:
        params: Spec params (unused; kept for the provider contract).
        context: Per-member build context.

    Returns:
        A ``TeamSkillLibraryReloadRail`` or ``None`` when no Skill library is
        available.
    """
    inp = TeamSkillLibraryReloadInput.resolve(params, context)
    if not inp.global_skills_dir:
        return None
    return TeamSkillLibraryReloadRail(global_skills_dir=Path(inp.global_skills_dir))


@harness_element(
    kind=ElementKind.RAIL,
    name=LEGACY_TEAM_SHARED_SKILL_LINK_REFRESH,
    description="Deprecated alias of swarm.team_skill_library_reload for "
    "checkpoints persisted before the soft-link→visibility migration.",
    input_model=TeamSkillLibraryReloadInput,
)
def _build_legacy_team_shared_skill_link_refresh_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> TeamSkillLibraryReloadRail | None:
    """Rebuild the modern library-reload rail under the legacy rail type name.

    OfficeAce 1.7.x team sessions persist
    ``swarm.team_shared_skill_link_refresh`` on each member DeepAgentSpec.
    1.8.x renamed that provider to ``swarm.team_skill_library_reload`` without
    an alias, so ``recover_from_session`` failed with ``Unknown rail type``.
    Old constructor params (e.g. ``team_skills_dir``) are ignored; the new rail
    reads ``global_skills_dir`` from the live build context.
    """
    return _build_team_skill_library_reload_rail(params, context)


class TeamWorkspaceReportPathInput(ConstructionInput):
    """Construction inputs for the team workspace report-path rail."""

    team_ws_root: str | None = context_field(
        attr="team_ws_root",
        description="Team shared workspace root path (gate; skipped when absent).",
    )
    team_id: str = context_field(attr="team_id", default="", description="Team name.")
    language: str = context_field(
        attr="language",
        default="cn",
        description="Resolved member language code.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_WORKSPACE_REPORT_PATH,
    description="Rewrites report paths under the shared team workspace root "
    "(skipped when no shared root is configured).",
    input_model=TeamWorkspaceReportPathInput,
)
def _build_team_workspace_report_path_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> TeamWorkspaceReportPathRail | None:
    """Build the team workspace report-path rail when a shared root exists.

    Args:
        params: Spec params (unused; kept for the provider contract).
        context: Per-member build context.

    Returns:
        A ``TeamWorkspaceReportPathRail`` rooted at the team workspace, or
        ``None`` when no shared workspace root is configured.
    """
    inp = TeamWorkspaceReportPathInput.resolve(params, context)
    if not inp.team_ws_root:
        return None
    return TeamWorkspaceReportPathRail(
        root_dir=inp.team_ws_root,
        team_id=inp.team_id,
        language=inp.language,
    )


class ContextProcessorInput(ConstructionInput):
    """Construction inputs for the context-compression rail."""

    context_engine_enabled: bool = param_field(
        default=True,
        description="Whether the context engine is enabled in config (gate).",
    )
    context_engine_config: dict[str, Any] = param_field(
        default_factory=dict,
        description="Context-engine config (compressor sub-configs).",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=CONTEXT_PROCESSOR,
    description="Context-compression rail, mounted only when the context engine "
    "is enabled in config.",
    input_model=ContextProcessorInput,
)
def _build_context_processor(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> Any | None:
    """Build the context-compression rail when the context engine is enabled.

    Args:
        params: Spec params (unused; kept for the provider contract).
        context: Per-member build context.

    Returns:
        A preset ``ContextProcessorRail`` when enabled, otherwise ``None``.
    """
    inp = ContextProcessorInput.resolve(params, context)
    if not inp.context_engine_enabled:
        return None
    return _build_context_processor_rail(
        {"context_engine_config": inp.context_engine_config}
    )


class ContextOverflowRecoveryInput(ConstructionInput):
    """Construction inputs for the context-overflow recovery rail."""

    context_engine_enabled: bool = param_field(
        default=True,
        description="Whether the context engine is enabled in config (gate).",
    )
    max_recovery_attempts: int = param_field(
        default=3,
        description="Max consecutive overflow recoveries before circuit-break.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=CONTEXT_OVERFLOW_RECOVERY,
    description="Recover from LLM context overflow (413) via FullCompact + retry; "
    "aligned with single-agent ContextOverflowRecoveryRail.",
    input_model=ContextOverflowRecoveryInput,
)
def _build_context_overflow_recovery(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> Any | None:
    """Build ContextOverflowRecoveryRail when the context engine is enabled."""
    inp = ContextOverflowRecoveryInput.resolve(params, context)
    if not inp.context_engine_enabled:
        return None
    # Prefer shared builder (fixed attempts=3) for parity with hot-reload path;
    # allow param override when callers pass an explicit value.
    if inp.max_recovery_attempts == 3:
        return _build_context_overflow_recovery_rail()
    try:
        from jiuwenswarm.agents.harness.common.rails.context_overflow_recovery_rail import (
            ContextOverflowRecoveryRail,
        )

        return ContextOverflowRecoveryRail(max_recovery_attempts=inp.max_recovery_attempts)
    except Exception as exc:
        logger.warning(
            "[SwarmRails] ContextOverflowRecoveryRail create failed: %s",
            exc,
        )
        return None


class TeamAdmissionInput(ConstructionInput):
    """Construction inputs for process-wide Team LLM admission."""

    max_concurrent_llm_calls: int = param_field(
        default=0,
        description="Process-wide concurrent Team LLM call ceiling; 0 disables.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_ADMISSION,
    description="Cap concurrent Team member LLM calls process-wide "
    "(especially when enable_swarmflow is false).",
    input_model=TeamAdmissionInput,
)
def _build_team_admission(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> Any | None:
    """Build TeamAdmissionRail when max_concurrent_llm_calls > 0."""
    inp = TeamAdmissionInput.resolve(params, context)
    return build_team_admission_rail(
        max_concurrent_llm_calls=inp.max_concurrent_llm_calls,
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=PLUGIN_RAILS,
    description="User-registered extension rails: a fresh instance of every "
    "registered rail extension, one per member.",
)
def _build_plugin_rails(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> list[Any]:
    """Build user-registered extension rails for a member.

    Enumerates every registered rail extension and instantiates a fresh
    instance per member, skipping any that fail to load.

    Args:
        params: Spec params (unused; kept for the provider contract).
        context: Per-member build context.

    Returns:
        A list of extension rail instances (possibly empty).
    """
    rail_manager = get_rail_manager(_runtime_scope_from_context(context))
    rails: list[Any] = []
    for rail_name in rail_manager.get_registered_rail_names():
        try:
            rail_instance = rail_manager.load_rail_instance_without_enabled_check(
                rail_name,
            )
            if rail_instance is not None:
                rails.append(rail_instance)
        except Exception as exc:
            logger.warning(
                "[SwarmRails] load extension rail %s failed: %s",
                rail_name,
                exc,
            )
    return rails


__all__ = [
    "RUNTIME_PROMPT",
    "TEAM_SKILL_STORAGE_POLICY",
    "TEAM_SKILL_LIBRARY_RELOAD",
    "LEGACY_TEAM_SHARED_SKILL_LINK_REFRESH",
    "TEAM_WORKSPACE_REPORT_PATH",
    "CONTEXT_PROCESSOR",
    "CONTEXT_OVERFLOW_RECOVERY",
    "TEAM_ADMISSION",
    "PLUGIN_RAILS",
    "SKILL_RETRIEVAL_PROMPT",
    "SYMPHONY_ORCHESTRATION_PROMPT",
    "A2A_OUTBOUND_TOOLKIT",
    "DISABLED_TOOLS",
    "TEAM_PERMISSION",
    "TEAM_PERMISSION_POLICY",
]


# ---------------------------------------------------------------------------
# team.permission_policy — TeamPermissionPolicyRail (leader prompt section)
# ---------------------------------------------------------------------------


TEAM_PERMISSION_POLICY = "swarm.team_permission_policy"


class TeamPermissionPolicyInput(ConstructionInput):
    """Construction inputs for the team permission policy prompt rail."""

    permissions_config: dict[str, Any] = param_field(
        default_factory=dict,
        description="Permission config dict used to generate permission "
        "rule descriptions via format_base_permissions_for_desc.",
    )
    language: str = context_field(
        attr="language",
        default="cn",
        description="Resolved member language code.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_PERMISSION_POLICY,
    description="Injects teammate permission rules into the leader's system prompt.",
    input_model=TeamPermissionPolicyInput,
)
def _build_team_permission_policy_rail(
    params: dict[str, Any],
    context: SwarmBuildContext,
) -> Any | None:
    """Build the permission policy prompt rail for the leader."""
    inp = TeamPermissionPolicyInput.resolve(params, context)
    if not inp.permissions_config.get("enabled"):
        return None

    from jiuwenswarm.agents.harness.team.rails.team_permission_policy_rail import (
        TeamPermissionPolicyRail,
    )

    return TeamPermissionPolicyRail(
        permissions_config=inp.permissions_config,
        language=inp.language,
    )


# ---------------------------------------------------------------------------
# team.permission — TeamPermissionRail (swarm-side thin provider)
# ---------------------------------------------------------------------------


TEAM_PERMISSION = "swarm.team_permission"


class TeamPermissionInput(ConstructionInput):
    """Construction inputs for the team permission rail."""

    permissions_config: dict[str, Any] = param_field(
        default_factory=dict,
        description="Full permission config dict (as consumed by "
        "openjiuwen.harness.security.engine.PermissionEngine).",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_PERMISSION,
    description="Team-mode permission guardrail with leader-mediated ASK resolution.",
    input_model=TeamPermissionInput,
)
def _build_team_permission_rail(params: dict[str, Any], context: Any) -> Any | None:
    """Build the team permission rail (gated on backend + messager availability).

    Thin swarm provider: reads ``permissions_config`` from ``RailSpec.params``
    (baked by config_specs) and runtime handles from ``BuildContext.extras``
    (injected by AgentConfigurator). The actual permission logic —
    openjiuwen.harness.security.engine.PermissionEngine,
    openjiuwen.agent_teams.rails.team_permission_rail.TeamPermissionRail,
    openjiuwen.agent_teams.rails.team_permission_rail.TeamApprovalOrchestrator —
    lives in openjiuwen.

    F_03：不再按 ``permissions_config.enabled`` 门控装配——开关不门控装配，
    enabled 已在 spec 期折算（team 级开关 AND 全局开关），disabled 是底线模式
    （引擎仅 always_on_components 白名单判定，host_guard 兜底总开关关闭），
    不是"不装配"。
    """
    backend = get_team_backend(context)
    messager = get_messager(context)
    if backend is None or messager is None:
        return None

    inp = TeamPermissionInput.resolve(params, context)
    # F_03：旧运行时门（enabled=false 直接 return None）移除——disabled 是底线
    # 模式而非"不装配"，host_guard 兜底依赖 rail 存在。

    from openjiuwen.agent_teams.rails.team_permission_rail import (
        TeamApprovalOrchestrator,
    )
    from openjiuwen.agent_teams.tools.message_manager import TeamMessageManager
    from openjiuwen.harness.security.host import ToolPermissionHost
    from openjiuwen.agent_teams.security.narrowing import narrow_permissions
    from uuid import uuid4

    from jiuwenswarm.agents.harness.team.rails.team_invoke_aware_permission_rail import (
        TeamInvokeAwarePermissionRail,
    )

    override = get_permissions_override(context)
    # else 分支取浅拷贝：底线归一要就地写 always_on_components，不得改 params
    # 共享引用（deepcopy 语义由 narrow_permissions 保证）。
    narrowed_config = (
        narrow_permissions(inp.permissions_config, override)
        if override
        else dict(inp.permissions_config)
    )
    # F_03：底线统一归一（与主链 _get_permissions_snapshot 同源）——配置源缺键 /
    # 误配标量时补播种 ["host_guard"]，team 成员的兜底与配置源解耦；enabled=true
    # 或显式 [] 时为 no-op。误配告警与主链 build_permission_rail 内联逻辑同源
    # （检视意见 F-4）：引擎对未知名/非 list 静默降级，宿主侧必须出日志。
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _normalize_disabled_always_on_floor,
        _warn_always_on_floor_misconfig,
    )

    _warn_always_on_floor_misconfig(narrowed_config)
    _normalize_disabled_always_on_floor(narrowed_config)

    message_manager = TeamMessageManager(
        backend.team_name,
        backend.member_name,
        backend.db,
        messager,
    )
    orchestrator = TeamApprovalOrchestrator(
        message_manager=message_manager,
        leader_member_name=backend.leader_member_name,
    )

    host = ToolPermissionHost(
        request_permission_confirmation=orchestrator.handle_approval_request,
    )

    # Unwrap invoke_tool so ASK targets cannot bypass leader-mediated approval
    # when ProgressiveToolRail proxies deferred tools.
    return TeamInvokeAwarePermissionRail(
        config=narrowed_config,
        host=host,
        permission_key=f"team:{backend.team_name}:member:{backend.member_name}:{uuid4().hex}",
    )
