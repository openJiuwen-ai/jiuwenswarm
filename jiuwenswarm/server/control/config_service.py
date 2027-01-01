# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Config query Control Service.

Reads ``config.yaml`` and process env directly so Front never imports
``jiuwenswarm.common.config`` (that module pulls OpenJiuwen KV-cache types).
Write/validate RPCs stay on the Runtime path.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from copy import deepcopy
import json
import logging
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values

from jiuwenswarm.common.browser_settings import project_browser_decision
from jiuwenswarm.common.cua_config import cua_backend_settings, is_cua_agent_enabled
from jiuwenswarm.common.logging_yaml import normalize_logging_paths_yaml
from jiuwenswarm.common.moa_config import flatten_moa_for_config_panel
from jiuwenswarm.common.permission_mode import canonical_permission_facade, permission_profile
from jiuwenswarm.common.runtime_platform import get_runtime_os
from jiuwenswarm.common.team_leader_harness import NATIVE_LEADER_HARNESS, configured_leader_harness
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.team_goal_config import leader_goal_enabled
from jiuwenswarm.common.paths import (
    get_config_file,
    get_env_file,
)
from jiuwenswarm.common.team_session_control import (
    TEAM_SESSION_CONTROL_DEFAULTS,
    flatten_team_session_control_for_config_panel,
)
from jiuwenswarm.common.kv_cache_affinity_config import get_affinity_status
from jiuwenswarm.server.control.a2ui_config import get_a2ui_config
from jiuwenswarm.server.control.responses import build_error_response

logger = logging.getLogger(__name__)

_PANEL_READ_LOCK = threading.Lock()
_PANEL_READS: dict[tuple, Future[dict[str, Any]]] = {}


def _panel_read_scope() -> tuple:
    """Identify concurrent reads by their live inputs and credential ownership."""
    from jiuwenswarm.enterprise import is_enterprise
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    files = []
    for getter in (get_config_file, get_env_file):
        path = Path(getter())
        try:
            stamp = path.stat()
            files.append((str(path), stamp.st_mtime_ns, stamp.st_ctime_ns, stamp.st_size, stamp.st_ino))
        except OSError:
            files.append((str(path), None))
    tenant = None
    if is_enterprise():
        tenant = (TenantContext.current_tenant_key(), TenantContext.current_triple(),
                  TenantContext.current_tenant_root(), TenantContext.current_agent_root(),
                  TenantContext.current_agent_workspace_root())
    return tuple(files), tuple(sorted(os.environ.items())), tenant


def _get_panel_shared() -> dict[str, Any]:
    """Coalesce in-flight reads only; completed reads never become a snapshot cache."""
    try:
        scope = _panel_read_scope()
    except OSError:
        return get_panel()
    with _PANEL_READ_LOCK:
        pending = _PANEL_READS.get(scope)
        owner = False
        if pending is None:
            owner = True
            pending = Future()
            _PANEL_READS[scope] = pending
    if owner:
        try:
            pending.set_result(get_panel())
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with _PANEL_READ_LOCK:
                _PANEL_READS.pop(scope, None)
    return deepcopy(pending.result())


def get_runtime_version() -> str:
    from jiuwenswarm.common.version import get_runtime_version as resolve

    return resolve()


def resolve_symphony_enabled(value: Any) -> bool:
    from jiuwenswarm.common.symphony_config import resolve_symphony_enabled as resolve

    return resolve(value)


def resolve_symphony_evolution_enabled(value: Any) -> bool:
    from jiuwenswarm.common.symphony_config import resolve_symphony_evolution_enabled as resolve

    return resolve(value)

_CONFIG_SET_ENV_MAP = {
    "jev_openrouter_api_key": "OPENROUTER_API_KEY",
    "jev_typesafe_api_key": "TYPESAFE_API_KEY",
    "jev_custom_api_key": "JEV_CUSTOM_API_KEY",
    "model_provider": "MODEL_PROVIDER",
    "model": "MODEL_NAME",
    "api_base": "API_BASE",
    "api_key": "API_KEY",
    "endpoint_profile": "ENDPOINT_PROFILE",
    "video_api_base": "VIDEO_API_BASE",
    "video_api_key": "VIDEO_API_KEY",
    "video_model": "VIDEO_MODEL_NAME",
    "video_provider": "VIDEO_PROVIDER",
    "video_endpoint_profile": "VIDEO_ENDPOINT_PROFILE",
    "video_vendor_key": "VIDEO_VENDOR_KEY",
    "video_plan": "VIDEO_PLAN",
    "video_enabled": "VIDEO_ENABLED",
    "video_gen_api_base": "VIDEO_GEN_API_BASE",
    "video_gen_api_key": "VIDEO_GEN_API_KEY",
    "video_gen_model": "VIDEO_GEN_MODEL_NAME",
    "video_gen_provider": "VIDEO_GEN_PROVIDER",
    "video_gen_protocol": "VIDEO_GEN_PROTOCOL",
    "video_gen_enabled": "VIDEO_GEN_ENABLED",
    "visual_gen_api_base": "VISUAL_GEN_API_BASE",
    "visual_gen_api_key": "VISUAL_GEN_API_KEY",
    "visual_gen_model": "VISUAL_GEN_MODEL_NAME",
    "visual_gen_provider": "VISUAL_GEN_PROVIDER",
    "visual_gen_protocol": "VISUAL_GEN_PROTOCOL",
    "visual_gen_enabled": "VISUAL_GEN_ENABLED",
    "music_gen_api_base": "MUSIC_GEN_API_BASE",
    "music_gen_api_key": "MUSIC_GEN_API_KEY",
    "music_gen_model": "MUSIC_GEN_MODEL_NAME",
    "music_gen_provider": "MUSIC_GEN_PROVIDER",
    "music_gen_protocol": "MUSIC_GEN_PROTOCOL",
    "music_gen_enabled": "MUSIC_GEN_ENABLED",
    "audio_api_base": "AUDIO_API_BASE",
    "audio_api_key": "AUDIO_API_KEY",
    "audio_model": "AUDIO_MODEL_NAME",
    "audio_provider": "AUDIO_PROVIDER",
    "audio_endpoint_profile": "AUDIO_ENDPOINT_PROFILE",
    "audio_vendor_key": "AUDIO_VENDOR_KEY",
    "audio_plan": "AUDIO_PLAN",
    "audio_enabled": "AUDIO_ENABLED",
    "asr_api_base": "ASR_API_BASE",
    "asr_api_key": "ASR_API_KEY",
    "asr_model": "ASR_MODEL_NAME",
    "tts_api_base": "TTS_API_BASE",
    "tts_api_key": "TTS_API_KEY",
    "tts_model": "TTS_MODEL_NAME",
    "tts_voice": "TTS_VOICE",
    "vision_api_base": "VISION_API_BASE",
    "vision_api_key": "VISION_API_KEY",
    "vision_model": "VISION_MODEL_NAME",
    "vision_provider": "VISION_PROVIDER",
    "vision_endpoint_profile": "VISION_ENDPOINT_PROFILE",
    "vision_vendor_key": "VISION_VENDOR_KEY",
    "vision_plan": "VISION_PLAN",
    "vision_enabled": "VISION_ENABLED",
    "email_address": "EMAIL_ADDRESS",
    "email_token": "EMAIL_TOKEN",
    "embed_enabled": "EMBED_ENABLED",
    "embed_api_key": "EMBED_API_KEY",
    "embed_api_base": "EMBED_API_BASE",
    "embed_model": "EMBED_MODEL",
    "jina_api_key": "JINA_API_KEY",
    "bocha_api_key": "BOCHA_API_KEY",
    "serper_api_key": "SERPER_API_KEY",
    "perplexity_api_key": "PERPLEXITY_API_KEY",
    "github_token": "GITHUB_TOKEN",
    "teamskills_market_url": "TEAM_SKILLS_HUB_BASE_URL",
    "teamskills_user_token": "TEAM_SKILLS_HUB_USER_TOKEN",
    "teamskills_system_token": "TEAM_SKILLS_HUB_SYSTEM_TOKEN",
    "teamskills_allowed_download_hosts": "TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS",
    "free_search_ddg_enabled": "FREE_SEARCH_DDG_ENABLED",
    "free_search_bing_enabled": "FREE_SEARCH_BING_ENABLED",
    "free_search_proxy_url": "FREE_SEARCH_PROXY_URL",
    "skills": "SKILLS",
    "max_iterations": "MAX_ITERATIONS",
    "completion_timeout": "COMPLETION_TIMEOUT",
    "team_name": "TEAM_NAME",
    "lifecycle": "LIFECYCLE",
    "teammate_mode": "TEAMATE_MODE",
    "spawn_mode": "SPAWN_MODE",
    "member_name": "MEMBER_NAME",
    "display_name": "DISPLAY_NAME",
    "persona": "PERSONA",
    "agent_key": "AGENT_KEY",
    "role_type": "ROLE_TYPE",
    "prompt_hint": "PROMPT_HINT",
}

_SWARMFLOW_ENABLED_PATH = ("modes", "team", "jiuwen_team", "enable_swarmflow")
_SWARMFLOW_BUDGET_PATH = ("modes", "team", "jiuwen_team", "swarmflow_budget")
_TEAM_DISPATCH_MODE_PATH = ("modes", "team", "jiuwen_team", "dispatch_mode")
_TEAM_TASK_VERIFICATION_PATH = ("modes", "team", "jiuwen_team", "enable_task_verification")
_TEAM_MEMBER_MESSAGING_PATH = ("modes", "team", "jiuwen_team", "enable_member_messaging")
_TEAM_MEMBER_SUBTASK_DEPTH_PATH = ("modes", "team", "jiuwen_team", "max_subtask_depth")
# Mirrors ``TEAM_CODE_TODO_REMINDER_DISABLED_CONFIG_PATH`` in ``jiuwenswarm.common.config``;
# duplicated because the Front process must not import the Runtime config module.
_TEAM_CODE_TODO_REMINDER_DISABLED_PATH = ("modes", "team", "jiuwen_team", "disable_code_todo_reminder")
_KV_CACHE_CONFIG_KEY = "kv_cache_affinity_config"
_KV_CACHE_ENABLED_KEY = "enable_kv_cache_affinity"


def _read_raw_config() -> dict[str, Any]:
    path = Path(get_config_file())
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            from jiuwenswarm.common.yaml_utils import safe_yaml_load

            loaded = safe_yaml_load(normalize_logging_paths_yaml(handle.read())) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[config_service] failed to read config.yaml: %s", exc)
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _nested(raw: dict[str, Any], path: tuple[str, ...], default: Any = None) -> Any:
    current: Any = raw
    for segment in path:
        if not isinstance(current, dict):
            return default
        current = current.get(segment)
    return default if current is None else current


def _depth_switch_text(value: Any) -> str:
    """Render ``max_subtask_depth`` as the member-subtask switch: on iff a depth > 0 (core F_128)."""
    if isinstance(value, bool):
        return "false"
    try:
        return "true" if int(value) > 0 else "false"
    except (TypeError, ValueError):
        return "false"


def _bool_text(value: Any, default: bool = False) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "true" if default else "false"
    return "true" if str(value).strip().lower() in {"true", "1", "yes", "on"} else "false"


def _experimental_entry_flags(raw: dict[str, Any]) -> dict[str, str]:
    """Expose persisted RSI/REA sidebar switches in the browser config payload."""
    flags: dict[str, str] = {}
    for key, section_name in (
        ("rsi_enabled", "rsi"),
        ("rea_enabled", "rea"),
    ):
        section = raw.get(section_name)
        enabled = section.get("enabled", True) if isinstance(section, dict) else True
        if isinstance(enabled, bool):
            flags[key] = "true" if enabled else "false"
        elif enabled is None:
            flags[key] = "true"
        elif isinstance(enabled, (int, float)):
            flags[key] = "true" if enabled else "false"
        elif str(enabled).strip().lower() in {"0", "false", "no", "off", ""}:
            flags[key] = "false"
        else:
            flags[key] = "true"
    return flags


def _affinity_enabled(raw: dict[str, Any]) -> bool:
    canonical = raw.get(_KV_CACHE_CONFIG_KEY)
    if isinstance(canonical, dict) and _KV_CACHE_ENABLED_KEY in canonical:
        return bool(canonical.get(_KV_CACHE_ENABLED_KEY, False))
    react = raw.get("react") if isinstance(raw.get("react"), dict) else {}
    legacy = react.get(_KV_CACHE_CONFIG_KEY)
    if isinstance(legacy, dict):
        return bool(legacy.get(_KV_CACHE_ENABLED_KEY, False))
    return False


def _flatten_symphony(raw: dict[str, Any]) -> dict[str, str]:
    """Project Front-safe Symphony switches without loading Runtime config code."""
    symphony = raw.get("symphony") if isinstance(raw.get("symphony"), dict) else {}
    orchestration = symphony.get("orchestration") if isinstance(symphony.get("orchestration"), dict) else {}
    experience = orchestration.get("experience") if isinstance(orchestration.get("experience"), dict) else {}
    retrieval = symphony.get("retrieval") if isinstance(symphony.get("retrieval"), dict) else {}
    output = retrieval.get("output") if isinstance(retrieval.get("output"), dict) else {}

    def value_or_default(source: dict[str, Any], key: str, default: Any) -> Any:
        value = source.get(key)
        return default if value is None else value

    return {
        "symphony_enabled": _bool_text(orchestration.get("enabled"), False),
        "symphony_evolution_enabled": _bool_text(experience.get("enabled"), False),
        "skill_retrieval_enabled": _bool_text(retrieval.get("enabled"), False),
        "skill_retrieval_max_results": str(value_or_default(output, "max_results", 10)),
        "skill_retrieval_max_output_chars": str(value_or_default(output, "max_chars", 12000)),
        "skill_retrieval_max_list_entries": str(value_or_default(output, "max_list_entries", 40)),
        "skill_retrieval_incremental_notice_max_chars": str(
            value_or_default(output, "incremental_notice_max_chars", 4000)
        ),
    }


def _flatten_recommendation(raw: dict[str, Any]) -> dict[str, str]:
    """The two switches as resolved, from the one implementation the rest of the app uses.

    ``raw`` is passed in, so the import stays lazy and this module still never loads
    ``jiuwenswarm.common.config`` (see the module docstring).
    """

    from jiuwenswarm.common.recommendation_switches import (
        flatten_recommendation_for_config_panel,
    )

    return flatten_recommendation_for_config_panel(raw)


def _flatten_external_cli(raw: dict[str, Any]) -> dict[str, str]:
    from jiuwenswarm.common.config_panel.external_cli_read import (
        EXTERNAL_CLI_CUSTOM_AGENTS_KEY,
        custom_agents_config_value,
        flatten_external_cli_agents_for_config_panel,
    )

    flat = flatten_external_cli_agents_for_config_panel(raw)
    flat[EXTERNAL_CLI_CUSTOM_AGENTS_KEY] = custom_agents_config_value()
    return flat


def _flatten_modes_team(raw: dict[str, Any]) -> dict[str, str]:
    modes = raw.get("modes")
    teams_raw = modes.get("team") if isinstance(modes, dict) else {}
    if not isinstance(teams_raw, dict):
        teams_raw = {}
    flat: dict[str, str] = {}
    agent_specs: dict[str, dict[str, Any]] = {}
    panel_cfg = raw.get("web_config_panel")
    if isinstance(panel_cfg, dict):
        registry = panel_cfg.get("agent_team_agents")
        if isinstance(registry, dict):
            for agent_key, spec in registry.items():
                if isinstance(agent_key, str) and isinstance(spec, dict):
                    agent_specs[agent_key] = spec

    def add_agent(agent_key: str, spec: Any) -> str:
        if agent_key and isinstance(spec, dict) and agent_key not in agent_specs:
            agent_specs[agent_key] = spec
        return agent_key

    def model_name_from_spec(spec: dict[str, Any]) -> str:
        model_cfg = spec.get("model")
        if not isinstance(model_cfg, dict):
            return ""
        if model_cfg.get("model") is not None:
            return str(model_cfg.get("model") or "")
        request_cfg = model_cfg.get("model_request_config")
        if isinstance(request_cfg, dict) and request_cfg.get("model") is not None:
            return str(request_cfg.get("model") or "")
        client_cfg = model_cfg.get("model_client_config")
        if isinstance(client_cfg, dict) and client_cfg.get("model_name") is not None:
            return str(client_cfg.get("model_name") or "")
        return ""

    for team_idx, (team_name, team_spec) in enumerate(teams_raw.items()):
        if team_idx >= 10 or not isinstance(team_spec, dict):
            continue
        prefix = f"team_{team_idx}_"
        flat[f"{prefix}name"] = str(team_spec.get("team_name") or team_name or "")
        flat[f"{prefix}lifecycle"] = str(team_spec.get("lifecycle") or "")
        flat[f"{prefix}teammate_mode"] = str(team_spec.get("teammate_mode") or "")
        flat[f"{prefix}spawn_mode"] = str(team_spec.get("spawn_mode") or "")
        flat[f"{prefix}enable_permissions"] = (
            "true" if bool(team_spec.get("enable_permissions", False)) else "false"
        )
        external_cli_agents = team_spec.get("external_cli_agents")
        flat[f"{prefix}external_cli_agents"] = (
            json.dumps(external_cli_agents, ensure_ascii=False)
            if isinstance(external_cli_agents, list)
            else ""
        )
        agents = team_spec.get("agents") if isinstance(team_spec.get("agents"), dict) else {}
        leader = team_spec.get("leader")
        if isinstance(leader, dict):
            for key in ("member_name", "display_name", "persona"):
                flat[f"{prefix}leader_{key}"] = str(leader.get(key) or "")
        leader_key = str(leader.get("agent_key") or "") if isinstance(leader, dict) else ""
        if not leader_key:
            leader_key = f"{team_name}_leader"
        flat[f"{prefix}leader_agent_key"] = add_agent(leader_key, agents.get("leader"))
        teammate_spec = agents.get("teammate")
        if isinstance(teammate_spec, dict):
            teammate = team_spec.get("teammate")
            teammate_key = str(teammate.get("agent_key") or "") if isinstance(teammate, dict) else ""
            if not teammate_key:
                teammate_key = f"{team_name}_teammate"
            flat[f"{prefix}teammate_agent_key"] = add_agent(teammate_key, teammate_spec)
        else:
            flat[f"{prefix}teammate_agent_key"] = ""
        members_out: list[dict[str, str]] = []
        members = team_spec.get("predefined_members")
        if isinstance(members, list):
            for member in members:
                if not isinstance(member, dict):
                    continue
                member_name = str(member.get("member_name") or "")
                agent_key = str(member.get("agent_key") or "")
                if not agent_key:
                    agent_key = f"{team_name}_{member_name}" if member_name else ""
                if agent_key:
                    add_agent(agent_key, agents.get(member_name))
                members_out.append(
                    {
                        "member_name": member_name,
                        "display_name": str(member.get("display_name") or ""),
                        "persona": str(member.get("persona") or ""),
                        "prompt_hint": str(member.get("prompt_hint") or ""),
                        "agent_key": agent_key,
                    }
                )
        flat[f"{prefix}predefined_members"] = json.dumps(members_out, ensure_ascii=False)
    for agent_idx, (agent_key, spec) in enumerate(agent_specs.items()):
        if agent_idx >= 10:
            break
        flat[f"agent_name_{agent_idx}"] = agent_key
        flat[f"agent_model_{agent_idx}"] = model_name_from_spec(spec)
        skills = spec.get("skills")
        flat[f"agent_skills_{agent_idx}"] = (
            ",".join(str(item) for item in skills) if isinstance(skills, list) else ""
        )
        flat[f"agent_max_iterations_{agent_idx}"] = str(spec.get("max_iterations") or 200)
        flat[f"agent_completion_timeout_{agent_idx}"] = str(spec.get("completion_timeout") or 600)
    return flat


def _resolve_env_vars(value: Any) -> Any:
    """Expand ``${VAR:-default}`` without importing ``common.config``."""
    if isinstance(value, str):
        pattern = r"\$\{([^:}]+)(?::-([^}]*))?\}"

        def replace_env(match: re.Match[str]) -> str:
            current = os.getenv(match.group(1))
            default = match.group(2)
            if default is not None:
                if current is None or current == "":
                    return default
                return current
            return current if current is not None else ""

        return re.sub(pattern, replace_env, value)
    if isinstance(value, dict):
        return {key: _resolve_env_vars(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_env_vars(item) for item in value]
    return value


def _resolve_browser_path(browser: dict[str, Any]) -> str:
    resolved = _resolve_env_vars(browser)
    if not isinstance(resolved, dict):
        return ""
    chrome_path = resolved.get("chrome_path", "")
    if isinstance(chrome_path, str):
        return chrome_path.strip()
    if not isinstance(chrome_path, dict):
        return ""
    platform_map = {
        "win32": "windows",
        "cygwin": "windows",
        "darwin": "macos",
        "linux": "linux",
        "linux2": "linux",
    }
    for key in (platform_map.get(sys.platform, "default"), "default"):
        value = chrome_path.get(key, "")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _browser_credential_environment() -> dict[str, str]:
    # Runtime writes credentials in another process; Front's startup env can be stale.
    environment = dict(os.environ)
    try:
        for key, value in dotenv_values(get_env_file(), encoding="utf-8-sig").items():
            if value is not None:
                environment[key] = value
    except OSError:
        logger.warning("[config_service] could not read saved browser credentials")
    return environment


def _design_generation_panel(raw: dict[str, Any]) -> dict[str, str]:
    """Flat design choices stored under ``design_generation``.

    Web ``config.get`` is this panel. The design model menu reads these two
    keys; a missing key is treated as no saved model and checks the first
    supported row. Empty string means that modality has no saved id yet.
    """
    block = raw.get("design_generation") if isinstance(raw, dict) else None
    saved: dict[str, str] = {}
    if isinstance(block, dict):
        for slot, key in (
            ("video_gen", "design_generation_video_gen"),
            ("visual_gen", "design_generation_visual_gen"),
        ):
            value = block.get(slot)
            if isinstance(value, str) and value.strip():
                saved[key] = value.strip()
    return {
        "design_generation_video_gen": saved.get("design_generation_video_gen", ""),
        "design_generation_visual_gen": saved.get("design_generation_visual_gen", ""),
    }


def get_panel() -> dict[str, Any]:
    """Return the Web/TUI config panel payload without Gateway handlers."""
    # 保存过的 .env 优先于本进程的 os.environ。生成类配置槽是由另一个进程写入的，
    # 这里的 os.environ 可能还停在修改之前——设置页因此一直显示旧的模型（火山方舟的
    # 默认值），而工具实际已经跑在用户新选的模型上了（MiniMax）。JEV 密钥早就因为这
    # 个跨进程时序问题改读文件；这个 map 里的每个字段其实都一样。
    environment = _browser_credential_environment()
    payload: dict[str, Any] = {
        param_key: (environment.get(env_key) or "")
        for param_key, env_key in _CONFIG_SET_ENV_MAP.items()
    }
    payload["embed_enabled"] = payload.get("embed_enabled") or "true"
    # Decrypt at the configuration owner; Gateway may use a different provider.
    asr_key = payload.get("asr_api_key")
    if asr_key:
        from jiuwenswarm.common.security.base_crypto import get_crypto_provider

        crypto = get_crypto_provider()
        if crypto is not None:
            try:
                payload["asr_api_key"] = str(crypto.decrypt(asr_key))
            except Exception:
                payload["asr_api_key"] = ""
                payload["asr_credential_error"] = "ASR credential decryption failed at AgentServer"
            else:
                payload["asr_api_key_decrypted"] = True

    tts_key = payload.get("tts_api_key")
    if tts_key:
        from jiuwenswarm.common.security.base_crypto import get_crypto_provider

        crypto = get_crypto_provider()
        if crypto is not None:
            try:
                payload["tts_api_key"] = str(crypto.decrypt(tts_key))
            except Exception:
                payload["tts_api_key"] = ""
                payload["tts_credential_error"] = "TTS credential decryption failed at AgentServer"
            else:
                payload["tts_api_key_decrypted"] = True

    payload["app_version"] = get_runtime_version()
    runtime_platform = (
        (os.getenv("JIUWENSWARM_RUNTIME_PLATFORM") or "").strip().lower() or "default"
    )
    payload["runtime_platform"] = runtime_platform
    payload["runtime_os"] = get_runtime_os()
    payload["external_cli_agents_supported"] = "false" if runtime_platform == "harmony" else "true"
    payload.update(cua_backend_settings())
    try:
        raw = _read_raw_config()
        payload.update(_experimental_entry_flags(raw))
        payload.update(flatten_moa_for_config_panel(raw))
        setup_guide_cfg = raw.get("setup_guide") or {}
        payload["setup_guide_enabled"] = _bool_text(
            setup_guide_cfg.get("enabled", True), True
        )
        react_cfg = raw.get("react") or {}
        payload["cua_agent_enabled"] = (
            "true" if is_cua_agent_enabled(_nested(raw, ("react", "subagents", "cua_agent"), {})) else "false"
        )
        ctx_cfg = react_cfg.get("context_engine_config") or {}
        payload["context_engine_enabled"] = _bool_text(ctx_cfg.get("enabled"), False)
        affinity = get_affinity_status(_resolve_env_vars(raw))
        payload["kv_cache_affinity_enabled"] = _bool_text(affinity["enabled"])
        payload["kv_cache_affinity_can_enable"] = affinity["can_enable"]
        payload["kv_cache_affinity_status"] = affinity
        perm_cfg = raw.get("permissions") or {}
        payload.update(canonical_permission_facade(permission_profile(perm_cfg)))
        evolution_cfg = (raw.get("react") or {}).get("evolution") or {}
        payload["skill_evolution"] = _bool_text(
            evolution_cfg.get("skill_evolution"), False
        )
        ttse_cfg = react_cfg.get("ttse") or {}
        payload["ttse_enabled"] = _bool_text(ttse_cfg.get("enabled"), False)
        from jiuwenswarm.common.config_panel.memory_config import flatten_memory_config

        payload.update(flatten_memory_config(raw))
        memory_cfg = (raw.get("memory") or {}).get("forbidden_memory_definition") or {}
        payload["memory_forbidden_enabled"] = _bool_text(memory_cfg.get("enabled"), False)
        payload["memory_forbidden_description"] = memory_cfg.get("description") or {}
        try:
            payload["a2ui_enabled"] = (
                "true" if get_a2ui_config(raw).enabled else "false"
            )
        except Exception:  # noqa: BLE001
            payload["a2ui_enabled"] = "false"
        trajectory_cfg = raw.get("trajectory_ui") or {}
        payload["trajectory_ui_enabled"] = _bool_text(trajectory_cfg.get("enabled"), False)
        payload["trajectory_ui_diagnosis_enabled"] = _bool_text(
            trajectory_cfg.get("diagnosis_enabled"), False
        )
        experimental_cfg = raw.get("experimental") or {}
        payload["task_full_duplex_enabled"] = _bool_text(
            experimental_cfg.get("task_full_duplex_enabled"), False
        )
        payload["task_asr_enabled"] = _bool_text(
            experimental_cfg.get("task_asr_enabled"), False
        )
        payload["team_message_delivery_enabled"] = _bool_text(
            experimental_cfg.get("team_message_delivery_enabled"), False
        )
        payload["team_organization_ui_enabled"] = _bool_text(
            experimental_cfg.get("team_organization_ui_enabled"), False
        )
        payload["comfyui_workflow_enabled"] = _bool_text(
            experimental_cfg.get("comfyui_workflow_enabled"), False
        )
        payload["acp_session_sidebar_enabled"] = _bool_text(
            experimental_cfg.get("acp_session_sidebar_enabled"), False
        )
        payload.update(flatten_team_session_control_for_config_panel(raw))
        payload["progressive_tool_optimize"] = _bool_text(
            raw.get("progressive_tool_optimize"), False
        )
        payload["swarmflow_enabled"] = _bool_text(
            _nested(raw, _SWARMFLOW_ENABLED_PATH, False)
        )
        payload["team_leader_goal_enabled"] = (
            "true" if leader_goal_enabled(_nested(raw, ("modes", "team", "jiuwen_team"), {})) else "false"
        )
        payload["team_scheduled_dispatch_enabled"] = (
            "true" if str(_nested(raw, _TEAM_DISPATCH_MODE_PATH, "autonomous")).strip() == "scheduled" else "false"
        )
        # Default of the chat page's per-session leader harness selector.
        payload["team_leader_harness"] = configured_leader_harness(raw)
        payload["team_task_verification_enabled"] = _bool_text(
            _nested(raw, _TEAM_TASK_VERIFICATION_PATH, False)
        )
        payload["team_member_messaging_enabled"] = _bool_text(
            _nested(raw, _TEAM_MEMBER_MESSAGING_PATH, False)
        )
        payload["team_member_subtasks_enabled"] = _depth_switch_text(
            _nested(raw, _TEAM_MEMBER_SUBTASK_DEPTH_PATH, 0)
        )
        payload["team_code_todo_reminder_disabled"] = _bool_text(
            _nested(raw, _TEAM_CODE_TODO_REMINDER_DISABLED_PATH, False)
        )
        budget = _nested(raw, _SWARMFLOW_BUDGET_PATH)
        if budget is not None:
            payload["swarmflow_budget"] = str(budget)
        payload.update(_flatten_external_cli(raw))
        payload.update(_flatten_symphony(raw))
        payload.update(_flatten_recommendation(raw))
        if not payload.get("free_search_ddg_enabled"):
            payload["free_search_ddg_enabled"] = "false"
        if not payload.get("free_search_bing_enabled"):
            payload["free_search_bing_enabled"] = "false"
        payload.update(_flatten_modes_team(raw))
        models_cfg = raw.get("models") or {}
        payload["enable_free_models"] = _bool_text(
            models_cfg.get("enable_free_models", True), True
        )
        # Runtime config_get_handler appends the same keys. This Front panel
        # is the payload the browser actually receives, so they have to be here too.
        # Keep these fields in the packaged panel payload: the Web UI uses them
        # to decide whether PTC belongs in the user-visible mode selector.
        from jiuwenswarm.common.ptc_config import (
            PTC_REQUIRES_FULL_ACCESS_ENFORCED,
            is_ptc_enabled,
        )

        payload["ptc_enabled"] = (
            "true" if is_ptc_enabled(_resolve_env_vars(raw)) else "false"
        )
        payload["ptc_requires_full_access"] = (
            "true" if PTC_REQUIRES_FULL_ACCESS_ENFORCED else "false"
        )
        payload.update(_design_generation_panel(raw))
        # Authoritative swarmflow gate for the web landing page: the welcome
        # session has no metadata snapshot to read, so the browser derives the
        # toggle visibility from this key. request=None routes with an empty
        # OwnerIdentity (unconditional policies only) — same semantics as the
        # recovery path. Community editions never emit the key (clients treat
        # a missing key as allowed). We are on a to_thread worker without a
        # running loop, so asyncio.run is safe here.
        #
        # These keys are the identity-free baseline of the shared panel:
        # concurrent reads coalesce in _PANEL_READS, so per-user resolution
        # cannot live here. The control-plane CONFIG_GET response re-resolves
        # the policy against the requesting identity in _handle_config_request
        # (_overlay_swarmflow_gate_for_request) — conditional policies light up
        # there (issue #8769).
        from jiuwenswarm.enterprise.edition import is_enterprise

        if is_enterprise():
            try:
                from jiuwenswarm.enterprise.team.swarmflow_policy import (
                    resolve_enterprise_swarmflow,
                )

                policy = asyncio.run(resolve_enterprise_swarmflow(None))
                allowed = isinstance(policy, dict) and policy.get("allowed") is True
                payload["swarmflow_allowed"] = "true" if allowed else "false"
                # Landing-page default for the toggle: only an explicitly
                # delivered default_enabled mirrors as "on"; an undelivered
                # key keeps the toggle at its off default.
                if isinstance(policy, dict) and "default_enabled" in policy:
                    payload["swarmflow_default_enabled"] = (
                        "true" if policy.get("default_enabled") is True else "false"
                    )
            except Exception:  # noqa: BLE001 - fail closed on any read/parse error
                logger.warning(
                    "[config_service] swarmflow policy resolve failed; failing closed",
                    exc_info=True,
                )
                payload["swarmflow_allowed"] = "false"
    except Exception as exc:  # noqa: BLE001
        logger.warning("[config_service] panel yaml merge failed: %s", exc)
        for key, value in flatten_moa_for_config_panel({}).items():
            payload.setdefault(key, value)
        payload.setdefault("context_engine_enabled", "false")
        payload.setdefault("cua_agent_enabled", "true" if is_cua_agent_enabled(None) else "false")
        payload.setdefault("kv_cache_affinity_enabled", "false")
        payload.setdefault("permissions_enabled", "false")
        payload.setdefault("permissions_profile", "full_access")
        from jiuwenswarm.common.ptc_config import (
            PTC_REQUIRES_FULL_ACCESS_ENFORCED,
            is_ptc_enabled,
        )

        payload.setdefault("ptc_enabled", "true" if is_ptc_enabled({}) else "false")
        payload.setdefault(
            "ptc_requires_full_access",
            "true" if PTC_REQUIRES_FULL_ACCESS_ENFORCED else "false",
        )
        payload.setdefault("rsi_enabled", "true")
        payload.setdefault("rea_enabled", "true")
        payload.setdefault("setup_guide_enabled", "true")
        payload.setdefault("skill_evolution", "false")
        payload.setdefault("ttse_enabled", "false")
        payload.setdefault("memory_forbidden_enabled", "false")
        payload.setdefault("memory_forbidden_description", "")
        payload.setdefault("a2ui_enabled", "false")
        payload.setdefault("trajectory_ui_enabled", "false")
        payload.setdefault("trajectory_ui_diagnosis_enabled", "false")
        payload.setdefault("team_message_delivery_enabled", "false")
        payload.setdefault("team_organization_ui_enabled", "false")
        payload.setdefault("task_full_duplex_enabled", "false")
        payload.setdefault("task_asr_enabled", "false")
        payload.setdefault("comfyui_workflow_enabled", "false")
        payload.setdefault("acp_session_sidebar_enabled", "false")
        payload.setdefault("progressive_tool_optimize", "false")
        payload.setdefault("swarmflow_enabled", "false")
        # Enterprise deployments deny when the panel failed before the gate
        # segment ran; community editions stay permissive.
        try:
            from jiuwenswarm.enterprise.edition import is_enterprise as _is_enterprise

            payload.setdefault("swarmflow_allowed", "false" if _is_enterprise() else "true")
        except Exception:  # noqa: BLE001
            payload.setdefault("swarmflow_allowed", "true")
        payload.setdefault("team_scheduled_dispatch_enabled", "false")
        payload.setdefault("team_leader_harness", NATIVE_LEADER_HARNESS)
        payload.setdefault("team_task_verification_enabled", "false")
        payload.setdefault("team_member_messaging_enabled", "false")
        payload.setdefault("team_member_subtasks_enabled", "false")
        payload.setdefault("team_code_todo_reminder_disabled", "false")
        payload.setdefault("team_leader_goal_enabled", "false")
        for key, default in TEAM_SESSION_CONTROL_DEFAULTS.items():
            payload.setdefault(key, "true" if default else "false")
        payload.setdefault("free_search_ddg_enabled", "false")
        payload.setdefault("free_search_bing_enabled", "false")
        payload.setdefault("topic_recommendation_enabled", "false")
        payload.setdefault("prompt_suggestion_enabled", "false")
        payload.setdefault("enable_free_models", "true")
        payload.setdefault("design_generation_video_gen", "")
        payload.setdefault("design_generation_visual_gen", "")
    return payload


def _overlay_swarmflow_gate_for_request(
    payload: dict[str, Any], request: AgentRequest
) -> dict[str, Any]:
    """Re-resolve the swarmflow gate against the requesting identity.

    ``get_panel`` emits the gate keys with an empty OwnerIdentity because
    ``_PANEL_READS`` coalesces concurrent reads into one shared payload that
    must stay identity-free. The control-plane CONFIG_GET response therefore
    re-resolves the policy per request here and overrides that shared
    baseline, so conditional ``team_swarmflow_policy`` rows (e.g.
    ``user_id in ('test')``) reach the web welcome page (issue #8769). This
    control-plane path is what the browser's config.get actually hits; the
    exec-plane ``ConfigAdapter`` overlay stays for the proxied runtime
    channel.

    Mirrors the worker overlay semantics: enterprise-only (community editions
    never emit the keys), resolution error fails closed. Runs on a to_thread
    worker without a running loop, so ``asyncio.run`` is safe here.
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return payload
    try:
        from jiuwenswarm.enterprise.team.swarmflow_policy import (
            resolve_enterprise_swarmflow,
        )

        policy = asyncio.run(resolve_enterprise_swarmflow(request))
    except Exception:  # noqa: BLE001 - fail closed on any read/parse error
        logger.warning(
            "[config_service] swarmflow policy resolve failed; failing closed",
            exc_info=True,
        )
        policy = None
    allowed = isinstance(policy, dict) and policy.get("allowed") is True
    payload["swarmflow_allowed"] = "true" if allowed else "false"
    # Landing-page default for the toggle: only an explicitly delivered
    # default_enabled mirrors as "on"; an undelivered key keeps the toggle
    # at its off default.
    if isinstance(policy, dict) and "default_enabled" in policy:
        payload["swarmflow_default_enabled"] = (
            "true" if policy.get("default_enabled") is True else "false"
        )
    return payload


async def handle_config_request(request: AgentRequest) -> AgentResponse:
    """Read control configuration without blocking the Front event loop."""
    return await asyncio.to_thread(_handle_config_request, request)


def _handle_config_request(request: AgentRequest) -> AgentResponse:
    method = request.req_method
    if method == ReqMethod.CONFIG_GET:
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=_overlay_swarmflow_gate_for_request(_get_panel_shared(), request),
            metadata=request.metadata,
        )
    raw = _read_raw_config()
    if method == ReqMethod.LOCALE_GET_CONF:
        from jiuwenswarm.common.i18n import normalize_preferred_language

        lang = normalize_preferred_language(raw.get("preferred_language"))
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"preferred_language": lang},
            metadata=request.metadata,
        )
    if method == ReqMethod.PATH_GET:
        browser = raw.get("browser") or {}
        if not isinstance(browser, dict):
            browser = {}
        decision = browser.get("decision")
        decision = _resolve_env_vars(decision) if isinstance(decision, dict) else {}
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "chrome_path": _resolve_browser_path(browser),
                "headless": browser.get("headless")
                if isinstance(browser.get("headless"), bool)
                else True,
                **project_browser_decision(decision, _browser_credential_environment()),
            },
            metadata=request.metadata,
        )
    if method == ReqMethod.MEMORY_FORBIDDEN_GET:
        payload = ((raw.get("memory") or {}).get("forbidden_memory_definition", {}))
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload if isinstance(payload, dict) else {},
            metadata=request.metadata,
        )
    return build_error_response(
        request, "unsupported control config method", code="BAD_REQUEST"
    )
