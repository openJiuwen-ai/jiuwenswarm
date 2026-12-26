# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Config-sourced capability specs for swarm team members.

This module is the rewritten "member capability" assembly: a member's rails,
tools and sub-agents are declared entirely as ``RailSpec`` / ``BuiltinToolSpec``
/ ``SubAgentSpec`` references to ``swarm.*`` providers, derived from the config
source and the member role. It deliberately depends on **no DeepAgent instance**
— only on the config mapping and the provider name constants re-exported by
:mod:`jiuwenswarm.agents.swarm.registry`.

``build_member_deep_agent_spec`` folds those specs onto a base ``DeepAgentSpec``
so openjiuwen builds the member from the merged spec. Two modes are supported:

* ``team`` — the chat team profile (common rails + base tools).
* ``code.team`` / ``team.plan`` — the code profile (``swarm.code_*`` rails, code
    sub-agents, code system prompt), all still purely declarative.
"""

from __future__ import annotations

import copy
import logging
import os
from typing import (
    Any,
    Callable,
)

from openjiuwen.agent_teams.schema.deep_agent_spec import (
    BuiltinToolSpec,
    DeepAgentSpec,
    RailSpec,
    SubAgentSpec,
)
from openjiuwen.agent_teams.rails.builtin_elements import SKILL_USE as CORE_SKILL_USE
from openjiuwen.agent_teams.rails.elements import TEAM_SKILL_USE
from openjiuwen.core.context_engine.context.context_utils import ContextUtils
from openjiuwen.core.context_engine.schema.config import ContextEngineConfig
from openjiuwen.core.foundation.kv_cache import KVCacheAffinityConfig
from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.harness.prompts import resolve_language
from openjiuwen.harness.rails import SkillUseRail

from jiuwenswarm.common.config import (
    ASCEND_AFFINITY_PROVIDER,
    _get_ttse_config,
    coerce_config_bool,
    get_default_model_provider,
    get_evolution_auto_save_enabled,
    get_evolution_review_trigger_enabled,
    get_passive_skill_evolution_triggers,
    get_skill_create_enabled,
    get_team_evolution_signal_trigger_enabled,
    get_team_ttse_enabled,
    get_ttse_embedding_config,
    resolve_string_or_list_config,
    resolve_shared_ttse_bank,
)
from jiuwenswarm.common.utils import get_agent_workspace_dir
from jiuwenswarm.agents.harness.common.multimodal.image_budget import (
    resolve_multimodal_image_max_count,
    resolve_multimodal_image_total_bytes,
)
from jiuwenswarm.agents.harness.common.tools.model_capabilities import (
    supports_native_image,
)
from jiuwenswarm.agents.harness.team.team_runtime_inheritance import (
    get_context_engine_enabled,
    resolve_model_config,
)
from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.providers import tools as _tools
from jiuwenswarm.agents.harness.common.browser_defaults import (
    DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.agent_config_helpers import (
    _agent_ras_kwargs_from_config,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.context_window import (
    catalog_window_from_entry,
    catalog_window_from_model_entries,
    parse_positive_window_tokens,
)

# Modes that route to the code adapter and get the code member profile.
_CODE_MODES: frozenset[str] = frozenset({"code.team", "team.plan"})
_TEAM_CONTEXT_WINDOW_TOKENS = 200_000
logger = logging.getLogger(__name__)

# Hard boundary: TeamSkillUseRail is required. Silently folding to
# ``core.skill_use`` would look like a successful team start while visibility
# never mounts — worse than ImportError at assembly time.


def _kv_cache_affinity_config(config: dict[str, Any]) -> KVCacheAffinityConfig:
    react = config.get("react")
    react = react if isinstance(react, dict) else {}
    raw = react.get("kv_cache_affinity_config")
    raw = raw if isinstance(raw, dict) else {}
    affinity_enabled = bool(raw.get("enable_kv_cache_affinity", False))
    if affinity_enabled:
        provider = get_default_model_provider(config)
        if provider != ASCEND_AFFINITY_PROVIDER:
            logger.warning(
                "Team KV cache affinity failed closed: default provider=%s requires=%s",
                provider or "<empty>",
                ASCEND_AFFINITY_PROVIDER,
            )
            affinity_enabled = False
    return KVCacheAffinityConfig(
        enable_kv_cache_release=bool(raw.get("enable_kv_cache_release", False)),
        enable_kv_cache_affinity=affinity_enabled,
    )


# Rails common to both roles, in mount order. Each entry is a ``swarm.*``
# provider name re-exported from the registry (no hard-coded strings).
_COMMON_RAIL_NAMES: tuple[str, ...] = (
    registry.RUNTIME_PROMPT,
    # auto 档（relay 下发 enable_routing）成员级路由：每个成员各自跑分类器。
    # 自身按 config.yaml::model_routing.enabled + JIUWENSWARM_MODEL_ROUTING_ENABLED
    # 门控，关闭时 provider 返回 None（不挂载）。
    registry.MODEL_ROUTING,
    registry.REQUEST_SCOPED_MCP_TOOLS,
    registry.TEAM_SKILL_STORAGE_POLICY,
    registry.TEAM_SKILL_LIBRARY_RELOAD,
    registry.RESPONSE_PROMPT,
    registry.TEAM_ACCEL_PROMPT,
    registry.TEAM_ACCEL_SYS,
    registry.STREAM_EVENT,
    registry.WORKSPACE_QUOTA,
    registry.TASK_PLANNING,
    registry.SECURITY,
    registry.HEARTBEAT,
    registry.AVATAR_PROMPT,
    registry.TEAM_WORKSPACE_REPORT_PATH,
    registry.CONTEXT_PROCESSOR,
    registry.CONTEXT_OVERFLOW_RECOVERY,
    registry.TEAM_ADMISSION,
    registry.PERSONAL_CONTEXT,
    # Session-level OfficeAce user profile (same family as PERSONAL_CONTEXT).
    # Provider returns None when credentials/provider gate is off.
    registry.OFFICE_ACE_USER_PROFILE,
    # Team-scoped external memory (user-level memory cloud): leader-only
    # sync_turn, all-member external_memory_search, role-gated prefetch.
    # Provider returns None when external-memory / team gates are off.
    registry.TEAM_EXTERNAL_MEMORY,
    registry.PLUGIN_RAILS,
    registry.SKILL_RETRIEVAL_PROMPT,
    registry.SYMPHONY_ORCHESTRATION_PROMPT,
    registry.A2A_OUTBOUND_TOOLKIT,
    registry.DISABLED_TOOLS,
)

# Tools common to both roles. Each element self-gates on config, so all are
# declared; an unconfigured element simply yields no tools.
#
# Agent-only tools (ordinary Agent mode via interface_deep / ProgressiveToolRail)
# must NOT appear here — e.g. registry.LONG_HORIZON / long_horizon_task.
_COMMON_TOOL_NAMES: tuple[str, ...] = (
    registry.WEB_SEARCH,
    registry.WEB_FETCH,
    registry.VISION,
    registry.AUDIO,
    # Skill-management tools (search/install/uninstall_skill) are registered by
    # the MEMBER_SKILL_TOOLKIT rail (appended below), which owns them with a
    # library-reload callback. Declaring SKILL_TOOLKIT here too only double-
    # registers the same-named tools, logging a refresh + duplicate-ability
    # warning per tool every build; the rail is the sole registrar.
    registry.SKILL_RETRIEVAL,
    registry.SYMPHONY_TOOLKIT,
    registry.USER_TODOS,
    registry.VIDEO,
    registry.IMAGE_GEN,
    registry.XIAOYI_PHONE,
    registry.CRON_TOOLS,
    registry.SEND_FILE,
)

# Parameterless code-profile rails (the code variant of the common rails plus
# code-specific rails). ``code_confirm_interrupt`` and ``member_skill_toolkit``
# carry params and are appended separately.
_CODE_RAIL_NAMES: tuple[str, ...] = (
    registry.CODE_RUNTIME_PROMPT,
    # 同 _COMMON_RAIL_NAMES：code.team / team.plan 成员也要能 auto 档路由。
    registry.MODEL_ROUTING,
    registry.REQUEST_SCOPED_MCP_TOOLS,
    registry.RESPONSE_PROMPT,
    registry.TEAM_ACCEL_PROMPT,
    registry.STREAM_EVENT,
    registry.WORKSPACE_QUOTA,
    registry.SECURITY,
    registry.CODE_LSP,
    registry.CODE_PROJECT_MEMORY,
    registry.PERMISSION_INTERRUPT,
    registry.TEAM_ACCEL_SYS,
    registry.CODE_CODING_MEMORY,
    registry.CODE_AGENT_MODE,
    registry.STRUCTURED_ASK_USER,
    registry.CONTEXT_PROCESSOR,
    registry.CONTEXT_OVERFLOW_RECOVERY,
    registry.TEAM_ADMISSION,
    registry.PERSONAL_CONTEXT,
    registry.OFFICE_ACE_USER_PROFILE,
    registry.TEAM_EXTERNAL_MEMORY,
    registry.CODE_TASK_PLANNING,
    registry.CODE_AGENT_RAIL,
    registry.USER_HOOKS,
    # Skill rail is declared separately as ``core.team.skill_use`` (see
    # ``_team_skill_use_rail_spec``) so AgentConfigurator completes identity
    # and does not remount a second generic SkillUseRail.
    registry.SKILL_RETRIEVAL_PROMPT,
    registry.SYMPHONY_ORCHESTRATION_PROMPT,
    registry.A2A_OUTBOUND_TOOLKIT,
    registry.DISABLED_TOOLS,
)

# Rails shared with the team profile, appended to the code profile.
_CODE_SHARED_RAIL_NAMES: tuple[str, ...] = (
    registry.TEAM_WORKSPACE_REPORT_PATH,
    registry.PLUGIN_RAILS,
)

# Code member tools: the common tool set plus the code-exclusive acp_chat.
# long_horizon_task stays Agent-only (not mounted for code.team / team.plan).
_CODE_TOOL_NAMES: tuple[str, ...] = (
    registry.WEB_SEARCH,
    registry.WEB_FETCH,
    registry.VISION,
    registry.AUDIO,
    # See _COMMON_TOOL_NAMES: skill tools come from the MEMBER_SKILL_TOOLKIT
    # rail; declaring SKILL_TOOLKIT here too would double-register them.
    registry.SKILL_RETRIEVAL,
    registry.SYMPHONY_TOOLKIT,
    registry.USER_TODOS,
    registry.VIDEO,
    registry.IMAGE_GEN,
    registry.XIAOYI_PHONE,
    registry.CODE_EXTRA_TOOLS,
    registry.CRON_TOOLS,
    registry.SEND_FILE,
)

# code_agent sub-agents are always-on (explore / plan) or config-gated.
_DEFAULT_SUBAGENT_MAX_ITERATIONS = 15


def _is_code_mode(mode: str) -> bool:
    """Return whether *mode* routes to the code member profile."""
    return mode in _CODE_MODES


def _resolve_member_skills(config: dict[str, Any], role: str) -> list[str]:
    """Resolve the skill names selected for *role* from the config source.

    Mirrors the legacy ``resolve_member_skills``: reads ``config.agents.<role>.skills``
    and returns the cleaned, non-empty names.

    Args:
        config: The resolved ``config.yaml`` mapping (team blueprint shape).
        role: The member role ("leader" or "teammate").

    Returns:
        The selected skill names for the role (possibly empty).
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


def _resolve_member_skills_for_spec(
    config: dict[str, Any],
    role: str,
    base_spec: Any,
    member_name: str | None = None,
) -> list[str]:
    """Resolve skill names for one member, preferring its own spec entry.

    Predefined members are keyed by ``member_name`` (not by role), so
    ``config.agents.<role>`` misses them and every member ended up with an
    empty skill view. The per-member template (``base_spec.skills``, populated
    by ``load_team_spec_dict`` from ``modes.team.<id>.agents.<member_name>``)
    is authoritative; ``config.agents`` entries remain the fallback for
    team-editor-shaped configs that only carry role-level skills.
    """
    spec_skills = getattr(base_spec, "skills", None)
    if isinstance(spec_skills, list):
        return [str(skill).strip() for skill in spec_skills if str(skill).strip()]
    member_name = str(member_name or getattr(base_spec, "member_name", "") or "").strip()
    if member_name and member_name not in {"leader", "teammate"}:
        agents = config.get("agents") if isinstance(config, dict) else None
        member = agents.get(member_name) if isinstance(agents, dict) else None
        if isinstance(member, dict) and isinstance(member.get("skills"), list):
            return [str(skill).strip() for skill in member["skills"] if str(skill).strip()]
    return _resolve_member_skills(config, role)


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
    env_value = os.getenv("SYMPHONY_SKILL_RETRIEVAL_ENABLED")
    if env_value is not None and env_value.strip():
        return env_value.strip().lower() in {"1", "true", "yes", "on", "enabled"}

    symphony = _config_section(config or {}, "symphony")
    retrieval = symphony.get("skill_retrieval")
    if isinstance(retrieval, dict):
        return bool(retrieval.get("enabled", False))
    return False


# Legacy / alternate Skill-rail type names that must collapse into one
# ``core.team.skill_use`` so Leader and Teammate share the same visibility track.
_LEGACY_SKILL_RAIL_TYPES: frozenset[str] = frozenset(
    {
        CORE_SKILL_USE,
        "skill_use",
        "SkillUseRail",
        registry.CODE_SKILL_USE,
        TEAM_SKILL_USE,
    }
)


def _team_skill_use_rail_spec(config: dict[str, Any]) -> RailSpec:
    """Declare a bare team Skill rail; AgentConfigurator fills identity later.

    Empty member identity is intentional: swarm blueprints cannot know the
    spawned member name. ``complete_declared_team_skill_rails`` fills paths and
    ``bootstrap_allow`` once the member exists. ``skills_dir`` is set here to
    the full DeepAdapter-aligned library list so completion does not replace it
    with the single-path ``global_skills_dir()`` pin (Ace SHARED tips stay
    visible; pure Web without SHARED keeps workspace skills).
    """
    from jiuwenswarm.common.utils import resolve_team_skill_library_dirs

    skill_mode = (
        SkillUseRail.SKILL_MODE_AUTO_LIST
        if _retrieval_enabled(config)
        else _skill_mode(config)
    )
    return RailSpec(
        type=TEAM_SKILL_USE,
        params={
            "skill_mode": skill_mode,
            "include_tools": False,
            "skills_dir": [str(path) for path in resolve_team_skill_library_dirs()],
        },
    )


def _fold_team_skill_use_rails(
    rails: list[RailSpec],
    *,
    force_auto_list: bool = False,
) -> list[RailSpec]:
    """Collapse every Skill-use rail into a single ``core.team.skill_use``.

    Prefer params from an already-declared ``core.team.skill_use`` (capability
    specs) over a legacy base-spec ``SkillUseRail``, so retrieval auto-list
    and include_tools=False survive the fold. When *force_auto_list* is true,
    exposure is forced to AUTO_LIST regardless of the source params.
    """
    preferred_params: dict[str, Any] | None = None
    team_params: dict[str, Any] | None = None
    for rail in rails:
        if rail.type not in _LEGACY_SKILL_RAIL_TYPES:
            continue
        if preferred_params is None:
            preferred_params = dict(rail.params or {})
        if rail.type == TEAM_SKILL_USE:
            team_params = dict(rail.params or {})
    if preferred_params is None:
        return list(rails)

    params = dict(team_params if team_params is not None else preferred_params)
    if force_auto_list:
        params["skill_mode"] = SkillUseRail.SKILL_MODE_AUTO_LIST
        params["include_tools"] = False
    elif "include_tools" not in params:
        params["include_tools"] = False

    folded: list[RailSpec] = []
    emitted = False
    for rail in rails:
        if rail.type not in _LEGACY_SKILL_RAIL_TYPES:
            folded.append(rail)
            continue
        if emitted:
            continue
        emitted = True
        folded.append(RailSpec(type=TEAM_SKILL_USE, params=params))
    return folded


def _normalize_skill_use_rails_for_agentic_retrieval(rails: list[RailSpec]) -> list[RailSpec]:
    """Backward-compatible alias used by older call sites / tests."""
    return _fold_team_skill_use_rails(rails, force_auto_list=True)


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


def _team_admission_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for process-wide Team LLM admission."""
    from jiuwenswarm.agents.harness.team.rails.team_admission_rail import (
        resolve_team_admission_limit,
        resolve_team_section_for_admission,
    )

    team_key = ""
    if isinstance(config, dict):
        team_key = str(config.get("team_name") or "").strip()
    team_cfg = resolve_team_section_for_admission(config, team_key=team_key or None)
    return {
        "max_concurrent_llm_calls": resolve_team_admission_limit(team_cfg),
    }


def _permission_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the permission-interrupt rail."""
    return {
        "permissions_config": _config_section(config, "permissions"),
        "model_name": _permission_model_name(config),
    }


def _team_permissions_config(config: dict[str, Any], enable_permissions: bool) -> dict[str, Any]:
    """Team 权限 rail 的入参 permissions 配置（F_03：开关不门控装配）。

    team 级 ``enable_permissions`` 只决定审批流是否生效——false 时把
    ``permissions.enabled`` 折算为 False（引擎仅对 always_on_components 白名单
    内组件判定，host_guard 兜底总开关关闭场景），rail 装配本身恒发生，配置
    原样传给 agent_shield 引擎裁决（S_17 N1）。返回 deepcopy，不改缓存共享
    引用；调用方以 ``{**config, "permissions": <本函数返回值>}`` 覆盖后交给
    ``_rail_params``，保证各权限 rail 的 params 工厂取到折算后的配置。
    """
    section = copy.deepcopy(_config_section(config, "permissions"))
    if not enable_permissions:
        section["enabled"] = False
    return section


def _team_evolution_rail_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the leader team skill-evolution rail."""
    return {
        "signal_trigger": get_team_evolution_signal_trigger_enabled(config),
        "evolution_model_config": _evolution_model_config(config),
        "review_trigger": get_evolution_review_trigger_enabled(config),
        "auto_save": get_evolution_auto_save_enabled(config),
    }


def _member_evolution_rail_params(config: dict[str, Any]) -> dict[str, Any]:
    """Attribute params for the member skill-evolution rail."""
    triggers = get_passive_skill_evolution_triggers(config)
    return {
        "evolution_model_config": _evolution_model_config(config),
        "signal_trigger": triggers["signal_trigger"],
        "review_trigger": triggers["review_trigger"],
    }


def _llm_retry_params(config: dict[str, Any]) -> dict[str, Any]:
    """Project adapter retry settings into the serializable member rail spec."""
    guard = _config_section(config, "execution_guard")
    retry = _config_section(guard, "llm_retry_rail")
    params: dict[str, Any] = {
        "max_retries": retry.get("max_retries", 2),
        "repeat_min_pattern_chars": retry.get("repeat_min_pattern_chars", 2),
        "repeat_max_pattern_chars": retry.get("repeat_max_pattern_chars", 64),
        "repeat_min_count": retry.get("repeat_min_count", 6),
        "repeat_min_total_chars": retry.get("repeat_min_total_chars", 160),
        "repeat_window_chars": retry.get("repeat_window_chars", 1024),
        "single_char_repeat_count": retry.get("single_char_repeat_count", 100),
        "retry_transient_invoke_errors": retry.get("retry_transient_invoke_errors", True),
        "notify_user_on_retry": retry.get("notify_user_on_retry", True),
        "notify_user_on_exhausted": retry.get("notify_user_on_exhausted", True),
    }
    return params


# Per-element attribute params, keyed by provider name; empty for parameterless.
_RAIL_PARAM_BUILDERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    registry.DISABLED_TOOLS: lambda c: {
        "disabled_tools": resolve_string_or_list_config(
            _config_section(c, "react").get("disabled_tools")
        )
    },
    registry.CONTEXT_PROCESSOR: _context_processor_params,
    registry.CONTEXT_OVERFLOW_RECOVERY: lambda c: {
        "context_engine_enabled": get_context_engine_enabled(c),
        "max_recovery_attempts": 3,
    },
    registry.TEAM_ADMISSION: _team_admission_params,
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
    registry.TEAM_MEMBER_LLM_RETRY: _llm_retry_params,
    registry.CODE_CODING_MEMORY: lambda c: {
        "embed_config": _config_section(c, "embed")
    },
    registry.USER_HOOKS: lambda c: {"hooks_section": _config_section(c, "hooks")},
    registry.CODE_SKILL_USE: lambda c: {
        "skill_mode": _skill_mode(c),
        "include_tools": not _retrieval_enabled(c),
    },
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


def _llm_retry_enabled(config: dict[str, Any]) -> bool:
    """Reuse the adapter's existing retry guard switch for team members."""
    guard = _config_section(config, "execution_guard")
    retry = _config_section(guard, "llm_retry_rail")
    return retry.get("enabled", False) is True


def _member_model_name(base_spec: DeepAgentSpec) -> str:
    """Return the member's resolved model name ("" when it uses the default model).

    The model name lives on ``ModelRequestConfig.model_name``; a few blueprint /
    legacy shapes put it on the client config dict instead, so both are checked.
    """
    model = getattr(base_spec, "model", None)
    request_config = getattr(model, "model_request_config", None)
    if isinstance(request_config, dict):
        name = str(request_config.get("model_name") or "").strip()
        if name:
            return name
    name = str(getattr(request_config, "model_name", "") or "").strip()
    if name:
        return name
    client_config = getattr(model, "model_client_config", None)
    if isinstance(client_config, dict):
        return str(client_config.get("model_name") or "").strip()
    return str(getattr(client_config, "model_name", "") or "").strip()


def _model_entry_name(entry: dict[str, Any]) -> str:
    """Return the ``model_name`` of a ``models.defaults`` entry."""
    client_config = entry.get("model_client_config")
    if isinstance(client_config, dict):
        name = str(client_config.get("model_name") or "").strip()
        if name:
            return name
    return str(entry.get("model_name") or "").strip()


def _model_entry_alias(entry: dict[str, Any]) -> str:
    """Return the entry's top-level ``alias`` ("" when undeclared).

    成员 spec 的模型名可能声明的是 alias 而不是 ``model_client_config.model_name``
    （条目允许带顶层 ``alias``），因此匹配成员模型名时两个字段都算命中。
    """
    return str(entry.get("alias") or "").strip()


def _positive_context_window_tokens(raw: Any) -> int | None:
    """Accept positive integer settings; ignore empty or invalid window limits."""
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def _team_context_engine_config(
    config: dict[str, Any],
    base_spec: DeepAgentSpec,
    *,
    selected_window: Any = None,
    ignore_selected: bool = False,
) -> ContextEngineConfig:
    """在 Team 副本继承产品配置，并合成成员压缩分母。

    优先级（与单 Agent 对齐，Team 硬顶仅作用于无 selected 路径）：
    1. 合法 ``selected_context_window_tokens``（可突破 200K 硬顶；Auto 忽略）
    2. 否则 ``min(硬顶200K, model_window, product, member, catalog同级上限)``
    3. 无 catalog 时与改前四路 min 一致
    """
    product_config = _config_section(
        _config_section(config, "react"), "context_engine_config",
    )
    member_config = base_spec.context_engine_config or {}
    if isinstance(member_config, ContextEngineConfig):
        # SDK 默认值不应覆盖产品配置；成员明确声明的字段才有覆盖权。
        member_config = member_config.model_dump(exclude_unset=True)
    product_window = _positive_context_window_tokens(product_config.get("context_window_tokens"))
    member_window = _positive_context_window_tokens(member_config.get("context_window_tokens"))
    merged_config: dict[str, Any] = {}
    for source in (product_config, member_config):
        for key, value in source.items():
            if key in ContextEngineConfig.model_fields:
                merged_config[key] = value
    # 窗口单独取各来源的最小正整数，非法值不进入 SDK 校验或掩盖更小上限。
    merged_config["context_window_tokens"] = None
    context_config = ContextEngineConfig.model_validate(merged_config).model_copy(deep=True)
    model_name = context_config.model_name or _member_model_name(base_spec)
    entries = _declared_model_entries(config)
    if not model_name and entries:
        default_entry = next(
            (entry for entry in entries if entry.get("is_default") is True), entries[0],
        )
        model_name = _model_entry_name(default_entry)
    matched_entry: dict[str, Any] | None = None
    for entry in entries:
        if model_name and model_name in {_model_entry_name(entry), _model_entry_alias(entry)}:
            model_name = _model_entry_name(entry)
            matched_entry = entry
            break

    if not ignore_selected:
        selected_tokens = parse_positive_window_tokens(selected_window)
        if selected_tokens is not None:
            logger.info(
                "[ModelWindow] team applied model=%s effective=%s source=selected",
                model_name or "<default>",
                selected_tokens,
            )
            return context_config.model_copy(update={"context_window_tokens": selected_tokens})

    catalog_window = catalog_window_from_entry(matched_entry) if matched_entry else None
    if catalog_window is None:
        catalog_window = catalog_window_from_model_entries(
            entries,
            model_name=model_name or "",
            model_alias=_model_entry_alias(matched_entry) if matched_entry else "",
        )
    model_window = ContextUtils.resolve_context_max(
        model_name=model_name,
        model_context_window_tokens=context_config.model_context_window_tokens,
    )
    # 用独立运行时配置承接产品上限，避免修改 SDK 模型表或共享模板。
    window = min(
        _TEAM_CONTEXT_WINDOW_TOKENS,
        model_window,
        product_window or _TEAM_CONTEXT_WINDOW_TOKENS,
        member_window or _TEAM_CONTEXT_WINDOW_TOKENS,
        catalog_window or _TEAM_CONTEXT_WINDOW_TOKENS,
    )
    if any(
        explicit is not None and window < explicit
        for explicit in (product_window, member_window, catalog_window)
    ):
        logger.info(
            "Team context window capped: model=%s product_window=%s member_window=%s "
            "catalog_window=%s model_window=%s team_limit=%s window=%s",
            model_name or "<default>", product_window, member_window,
            catalog_window, model_window, _TEAM_CONTEXT_WINDOW_TOKENS, window,
        )
    elif catalog_window is not None:
        logger.info(
            "[ModelWindow] team applied model=%s effective=%s source=team_min "
            "catalog_window=%s",
            model_name or "<default>",
            window,
            catalog_window,
        )
    return context_config.model_copy(update={"context_window_tokens": window})


def _declared_model_entries(config: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return the model entries declared by the raw config (no decryption/copy).

    能力位解析只需要 ``model_client_config.model_name`` / ``alias`` /
    ``modalities`` 三个声明字段，而 ``get_default_models`` 会 deepcopy 全量条目
    并逐个解密 api_key；team 装配按「每个成员、每一轮」调用本函数，走那条路径
    纯属浪费（[[S_22]] N10）。这里直接读原始 config，条目选取优先级与
    ``get_default_models`` 一致：``models.defaults``（非空 list）> ``models.default``
    （单 dict）；两者都没有（env 兜底形态）→ 空列表，能力位按"未声明即不支持"处理。
    """
    models = config.get("models") if isinstance(config, dict) else None
    models = models if isinstance(models, dict) else {}
    declared = models.get("defaults")
    if isinstance(declared, list) and declared:
        return [entry for entry in declared if isinstance(entry, dict)]
    single = models.get("default")
    if isinstance(single, dict):
        return [single]
    return []


def _resolve_member_native_image_enabled(
    config: dict[str, Any], base_spec: DeepAgentSpec
) -> bool:
    """Resolve the member's native-image capability from the declared modalities.

    Follows the adapter's single-source rule ([[S_22]] N2): only a model entry
    whose ``modalities`` contains ``image`` enables native image input — no
    built-in capability table and no model-name guessing. A member spec that
    pins a model matches that entry by name or alias; otherwise the default
    entry decides.
    """
    entries = _declared_model_entries(config)
    if not entries:
        return False
    model_name = _member_model_name(base_spec)
    if model_name:
        for entry in entries:
            if model_name in {_model_entry_name(entry), _model_entry_alias(entry)}:
                return supports_native_image(entry.get("modalities"))
        # 成员锁定了一个未声明的模型名时不得回落到默认条目：那等于拿"别的模型"的
        # 能力位决定本成员能否原生看图（可能把纯文本成员判成支持，反向亦然），
        # 违反 N2「模型条目是唯一依据、未声明即不支持」。warning 记下成员模型名，
        # 便于定位这种难以察觉的配置漂移。
        logger.warning(
            "[swarm.config_specs] member model %r is not declared in "
            "models.defaults; native image input disabled",
            model_name,
        )
        return False
    default_entry = next(
        (entry for entry in entries if entry.get("is_default") is True), entries[0]
    )
    return supports_native_image(default_entry.get("modalities"))


def _multimodal_image_rail_params(
    config: dict[str, Any], native_image_enabled: bool
) -> dict[str, Any]:
    """Build the leader multimodal rail params (capability flag + image budgets)."""
    react = _config_section(config, "react")
    return {
        "enable_image_multimodal": bool(native_image_enabled),
        # 字节预算缺项回落到出厂默认而非 0：0 是"不限"，缺省即不限等于没有闸门。
        "max_total_bytes": resolve_multimodal_image_total_bytes(
            react.get("multimodal_image_budget")
        ),
        "max_visual_tokens": react.get("multimodal_image_token_budget", 0),
        "max_count": resolve_multimodal_image_max_count(
            react.get("multimodal_image_max_count")
        ),
    }


def _team_common_rail_names(role: str) -> tuple[str, ...]:
    """Shared chat-team rails; leaders omit harness todo planning."""
    if role == "leader":
        return tuple(name for name in _COMMON_RAIL_NAMES if name != registry.TASK_PLANNING)
    return _COMMON_RAIL_NAMES


def _code_base_rail_names(role: str) -> tuple[str, ...]:
    """Code-profile rails minus permission interrupt; leaders omit code todo planning.

    ``PERMISSION_INTERRUPT`` is excluded from this base list for all members
    (teammates are headless); chat-team Leaders are assembled by
    ``_build_team_capability_specs`` and do receive the user-facing interrupt.
    Since F_03, code.team/team.plan Leaders get PERMISSION_INTERRUPT re-added
    by ``_build_code_capability_specs`` (always-mounted floor), so "excluded
    for all members" no longer holds at the final spec level — teammates still
    get no PERMISSION_INTERRUPT (their floor rides ``swarm.team_permission``).
    """
    names = tuple(
        name for name in _CODE_RAIL_NAMES
        if name != registry.PERMISSION_INTERRUPT
    )
    if role == "leader":
        return tuple(name for name in names if name != registry.CODE_TASK_PLANNING)
    return names


def _ttse_bank_path(role: str) -> str:
    """Shared service bank for the leader and every member.

    ``role`` is unused: leader windows and member windows write one file.
    Resolve while the request tenant CV is bound.
    """

    del role
    return str(resolve_shared_ttse_bank(get_agent_workspace_dir()))


def _ttse_evolution_model_config(config: dict[str, Any]) -> dict[str, Any]:
    """Judge/induce model. ``react.ttse.model_name`` may pick a ``models.defaults`` entry."""

    fallback = _evolution_model_config(config)
    wanted = str(_get_ttse_config(config).get("model_name") or "").strip()
    if not wanted:
        return fallback
    models = config.get("models") if isinstance(config, dict) else None
    defaults = models.get("defaults") if isinstance(models, dict) else None
    if isinstance(defaults, list):
        for entry in defaults:
            if not isinstance(entry, dict):
                continue
            client = entry.get("model_client_config") or {}
            if str(client.get("model_name") or "").strip() != wanted:
                continue
            return {
                "model_client_config": dict(client),
                "model_config_obj": dict(entry.get("model_config_obj") or {}),
                "model_name": wanted,
            }
    logger.warning(
        "[swarm.ttse] model_name=%s is not in models.defaults; using the default evolution model",
        wanted,
    )
    return fallback


def _ttse_runtime_knobs(block: dict[str, Any]) -> dict[str, Any]:
    """Dream, consult, and trajectory-export values shared with the single-agent rail.

    Missing keys use the same defaults as ``interface_deep._build_ttse_rail``.
    Core ``TTSEConfig`` itself defaults ``dream_interval`` to 20; the single-agent
    path uses 50, and the team path must match that.
    """

    try:
        dream_interval = int(block.get("dream_interval", 50))
    except (TypeError, ValueError):
        dream_interval = 50
    try:
        dream_min_hours = float(block.get("dream_min_hours", 24.0))
    except (TypeError, ValueError):
        dream_min_hours = 24.0
    try:
        dream_ttl_days = int(block.get("dream_ttl_days", 90))
    except (TypeError, ValueError):
        dream_ttl_days = 90
    try:
        consult_top_k = int(block.get("consult_top_k", 8) or 8)
    except (TypeError, ValueError):
        consult_top_k = 8
    if consult_top_k <= 0:
        consult_top_k = 8
    consult_retrieve_mode = str(block.get("consult_retrieve_mode") or "").strip().lower()
    if consult_retrieve_mode not in ("hybrid", "embed", "bm25"):
        consult_retrieve_mode = "hybrid"
    try:
        consult_rrf_k = int(block.get("consult_rrf_k", 60) or 60)
    except (TypeError, ValueError):
        consult_rrf_k = 60
    return {
        "dream_interval": dream_interval,
        "dream_min_hours": dream_min_hours,
        "dream_ttl_days": dream_ttl_days,
        "consult_top_k": consult_top_k,
        "consult_retrieve_mode": consult_retrieve_mode,
        "consult_rrf_k": consult_rrf_k,
        "trajectory_export_enabled": coerce_config_bool(
            block.get("trajectory_export_enabled"), False
        ),
        "trajectory_export_path": str(block.get("trajectory_export_path") or "").strip(),
    }


def _ttse_rail_params(config: dict[str, Any]) -> dict[str, Any]:
    """Bake TTSE harness settings so spawn/recover builders do not re-read config.yaml."""

    block = _get_ttse_config(config)
    return {
        "evolution_model_config": _ttse_evolution_model_config(config),
        "evolve_enabled": coerce_config_bool(block.get("evolve_enabled"), True),
        "inject_enabled": coerce_config_bool(block.get("inject_enabled"), True),
        "dream_enabled": coerce_config_bool(block.get("dream_enabled"), True),
        "leader_bank_path": _ttse_bank_path("leader"),
        "member_bank_path": _ttse_bank_path("member"),
        "embedding_config": get_ttse_embedding_config(config),
        **_ttse_runtime_knobs(block),
    }


def _role_evolution_rails(config: dict[str, Any], role: str) -> list[RailSpec]:
    """Return the role-specific evolution rails (shared by both profiles)."""
    if role == "leader":
        specs = [
            RailSpec(
                type=registry.TEAM_SKILL_EVOLUTION,
                params=_team_evolution_rail_params(config),
            ),
            RailSpec(
                type=registry.TEAM_SKILL_CREATE,
                params={"skill_create": get_skill_create_enabled(config)},
            ),
        ]
        if get_team_ttse_enabled(config):
            specs.append(
                RailSpec(type=registry.TEAM_TTSE, params=_ttse_rail_params(config))
            )
        return specs
    specs = [
        RailSpec(
            type=registry.MEMBER_SKILL_EVOLUTION,
            params=_member_evolution_rail_params(config),
        ),
    ]
    if get_team_ttse_enabled(config):
        specs.append(RailSpec(type=registry.MEMBER_TTSE, params=_ttse_rail_params(config)))
    return specs


def _build_team_capability_specs(
    config: dict[str, Any],
    role: str,
    *,
    enable_permissions: bool = False,
    member_skills: list[str] | None = None,
) -> tuple[list[RailSpec], list[BuiltinToolSpec]]:
    """Build the chat-team profile rail/tool specs for a member."""
    rails_specs: list[RailSpec] = [
        RailSpec(type=name, params=_rail_params(name, config))
        for name in _team_common_rail_names(role)
    ]
    if role in {"leader", "teammate"} and _llm_retry_enabled(config):
        rails_specs.append(
            RailSpec(
                type=registry.TEAM_MEMBER_LLM_RETRY,
                params=_rail_params(registry.TEAM_MEMBER_LLM_RETRY, config),
            )
        )
    if role == "leader":
        rails_specs.append(RailSpec(type=registry.STRUCTURED_ASK_USER))

    # One shared Skill track for Leader + Teammate (M2 路1). Soft-link toolkit
    # remains below; do not also declare core.skill_use / swarm.code_skill_use.
    rails_specs.append(_team_skill_use_rail_spec(config))
    rails_specs.append(
        RailSpec(
            type=registry.MEMBER_SKILL_TOOLKIT,
            params={"skills": member_skills if member_skills is not None else _resolve_member_skills(config, role)},
        )
    )

    # F_03：开关不门控装配——team 级开关只折算进传入配置的 enabled（审批流），
    # 权限 rail 恒挂载，总开关关闭时由引擎按 always_on_components 兜底判定。
    _perm_override = {
        **config,
        "permissions": _team_permissions_config(config, enable_permissions),
    }

    if role == "teammate":
        # Teammates are headless in a Team run.  TeamPermissionRail forwards
        # ASK decisions to the Leader's approve_tool flow instead of creating
        # a frontend interrupt for the teammate itself.
        rails_specs.append(
            RailSpec(
                type=registry.TEAM_PERMISSION,
                params=_rail_params(registry.TEAM_PERMISSION, _perm_override),
            ),
        )

    if role == "leader":
        # These Rails serve different consumers: the policy Rail teaches the
        # Leader how to approve teammate requests, while PermissionInterruptRail
        # exposes the Leader's own ASK decisions through the user-facing Team
        # stream.  Keeping both mounted avoids silently auto-approving Leader
        # tool calls and does not change teammate approval semantics.
        # Policy rail 在 enabled=False（无审批流）时内部返回 None，仅
        # PERMISSION_INTERRUPT 保留 always_on 底线判定。
        rails_specs.extend(
            [
                RailSpec(
                    type=registry.TEAM_PERMISSION_POLICY,
                    params=_rail_params(registry.TEAM_PERMISSION_POLICY, _perm_override),
                ),
                RailSpec(
                    type=registry.PERMISSION_INTERRUPT,
                    params=_rail_params(registry.PERMISSION_INTERRUPT, _perm_override),
                ),
            ]
        )

    rails_specs.extend(_role_evolution_rails(config, role))
    # Progressive filter last: before_model_call reads the full registered set.
    rails_specs.append(RailSpec(type=registry.TEAM_PROGRESSIVE_TOOL))

    tool_specs: list[BuiltinToolSpec] = [
        BuiltinToolSpec(type=name, params=_tool_params(name, config))
        for name in _COMMON_TOOL_NAMES
    ]
    return rails_specs, tool_specs


def _build_code_capability_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
    *,
    enable_permissions: bool = False,
    member_skills: list[str] | None = None,
) -> tuple[list[RailSpec], list[BuiltinToolSpec]]:
    """Build the code profile (code.team / team.plan) rail/tool specs for a member.

    Team 权限 rail 的装配不再门控在 ``enable_permissions`` 上（F_03：开关不门控
    装配，总开关裁决下沉 agent_shield 引擎）——teammate 恒挂
    ``TeamPermissionRail``（leader-mediated ASK，headless 无死锁），leader 恒挂
    ``TeamPermissionPolicyRail`` + ``PermissionInterruptRail``（对齐普通 code
    profile 的自工具判定）。team 级开关只折算进传入配置的 ``enabled``：true →
    完整审批流；false → 引擎仅对 always_on_components（host_guard 底线）判定，
    其余放行。
    """
    is_team_plan_leader = mode == "team.plan" and role == "leader"

    rails_specs: list[RailSpec] = [
        RailSpec(type=name, params=_rail_params(name, config))
        for name in _code_base_rail_names(role)
    ]
    if role in {"leader", "teammate"} and _llm_retry_enabled(config):
        rails_specs.append(
            RailSpec(
                type=registry.TEAM_MEMBER_LLM_RETRY,
                params=_rail_params(registry.TEAM_MEMBER_LLM_RETRY, config),
            )
        )

    if is_team_plan_leader:
        rails_specs.append(RailSpec(type=registry.TEAM_PLAN_APPROVAL))

    # F_03：开关不门控装配——同 chat builder，team 级开关只折算 enabled。
    _perm_override = {
        **config,
        "permissions": _team_permissions_config(config, enable_permissions),
    }

    if role == "teammate":
        rails_specs.append(
            RailSpec(
                type=registry.TEAM_PERMISSION,
                params=_rail_params(registry.TEAM_PERMISSION, _perm_override),
            ),
        )

    if role == "leader":
        # Policy rail 在 enabled=False（无审批流）时内部返回 None，仅
        # PERMISSION_INTERRUPT 保留 always_on 底线判定（对齐 chat leader）。
        rails_specs.append(
            RailSpec(
                type=registry.TEAM_PERMISSION_POLICY,
                params=_rail_params(registry.TEAM_PERMISSION_POLICY, _perm_override),
            ),
        )
        rails_specs.append(
            RailSpec(
                type=registry.PERMISSION_INTERRUPT,
                params=_rail_params(registry.PERMISSION_INTERRUPT, _perm_override),
            ),
        )

    if mode != "team.plan":
        rails_specs.append(
            RailSpec(
                type=registry.CODE_CONFIRM_INTERRUPT,
                params={"tool_names": ["switch_mode", "exit_plan_mode"]},
            ),
        )
    # Fold code SkillUseRail into the same team Skill track as chat members.
    rails_specs.append(_team_skill_use_rail_spec(config))
    rails_specs.append(
        RailSpec(
            type=registry.MEMBER_SKILL_TOOLKIT,
            params={"skills": member_skills if member_skills is not None else _resolve_member_skills(config, role)},
        )
    )
    rails_specs.extend(
        RailSpec(type=name, params=_rail_params(name, config))
        for name in _CODE_SHARED_RAIL_NAMES
    )
    rails_specs.extend(_role_evolution_rails(config, role))
    # Same progressive rail as chat team; code extras stay deferred unless eager.
    rails_specs.append(RailSpec(type=registry.TEAM_PROGRESSIVE_TOOL))

    tool_specs: list[BuiltinToolSpec] = [
        BuiltinToolSpec(type=name, params=_tool_params(name, config))
        for name in _CODE_TOOL_NAMES
    ]
    return rails_specs, tool_specs


def build_member_capability_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
    *,
    enable_permissions: bool = False,
    member_skills: list[str] | None = None,
) -> tuple[list[RailSpec], list[BuiltinToolSpec]]:
    """Build the rail and tool specs for a team member.

    Branches by mode: the code modes get the code profile (``swarm.code_*``
    rails), all other modes get the chat-team profile. The member-skill toolkit
    rail carries the member's selected skill names (``member_skills`` when
    provided, else role-level ``config.agents.<role>.skills``), and the role
    adds its skill evolution rails.

    Args:
        config: The resolved ``config.yaml`` mapping (team blueprint shape).
        mode: The request mode ("team" / "code.team" / "team.plan").
        role: The member role ("leader" or "teammate").
        enable_permissions: Effective team permission toggle from TeamAgentSpec.
        member_skills: Per-member skill names (from the member's own spec
            entry); None falls back to role-level resolution.

    Returns:
        A ``(rails_specs, tool_specs)`` tuple of openjiuwen specs.
    """
    if _is_code_mode(mode):
        return _build_code_capability_specs(
            config, mode, role,
            enable_permissions=enable_permissions,
            member_skills=member_skills,
        )
    return _build_team_capability_specs(
        config, role,
        enable_permissions=enable_permissions,
        member_skills=member_skills,
    )


def _is_subagent_enabled(sub_cfg: Any) -> bool:
    """Return whether a ``react.subagents.<name>`` entry is enabled."""
    return isinstance(sub_cfg, dict) and bool(sub_cfg.get("enabled", False))


def _is_subagent_default_enabled(sub_cfg: Any) -> bool:
    """Return True unless the entry is an explicit ``enabled: false``."""
    if not isinstance(sub_cfg, dict):
        return True
    return sub_cfg.get("enabled", True) is not False


def _subagent_default_max_iterations(name: str, react_cfg: dict[str, Any]) -> int:
    """Resolve the default iteration budget for a named swarm sub-agent."""
    if name == "browser_agent":
        return DEFAULT_BROWSER_AGENT_MAX_ITERATIONS
    if name == "statusline-setup":
        return registry.DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS
    return react_cfg.get("max_iterations", _DEFAULT_SUBAGENT_MAX_ITERATIONS)


def _subagent_language(mode: str, role: str, config: dict[str, Any]) -> str:
    """Resolve the code sub-agent runtime language (mirrors ``code_runtime_language``).

    Code mode is English-only except the team.plan leader, which uses the
    configured preferred language. Baked into ``factory_kwargs`` so the generic
    openjiuwen sub-agent providers stay free of swarm mode/role policy.
    """
    if mode == "team.plan" and role == "leader":
        return resolve_language((config or {}).get("preferred_language", "zh"))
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
    max_iterations = _subagent_default_max_iterations(name, react_cfg)
    if isinstance(sub_cfg, dict) and sub_cfg.get("max_iterations"):
        max_iterations = sub_cfg["max_iterations"]
    card_kwargs: dict[str, Any] = {"name": name}
    if name == "statusline-setup":
        card_kwargs["id"] = "jiuwenswarm.statusline-setup"
    return SubAgentSpec(
        agent_card=AgentCard(**card_kwargs),
        system_prompt="",
        factory_name=factory_name,
        factory_kwargs={
            "max_iterations": int(max_iterations),
            "language": language,
        },
    )


def build_member_subagent_specs(
    config: dict[str, Any],
    mode: str,
    role: str,
) -> list[SubAgentSpec]:
    """Build the declarative sub-agent specs for a swarm member.

    Status-line setup is default-on for every mode. Code modes additionally
    include explore / plan. code / browser are config-gated via
    ``react.subagents.<name>.enabled``.

    Args:
        config: The resolved ``config.yaml`` mapping.
        mode: The request mode.
        role: The member role (reserved, both roles get the same sub-agents).

    Returns:
        The ``SubAgentSpec`` list.
    """
    react = (config or {}).get("react", {})
    react = react if isinstance(react, dict) else {}
    subagents_cfg = react.get("subagents", {}) if isinstance(react, dict) else {}
    language = _subagent_language(mode, role, config)

    specs: list[SubAgentSpec] = []
    statusline_cfg = (
        subagents_cfg.get("statusline-setup")
        if isinstance(subagents_cfg, dict)
        else None
    )
    if _is_subagent_default_enabled(statusline_cfg):
        specs.append(
            _code_subagent_spec(
                "statusline-setup",
                registry.STATUSLINE_SETUP_AGENT,
                react,
                language,
            )
        )
    if not _is_code_mode(mode):
        return specs
    specs.extend(
        [
            _code_subagent_spec("explore_agent", registry.EXPLORE_AGENT, react, language),
            _code_subagent_spec("plan_agent", registry.PLAN_AGENT, react, language),
        ]
    )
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


def build_member_deep_agent_spec(
    config: dict[str, Any],
    mode: str,
    role: str,
    base_spec: DeepAgentSpec,
    *,
    member_name: str | None = None,
    enable_permissions: bool = False,
    mcp_configs: list[McpServerConfig] | None = None,
    selected_window: Any = None,
    ignore_selected: bool = False,
) -> DeepAgentSpec:
    """Fold the member capability specs onto *base_spec*.

    Appends the rails/tools (and, for code modes, sub-agents + the code system
    prompt) after the base spec's existing entries and returns a new
    ``DeepAgentSpec`` (the input is left unmodified).

    Args:
        config: The resolved ``config.yaml`` mapping.
        mode: The request mode ("team" / "code.team" / "team.plan").
        role: The member role ("leader" or "teammate").
        base_spec: The base member ``DeepAgentSpec`` to extend.
        member_name: Named member key for config skill fallback.
        enable_permissions: Effective team permission toggle from TeamAgentSpec.
        mcp_configs: MCP server configs inherited from ``config.yaml``.
        selected_window: Optional ``selected_context_window_tokens`` from chat.send.
        ignore_selected: When True (Auto ``enable_routing``), discard selected.

    Returns:
        A new ``DeepAgentSpec`` with the capability specs applied.
    """
    rails_specs, tool_specs = build_member_capability_specs(
        config, mode, role,
        enable_permissions=enable_permissions,
        member_skills=_resolve_member_skills_for_spec(config, role, base_spec, member_name),
    )

    merged_rails = list(base_spec.rails or [])
    existing_runtime_rails = {
        rail.type for rail in merged_rails
        if rail.type in {registry.STREAM_EVENT, registry.REQUEST_SCOPED_MCP_TOOLS}
    }
    merged_rails.extend(rail for rail in rails_specs if rail.type not in existing_runtime_rails)
    # 原生图片输入：team 成员都不是 adapter 的 self._instance，上传清单只能经
    # build context 到成员侧，所以由 swarm provider 给每个成员挂 rail（[[S_22]] N10）。
    # 授权边界不在挂载处而在物化处：清单内的路径 + 成员自己历史里的引用行才出图，
    # leader 用 send_message 转发引用行即视为分发（任务看板里的纯路径不算）。
    explicit_native_image = getattr(base_spec, "enable_read_image_multimodal", None)
    native_image_enabled = (
        bool(explicit_native_image)
        if explicit_native_image is not None
        else _resolve_member_native_image_enabled(config, base_spec)
    )
    if not any(rail.type == registry.MULTIMODAL_IMAGE for rail in merged_rails):
        rail_params = _multimodal_image_rail_params(config, native_image_enabled)
        if role == "leader":
            # leader 多一段"怎么把图交给成员"的提示（send_message 保留引用行）。
            rail_params["dispatch_hint"] = True
        merged_rails.append(
            RailSpec(type=registry.MULTIMODAL_IMAGE, params=rail_params)
        )
    merged_tools = list(base_spec.tools or [])
    merged_tools.extend(tool_specs)
    merged_mcps = _merge_mcp_configs(base_spec.mcps, mcp_configs)

    retrieval_enabled = _retrieval_enabled(config)
    # Always fold legacy Skill rails into one team Skill track (Leader=Teammate).
    merged_rails = _fold_team_skill_use_rails(
        merged_rails,
        force_auto_list=retrieval_enabled,
    )

    update: dict[str, Any] = {
        "rails": merged_rails,
        "tools": merged_tools,
        "mcps": merged_mcps,
        "kv_cache_affinity_config": _kv_cache_affinity_config(config),
        "context_engine_config": _team_context_engine_config(
            config,
            base_spec,
            selected_window=selected_window,
            ignore_selected=ignore_selected,
        ),
        # 显式写死能力位：openjiuwen 对成员 None 一律兜底 False（省掉每成员一次
        # 探测 LLM 往返），不写这里的话 rail 即便挂上也走非原生分支。
        "enable_read_image_multimodal": native_image_enabled,
    }
    # 与单 Agent create_deep_agent 使用同一 YAML 门控：缺段保持 None 走内核默认；
    # enabled: false 写成 False；否则写入整段 dict，供 spawn / 恢复后的 resolve_parts 透传。
    ras_kwargs = _agent_ras_kwargs_from_config(config)
    if "agent_ras" in ras_kwargs:
        update["agent_ras"] = ras_kwargs["agent_ras"]
    if role == "leader":
        # Leaders use the team task board (create_task / view_task / update_task).
        # Force off agent-core's enable_task_planning auto-inject path so a YAML
        # base spec cannot re-mount harness todo rails via resolve_deep_agent_parts.
        update["enable_task_planning"] = False
    if not _is_code_mode(mode):
        update["enable_skill_discovery"] = not retrieval_enabled

    subagent_specs = build_member_subagent_specs(config, mode, role)

    react_for_gp = (config or {}).get("react", {})
    react_for_gp = react_for_gp if isinstance(react_for_gp, dict) else {}
    gp_cfg = (
        react_for_gp.get("subagents", {}).get("general_agent")
        if isinstance(react_for_gp.get("subagents"), dict)
        else None
    )
    # Team stays on synchronous task_tool (subagent runtime is not wired here),
    # so this flag is the task_tool gate. An explicit false must clear a base
    # spec that already turned general-purpose on.
    update["add_general_purpose_agent"] = _is_subagent_enabled(gp_cfg)

    # In team mode, base_spec includes a browser_agent with hardcoded
    # server_id="playwright_official_stdio". All members share that single
    # @playwright/mcp subprocess → single Chrome window. Replace it with
    # SWARM_BROWSER_AGENT which builds a unique server_id per member
    # (session_id + role), giving each member their own isolated Chrome.
    # In code mode build_member_subagent_specs already returns SWARM_BROWSER_AGENT,
    # so this branch only runs for non-code modes.
    team_browser_spec: SubAgentSpec | None = None
    if not _is_code_mode(mode):
        react_cfg = (config or {}).get("react", {})
        react_cfg = react_cfg if isinstance(react_cfg, dict) else {}
        subagents_cfg = react_cfg.get("subagents", {}) if isinstance(react_cfg, dict) else {}
        if isinstance(subagents_cfg, dict) and _is_subagent_enabled(subagents_cfg.get("browser_agent")):
            language = _subagent_language(mode, role, config)
            team_browser_spec = _code_subagent_spec(
                "browser_agent", registry.SWARM_BROWSER_AGENT, react_cfg, language
            )

    if subagent_specs or team_browser_spec:
        merged_subagents = list(base_spec.subagents or [])
        # Remove any browser_agent from base_spec to prevent the shared
        # playwright_official_stdio entry from co-existing with our isolated one.
        if team_browser_spec or any(
            getattr(s, "subagent_type", None) == "browser_agent" for s in subagent_specs
        ):
            merged_subagents = [
                s for s in merged_subagents
                if getattr(s, "subagent_type", None) != "browser_agent"
            ]
        if team_browser_spec:
            merged_subagents.append(team_browser_spec)
        merged_subagents.extend(subagent_specs)
        update["subagents"] = merged_subagents

    if _is_code_mode(mode):
        from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
            build_code_system_prompt,
        )

        update["system_prompt"] = build_code_system_prompt()

    return base_spec.model_copy(update=update)


def _merge_mcp_configs(
    base_mcps: list[McpServerConfig] | None,
    config_mcps: list[McpServerConfig] | None,
) -> list[McpServerConfig] | None:
    merged = list(base_mcps or [])
    if not config_mcps:
        return merged or None

    existing_ids = {
        str(getattr(cfg, "server_id", "") or "").strip()
        for cfg in merged
    }
    existing_names = {
        str(getattr(cfg, "server_name", "") or "").strip()
        for cfg in merged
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
