# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Config-sourced code-mode rail providers for swarm team assembly.

Each code (code.team / team.plan.code) member rail is declared as a ``swarm.code_*``
factory resolved during ``spec.build()``. The factories mirror the construction
in ``interface_code.py::_build_*_rail`` but read everything from the build
context (config / project_dir / workspace) instead of a live adapter, so code
members are assembled **purely declaratively** — no ``configure_team_member_agent``,
no post-build / rail.init imperative mounting.

The ``CodingMemoryRail`` instance is stashed on ``ctx.extras`` so the code_agent
sub-agent can share it: ``DeepAgentSpec.build`` builds rails before sub-agents
under the same ``build_ctx`` (whose ``extras`` is one shared dict). See
:mod:`jiuwenswarm.agents.swarm.providers.code_subagents`.

Heavy / adapter-coupled symbols (``create_coding_memory_rail``,
``JiuwenAgentModeRail``, ``CodeAgentRail``) are imported lazily inside the
factories to avoid pulling the code adapter at module load.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from functools import partial
from typing import Any

from openjiuwen.agent_teams.harness.manifest import (
    ConstructionInput,
    context_field,
    ElementKind,
    harness_element,
    param_field,
)
from openjiuwen.harness.prompts import resolve_language
from agent_gateway.common.mode_matrix import (
    is_code_profile_mode,
    is_team_mode,
    is_team_plan_mode,
)

from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.common.paths import get_agent_workspace_dir

logger = logging.getLogger(__name__)

# Provider name constants; namespaced under the shared "swarm." prefix.
CODE_RUNTIME_PROMPT = "swarm.code_runtime_prompt"
CODE_PROJECT_MEMORY = "swarm.code_project_memory"
CODE_AGENT_MD = "swarm.code_agent_md"
PERMISSION_INTERRUPT = "swarm.permission_interrupt"
CODE_CODING_MEMORY = "swarm.code_coding_memory"
CODE_AGENT_MODE = "swarm.code_agent_mode"
TEAM_PLAN_APPROVAL = "swarm.team_plan_approval"
STRUCTURED_ASK_USER = "swarm.structured_ask_user"
CODE_TASK_PLANNING = "swarm.code_task_planning"
CODE_AGENT_RAIL = "swarm.code_agent_rail"
USER_HOOKS = "swarm.user_hooks"

# Key under ``ctx.extras`` where the main agent's CodingMemoryRail is published
# for the code_agent sub-agent to reuse the same instance.
CODING_MEMORY_EXTRAS_KEY = "_coding_memory_rail"

_TEAM_PLAN_EXIT_NOTIFICATION_EN = """\
<system-reminder>
The user approved the team plan. Continue as the Team Leader inside the
team runtime. Do not implement directly as a single agent. Organize the team,
delegate the approved work, and coordinate the members through completion.
</system-reminder>"""

_TEAM_PLAN_EXIT_NOTIFICATION_CN = """\
<system-reminder>
用户已批准团队计划。请继续作为 Team Leader 工作，不要由 Leader 独自完成全部任务。
立即按已批准的计划组织团队协作、分派工作并推动成员完成交付。
</system-reminder>"""


def _is_team_plan_leader(ctx: SwarmBuildContext) -> bool:
    """Return whether this build context is a normal/code Team Plan leader."""
    return is_team_plan_mode(ctx.mode) and ctx.role == "leader"


def _preferred_as_runtime_language(config: dict[str, Any] | None) -> str:
    """Map yaml / memo preferred_language to harness ``cn`` / ``en``."""
    from jiuwenswarm.common.i18n import to_runtime_language
    from jiuwenswarm.enterprise.config.preferred_language import (
        resolve_preferred_language,
    )

    mapped = to_runtime_language(resolve_preferred_language())
    if mapped is not None:
        return resolve_language(mapped)
    mapped = to_runtime_language((config or {}).get("preferred_language"))
    return resolve_language(mapped)


def code_runtime_language(ctx: SwarmBuildContext) -> str:
    """Resolve the code member's runtime-prompt language.

    Code mode is English-only except the team.plan.code leader, which uses the
    configured preferred language (mirrors the legacy ``force_english_runtime_prompt``
    / ``team_plan_runtime_language`` handling).

    Args:
        ctx: The per-member build context.

    Returns:
        The resolved language code ("en" or the configured preferred language).
    """
    if _is_team_plan_leader(ctx):
        return _preferred_as_runtime_language(ctx.config)
    return "en"


def structured_ask_user_language(ctx: SwarmBuildContext) -> str:
    """Resolve the StructuredAskUserRail language for team/code profiles."""
    if ctx.role == "leader" and (is_team_mode(ctx.mode) or is_team_plan_mode(ctx.mode)):
        return _preferred_as_runtime_language(ctx.config)
    return code_runtime_language(ctx)


def _project_dir(ctx: SwarmBuildContext) -> str:
    """Resolve the code project directory from the build context."""
    workspace_root = (
        getattr(ctx.workspace, "root_path", None) if ctx.workspace else None
    )
    return ctx.project_dir or workspace_root or "./"


def _workspace_root(ctx: SwarmBuildContext) -> str | None:
    """Resolve the member workspace root path (None when absent)."""
    return getattr(ctx.workspace, "root_path", None) if ctx.workspace else None


def _code_agent_workspace_dir(ctx: SwarmBuildContext) -> str:
    """Resolve the CodeAgentRail workspace dir (workspace root or project dir)."""
    return str(_workspace_root(ctx) or _project_dir(ctx))


class CodeRuntimePromptInput(ConstructionInput):
    """Construction inputs for the code runtime prompt rail."""

    language: str = context_field(
        resolver=code_runtime_language,
        default="en",
        description="Code runtime language (English, or plan-leader preferred language).",
    )
    channel: str = context_field(
        attr="channel", default="default", description="Resolved channel key."
    )
    project_dir: str | None = context_field(
        attr="project_dir",
        description="Resolved user project directory.",
    )
    trusted_dirs: list[str] | None = context_field(
        attr="trusted_dirs",
        description="Additional workspace roots bound to this Web chat.",
    )
    member_workspace_root: str | None = context_field(
        resolver=_workspace_root,
        description="The member's own workspace when no project is bound.",
    )
    task_workspace_root: str | None = context_field(
        attr="task_workspace_root", description="Shared task root for a projectless team.",
    )
    team_outputs_dir: str | None = context_field(
        attr="team_outputs_dir", description="Final deliverables shared by the team.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=CODE_RUNTIME_PROMPT,
    description="Code-mode runtime prompt rail (English, or the configured language "
    "for the team.plan.code leader).",
    input_model=CodeRuntimePromptInput,
)
def build_code_runtime_prompt(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build the code RuntimePromptRail (English, or configured lang for plan leader)."""
    from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import (
        RuntimePromptRail,
    )

    try:
        inp = CodeRuntimePromptInput.resolve(params, ctx)
        rail = RuntimePromptRail(language=inp.language, channel=inp.channel)
        # Code-team members need the same per-request runtime binding as the
        # regular team profile; otherwise mode falls back to "unknown".
        rail.set_mode(ctx.mode)
        rail.set_session_id(ctx.session_id)
        # Match the SDK's default shell cwd. Its private workspace remains separate.
        work = None if inp.project_dir else ctx.resolve_member_work_dir()
        rail.set_runtime_paths(
            cwd=inp.project_dir or work or inp.member_workspace_root,
            project_dir=inp.project_dir,
            workspace_dir=inp.member_workspace_root,
            task_workspace_root=inp.task_workspace_root if work else None,
            task_work_dir=work,
            task_outputs_dir=inp.team_outputs_dir if work else None,
        )
        if inp.channel == "web":
            rail.set_trusted_dirs(inp.trusted_dirs)
        return rail
    except Exception as exc:
        logger.warning("[swarm.code_runtime_prompt] create failed: %s", exc)
        return None


class CodeAgentMdInput(ConstructionInput):
    """Construction inputs for the code member project-instruction rail."""

    project_dir: str | None = context_field(
        attr="project_dir",
        description="Resolved user project directory (search root for instruction files).",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=CODE_AGENT_MD,
    description="Code-member project instruction attachment (agent.md / claude.md, "
    "nearest hit from the session working directory upward within three levels).",
    input_model=CodeAgentMdInput,
)
def build_code_agent_md(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build the AgentMdPromptRail for code members (prompt attachment)."""
    from jiuwenswarm.agents.harness.code.rails.agent_md_prompt_rail import (
        AgentMdPromptRail,
    )

    try:
        inp = CodeAgentMdInput.resolve(params, ctx)
        rail = AgentMdPromptRail()
        rail.set_runtime_paths(cwd=inp.project_dir)
        return rail
    except Exception as exc:
        logger.warning("[swarm.code_agent_md] create failed: %s", exc)
        return None


class CodeProjectMemoryInput(ConstructionInput):
    """Construction inputs for the code project-memory rail."""

    project_dir: str = context_field(
        resolver=_project_dir,
        default="./",
        description="Project root scanned for memory files.",
    )
    language: str = context_field(
        resolver=code_runtime_language,
        default="en",
        description="Code runtime language.",
    )
    additional_directories: list[str] = param_field(
        default_factory=list,
        description="Extra memory directories from config (react.project_memory) or env.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=CODE_PROJECT_MEMORY,
    description="Project memory rail (auto-loads JIUWENSWARM.md / CLAUDE.md and any "
    "additional configured directories).",
    input_model=CodeProjectMemoryInput,
)
def build_code_project_memory(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build ProjectMemoryRail (auto-loads JIUWENSWARM.md / CLAUDE.md etc.)."""
    from jiuwenswarm.agents.harness.common.rails import ProjectMemoryRail

    try:
        inp = CodeProjectMemoryInput.resolve(params, ctx)
        return ProjectMemoryRail(
            workspace=inp.project_dir,
            language=inp.language,
            additional_directories=tuple(inp.additional_directories),
        )
    except Exception as exc:
        logger.warning("[swarm.code_project_memory] create failed: %s", exc)
        return None


class PermissionInterruptInput(ConstructionInput):
    """Construction inputs for the permission-interrupt rail."""

    permissions_config: dict[str, Any] = param_field(
        default_factory=dict,
        description="Permission settings (enabled / tools / rules) from config.permissions.",
    )
    model_name: str = param_field(
        default="gpt-4",
        description="Model name from config models.default (drives permission policy).",
    )
    trusted_dirs: list[str] | None = context_field(
        attr="trusted_dirs",
        description="Directories the client declared as trusted for this request.",
    )
    project_dir: str | None = context_field(
        attr="project_dir",
        description="Frontend/session project directory; merged into file_guard trusted_dirs.",
    )
    group_id: str | None = param_field(
        default=None,
        description="Owning public group ID when projecting native permission interrupts into GroupQuestions.",
    )
    group_member_name: str | None = param_field(
        default=None,
        description="Public group member name owning this permission interrupt.",
    )
    group_execution_id: str | None = param_field(
        default=None,
        description="Private execution ID associated with this group permission interrupt.",
    )


class _TeamPlanPermissionInterruptRail:
    """Delegate permission checks while letting plan approval own exit_plan_mode."""

    def __init__(self, wrapped: Any) -> None:
        self._wrapped = wrapped
        self.priority = getattr(wrapped, "priority", 90)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._wrapped, name)

    def init(self, agent: Any) -> None:
        init = getattr(self._wrapped, "init", None)
        if callable(init):
            init(agent)

    def uninit(self, agent: Any) -> None:
        uninit = getattr(self._wrapped, "uninit", None)
        if callable(uninit):
            uninit(agent)

    def get_callbacks(self) -> dict[Any, Any]:
        callbacks = dict(self._wrapped.get_callbacks())
        from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent

        if AgentCallbackEvent.BEFORE_TOOL_CALL in callbacks:
            callbacks[AgentCallbackEvent.BEFORE_TOOL_CALL] = self.before_tool_call
        return callbacks

    async def before_tool_call(self, ctx: Any) -> None:
        inputs = getattr(ctx, "inputs", None)
        tool_name = str(getattr(inputs, "tool_name", "") or "").strip()
        if tool_name == "exit_plan_mode":
            return
        await self._wrapped.before_tool_call(ctx)


@harness_element(
    kind=ElementKind.RAIL,
    name=PERMISSION_INTERRUPT,
    description="Permission-interrupt rail for full or always-on tool checks.",
    input_model=PermissionInterruptInput,
)
def build_permission_interrupt(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build the permission rail when the tool policy requires it."""
    from openjiuwen.agent_teams.rails.team_context import get_permissions_override

    always_on_only = False
    team_policy = False
    member_override_lookup_failed = False
    member_override_active = False
    try:
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            apply_permission_trusted_dirs,
            build_permission_rail,
        )
        from jiuwenswarm.agents.harness.common.a4p.runtime import is_a4p_preauthorization_active
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import permission_rail_required
        from jiuwenswarm.enterprise import is_enterprise

        # Enterprise cron always mounts the guardrail (independent of A4P).
        # Personal cron keeps the unattended default: skip unless A4P is on.
        # ``request_metadata["cron"]`` / ``channel_id == "__cron__"`` mark
        # unattended runs (see CronScheduler team/single-agent paths).
        request_meta = getattr(ctx, "request_metadata", None) or {}
        is_cron = bool(request_meta.get("cron") or getattr(ctx, "channel_id", None) == "__cron__")
        if is_cron and not is_enterprise() and not is_a4p_preauthorization_active(ctx.config or {}):
            return None

        inp = PermissionInterruptInput.resolve(params, ctx)
        always_on_only = not inp.permissions_config.get("enabled") and permission_rail_required(
            inp.permissions_config,
        )
        role = getattr(getattr(ctx, "role", None), "value", getattr(ctx, "role", None))
        is_teammate = str(role or "").strip().lower() == "teammate"
        member_permissions_override = None
        member_id = None
        if is_teammate:
            try:
                member_permissions_override = get_permissions_override(ctx)
            except Exception:
                member_override_lookup_failed = True
                logger.exception(
                    "[swarm.permission_interrupt] failed to read teammate permissions_override"
                )
                raise
            if member_permissions_override is not None and not isinstance(
                member_permissions_override, Mapping
            ):
                member_override_lookup_failed = True
                raise TypeError("member_permissions_override_must_be_mapping")
            member_id = str(
                getattr(ctx, "member_card_id", None)
                or getattr(ctx, "member_name", None)
                or ""
            ).strip() or None
            member_override_active = bool(member_permissions_override)
        # Keep the member snapshot's a4p. Enterprise process get_config() often
        # still has a4p.enabled=False; the rail overlay is what cron checks use
        # when the host session gate was not bound.
        rail_config: dict[str, Any] = {"permissions": inp.permissions_config}
        member_config = getattr(ctx, "config", None)
        if isinstance(member_config, dict):
            member_a4p = member_config.get("a4p")
            if isinstance(member_a4p, dict):
                rail_config["a4p"] = member_a4p
        member_scope = None
        team_policy = is_enterprise() and bool(getattr(ctx, "member_name", None))
        if team_policy:
            from jiuwenswarm.agents.harness.team.rails.team_skill_authorization_rail import (
                member_skill_scope,
            )

            member_scope = member_skill_scope(ctx, inp.permissions_config)
        teammate = team_policy and is_teammate
        permission_key = member_scope.permission_key if member_scope else None
        if teammate and not permission_key:
            from uuid import uuid4

            from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import session_permission_key

            # Teammates without a skill gate must not overwrite the leader's manager entry.
            permission_key = f"{session_permission_key(ctx.session_id)}/member:{uuid4().hex}"
        rail = build_permission_rail(
            config=rail_config,
            llm=None,
            model_name=inp.model_name,
            session_id=getattr(ctx, "session_id", None) or None,
            channel_id=getattr(ctx, "channel_id", ""),
            permission_key=permission_key,
            is_team_teammate=teammate,
            member_permissions_override=member_permissions_override,
            member_id=member_id,
        )
        if rail is not None:
            apply_permission_trusted_dirs(
                rail,
                trusted_dirs=inp.trusted_dirs,
                project_dir=inp.project_dir,
            )
    except Exception as exc:
        # Never drop the member's baseline checks on an authorization store failure.
        fail_closed = any(
            (
                always_on_only,
                team_policy,
                member_override_lookup_failed,
                member_override_active,
            )
        )
        if fail_closed:
            raise
        logger.warning("[swarm.permission_interrupt] create failed: %s", exc)
        return None
    if rail is None:
        return None
    channel = getattr(ctx, "channel_id", "")
    interactive_web = channel == "web" and not is_cron
    if team_policy and interactive_web and getattr(ctx, "session_id", None):
        from jiuwenswarm.server.runtime.team_recovery import consume_tool_card

        rail.consume_team_tool_card = partial(consume_tool_card, ctx.session_id)
    permission = _TeamPlanPermissionInterruptRail(rail) if _is_team_plan_leader(ctx) else rail
    group_id = inp.group_id or (
        getattr(ctx, "session_id", None)
        if "group_members" in request_meta
        else None
    )
    if group_id:
        from jiuwenswarm.agents.swarm.group_questions import GroupPermissionInterruptRail

        permission = GroupPermissionInterruptRail(
            permission,
            ctx,
            {
                "group_id": group_id,
                "member_name": inp.group_member_name or getattr(ctx, "member_name", None),
                "execution_id": inp.group_execution_id,
            },
        )
    if member_scope is None or channel == "process_cli":
        return permission
    return [permission, member_scope.build_gate(rail, is_cron=is_cron)]


class CodeCodingMemoryInput(ConstructionInput):
    """Construction inputs for the coding-memory rail."""

    project_dir: str | None = context_field(
        attr="project_dir", description="Code project directory."
    )
    workspace_root: str | None = context_field(
        resolver=_workspace_root,
        description="Member workspace root (defaults to ./ when absent).",
    )
    embed_config: dict[str, Any] = param_field(
        default_factory=dict,
        description="Embedding config (api key / base url / model) from config.embed.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=CODE_CODING_MEMORY,
    description="Coding memory rail; also published on the build context so the code "
    "sub-agent reuses the same instance.",
    input_model=CodeCodingMemoryInput,
)
def build_code_coding_memory(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build CodingMemoryRail and publish it on ``ctx.extras`` for code_agent reuse."""
    from jiuwenswarm.common.team_memory_binding import uses_jiuwen_team_memory
    if uses_jiuwen_team_memory(ctx.config or {}, ctx.mode):
        return None

    try:
        from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
            create_coding_memory_rail,
        )

        inp = CodeCodingMemoryInput.resolve(params, ctx)
        workspace_root = str(inp.workspace_root or "./")
        effective_project_dir = inp.project_dir or workspace_root
        # The build workspace identifies the project. Persistent Coding Memory
        # belongs to the agent-owned system workspace instead.
        agent_workspace_dir = str(get_agent_workspace_dir())
        rail = create_coding_memory_rail(
            project_dir=effective_project_dir,
            agent_workspace_dir=agent_workspace_dir,
            config={"embed": inp.embed_config},
        )
        # Share the instance with the code_agent sub-agent via the build context.
        ctx.extras[CODING_MEMORY_EXTRAS_KEY] = rail
        return rail
    except Exception as exc:
        logger.warning("[swarm.code_coding_memory] create failed: %s", exc)
        return None


@harness_element(
    kind=ElementKind.RAIL,
    name=CODE_AGENT_MODE,
    description="Profile-aware plan-mode rail for code members and Team Plan leaders.",
)
def build_code_agent_mode(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build one profile-aware plan rail for code or normal Team Plan contexts."""
    try:
        if (
            is_team_plan_mode(ctx.mode)
            and not is_code_profile_mode(ctx.mode)
            and ctx.role == "leader"
        ):
            from jiuwenswarm.agents.harness.work.rails.work_agent_mode_rail import (
                WorkAgentModeRail,
            )

            language = _preferred_as_runtime_language(ctx.config)
            notification = (
                _TEAM_PLAN_EXIT_NOTIFICATION_EN
                if language == "en"
                else _TEAM_PLAN_EXIT_NOTIFICATION_CN
            )
            return WorkAgentModeRail(
                language=language,
                exit_plan_notification=notification,
            )
        if not is_code_profile_mode(ctx.mode):
            return None

        from jiuwenswarm.agents.harness.code.rails.code_agent_mode_rail import (
            CodeAgentModeRail,
        )
        from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
            _CODE_PLAN_ALLOWED_TOOLS,
            _PLAN_MODE_SYSTEM_NOTE,
            _code_enter_plan_instructions,
        )

        exit_notification = (
            _TEAM_PLAN_EXIT_NOTIFICATION_EN
            if _is_team_plan_leader(ctx)
            else None
        )
        return CodeAgentModeRail(
            allowed_tools=list(_CODE_PLAN_ALLOWED_TOOLS),
            plan_mode_system_note=_PLAN_MODE_SYSTEM_NOTE,
            enter_plan_instructions=_code_enter_plan_instructions(ctx.config),
            exit_plan_notification=exit_notification,
        )
    except Exception as exc:
        logger.warning("[swarm.code_agent_mode] create failed: %s", exc)
        return None


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_PLAN_APPROVAL,
    description="Shared exit_plan_mode approval interrupt for Team Plan leaders.",
)
def build_team_plan_approval(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build the Team Plan leader approval rail for ``exit_plan_mode``."""
    try:
        if not _is_team_plan_leader(ctx):
            return None
        from jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail import (
            PlanApprovalInterruptRail,
        )

        return PlanApprovalInterruptRail()
    except Exception as exc:
        logger.warning("[swarm.team_plan_approval] create failed: %s", exc)
        return None


class StructuredAskUserInput(ConstructionInput):
    """Construction inputs for the structured ask-user rail."""

    language: str = context_field(
        resolver=structured_ask_user_language,
        default="en",
        description="Structured ask-user language.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=STRUCTURED_ASK_USER,
    description="Structured ask-user rail in the code runtime language.",
    input_model=StructuredAskUserInput,
)
def build_structured_ask_user(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build the StructuredAskUserRail in the code runtime language."""
    from jiuwenswarm.agents.harness.common.rails import StructuredAskUserRail

    try:
        if (ctx.request_metadata or {}).get("supports_user_interaction") is False:
            return None
        inp = StructuredAskUserInput.resolve(params, ctx)
        return StructuredAskUserRail(language=inp.language)
    except Exception as exc:
        logger.warning("[swarm.structured_ask_user] create failed: %s", exc)
        return None


@harness_element(
    kind=ElementKind.RAIL,
    name=CODE_TASK_PLANNING,
    description="Code-specific task planning rail (Claude-Code-aligned todo tools).",
)
def build_code_task_planning(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build the code-specific task planning rail (CC-aligned todo tools)."""
    try:
        from jiuwenswarm.agents.harness.code.rails import CodeTaskPlanningRail

        return CodeTaskPlanningRail(enable_task_reminders=params.get("enable_task_reminders", True))
    except Exception as exc:
        logger.warning("[swarm.code_task_planning] create failed: %s", exc)
        return None


class CodeAgentRailInput(ConstructionInput):
    """Construction inputs for the CodeAgentRail."""

    workspace_dir: str = context_field(
        resolver=_code_agent_workspace_dir,
        default="./",
        description="Workspace dir for /agents custom agents (workspace root or project dir).",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=CODE_AGENT_RAIL,
    description="CodeAgentRail managing /agents custom agents, rooted at the workspace.",
    input_model=CodeAgentRailInput,
)
def build_code_agent_rail(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build CodeAgentRail (manages /agents custom agents) rooted at the workspace."""
    try:
        from jiuwenswarm.server.runtime.agent_adapter.code_agent_rail import (
            CodeAgentRail,
        )

        inp = CodeAgentRailInput.resolve(params, ctx)
        return CodeAgentRail(workspace_dir=inp.workspace_dir)
    except Exception as exc:
        logger.warning("[swarm.code_agent_rail] create failed: %s", exc)
        return None


class UserHooksInput(ConstructionInput):
    """Construction inputs for the user-hook rail."""

    hooks_section: dict[str, Any] = param_field(
        default_factory=dict,
        description="User hooks config section (config.hooks); built when it declares events.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=USER_HOOKS,
    description="User hook rail built from config.hooks (skipped when no events are "
    "configured).",
    input_model=UserHooksInput,
)
def build_user_hooks(params: dict[str, Any], ctx: SwarmBuildContext) -> Any:
    """Build UserHookRail from ``config.hooks`` (None when no events are configured)."""
    try:
        from jiuwenswarm.common.hooks_config import load_hooks_config
        from jiuwenswarm.server.hooks.user_hook_rail import UserHookRail

        inp = UserHooksInput.resolve(params, ctx)
        hooks_config = load_hooks_config({"hooks": inp.hooks_section})
        if getattr(hooks_config, "events", None):
            return UserHookRail(hooks_config, subagent_type=ctx.member_name or "swarm_member")
        return None
    except Exception as exc:
        logger.warning("[swarm.user_hooks] create failed: %s", exc)
        return None


__all__ = [
    "CODE_RUNTIME_PROMPT",
    "CODE_PROJECT_MEMORY",
    "PERMISSION_INTERRUPT",
    "CODE_CODING_MEMORY",
    "CODE_AGENT_MODE",
    "TEAM_PLAN_APPROVAL",
    "STRUCTURED_ASK_USER",
    "CODE_TASK_PLANNING",
    "CODE_AGENT_RAIL",
    "USER_HOOKS",
    "CODING_MEMORY_EXTRAS_KEY",
    "code_runtime_language",
    "structured_ask_user_language",
]
