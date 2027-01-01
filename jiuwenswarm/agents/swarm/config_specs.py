# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Config-sourced capability specs for swarm team members.

This module is the rewritten "member capability" assembly: a member's rails,
tools and sub-agents are declared entirely as ``RailSpec`` / ``BuiltinToolSpec``
/ ``SubAgentSpec`` references to ``swarm.*`` providers, derived from the config
source and the member role. It deliberately depends on **no DeepAgent instance**
— only on the config mapping and the provider name constants re-exported by
:mod:`jiuwenswarm.agents.swarm.registry`.

``build_member_deep_agent_spec`` folds those specs onto a base ``DeepAgentSpec``
so openjiuwen builds the member from the merged spec. Two profiles are supported:

* ``team`` — the chat team profile (common rails + base tools).
* ``code.team`` / ``team.plan.code`` — the code profile (``swarm.code_*`` rails, code
    sub-agents, code system prompt), all still purely declarative.

``build_reviewer_deep_agent_spec`` narrows the assembled teammate spec into the
base spec of the one-shot reviewers that scheduled dispatch spawns per review
round (``TeamAgentSpec.reviewer_agent``).
"""

from __future__ import annotations

import os
from typing import (
    Any,
    Callable,
)

from openjiuwen.agent_teams.schema.deep_agent_spec import (
    BuiltinToolSpec,
    DeepAgentSpec,
    ProgressiveToolSpec,
    RailSpec,
    SubAgentSpec,
)
from openjiuwen.agent_teams.agent.scheduling.reviewer_spec import build_reviewer_agent_spec
from openjiuwen.agent_teams.rails.builtin_elements import SKILL_USE as CORE_SKILL_USE
from openjiuwen.agent_teams.rails.elements import TEAM_SKILL_USE
from openjiuwen.core.kv_cache import KVCacheAffinityConfig
from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.harness.prompts import resolve_language
from openjiuwen.harness.rails import SkillUseRail
from agent_gateway.common.mode_matrix import (
    NEW_TEAM_CODE_NORMAL,
    NEW_TEAM_CODE_PLAN,
    NEW_TEAM_DESIGN,
    TEAM_PLAN_CODE_MODE,
    is_team_plan_mode,
)

from jiuwenswarm.agents.harness.common.browser_defaults import (
    DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
)
from jiuwenswarm.agents.harness.common.cua_defaults import (
    DEFAULT_CUA_AGENT_MAX_ITERATIONS,
    resolve_cua_factory_options,
)
from jiuwenswarm.common.config import (
    get_evolution_auto_save_enabled,
    get_progressive_tool_enabled,
    get_skill_evolution_enabled,
    get_symphony_evolution_enabled,
)
from jiuwenswarm.common.cua_config import is_cua_agent_enabled, is_cua_backend_available
from jiuwenswarm.common.kv_cache_affinity_config import (
    build_application_kv_cache_affinity_config,
)
from jiuwenswarm.agents.harness.team.team_runtime_inheritance import (
    get_context_engine_enabled,
    resolve_model_config,
)
from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.providers import tools as _tools
from jiuwenswarm.enterprise.edition import is_enterprise

TEAM_APPROVAL_RAIL_TYPES = frozenset({
    registry.STREAM_EVENT, registry.STRUCTURED_ASK_USER, registry.TEAM_PERMISSION_POLICY,
    registry.CODE_CONFIRM_INTERRUPT, registry.PERMISSION_INTERRUPT, registry.TEAM_PERMISSION,
})

# Modes that route to the code adapter and get the code member profile.
_CODE_MODES: frozenset[str] = frozenset(
    {
        "code.team",
        TEAM_PLAN_CODE_MODE,
        NEW_TEAM_CODE_NORMAL,
        NEW_TEAM_CODE_PLAN,
    }
)


def _kv_cache_affinity_config(config: dict[str, Any]) -> KVCacheAffinityConfig:
    return build_application_kv_cache_affinity_config(config)


# Rails common to both roles, in mount order. Each entry is a ``swarm.*``
# provider name re-exported from the registry (no hard-coded strings).
_COMMON_RAIL_NAMES: tuple[str, ...] = (
    registry.USER_HOOKS,
    registry.RUNTIME_PROMPT,
    registry.TEAM_SKILL_STORAGE_POLICY,
    # Reloads the member's Skill view after a write into the single library.
    # Replaces the former link-refresh rail: there is no per-team link view.
    registry.TEAM_SKILL_LIBRARY_RELOAD,
    registry.RESPONSE_PROMPT,
    registry.SYS_OPERATION,
    registry.STREAM_EVENT,
    registry.WORKSPACE_QUOTA,
    registry.TASK_PLANNING,
    registry.SECURITY,
    registry.MODEL_ANOMALY_DETECTION,
    registry.HEARTBEAT,
    registry.AVATAR_PROMPT,
    registry.MULTIMODAL_IMAGE,
    registry.TEAM_WORKSPACE_REPORT_PATH,
    registry.CONTEXT_PROCESSOR,
    registry.PERSONAL_CONTEXT,
    registry.PLUGIN_RAILS,
    registry.SKILL_RETRIEVAL_PROMPT,
    registry.SYMPHONY_ORCHESTRATION_PROMPT,
)

# Tools common to both roles. Each element self-gates on config, so all are
# declared; an unconfigured element simply yields no tools.
_COMMON_TOOL_NAMES: tuple[str, ...] = (
    registry.WEB_SEARCH,
    registry.WEB_FETCH,
    registry.WEB_PAID_SEARCH,
    registry.VISION,
    registry.AUDIO,
    # Skill-management tools (search/install/uninstall_skill) are registered by
    # the MEMBER_SKILL_TOOLKIT rail (appended below), which owns them and
    # reloads the member's Skill view after a mutation. Declaring SKILL_TOOLKIT
    # here too only double-registers the same-named tools, logging a refresh +
    # duplicate-ability warning per tool every build; the rail is the sole
    # registrar.
    registry.SKILL_RETRIEVAL,
    registry.SYMPHONY_TOOLKIT,
    registry.VIDEO,
    registry.IMAGE_GEN,
    registry.VIDEO_GEN,
    registry.VISUAL_GEN,
    registry.XIAOYI_PHONE,
    registry.CRON_TOOLS,
    registry.SEND_FILE,
    # Shared office document readers, archive tools and diff_files, plus the
    # enterprise AGENT_EXTRA_TOOLS extensions: leader and teammate both get them
    # (parity with single-agent work mode).
    registry.DOCUMENT_TOOLS,
    registry.AGENT_EXTRA_TOOLS,
)

# Parameterless code-profile rails (the code variant of the common rails plus
# code-specific rails). ``code_confirm_interrupt`` carries params and is
# appended separately, as is ``member_skill_toolkit``, which is appended next
# to the Skill rail it complements.
_CODE_RAIL_NAMES: tuple[str, ...] = (
    registry.CODE_RUNTIME_PROMPT,
    registry.RESPONSE_PROMPT,
    registry.STREAM_EVENT,
    registry.MULTIMODAL_IMAGE,
    registry.SECURITY,
    registry.MODEL_ANOMALY_DETECTION,
    registry.HEARTBEAT,
    registry.CODE_LSP,
    registry.CODE_PROJECT_MEMORY,
    registry.CODE_AGENT_MD,
    registry.PERMISSION_INTERRUPT,
    registry.SYS_OPERATION,
    registry.CODE_CODING_MEMORY,
    registry.CODE_AGENT_MODE,
    registry.STRUCTURED_ASK_USER,
    registry.CONTEXT_PROCESSOR,
    registry.PERSONAL_CONTEXT,
    registry.CODE_TASK_PLANNING,
    registry.CODE_AGENT_RAIL,
    registry.USER_HOOKS,
    # The Skill rail is appended separately: it is the team-owned
    # ``core.team.skill_use``, shared with the chat profile.
    registry.SKILL_RETRIEVAL_PROMPT,
    registry.SYMPHONY_ORCHESTRATION_PROMPT,
)

# Rails shared with the team profile, appended to the code profile.
_CODE_SHARED_RAIL_NAMES: tuple[str, ...] = (
    registry.TEAM_WORKSPACE_REPORT_PATH,
    registry.PLUGIN_RAILS,
)

# Code member tools: the common tool set plus the code-exclusive acp_chat.
_CODE_TOOL_NAMES: tuple[str, ...] = (
    registry.WEB_SEARCH,
    registry.WEB_FETCH,
    registry.WEB_PAID_SEARCH,
    registry.VISION,
    registry.AUDIO,
    # See _COMMON_TOOL_NAMES: skill tools come from the MEMBER_SKILL_TOOLKIT
    # rail; declaring SKILL_TOOLKIT here too would double-register them.
    registry.SKILL_RETRIEVAL,
    registry.SYMPHONY_TOOLKIT,
    registry.VIDEO,
    registry.IMAGE_GEN,
    registry.VIDEO_GEN,
    registry.VISUAL_GEN,
    registry.XIAOYI_PHONE,
    registry.CODE_EXTRA_TOOLS,
    registry.CRON_TOOLS,
    registry.SEND_FILE,
    # Shared office document readers, archive tools and diff_files, plus the
    # enterprise AGENT_EXTRA_TOOLS extensions (same as _COMMON_TOOL_NAMES).
    registry.DOCUMENT_TOOLS,
    registry.AGENT_EXTRA_TOOLS,
)

# Rails a scheduled-dispatch reviewer keeps from the teammate's set, per profile.
# A reviewer only inspects a deliverable and votes: it keeps prompt framing,
# read-only file and shell access (SYS_OPERATION is switched to read-only by
# ``build_reviewer_agent_spec``), event streaming, safety and context handling.
# Planning, scheduling, Skill management / evolution, permission and plugin
# rails are left out.
_REVIEWER_TEAM_RAIL_NAMES: tuple[str, ...] = (
    registry.RUNTIME_PROMPT,
    registry.RESPONSE_PROMPT,
    registry.SYS_OPERATION,
    registry.STREAM_EVENT,
    registry.SECURITY,
    registry.MODEL_ANOMALY_DETECTION,
    registry.MULTIMODAL_IMAGE,
    registry.CONTEXT_PROCESSOR,
    # The reviewer makes model calls of its own; without this rail an OpenCode
    # Go reviewer sends no session header while every other member sends one.
    registry.OPENCODE_SESSION,
)
_REVIEWER_CODE_RAIL_NAMES: tuple[str, ...] = (
    registry.CODE_RUNTIME_PROMPT,
    registry.RESPONSE_PROMPT,
    registry.SYS_OPERATION,
    registry.STREAM_EVENT,
    registry.SECURITY,
    registry.MODEL_ANOMALY_DETECTION,
    registry.MULTIMODAL_IMAGE,
    registry.CONTEXT_PROCESSOR,
    registry.CODE_LSP,
    registry.CODE_AGENT_MD,
    registry.OPENCODE_SESSION,
)
# The Skill rail stays so a reviewer can use installed Skills (e.g. to read a
# PDF deliverable); installing / removing Skills is a separate rail left out.
_REVIEWER_SKILL_RAIL_TYPES: frozenset[str] = frozenset({CORE_SKILL_USE, TEAM_SKILL_USE})
# Tools a reviewer keeps: web lookup for fact / originality checks and
# perception tools for media deliverables.
_REVIEWER_TOOL_NAMES: tuple[str, ...] = (
    registry.WEB_SEARCH,
    registry.WEB_FETCH,
    registry.WEB_PAID_SEARCH,
    registry.VISION,
    registry.AUDIO,
    registry.VIDEO,
)

# code_agent sub-agents are always-on (explore / plan) or config-gated.


def _is_code_mode(mode: str) -> bool:
    """Return whether *mode* routes to the code member profile."""
    return mode in _CODE_MODES


# Design profile (team.design) capability set. The design leader is a
# conversation surface over the design canvas and the workers are per-node
# executors: skill/symphony/task-planning rails and the generic web/media
# tools are out (the designer graph tools arrive via the agent_group leader
# template, not the profile). Everything else — runtime/response prompts,
# streaming, security, anomaly detection, heartbeat, context — stays because
# the team runtime's session mechanics depend on them.
_DESIGN_RAIL_NAMES: tuple[str, ...] = (
    registry.RUNTIME_PROMPT,
    registry.RESPONSE_PROMPT,
    registry.STREAM_EVENT,
    registry.SECURITY,
    registry.MODEL_ANOMALY_DETECTION,
    registry.MULTIMODAL_IMAGE,
    registry.TEAM_WORKSPACE_REPORT_PATH,
    registry.CONTEXT_PROCESSOR,
)

_DESIGN_TOOL_NAMES: tuple[str, ...] = (
    registry.VISION,
    registry.AUDIO,
)

_DESIGN_LEADER_TOOL_NAMES: tuple[str, ...] = (
    registry.WEB_SEARCH,
    registry.WEB_FETCH,
    registry.WEB_PAID_SEARCH,
)


def _is_design_mode(mode: str) -> bool:
    """Return whether *mode* routes to the design member profile."""
    return mode == NEW_TEAM_DESIGN


def _build_design_capability_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
    *,
    enable_permissions: bool = False,
) -> tuple[list[RailSpec], list[BuiltinToolSpec]]:
    """Build the design profile (team.design) specs for a member."""
    rail_names = _DESIGN_RAIL_NAMES
    if role != "leader":
        rail_names = (*rail_names, registry.SYS_OPERATION)
    rails_specs: list[RailSpec] = [
        RailSpec(type=name, params=_rail_params(name, config))
        for name in rail_names
    ]
    if role == "leader":
        rails_specs.append(RailSpec(type=registry.STRUCTURED_ASK_USER))
        # Leader authoring rail: the designer_graph_autorun tool — a fresh
        # creative request runs the service-side Director chain that composes
        # the execution graph (analyze → brief → review → storyboard →
        # review → graph → validate).
        rails_specs.append(RailSpec(type=registry.DESIGNER_AUTHORING))
        # Leader execution rail: the swarmflow tool (canvas
        # compilation/trigger from the conversation, single-node rerun,
        # cascade rerun) + its prompt section. Graph editing
        # (designer_graph_tools) and execution stay two tools on two rails.
        rails_specs.append(RailSpec(type=registry.DESIGNER_EXECUTION))
        # Surface sanitizer: subtract the capability surfaces agent-core
        # mounts unconditionally (workspace_meta, org_* control tools,
        # group chat) — single-repo removal instead of patching agent-core.
        # Low rail priority => initializes after the mounting rails and
        # sees the fully assembled surface.
        rails_specs.append(RailSpec(type=registry.DESIGNER_SURFACE_SANITIZER))
    if enable_permissions and role in {"leader", "teammate"}:
        rails_specs.append(
            RailSpec(
                type=registry.PERMISSION_INTERRUPT,
                params=_rail_params(registry.PERMISSION_INTERRUPT, config),
            ),
        )

    tool_names = _DESIGN_TOOL_NAMES
    if role == "leader":
        # The canvas tools (graph_get / graph_patch / node_run / read_upstream /
        # model calls — the picked designer toolset) mount via the registered
        # provider, which resolves the session's graph binding. No send_file:
        # node outputs reach the frontend through the canvas node contract
        # (DESIGNER_RUN_UPDATED / graph output_refs), not chat file delivery.
        tool_names = (*tool_names, *_DESIGN_LEADER_TOOL_NAMES, registry.DESIGNER_GRAPH_TOOLS)
    tool_specs: list[BuiltinToolSpec] = [
        BuiltinToolSpec(type=name, params=_tool_params(name, config))
        for name in tool_names
    ]
    return rails_specs, tool_specs


def _resolve_member_skills(config: dict[str, Any], role: str) -> list[str]:
    """Resolve the seed allow-list for *role* from the config source.

    Reads ``config.agents.<role>.skills`` and returns the cleaned, non-empty
    names.

    This is **no longer the runtime authority**. The value is only the seed for
    a member's ``skills-visibility.json``, carried by the ``core.team.skill_use``
    rail as its ``bootstrap_allow`` and written once — by
    ``openjiuwen.agent_teams.rails.team_skill_use_rail.create_team_skill_use_rail``,
    the single seeder — when the file does not exist yet; afterwards the
    document decides what the member sees and editing this config key changes
    nothing for members that already have one. The value is also per *role*,
    while the document is per member *instance*: the rail resolves the member
    identity at setup time, so nothing else has to expand role to instance.

    Args:
        config: The resolved ``config.yaml`` mapping (team blueprint shape).
        role: The member role ("leader" or "teammate").

    Returns:
        The seed skill names for the role (possibly empty; empty means the
        member inherits the whole Skill library).
    """
    agents = config.get("agents") if isinstance(config, dict) else None
    if not isinstance(agents, dict):
        return []
    member = agents.get(role)
    if not isinstance(member, dict):
        return []
    skills = member.get("skills")
    if not isinstance(skills, list):
        return []
    return [str(skill).strip() for skill in skills if str(skill).strip()]


# ---------------------------------------------------------------------------
# Config-attribute extraction: harness settings (config.yaml) baked into spec
# ``params`` at spec-build time. Per-request environment values stay on the
# build context; only these attributes are projected into ``RailSpec.params`` /
# ``BuiltinToolSpec.params``.
# ---------------------------------------------------------------------------


def _config_section(config: dict[str, Any], key: str) -> dict[str, Any]:
    """Return ``config[key]`` as a dict (empty when absent or the wrong type)."""
    section = (config or {}).get(key, {})
    return section if isinstance(section, dict) else {}


def _evolution_model_config(config: dict[str, Any]) -> dict[str, Any]:
    """Resolve the serializable evolution model config (the LLM is built later)."""
    model_client_config, model_config_obj, model_name = resolve_model_config(
        config or {}
    )
    return {
        "model_client_config": model_client_config,
        "model_config_obj": model_config_obj,
        "model_name": model_name,
    }


def _skill_mode(config: dict[str, Any]) -> str:
    """Resolve the validated skill-use mode from ``react.skill_mode``."""
    if _retrieval_enabled(config):
        return SkillUseRail.SKILL_MODE_AUTO_LIST
    react = _config_section(config, "react")
    raw = react.get("skill_mode", SkillUseRail.SKILL_MODE_ALL)
    valid = {SkillUseRail.SKILL_MODE_AUTO_LIST, SkillUseRail.SKILL_MODE_ALL}
    return raw if isinstance(raw, str) and raw in valid else SkillUseRail.SKILL_MODE_ALL


def _retrieval_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return whether agentic skill retrieval is enabled for this config."""
    from jiuwenswarm.common.symphony_config import load_symphony_config
    return load_symphony_config(config or {}).retrieval.enabled


def _team_skill_use_rail_spec(config: dict[str, Any], role: str) -> RailSpec:
    """Declare the team Skill rail for a member of either profile.

    Only the exposure mode and the seed allow-list are declared here. The rail
    reads the one physical Skill library narrowed by the member's and the team's
    ``skills-visibility.json``, and those declaration paths are keyed on a
    member identity that is minted per spawn, long after this spec is built —
    ``openjiuwen.agent_teams.skill.rail_spec.complete_declared_team_skill_rails``
    fills them in during member setup, together with the library root.

    Declaring the rail here rather than leaving it to the team's auto-add is
    what keeps ``react.skill_mode`` / agentic retrieval honoured: the auto-add
    has no config to read and would default to ALL mode.

    Args:
        config: The resolved config mapping.
        role: Member role, whose ``config.agents.<role>.skills`` seeds the
            member declaration the first time it is written.

    Returns:
        A ``core.team.skill_use`` RailSpec.
    """
    return RailSpec(
        type=TEAM_SKILL_USE,
        params={
            "skill_mode": _skill_mode(config),
            "bootstrap_allow": _resolve_member_skills(config, role),
        },
    )


def _collapse_skill_use_rails(
    rails: list[RailSpec], *, retrieval_enabled: bool
) -> list[RailSpec]:
    """Keep exactly one Skill rail, the first declared one.

    A member must never mount two Skill rails: they scan the same library and
    register the same ``skill`` / ``list_skill`` tools, which costs a duplicate
    prompt section and a duplicate-ability warning per tool on every build. The
    base spec's rails come first, so a blueprint that declares its own Skill
    rail wins over the one this module appends — the same precedence
    ``openjiuwen.agent_teams.skill.rail_spec`` applies on the team side.

    When agentic retrieval is on, the survivor is additionally pinned to
    auto-list: the model discovers Skills through the retrieval tools instead
    of having the whole library injected into its prompt.

    Args:
        rails: The merged rail declarations, base spec first.
        retrieval_enabled: Whether agentic skill retrieval is enabled.

    Returns:
        The rail list with at most one Skill rail left.
    """
    skill_rail_types = {CORE_SKILL_USE, TEAM_SKILL_USE, "skill_use", "SkillUseRail"}
    has_skill_rail = False
    collapsed: list[RailSpec] = []
    for rail in rails:
        if rail.type in skill_rail_types:
            if has_skill_rail:
                continue
            has_skill_rail = True
            if retrieval_enabled:
                params = dict(rail.params or {})
                params["skill_mode"] = SkillUseRail.SKILL_MODE_AUTO_LIST
                params["include_tools"] = False
                rail = rail.model_copy(update={"params": params})
            collapsed.append(rail)
            continue
        collapsed.append(rail)
    return collapsed


def _additional_directories(config: dict[str, Any]) -> list[str]:
    """Resolve project-memory additional directories from config + env."""
    react = _config_section(config, "react")
    raw = react.get("project_memory", {}).get("additional_directories")
    if raw is None:
        raw = os.getenv("JIUWENSWARM_ADDITIONAL_DIRECTORIES", "")
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(os.pathsep) if item.strip()]
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _permission_model_name(config: dict[str, Any]) -> str:
    """Resolve the permission rail's model name from config."""
    return (
        _config_section(config, "models")
        .get("default", {})
        .get("model_client_config", {})
        .get("model_name", "gpt-4")
    )


def _acp_enabled(config: dict[str, Any]) -> bool:
    """Resolve whether ACP agents are configured (gates the acp_chat tool)."""
    acp_cfg = (config or {}).get("acp_agents")
    return isinstance(acp_cfg, dict) and bool(acp_cfg)


def _context_processor_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the context-compression rail.

    ``context_engine_config`` lives under ``react`` in config.yaml; reading it
    at the top level returned ``{}``, leaving the rail with an empty config and
    no compressors mounted.
    """
    react = _config_section(config, "react")
    return {
        "context_engine_enabled": get_context_engine_enabled(config),
        "context_engine_config": _config_section(react, "context_engine_config"),
    }


def _model_anomaly_detection_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the model-anomaly / tool-loop compact rail."""
    guard = _config_section(config, "execution_guard")
    return {
        "rail_config": _config_section(guard, "model_anomaly_detection_rail"),
    }


def _permission_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the permission-interrupt rail."""
    return {
        "permissions_config": _config_section(config, "permissions"),
        "model_name": _permission_model_name(config),
    }


def _team_evolution_rail_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the leader team skill-evolution rail."""
    return {
        "evolution_model_config": _evolution_model_config(config),
        "auto_save": get_evolution_auto_save_enabled(config),
    }


def _member_evolution_rail_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the member skill-evolution rail."""
    return {
        "evolution_model_config": _evolution_model_config(config),
    }


# Per-element attribute params, keyed by provider name; empty for parameterless.
_RAIL_PARAM_BUILDERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    registry.CONTEXT_PROCESSOR: _context_processor_params,
    registry.MODEL_ANOMALY_DETECTION: _model_anomaly_detection_params,
    registry.CODE_PROJECT_MEMORY: lambda c: {
        "additional_directories": _additional_directories(c)
    },
    registry.PERMISSION_INTERRUPT: _permission_params,
    registry.TEAM_PERMISSION: lambda c: {
        "permissions_config": _config_section(c, "permissions"),
    },
    registry.TEAM_PERMISSION_POLICY: lambda c: {
        "permissions_config": _config_section(c, "permissions"),
    },
    registry.CODE_CODING_MEMORY: lambda c: {
        "embed_config": _config_section(c, "embed")
    },
    registry.USER_HOOKS: lambda c: {"hooks_section": _config_section(c, "hooks")},
    registry.CODE_WORKTREE: lambda c: {"enabled": True},
}


def _vision_tool_params(config: dict[str, Any]) -> dict[str, Any]:
    """Bake the core vision element's VisionModelConfig kwargs (empty disables it)."""
    return {"vision_model_config": _tools.vision_model_config_params(config)}


def _audio_tool_params(config: dict[str, Any]) -> dict[str, Any]:
    """Bake the core audio element's dedicated flag + AudioModelConfig kwargs."""
    return {
        "dedicated": _tools.audio_dedicated_configured(config),
        "audio_model_config": _tools.audio_model_config_params(config),
    }


_TOOL_PARAM_BUILDERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    registry.SEND_FILE: lambda c: {"channels_config": _config_section(c, "channels")},
    registry.CODE_EXTRA_TOOLS: lambda c: {"acp_enabled": _acp_enabled(c)},
    registry.VISION: _vision_tool_params,
    registry.AUDIO: _audio_tool_params,
}


def _rail_params(name: str, config: dict[str, Any]) -> dict[str, Any]:
    """Return attribute params baked into rail *name* (empty when parameterless)."""
    builder = _RAIL_PARAM_BUILDERS.get(name)
    return builder(config) if builder else {}


def _tool_params(name: str, config: dict[str, Any]) -> dict[str, Any]:
    """Return attribute params baked into tool *name* (empty when parameterless)."""
    builder = _TOOL_PARAM_BUILDERS.get(name)
    return builder(config) if builder else {}


def _team_common_rail_names(role: str) -> tuple[str, ...]:
    """Shared chat-team rails; leaders omit harness todo planning."""
    if role == "leader":
        return tuple(
            name for name in _COMMON_RAIL_NAMES if name != registry.TASK_PLANNING
        )
    return _COMMON_RAIL_NAMES


def _code_base_rail_names(role: str, *, enable_permissions: bool = False) -> tuple[str, ...]:
    """Code-profile rails; leaders omit code todo planning.

    ``PERMISSION_INTERRUPT`` is included only while the global permission switch
    is on. The user card is forwarded for teammates, so the rail is no longer
    limited to a headless member that cannot answer itself.
    """
    names = _CODE_RAIL_NAMES
    if not enable_permissions:
        names = tuple(name for name in names if name != registry.PERMISSION_INTERRUPT)
    if role == "leader":
        return tuple(name for name in names if name != registry.CODE_TASK_PLANNING)
    return names


def _role_evolution_rails(config: dict[str, Any], role: str) -> list[RailSpec]:
    """Return the role-specific skill-evolution rails (shared by both profiles)."""
    rails: list[RailSpec] = []
    if role == "leader" and get_symphony_evolution_enabled(config):
        rails.append(RailSpec(type=registry.SYMPHONY_GRAPH_EVOLUTION, params={}))
    if not get_skill_evolution_enabled(config):
        return rails
    if role == "leader":
        return [
            *rails,
            RailSpec(
                type=registry.TEAM_SKILL_EVOLUTION,
                params=_team_evolution_rail_params(config),
            ),
            # No params: the Skill library and the team visibility metadata
            # path are per-team runtime values resolved from the build context.
            # The team name is not known at spec-build time, so neither path
            # can be baked in here.
            RailSpec(
                type=registry.TEAM_SKILL_CREATE,
                params={},
            ),
        ]
    return [
        RailSpec(
            type=registry.MEMBER_SKILL_EVOLUTION,
            params=_member_evolution_rail_params(config),
        ),
    ]


def _build_team_capability_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
    *,
    enable_permissions: bool = False,
) -> tuple[list[RailSpec], list[BuiltinToolSpec]]:
    """Build the chat-team profile rail/tool specs for a member."""
    rails_specs: list[RailSpec] = [
        RailSpec(type=name, params=_rail_params(name, config))
        for name in _team_common_rail_names(role)
    ]
    if role == "leader":
        rails_specs.append(RailSpec(type=registry.STRUCTURED_ASK_USER))
        rails_specs.append(RailSpec(type=registry.SESSION_MESSAGING_ROUTE))
        if is_team_plan_mode(mode):
            rails_specs.extend(
                [
                    RailSpec(type=registry.CODE_AGENT_MODE),
                    RailSpec(type=registry.TEAM_PLAN_APPROVAL),
                ]
            )

    rails_specs.append(_team_skill_use_rail_spec(config, role))
    rails_specs.append(RailSpec(type=registry.MEMBER_SKILL_TOOLKIT))

    if enable_permissions and role in {"leader", "teammate"}:
        rails_specs.append(
            RailSpec(
                type=registry.PERMISSION_INTERRUPT,
                params=_rail_params(registry.PERMISSION_INTERRUPT, config),
            ),
        )

    rails_specs.extend(_role_evolution_rails(config, role))

    tool_specs: list[BuiltinToolSpec] = [
        BuiltinToolSpec(type=name, params=_tool_params(name, config))
        for name in _COMMON_TOOL_NAMES
    ]
    if role == "leader":
        tool_specs.append(BuiltinToolSpec(type=registry.A4P_INTENT_AUTHORIZATION))
        tool_specs.append(BuiltinToolSpec(type=registry.SESSION_MESSAGING_TOOLS))
    return rails_specs, tool_specs


def _build_code_capability_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
    *,
    enable_permissions: bool = False,
) -> tuple[list[RailSpec], list[BuiltinToolSpec]]:
    """Build the code profile (code.team / team.plan.code) specs for a member.

    When ``enable_permissions`` is true the leader and teammate mount
    ``swarm.permission_interrupt``. The same call is not also checked by
    ``TeamPermissionRail`` or ``TeamPermissionPolicyRail``. When the switch is
    false the rail stays off, so an ASK-level tool call is not left waiting
    for a card the cluster will not show.
    """
    is_team_plan_leader = is_team_plan_mode(mode) and role == "leader"

    rails_specs: list[RailSpec] = [
        RailSpec(type=name, params=_rail_params(name, config))
        for name in _code_base_rail_names(role, enable_permissions=enable_permissions)
    ]

    if is_team_plan_leader:
        rails_specs.append(RailSpec(type=registry.TEAM_PLAN_APPROVAL))

    if role == "leader":
        rails_specs.append(RailSpec(type=registry.SESSION_MESSAGING_ROUTE))

    # The plan-only approval gate belongs to the Leader. A code Team Plan
    # teammate must otherwise be assembled exactly like a code.team teammate.
    if not is_team_plan_leader:
        rails_specs.append(
            RailSpec(
                type=registry.CODE_CONFIRM_INTERRUPT,
                params={"tool_names": ["switch_mode", "exit_plan_mode"]},
            ),
        )
    rails_specs.append(_team_skill_use_rail_spec(config, role))
    rails_specs.append(RailSpec(type=registry.MEMBER_SKILL_TOOLKIT))
    rails_specs.extend(
        RailSpec(type=name, params=_rail_params(name, config))
        for name in _CODE_SHARED_RAIL_NAMES
    )
    rails_specs.extend(_role_evolution_rails(config, role))

    tool_specs: list[BuiltinToolSpec] = [
        BuiltinToolSpec(type=name, params=_tool_params(name, config))
        for name in _CODE_TOOL_NAMES
    ]
    if role == "leader":
        tool_specs.append(BuiltinToolSpec(type=registry.A4P_INTENT_AUTHORIZATION))
        tool_specs.append(BuiltinToolSpec(type=registry.SESSION_MESSAGING_TOOLS))
    return rails_specs, tool_specs


def build_member_capability_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
    *,
    enable_permissions: bool = False,
    team_smart: bool = False,
) -> tuple[list[RailSpec], list[BuiltinToolSpec]]:
    """Build the rail and tool specs for a team member.

    Branches by mode: the code modes get the code profile (``swarm.code_*``
    rails), all other modes get the chat-team profile. The member-skill toolkit
    rail carries the role's selected skill names, and the role adds its skill
    evolution rails.

    Args:
        config: The resolved ``config.yaml`` mapping (team blueprint shape).
        mode: The canonical team request mode.
        role: The member role ("leader" or "teammate").
        enable_permissions: Effective team permission toggle from TeamAgentSpec.

    Returns:
        A ``(rails_specs, tool_specs)`` tuple of openjiuwen specs.
    """
    if role == "leader" and (config.get("experimental") or {}).get("team_organization_ui_enabled", False):
        availability = RailSpec(type=registry.ORGANIZATION_AVAILABILITY)
    else:
        availability = None
    if _is_code_mode(mode):
        rails, tools = _build_code_capability_specs(
            config, mode, role, enable_permissions=enable_permissions
        )
    elif _is_design_mode(mode):
        rails, tools = _build_design_capability_specs(
            config, mode, role, enable_permissions=enable_permissions
        )
    else:
        rails, tools = _build_team_capability_specs(
            config, mode, role, enable_permissions=enable_permissions
        )
    from jiuwenswarm.common.team_memory_binding import uses_jiuwen_team_memory
    if uses_jiuwen_team_memory(config, mode):
        rails = [rail for rail in rails if rail.type != registry.CODE_CODING_MEMORY]
        rails.append(RailSpec(type=registry.TEAM_MEMORY))
    # OpenCode Go models need a member-scoped session header; the rail is a
    # no-op for every other vendor, so mounting it needs no config gate.
    rails.append(RailSpec(type=registry.OPENCODE_SESSION))
    if role == "leader" and is_enterprise():
        rails.append(RailSpec(type=registry.TEAM_LEADER_TRACE_NAME))
    if availability is not None:
        rails.append(availability)
    if (config.get("experimental") or {}).get("team_organization_ui_enabled", False):
        rails.append(RailSpec(type=registry.ORGANIZATION_MODEL))
        if role == "leader":
            tools.append(BuiltinToolSpec(type=registry.ORGANIZATION_MODEL_TOOLS))
            rails.append(RailSpec(type=registry.ORGANIZATION_OWNER_INBOX))
            tools.append(BuiltinToolSpec(type=registry.ORGANIZATION_OWNER_INBOX_TOOLS))
    if team_smart:
        rails = [rail for rail in rails if rail.type not in TEAM_APPROVAL_RAIL_TYPES]
        rails.append(RailSpec(
            type=registry.TEAM_PERMISSION,
            params={**_rail_params(registry.TEAM_PERMISSION, config), "team_smart": True},
        ))
    return rails, tools


def _is_subagent_enabled(sub_cfg: Any) -> bool:
    """Return whether a ``react.subagents.<name>`` entry is enabled."""
    return isinstance(sub_cfg, dict) and bool(sub_cfg.get("enabled", False))


def _is_subagent_default_enabled(sub_cfg: Any) -> bool:
    """Return true unless a subagent is explicitly disabled."""
    return not isinstance(sub_cfg, dict) or sub_cfg.get("enabled", True) is not False


def _subagent_language(mode: str, role: str, config: dict[str, Any]) -> str:
    """Resolve the code sub-agent runtime language (mirrors ``code_runtime_language``).

    Code mode is English-only except the team.plan.code leader, which uses the
    configured preferred language. Baked into ``factory_kwargs`` so the generic
    openjiuwen sub-agent providers stay free of swarm mode/role policy.
    """
    if is_team_plan_mode(mode) and role == "leader":
        from jiuwenswarm.common.i18n import to_runtime_language
        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_preferred_language,
        )

        mapped = to_runtime_language(resolve_preferred_language())
        if mapped is None:
            mapped = to_runtime_language((config or {}).get("preferred_language"))
        return resolve_language(mapped)
    return "en"


def _code_subagent_spec(
    name: str,
    factory_name: str,
    react_cfg: dict[str, Any],
    language: str,
) -> SubAgentSpec:
    """Build a declarative ``SubAgentSpec`` for a code sub-agent provider.

    The ``agent_card`` / ``system_prompt`` are placeholders: ``SubAgentSpec.build``
    short-circuits to the registered provider (by ``factory_name``), which returns
    a fully-formed ``SubAgentConfig``.
    """
    subagents_cfg = (
        react_cfg.get("subagents", {}) if isinstance(react_cfg, dict) else {}
    )
    sub_cfg = subagents_cfg.get(name) if isinstance(subagents_cfg, dict) else None
    if name == "browser_agent":
        max_iterations = DEFAULT_BROWSER_AGENT_MAX_ITERATIONS
    elif name == "cua_agent":
        max_iterations = DEFAULT_CUA_AGENT_MAX_ITERATIONS
    elif name == "statusline-setup":
        max_iterations = registry.DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS
    else:
        max_iterations = react_cfg.get("max_iterations", 1000)
    if isinstance(sub_cfg, dict) and sub_cfg.get("max_iterations") is not None:
        max_iterations = sub_cfg["max_iterations"]
    if max_iterations is not None:
        max_iterations = int(max_iterations)
    card_kwargs: dict[str, Any] = {"name": name}
    if name == "statusline-setup":
        card_kwargs["id"] = "jiuwenswarm.statusline-setup"
    factory_kwargs: dict[str, Any] = {
        "max_iterations": max_iterations,
        "language": language,
    }
    if name == "cua_agent":
        # Provider param names (see CuaAgentInput) drop the agent-core prefix.
        for key, value in resolve_cua_factory_options(sub_cfg).items():
            factory_kwargs[key.removeprefix("cua_")] = value
    return SubAgentSpec(
        agent_card=AgentCard(**card_kwargs),
        system_prompt="",
        factory_name=factory_name,
        factory_kwargs=factory_kwargs,
    )


def _is_explore_subagent(spec: Any) -> bool:
    """Return whether ``spec`` declares the explore sub-agent.

    Upstream team specs reach us in more than one shape, so all three identity
    carriers are checked: ``subagent_type`` (present on some platform spec
    objects), ``factory_name``, and the agent card name.

    Args:
        spec: A sub-agent spec from a base team spec or from
            :func:`build_member_subagent_specs`.

    Returns:
        True when the spec declares ``explore_agent``.
    """
    return (
        getattr(spec, "subagent_type", None) == "explore_agent"
        or getattr(spec, "factory_name", None) == registry.EXPLORE_AGENT
        or getattr(getattr(spec, "agent_card", None), "name", None) == "explore_agent"
    )



def _is_browser_subagent(spec: Any) -> bool:
    """Return whether ``spec`` declares the browser sub-agent.

    Same three-carrier match as :func:`_is_explore_subagent`: a base team
    spec's shared ``SubAgentSpec`` carries no ``subagent_type`` field (the
    pydantic model drops the keyword), so the agent card name and the
    ``factory_name`` are what actually identify it, while foreign platform
    spec objects may only expose ``subagent_type``.

    Args:
        spec: A sub-agent spec from a base team spec or from
            :func:`build_member_subagent_specs`.

    Returns:
        True when the spec declares the shared ``browser_agent``.
    """
    return (
        getattr(spec, "subagent_type", None) == "browser_agent"
        or getattr(spec, "factory_name", None) == registry.SWARM_BROWSER_AGENT
        or getattr(getattr(spec, "agent_card", None), "name", None) == "browser_agent"
    )


def build_member_subagent_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
) -> list[SubAgentSpec]:
    """Build declarative member subagent specs.

    The status-line setup agent is available in every mode when enabled.
    Code modes additionally include explore / plan. Every sub-agent is gated by
    ``react.subagents.<name>.enabled``; status-line setup, explore and plan
    default to on (only an explicit ``false`` drops them), while code / browser
    require an explicit ``true``. The cua (desktop) sub-agent is mode-agnostic
    and likewise requires an explicit ``true``.

    Args:
        config: The resolved ``config.yaml`` mapping.
        mode: The request mode.
        role: The member role (reserved, both roles get the same sub-agents).

    Returns:
        The ``SubAgentSpec`` list. Non-code modes contain only the default-enabled
        status-line setup agent; code modes also contain their code sub-agents.
    """
    react = (config or {}).get("react", {})
    react = react if isinstance(react, dict) else {}
    subagents_cfg = react.get("subagents", {}) if isinstance(react, dict) else {}
    language = _subagent_language(mode, role, config)

    specs: list[SubAgentSpec] = []
    if _is_subagent_default_enabled(
        subagents_cfg.get("statusline-setup")
        if isinstance(subagents_cfg, dict)
        else None
    ):
        specs.append(
            _code_subagent_spec(
                "statusline-setup",
                registry.STATUSLINE_SETUP_AGENT,
                react,
                language,
            )
        )

    # cua_agent drives the host desktop, which is not a code-profile concern,
    # so every mode uses the same release default and explicit user preference.
    if is_cua_agent_enabled(
        subagents_cfg.get("cua_agent") if isinstance(subagents_cfg, dict) else None
    ) and is_cua_backend_available():
        specs.append(
            _code_subagent_spec("cua_agent", registry.SWARM_CUA_AGENT, react, language)
        )

    if not _is_code_mode(mode):
        return specs

    # Explore / plan are the code profile's core sub-agents and stay mounted
    # unless a config entry turns them off explicitly, so an absent entry keeps
    # the long-standing behaviour.
    for name, factory_name in (
        ("explore_agent", registry.EXPLORE_AGENT),
        ("plan_agent", registry.PLAN_AGENT),
    ):
        sub_cfg = subagents_cfg.get(name) if isinstance(subagents_cfg, dict) else None
        if _is_subagent_default_enabled(sub_cfg):
            specs.append(_code_subagent_spec(name, factory_name, react, language))
    if isinstance(subagents_cfg, dict):
        if _is_subagent_enabled(subagents_cfg.get("code_agent")):
            specs.append(
                _code_subagent_spec("code_agent", registry.CODE_AGENT, react, language)
            )
        if _is_subagent_enabled(subagents_cfg.get("browser_agent")):
            specs.append(
                _code_subagent_spec(
                    "browser_agent", registry.SWARM_BROWSER_AGENT, react, language
                )
            )
    return specs


def with_team_smart_permission(config: dict[str, Any], spec: DeepAgentSpec) -> DeepAgentSpec:
    """Replace only approval declarations after the final Team roster is known."""
    rails = [rail for rail in spec.rails or () if rail.type not in TEAM_APPROVAL_RAIL_TYPES]
    rails.append(RailSpec(type=registry.TEAM_PERMISSION,
                          params={**_rail_params(registry.TEAM_PERMISSION, config), "team_smart": True}))
    return spec.model_copy(update={"rails": rails})


def build_member_deep_agent_spec(
    config: dict[str, Any],
    mode: str,
    role: str,
    base_spec: DeepAgentSpec,
    *,
    enable_permissions: bool = False,
    mcp_configs: list[McpServerConfig] | None = None,
    disable_code_todo_reminder: bool = False,
    team_smart: bool = False,
) -> DeepAgentSpec:
    """Fold the member capability specs onto *base_spec*.

    Adds default rail/tool declarations for types absent from the base spec
    (and, for code modes, sub-agents and the code system prompt). Returns a new
    ``DeepAgentSpec`` (the input is left unmodified). Leaders never carry
    sub-agents: their spec's subagent list is pinned empty so agent-core
    mounts no SubagentRail and the leader has no ``task_tool`` surface —
    delegation goes through the team-native runner tools instead.

    Args:
        config: The resolved ``config.yaml`` mapping.
        mode: The canonical team request mode.
        role: The member role ("leader" or "teammate").
        base_spec: The base member ``DeepAgentSpec`` to extend.
        enable_permissions: Effective team permission toggle from TeamAgentSpec.
        mcp_configs: MCP server configs inherited from ``config.yaml``.
        disable_code_todo_reminder: Suppress periodic Todo reminders for scheduled Code agents.

    Returns:
        A new ``DeepAgentSpec`` with the capability specs applied.
    """
    rails_specs, tool_specs = build_member_capability_specs(
        config,
        mode,
        role,
        enable_permissions=enable_permissions,
        team_smart=team_smart,
    )

    # Keep the blueprint's parameters when enriching it again for a private team.
    merged_rails = list(base_spec.rails or [])
    if team_smart:
        merged_rails = [rail for rail in merged_rails if rail.type not in TEAM_APPROVAL_RAIL_TYPES]
    rail_types = {rail.type for rail in merged_rails}
    for rail in rails_specs:
        if rail.type not in rail_types:
            merged_rails.append(rail)
            rail_types.add(rail.type)
    if disable_code_todo_reminder and _is_code_mode(mode):
        merged_rails = [
            rail.model_copy(update={"params": {**(rail.params or {}), "enable_task_reminders": False}})
            if rail.type == registry.CODE_TASK_PLANNING else rail
            for rail in merged_rails
        ]
    merged_tools = list(base_spec.tools or [])
    tool_types = {tool.type for tool in merged_tools if isinstance(tool, BuiltinToolSpec)}
    for tool in tool_specs:
        if tool.type not in tool_types:
            merged_tools.append(tool)
            tool_types.add(tool.type)
    merged_mcps = _merge_mcp_configs(base_spec.mcps, mcp_configs)

    retrieval_enabled = _retrieval_enabled(config)
    merged_rails = _collapse_skill_use_rails(
        merged_rails, retrieval_enabled=retrieval_enabled
    )

    update: dict[str, Any] = {
        "rails": merged_rails,
        "tools": merged_tools,
        "mcps": merged_mcps,
        "kv_cache_affinity_config": _kv_cache_affinity_config(config),
        # a2ui 不挂 DeepAgentSpec：Leader/Teammate 共用同一份已 resolve 的
        # config（含 enterprise apply 后的 config.a2ui），运行时由
        # get_current_a2ui_config → A2UI 请求级读源，与 kv_cache 写进 spec 不同。
    }
    if get_progressive_tool_enabled(config):
        # Same top-level ``progressive_tool_enabled`` switch the single-agent
        # adapters read: the member mounts the harness ProgressiveToolRail
        # (``tool_search`` + deferred tools) exactly like a single agent does.
        # Team coordination tools stay DIRECT — ``TeamToolRail`` declares
        # their exposure — so only the long tail is discovered on demand.
        # Written only when enabled so a disabled switch keeps the base spec
        # byte-identical (a YAML base spec may carry its own value).
        update["progressive_tool"] = ProgressiveToolSpec(enabled=True)
    # New agent-core routes only the supported core startup providers through
    # tool.register. Keep the update capability-gated so a rolling upgrade can
    # construct against an older Core; that combination intentionally retains
    # the legacy direct-registration path, including all swarm.* providers.
    if registry.supports_tool_registration_event():
        update["tool_registration_mode"] = registry.TOOL_REGISTRATION_MODE
        update["event_tool_types"] = list(registry.EVENT_TOOL_TYPES)
    if registry.supports_subagent_registration_event():
        update["subagent_registration_mode"] = registry.SUBAGENT_REGISTRATION_MODE
        update["event_subagent_types"] = list(registry.EVENT_SUBAGENT_TYPES)
    from jiuwenswarm.common.eval_mode import is_eval_mode
    if not is_eval_mode() and registry.supports_rail_registration_event():
        from jiuwenswarm.server.runtime.agent_adapter.rail_registration import (
            build_rail_registration_meta,
        )

        update["rail_registration_mode"] = registry.RAIL_REGISTRATION_MODE
        update["rail_registration_meta"] = build_rail_registration_meta(
            mode,
            role=role,
        )
    if role == "leader":
        # Leaders use the team task board (create_task / view_task / update_task).
        # Force off agent-core's enable_task_planning auto-inject path so a YAML
        # base spec cannot re-mount harness todo rails via resolve_deep_agent_parts.
        update["enable_task_planning"] = False
        # Leaders dispatch through the team-native runner tools (build_team /
        # spawn_teammate) and carry no sub-agents: agent-core mounts SubagentRail
        # — and with it the task_tool surface — only for a non-empty subagent
        # list, so pinning the list empty keeps task_tool off the leader even
        # when a YAML base spec configures one.
        update["subagents"] = []
    if not _is_code_mode(mode):
        update["enable_skill_discovery"] = not retrieval_enabled

    # Teammates build their member sub-agent set here; the leader branch above
    # already pinned subagents empty, so the leader skips the build entirely.
    subagent_specs: list[SubAgentSpec] = []
    if role != "leader":
        subagent_specs = build_member_subagent_specs(config, mode, role)

    # In team mode, base_spec includes a browser_agent with hardcoded
    # server_id="playwright_official_stdio". All members share that single
    # @playwright/mcp subprocess → single Chrome window. Replace it with
    # SWARM_BROWSER_AGENT which builds a unique server_id per member
    # (session_id + role), giving each member their own isolated Chrome.
    # In code mode build_member_subagent_specs already returns SWARM_BROWSER_AGENT,
    # so this branch only runs for non-code modes.
    team_browser_spec: SubAgentSpec | None = None
    if role != "leader" and not _is_code_mode(mode):
        react_cfg = (config or {}).get("react", {})
        react_cfg = react_cfg if isinstance(react_cfg, dict) else {}
        subagents_cfg = (
            react_cfg.get("subagents", {}) if isinstance(react_cfg, dict) else {}
        )
        if isinstance(subagents_cfg, dict) and _is_subagent_enabled(
            subagents_cfg.get("browser_agent")
        ):
            language = _subagent_language(mode, role, config)
            team_browser_spec = _code_subagent_spec(
                "browser_agent", registry.SWARM_BROWSER_AGENT, react_cfg, language
            )

    if subagent_specs or team_browser_spec:
        merged_subagents = list(base_spec.subagents or [])
        # Drop a base_spec explore_agent when we contribute our own: code modes
        # always declare one in build_member_subagent_specs, and two specs under
        # the same name would just shadow each other in create_subagent.
        # SubAgentSpec has no subagent_type field, so the name / factory_name
        # checks are what actually match here.
        if any(_is_explore_subagent(spec) for spec in subagent_specs):
            merged_subagents = [
                spec for spec in merged_subagents if not _is_explore_subagent(spec)
            ]
        # Remove any browser_agent from base_spec to prevent the shared
        # playwright_official_stdio entry from co-existing with our isolated one.
        # SubAgentSpec has no subagent_type field, so the card / factory name
        # checks are what actually match here (see _is_browser_subagent).
        if team_browser_spec or any(_is_browser_subagent(s) for s in subagent_specs):
            merged_subagents = [
                s for s in merged_subagents if not _is_browser_subagent(s)
            ]
        if team_browser_spec:
            merged_subagents.append(team_browser_spec)
        # Core binds subagents by card name (or ID when unnamed), regardless of their factory settings.
        subagent_keys = {spec.agent_card.name or spec.agent_card.id for spec in merged_subagents}
        for spec in subagent_specs:
            key = spec.agent_card.name or spec.agent_card.id
            if key not in subagent_keys:
                merged_subagents.append(spec)
                subagent_keys.add(key)
        update["subagents"] = merged_subagents

    if _is_code_mode(mode):
        from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
            build_code_system_prompt,
        )

        update["system_prompt"] = build_code_system_prompt()

    return base_spec.model_copy(update=update)


def build_reviewer_deep_agent_spec(mode: str, teammate_spec: DeepAgentSpec) -> DeepAgentSpec:
    """Narrow the assembled teammate spec into the scheduled-dispatch reviewer spec.

    Starts from the fully assembled teammate spec so rail params, the project
    cwd and MCP servers carry over, then keeps only the reviewer allow-lists on
    top of the framework trimming (read-only file tools, no todo planning, no
    sub-agents).

    Args:
        mode: The canonical team request mode; selects the chat or code profile.
        teammate_spec: The teammate spec after capability assembly.

    Returns:
        A new ``DeepAgentSpec`` for ``TeamAgentSpec.reviewer_agent``.
    """
    rail_names = _REVIEWER_CODE_RAIL_NAMES if _is_code_mode(mode) else _REVIEWER_TEAM_RAIL_NAMES
    return build_reviewer_agent_spec(
        teammate_spec,
        rail_types={*rail_names, *_REVIEWER_SKILL_RAIL_TYPES},
        tool_types=_REVIEWER_TOOL_NAMES,
    )


def _merge_mcp_configs(
    base_mcps: list[McpServerConfig] | None,
    config_mcps: list[McpServerConfig] | None,
) -> list[McpServerConfig] | None:
    merged = list(base_mcps or [])
    if not config_mcps:
        return merged or None

    existing_ids = {str(getattr(cfg, "server_id", "") or "").strip() for cfg in merged}
    existing_names = {
        str(getattr(cfg, "server_name", "") or "").strip() for cfg in merged
    }

    for cfg in config_mcps:
        server_id = str(getattr(cfg, "server_id", "") or "").strip()
        server_name = str(getattr(cfg, "server_name", "") or "").strip()
        duplicate_id = bool(server_id and server_id in existing_ids)
        duplicate_name = bool(server_name and server_name in existing_names)
        if duplicate_id or duplicate_name:
            continue
        merged.append(cfg.model_copy(deep=True))
        if server_id:
            existing_ids.add(server_id)
        if server_name:
            existing_names.add(server_name)

    return merged or None


__all__ = [
    "build_member_capability_specs",
    "build_member_subagent_specs",
    "build_member_deep_agent_spec",
]
