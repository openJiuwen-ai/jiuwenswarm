# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Web 侧 config.set / config.save_all 域 handler 下沉实现（自 gateway app_web_handlers 迁出）。

gateway 拆分：ConfigAdapter（AgentServer 进程）复用这些成熟实现时不再 import
``gateway.channel_manager.web.app_web_handlers``。gateway 侧 ``_register_web_handlers``
通过本模块间接消费同一实现，保持单一实现源。

对外入口：
- ``register_config_set_handlers(channel, *, on_config_saved=None, agent_client=None,
  ensure_codex_dependency=None, ensure_claude_dependency=None)``：在 channel 上注册
  ``config.set`` / ``config.save_all`` 本地 handler（AgentOS 多用户 E2A 代理分叉由
  gateway 侧 ``_register_config_proxy`` 包装，本模块仅提供本地 handler）。
- ``apply_config_payload(params, ...)``：纯写盘管线（.env + config.yaml），供
  ConfigAdapter 等非 channel 场景复用。
- ``ensure_codex_dependency`` / ``ensure_claude_dependency``：外部 CLI 依赖安装器由
  调用方注入（gateway 进程持有安装状态机；AgentServer/ConfigAdapter 上下文不注入时
  视为依赖已可用，跳过安装流程）。
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import importlib.util
import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.llm import ProviderType

from jiuwenswarm.common.external_cli_runtime import missing_external_cli_sdk_modules
from jiuwenswarm.common.login_model_name import strip_login_model_suffix
from jiuwenswarm.common.permission_mode import canonical_permission_facade, permission_profile
from jiuwenswarm.common.runtime_platform import get_runtime_os
from jiuwenswarm.common.team_session_control import (
    TEAM_SESSION_CONTROL_DEFAULTS,
    flatten_team_session_control_for_config_panel,
)
from jiuwenswarm.common.team_goal_config import leader_goal_enabled, resolve_leader_goal_update
from jiuwenswarm.common.config import (
    DEFAULT_SWARMFLOW_ENABLED,
    DEFAULT_SWARMFLOW_WORKTREE_ENABLED,
    DEFAULT_TEAM_DISPATCH_MODE,
    DEFAULT_TEAM_MEMBER_MESSAGING_ENABLED,
    DEFAULT_TEAM_TASK_VERIFICATION_ENABLED,
    EXTERNAL_CLI_AGENTS_CONFIG_PATH,
    EXTERNAL_CLI_DISABLED_MODES_CONFIG_PATH,
    SWARMFLOW_BUDGET_CONFIG_PATH,
    SWARMFLOW_ENABLED_CONFIG_PATH,
    SWARMFLOW_WORKTREE_CONFIG_PATH,
    TEAM_DISPATCH_MODE_CONFIG_PATH,
    TEAM_MEMBER_MESSAGING_CONFIG_PATH,
    TEAM_MEMBER_SUBTASK_DEPTH_CONFIG_PATH,
    TEAM_TASK_VERIFICATION_CONFIG_PATH,
    coerce_config_bool,
    coerce_subtask_depth,
    get_config,
    get_config_raw,
    get_team_code_todo_reminder_disabled,
    resolve_env_vars,
    replace_teams_in_config,
    update_a2ui_in_config,
    update_context_engine_enabled_in_config,
    update_cua_agent_enabled_in_config,
    update_default_model_provider_in_config,
    update_enable_free_models_in_config,
    update_external_cli_agents_in_config,
    update_external_cli_disabled_modes_in_config,
    update_external_cli_path_histories_in_config,
    update_kv_cache_affinity_enabled_in_config,
    update_memory_forbidden_description_in_config,
    update_memory_forbidden_enabled_in_config,
    update_permissions_profile_in_config,
    update_progressive_tool_optimize_in_config,
    update_rea_enabled_in_config,
    update_rsi_enabled_in_config,
    update_setup_guide_enabled_in_config,
    update_skill_evolution_enabled_in_config,
    update_ttse_enabled_in_config,
    update_skill_retrieval_in_config,
    update_swarmflow_budget_in_config,
    update_swarmflow_enabled_in_config,
    update_symphony_in_config,
    update_task_full_duplex_in_config,
    update_team_message_delivery_in_config,
    update_team_organization_ui_in_config,
    update_acp_session_sidebar_enabled_in_config,
    update_comfyui_workflow_enabled_in_config,
    update_team_session_control_in_config,
    update_task_asr_in_config,
    update_team_code_todo_reminder_disabled_in_config,
    update_team_goal_settings_in_config,
    update_team_member_messaging_in_config,
    update_team_member_subtasks_in_config,
    update_team_task_verification_in_config,
    update_trajectory_diagnosis_in_config,
    update_default_models_in_config,
    update_login_model_settings_in_config,
)
from jiuwenswarm.common.recommendation_switches import (
    flatten_recommendation_for_config_panel,
    save_recommendation_switches,
)
from jiuwenswarm.common.config_panel.cua_permission_guide import open_macos_cua_permission_guide
from jiuwenswarm.common.config_panel.external_cli_read import (
    EXTERNAL_CLI_AGENT_KEY_SUFFIXES,
    EXTERNAL_CLI_AGENT_KINDS,
    EXTERNAL_CLI_CUSTOM_AGENTS_KEY,
    _uploaded_cli_path,
    custom_agents_config_value,
    external_cli_agent_key,
    external_cli_agent_kinds,
    flatten_external_cli_agents_for_config_panel,
)
from jiuwenswarm.common.config_panel.models_handlers import (
    ConfigPanelBadRequest,
    build_models_defaults_from_frontend,
)
from jiuwenswarm.common.context_window import parse_positive_int
from jiuwenswarm.common.cua_config import cua_backend_settings, is_cua_agent_enabled
from jiuwenswarm.common.model_errors import ModelSelectionError
from jiuwenswarm.common.moa_config import (
    MOA_CONFIG_KEYS,
    build_moa_config_from_frontend,
    flatten_moa_for_config_panel,
    save_moa_config_from_frontend,
)
from jiuwenswarm.common.kv_cache_affinity_config import (
    ASCEND_AFFINITY_PROVIDER,
    normalize_affinity_request,
    parse_bool as parse_kvc_bool,
    get_affinity_status,
)
from jiuwenswarm.common.config_panel.memory_config import (
    MEMORY_FIELDS, flatten_memory_config, parse_memory_updates, save_memory_updates,
)
from jiuwenswarm.common.paths import get_env_file
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.common.external_providers import ExternalProviderUnregistered, provider
from jiuwenswarm.common.symphony_config import (
    DEFAULT_EVOLUTION_ENABLED,
    DEFAULT_SYMPHONY_ENABLED,
    resolve_symphony_enabled,
    resolve_symphony_evolution_enabled,
)

logger = logging.getLogger(__name__)


class ConfigPanelInternalError(RuntimeError):
    """config 域写盘/内部失败（HTTP 语义 500）。"""


# --------------------------------------------------------------------------- #
# 热更新 scope 常量与变更集（自 app_web_handlers 迁出）
# --------------------------------------------------------------------------- #
WEB_CONFIG_RELOAD_CHANNEL_ID = "web"
SEARCH_RELOAD_ENV_KEYS = {
    "BOCHA_API_KEY", "PERPLEXITY_API_KEY", "SERPER_API_KEY", "JINA_API_KEY",
    "FREE_SEARCH_DDG_ENABLED", "FREE_SEARCH_BING_ENABLED",
}
MODEL_RELOAD_ENV_KEYS = {
    "MODEL_PROVIDER",
    "MODEL_NAME",
    "API_BASE",
    "API_KEY",
}
MULTIMODAL_RELOAD_ENV_KEYS = {
    "VIDEO_PROVIDER",
    "VIDEO_MODEL_NAME",
    "VIDEO_API_BASE",
    "VIDEO_API_KEY",
    "VIDEO_ENDPOINT_PROFILE",
    "VIDEO_CONTEXT_WINDOW_TOKENS",
    "AUDIO_PROVIDER",
    "AUDIO_MODEL_NAME",
    "AUDIO_API_BASE",
    "AUDIO_API_KEY",
    "AUDIO_ENDPOINT_PROFILE",
    "AUDIO_CONTEXT_WINDOW_TOKENS",
    "VISION_PROVIDER",
    "VISION_MODEL_NAME",
    "VISION_API_BASE",
    "VISION_API_KEY",
    "VISION_ENDPOINT_PROFILE",
    "VISION_CONTEXT_WINDOW_TOKENS",
    "VISION_ENABLED",
    "AUDIO_ENABLED",
    "VIDEO_ENABLED",
    "VIDEO_GEN_ENABLED",
    "VIDEO_GEN_API_BASE",
    "VIDEO_GEN_API_KEY",
    "VIDEO_GEN_MODEL_NAME",
    "VIDEO_GEN_PROVIDER",
    "VIDEO_GEN_PROTOCOL",
    "VIDEO_GEN_CONTEXT_WINDOW_TOKENS",
    "VISUAL_GEN_ENABLED",
    "VISUAL_GEN_API_BASE",
    "VISUAL_GEN_API_KEY",
    "VISUAL_GEN_MODEL_NAME",
    "VISUAL_GEN_PROVIDER",
    "VISUAL_GEN_PROTOCOL",
    "VISUAL_GEN_CONTEXT_WINDOW_TOKENS",
    "MUSIC_GEN_ENABLED",
    "MUSIC_GEN_API_BASE",
    "MUSIC_GEN_API_KEY",
    "MUSIC_GEN_MODEL_NAME",
    "MUSIC_GEN_PROVIDER",
    "MUSIC_GEN_PROTOCOL",
}
ASR_ENV_KEYS = {
    "ASR_API_BASE",
    "ASR_API_KEY",
    "ASR_MODEL_NAME",
}


@dataclass(frozen=True)
class ConfigChangeSet:
    env_updates: dict[str, str]
    yaml_updated: list[str]
    force: bool = False

    @property
    def changed(self) -> bool:
        return self.force or bool(self.env_updates or self.yaml_updated)

    @property
    def updated_keys(self) -> set[str]:
        return set(self.env_updates.keys()) | set(self.yaml_updated)

    @property
    def reload_scopes(self) -> set[str]:
        scopes: set[str] = set()
        if MODEL_RELOAD_ENV_KEYS & set(self.env_updates):
            scopes.add("model")
        if MULTIMODAL_RELOAD_ENV_KEYS & set(self.env_updates):
            scopes.add("multimodal")
        if ASR_ENV_KEYS & set(self.env_updates):
            scopes.add("web_ui")
        if SEARCH_RELOAD_ENV_KEYS & set(self.env_updates):
            scopes.add("search")
        for key in self.yaml_updated:
            key_text = str(key)
            if key_text == "team_leader_goal_enabled":
                # New-team policy only: do not rebuild active runners.
                scopes.add("web_ui")
                continue
            if key_text in MOA_CONFIG_KEYS:
                # Refresh UI settings; execution adopts snapshots at the next turn.
                scopes.add("web_ui")
                continue
            if key_text in {"models.defaults"} or key_text.startswith("models."):
                scopes.add("model")
            elif key_text in {"modes.team", "agents", "team", *TEAM_DISPATCH_CONFIG_KEYS}:
                scopes.add("team")
            elif key_text.startswith("permissions"):
                scopes.add("permissions")
            elif key_text.startswith("symphony") or key_text.startswith("skill_retrieval"):
                scopes.add("agent_runtime")
            elif key_text == "trajectory_ui_diagnosis_enabled":
                # Diagnosis owns the trajectory data plane and diagnosis entry.
                scopes.update({"agent_runtime", "web_ui"})
            elif key_text == "memory_portal_enabled":
                scopes.add("web_ui")
            elif key_text in WEB_UI_YAML_KEYS or key_text == "rea_enabled" or key_text.startswith("a2ui_"):
                scopes.add("web_ui")
            else:
                scopes.add("agent_runtime")
        if self.force and not scopes and not (
            self.yaml_updated and not self.env_updates
            and set(self.yaml_updated) <= MOA_CONFIG_KEYS
        ):
            scopes.add("agent_runtime")
        return scopes

    @property
    def reload_options(self) -> dict[str, Any]:
        return {
            "target_channel_id": WEB_CONFIG_RELOAD_CHANNEL_ID,
            "reload_scopes": sorted(self.reload_scopes),
        }


@dataclass(frozen=True)
class ConfigApplyResult:
    env_updates: dict[str, str]
    yaml_updated: list[str]
    codex_dependency_install: dict[str, Any] | None = None
    external_cli_dependency_installs: dict[str, dict[str, Any]] | None = None
    canonical_config: dict[str, str] | None = None
    pending_permission_profile: str | None = None
    pending_permission_key: str | None = None
    cua_agent_just_enabled: bool = False


# .env 路径（调用方可 monkeypatch 本模块属性以隔离测试）
ENV_FILE = get_env_file()


def _config_revision() -> str:
    """Content digest of the persisted config files (config.yaml + .env)."""
    digest = hashlib.sha256()
    for path in (ENV_FILE.with_name("config.yaml"), ENV_FILE):
        digest.update(b"file:" + str(path).encode("utf-8") + b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(b"<missing>")
        digest.update(b"\0")
    return digest.hexdigest()


def _refuse_default_snapshot_overwrite(config_params: dict[str, Any]) -> None:
    """Reject a full-set of config keys that would blank credentials/endpoints.

    A client that never received ``config.get`` builds a payload from built-in
    defaults; saving it would overwrite every non-empty setting with "". Such
    a payload covers the whole known key set instead of a user edit.
    """
    mapped = set(CONFIG_SET_ENV_MAP)
    if not mapped or not mapped.issubset(config_params):
        return
    cleared: list[str] = []
    for key, env_key in CONFIG_SET_ENV_MAP.items():
        value = config_params.get(key)
        if value in (None, "") and (os.getenv(env_key) or "").strip():
            cleared.append(key)
    if cleared:
        raise ConfigPanelBadRequest(
            "refusing to overwrite existing configuration with default/empty values: "
            + ", ".join(sorted(cleared)[:8])
        )


# 判定一个模型条目是否"真的配置过"：这些键任一非空即算已配置。
_MODEL_IDENTITY_KEYS = frozenset({"model_name", "model_repo_id", "api_key", "api_base"})


def _entry_has_model_identity(entry: Any) -> bool:
    """条目内是否出现非空的模型标识字段（递归下探 ``model_client_config`` 等嵌套结构）。"""
    if isinstance(entry, dict):
        for key, value in entry.items():
            if key in _MODEL_IDENTITY_KEYS and isinstance(value, str) and value.strip():
                return True
            if isinstance(value, (dict, list)) and _entry_has_model_identity(value):
                return True
        return False
    if isinstance(entry, list):
        return any(_entry_has_model_identity(item) for item in entry)
    return False


def _has_configured_models(raw_config: Any) -> bool:
    """磁盘配置里是否真的存在已配置的模型条目。

    不能用 ``common.config.get_default_models`` 判断：该函数在既无
    ``models.defaults`` 又无 ``models.default`` 时会用环境变量构造一条占位
    条目（字段全空）并返回，未配置任何模型时返回值照样非空。这里只看
    ``config.yaml`` 里 ``models.defaults`` / ``models.default`` / ``models.agentos``
    是否含有非空标识字段的条目。
    """
    if not isinstance(raw_config, dict):
        return False
    models = raw_config.get("models")
    if not isinstance(models, dict):
        return False
    return any(_entry_has_model_identity(models.get(key)) for key in ("defaults", "default", "agentos"))


# --------------------------------------------------------------------------- #
# 配置键映射（前端 param 名 -> 环境变量名 / config.yaml 路径）
# --------------------------------------------------------------------------- #
# 配置信息：config.get 返回、config.set 可修改的键（前端 param 名 -> 环境变量名）
# default 模型 + video/audio/vision 多模型
CONFIG_SET_ENV_MAP = {
    # default 模型（主对话）
    "model_provider": "MODEL_PROVIDER",
    "model": "MODEL_NAME",
    "api_base": "API_BASE",
    "api_key": "API_KEY",
    "endpoint_profile": "ENDPOINT_PROFILE",
    # video 模型
    "video_api_base": "VIDEO_API_BASE",
    "video_api_key": "VIDEO_API_KEY",
    "video_model": "VIDEO_MODEL_NAME",
    "video_provider": "VIDEO_PROVIDER",
    "video_endpoint_profile": "VIDEO_ENDPOINT_PROFILE",
    "video_vendor_key": "VIDEO_VENDOR_KEY",
    "video_plan": "VIDEO_PLAN",
    "video_context_window_tokens": "VIDEO_CONTEXT_WINDOW_TOKENS",
    "video_enabled": "VIDEO_ENABLED",
    # video processing (generation) - dedicated slot, separate from the
    # video-understanding fields above.
    "video_gen_api_base": "VIDEO_GEN_API_BASE",
    "video_gen_api_key": "VIDEO_GEN_API_KEY",
    "video_gen_model": "VIDEO_GEN_MODEL_NAME",
    "video_gen_provider": "VIDEO_GEN_PROVIDER",
    "video_gen_protocol": "VIDEO_GEN_PROTOCOL",
    "video_gen_context_window_tokens": "VIDEO_GEN_CONTEXT_WINDOW_TOKENS",
    "video_gen_enabled": "VIDEO_GEN_ENABLED",
    # visual processing (image generation) - dedicated slot, independent of
    # both visual_question_answering's VISION_* slot and image_tools.py's
    # DashScope-only generate_image (IMAGE_GEN_* slot).
    "visual_gen_api_base": "VISUAL_GEN_API_BASE",
    "visual_gen_api_key": "VISUAL_GEN_API_KEY",
    "visual_gen_model": "VISUAL_GEN_MODEL_NAME",
    "visual_gen_provider": "VISUAL_GEN_PROVIDER",
    "visual_gen_protocol": "VISUAL_GEN_PROTOCOL",
    "visual_gen_context_window_tokens": "VISUAL_GEN_CONTEXT_WINDOW_TOKENS",
    "visual_gen_enabled": "VISUAL_GEN_ENABLED",
    # music generation - Design BGM slot.
    "music_gen_api_base": "MUSIC_GEN_API_BASE",
    "music_gen_api_key": "MUSIC_GEN_API_KEY",
    "music_gen_model": "MUSIC_GEN_MODEL_NAME",
    "music_gen_provider": "MUSIC_GEN_PROVIDER",
    "music_gen_protocol": "MUSIC_GEN_PROTOCOL",
    "music_gen_enabled": "MUSIC_GEN_ENABLED",
    # audio 模型
    "audio_api_base": "AUDIO_API_BASE",
    "audio_api_key": "AUDIO_API_KEY",
    "audio_model": "AUDIO_MODEL_NAME",
    "audio_provider": "AUDIO_PROVIDER",
    "audio_endpoint_profile": "AUDIO_ENDPOINT_PROFILE",
    "audio_vendor_key": "AUDIO_VENDOR_KEY",
    "audio_plan": "AUDIO_PLAN",
    "audio_context_window_tokens": "AUDIO_CONTEXT_WINDOW_TOKENS",
    "audio_enabled": "AUDIO_ENABLED",
    # vision 模型
    "vision_api_base": "VISION_API_BASE",
    "vision_api_key": "VISION_API_KEY",
    "vision_model": "VISION_MODEL_NAME",
    "vision_provider": "VISION_PROVIDER",
    "vision_endpoint_profile": "VISION_ENDPOINT_PROFILE",
    "vision_vendor_key": "VISION_VENDOR_KEY",
    "vision_plan": "VISION_PLAN",
    "vision_context_window_tokens": "VISION_CONTEXT_WINDOW_TOKENS",
    "vision_enabled": "VISION_ENABLED",
    # 其他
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
    "jev_openrouter_api_key": "OPENROUTER_API_KEY",
    "jev_typesafe_api_key": "TYPESAFE_API_KEY",
    "jev_custom_api_key": "JEV_CUSTOM_API_KEY",
    "github_token": "GITHUB_TOKEN",
    "teamskills_market_url": "TEAM_SKILLS_HUB_BASE_URL",
    "teamskills_user_token": "TEAM_SKILLS_HUB_USER_TOKEN",
    "teamskills_system_token": "TEAM_SKILLS_HUB_SYSTEM_TOKEN",
    "teamskills_allowed_download_hosts": "TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS",
    "free_search_ddg_enabled": "FREE_SEARCH_DDG_ENABLED",
    "free_search_bing_enabled": "FREE_SEARCH_BING_ENABLED",
    "free_search_proxy_url": "FREE_SEARCH_PROXY_URL",
    # General ASR used by regular task chat. JoyAI keeps its VOICE_ASR_* settings.
    "asr_api_base": "ASR_API_BASE",
    "asr_api_key": "ASR_API_KEY",
    "asr_model": "ASR_MODEL_NAME",
    # agents
    "skills": "SKILLS",
    "max_iterations": "MAX_ITERATIONS",
    "completion_timeout": "COMPLETION_TIMEOUT",
    # team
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
# 配置项键名列表，用于日志等说明
CONFIG_KEYS = tuple(CONFIG_SET_ENV_MAP.keys())

# 来自 config.yaml 的配置项（前端 param 名 -> config.yaml 路径）
CONFIG_YAML_KEYS = frozenset({
    "context_engine_enabled",
    "kv_cache_affinity_enabled",
    "permissions_enabled",
    "memory_forbidden_enabled",
    "memory_forbidden_description",
    "a2ui_enabled",
    "rea_enabled",
    "rsi_enabled",
    "cua_agent_enabled",
    "trajectory_ui_diagnosis_enabled",
    "task_full_duplex_enabled",
    "team_message_delivery_enabled",
    "team_organization_ui_enabled",
    "comfyui_workflow_enabled",
    "acp_session_sidebar_enabled",
    *TEAM_SESSION_CONTROL_DEFAULTS,
    "task_asr_enabled",
    "topic_recommendation_enabled",
    "prompt_suggestion_enabled",
    "swarmflow_enabled",
    "swarmflow_budget",
    "team_scheduled_dispatch_enabled",
    "team_task_verification_enabled",
    "team_member_messaging_enabled",
    "team_member_subtasks_enabled",
    "team_code_todo_reminder_disabled",
    "team_leader_goal_enabled",
    "external_cli_agent_claude_enabled",
    "external_cli_agent_claude_use_builtin",
    "external_cli_agent_claude_cli_path",
    "external_cli_agent_claude_path_histories",
    "external_cli_agent_codex_enabled",
    "external_cli_agent_codex_use_builtin",
    "external_cli_agent_codex_cli_path",
    "external_cli_agent_codex_path_histories",
    "setup_guide_enabled",
    "skill_evolution",
    "ttse_enabled",
    "enable_free_models",
    "progressive_tool_optimize",
})
# Scheduled dispatch settings require a team reload.
TEAM_DISPATCH_CONFIG_KEYS = frozenset({
    "team_scheduled_dispatch_enabled",
    "team_task_verification_enabled",
    "team_member_messaging_enabled",
    "team_member_subtasks_enabled",
    "team_message_delivery_enabled",
    "team_code_todo_reminder_disabled",
    "team_leader_goal_enabled",
})
# Settings toggles that only change YAML; AgentServer reads the file next turn.
RECOMMENDATION_UI_CONFIG_KEYS = frozenset({
    "topic_recommendation_enabled",
    "prompt_suggestion_enabled",
})
WEB_UI_YAML_KEYS = frozenset({
    "acp_session_sidebar_enabled",
    "task_full_duplex_enabled",
    "team_organization_ui_enabled",
    "comfyui_workflow_enabled",
    *TEAM_SESSION_CONTROL_DEFAULTS,
    "setup_guide_enabled",
    "design_generation_video_gen",
    "design_generation_visual_gen",
    *RECOMMENDATION_UI_CONFIG_KEYS,
})
# Scopes that must reach AgentServer before config.save_all returns.
AGENT_RELOAD_SCOPES = frozenset({
    "model",
    "multimodal",
    "search",
    "team",
    "permissions",
    "agent_runtime",
})


def needs_agent_reload(scopes: set[str] | None) -> bool:
    """True when this save must wait for AgentServer to apply it."""

    if not scopes:
        return True
    return bool(scopes & AGENT_RELOAD_SCOPES)


EXTERNAL_CLI_AGENT_CONFIG_KEYS = frozenset({
    "external_cli_agent_claude_enabled",
    "external_cli_agent_claude_use_builtin",
    "external_cli_agent_claude_cli_path",
    "external_cli_agent_claude_path_histories",
    "external_cli_agent_codex_enabled",
    "external_cli_agent_codex_use_builtin",
    "external_cli_agent_codex_cli_path",
    "external_cli_agent_codex_path_histories",
})
DEFAULT_EXTERNAL_CLI_PUBLISH_HOST = "127.0.0.1"
DEFAULT_EXTERNAL_CLI_PUBLISH_PORT = "19000"
EXTERNAL_CLI_PUBLISH_PATH = "/ws"
UNSUPPORTED_WINDOWS_CLI_SUFFIXES = {".bat", ".cmd", ".ps1"}
PERMISSIONS_PROFILES = frozenset({"default", "automatic", "full_access"})


SYMPHONY_CONFIG_SPECS: dict[str, tuple[tuple[str, ...], str, Any]] = {
    "symphony_enabled": (("orchestration", "enabled"), "bool", DEFAULT_SYMPHONY_ENABLED),
    "symphony_evolution_enabled": (
        ("orchestration", "experience", "enabled"),
        "bool",
        DEFAULT_EVOLUTION_ENABLED,
    ),
}
SYMPHONY_CONFIG_KEYS = tuple(SYMPHONY_CONFIG_SPECS.keys())
SKILL_RETRIEVAL_CONFIG_SPECS: dict[str, tuple[tuple[str, ...], str, Any]] = {
    "skill_retrieval_enabled": (("enabled",), "bool", False),
    "skill_retrieval_max_results": (("output", "max_results"), "int", 10),
    "skill_retrieval_max_output_chars": (
        ("output", "max_chars"),
        "output_chars",
        12000,
    ),
    "skill_retrieval_max_list_entries": (
        ("output", "max_list_entries"),
        "int",
        40,
    ),
    "skill_retrieval_incremental_notice_max_chars": (
        ("output", "incremental_notice_max_chars"),
        "int",
        4000,
    ),
}
SKILL_RETRIEVAL_CONFIG_KEYS = tuple(SKILL_RETRIEVAL_CONFIG_SPECS.keys())


# --------------------------------------------------------------------------- #
# config panel 取值/扁平化工具（config.get 与 config.set 共用）
# --------------------------------------------------------------------------- #
def coerce_config_panel_value(value: Any, value_type: str, default: Any) -> Any:
    if value_type == "bool":
        return str(value).strip().lower() in ("true", "1", "yes", "on", "enabled")
    if value_type == "int":
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return default
    if value_type == "non_negative_int":
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return default
    if value_type == "raw_int":
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
    if value_type == "float":
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return default
    if value_type == "ratio":
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return default
        return parsed if 0.0 < parsed <= 1.0 else default
    if value_type == "output_chars":
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("max_output_chars must be an integer from 512 to 48000") from exc
        if not 512 <= parsed <= 48_000:
            raise ValueError("max_output_chars must be from 512 to 48000")
        return parsed
    return str(value if value is not None else default)


def set_nested_config_value(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    current = target
    for segment in path[:-1]:
        child = current.get(segment)
        if not isinstance(child, dict):
            child = {}
            current[segment] = child
        current = child
    current[path[-1]] = value


def get_nested_config_value(source: dict[str, Any], path: tuple[str, ...], default: Any) -> Any:
    current: Any = source
    for segment in path:
        if not isinstance(current, dict) or segment not in current:
            return default
        current = current.get(segment)
    return default if current is None else current


def flatten_symphony_for_config_panel(raw: dict[str, Any]) -> dict[str, str]:
    symphony = raw.get("symphony") if isinstance(raw.get("symphony"), dict) else {}
    flat: dict[str, str] = {}
    for key, (path, value_type, default) in SYMPHONY_CONFIG_SPECS.items():
        value = get_nested_config_value(symphony, path, default)
        if value_type == "bool":
            if key == "symphony_enabled":
                value = resolve_symphony_enabled(value)
            elif key == "symphony_evolution_enabled":
                value = resolve_symphony_evolution_enabled(value)
            flat[key] = "true" if bool(value) else "false"
        else:
            flat[key] = str(value)
    flat.update(flatten_skill_retrieval_for_config_panel(raw))
    return flat


def flatten_skill_retrieval_for_config_panel(raw: dict[str, Any]) -> dict[str, str]:
    symphony = raw.get("symphony") if isinstance(raw.get("symphony"), dict) else {}
    section = symphony.get("retrieval") if isinstance(symphony.get("retrieval"), dict) else {}
    flat: dict[str, str] = {}
    for key, (path, value_type, default) in SKILL_RETRIEVAL_CONFIG_SPECS.items():
        value = get_nested_config_value(section, path, default)
        if value_type == "bool":
            flat[key] = "true" if parse_config_switch_bool(value, key=key) else "false"
        else:
            flat[key] = str(value)
    return flat


def flatten_swarmflow_for_config_panel(raw: dict[str, Any]) -> dict[str, str]:
    enabled = get_nested_config_value(
        raw,
        SWARMFLOW_ENABLED_CONFIG_PATH,
        DEFAULT_SWARMFLOW_ENABLED,
    )
    budget = get_nested_config_value(raw, SWARMFLOW_BUDGET_CONFIG_PATH, None)
    flat = {
        "swarmflow_enabled": "true"
        if parse_config_switch_bool(enabled, key="swarmflow_enabled")
        else "false"
    }
    if budget is not None:
        flat["swarmflow_budget"] = str(budget)
    worktree_enabled = get_nested_config_value(
        raw,
        SWARMFLOW_WORKTREE_CONFIG_PATH,
        DEFAULT_SWARMFLOW_WORKTREE_ENABLED,
    )
    flat["swarmflow_worktree"] = (
        "true" if parse_config_switch_bool(worktree_enabled, key="swarmflow_worktree") else "false"
    )
    return flat


def flatten_team_dispatch_for_config_panel(raw: dict[str, Any]) -> dict[str, str]:
    from jiuwenswarm.common.team_leader_harness import configured_leader_harness

    dispatch_mode = get_nested_config_value(raw, TEAM_DISPATCH_MODE_CONFIG_PATH, DEFAULT_TEAM_DISPATCH_MODE)
    verification = get_nested_config_value(
        raw,
        TEAM_TASK_VERIFICATION_CONFIG_PATH,
        DEFAULT_TEAM_TASK_VERIFICATION_ENABLED,
    )
    member_messaging = get_nested_config_value(
        raw,
        TEAM_MEMBER_MESSAGING_CONFIG_PATH,
        DEFAULT_TEAM_MEMBER_MESSAGING_ENABLED,
    )
    subtask_depth = get_nested_config_value(raw, TEAM_MEMBER_SUBTASK_DEPTH_CONFIG_PATH, 0)
    team = get_nested_config_value(raw, ("modes", "team", "jiuwen_team"), {})
    return {
        "team_leader_goal_enabled": "true" if leader_goal_enabled(team) else "false",
        "team_scheduled_dispatch_enabled": "true" if str(dispatch_mode).strip() == "scheduled" else "false",
        "team_task_verification_enabled": "true" if parse_config_switch_bool(verification) else "false",
        "team_member_messaging_enabled": "true" if parse_config_switch_bool(member_messaging) else "false",
        # The depth doubles as the switch (core F_128): on means any depth > 0.
        "team_member_subtasks_enabled": "true" if coerce_subtask_depth(subtask_depth) > 0 else "false",
        "team_code_todo_reminder_disabled": "true" if get_team_code_todo_reminder_disabled(raw) else "false",
        # Read-only default for the chat page's leader harness selector; the
        # selection itself is per session and never written back here.
        "team_leader_harness": configured_leader_harness(raw),
    }


def custom_external_cli_config_keys() -> tuple[str, ...]:
    """Return the settings keys of the installed custom agents."""
    from jiuwenswarm.common.custom_agent_runtime import custom_agent_names

    return tuple(
        external_cli_agent_key(cli_agent, suffix)
        for cli_agent in custom_agent_names()
        for suffix in EXTERNAL_CLI_AGENT_KEY_SUFFIXES
    )


def is_external_cli_agent_config_key(key: str) -> bool:
    """Return whether ``key`` is a settings key of a built-in or custom agent."""
    return key in EXTERNAL_CLI_AGENT_CONFIG_KEYS or key in custom_external_cli_config_keys()


def parse_config_switch_bool(value: Any, *, key: str = "") -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    logger.warning(
        "Unrecognized boolean value for %s: %r; falling back to false",
        key or "config option",
        value,
    )
    return False


def flatten_modes_team_for_config_panel(raw: dict[str, Any]) -> dict[str, str]:
    """Return the legacy flat fields consumed by the web config panel."""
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
        if not agent_key:
            return ""
        if isinstance(spec, dict) and agent_key not in agent_specs:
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
        team_prefix = f"team_{team_idx}_"
        flat[f"{team_prefix}name"] = str(team_spec.get("team_name") or team_name or "")
        flat[f"{team_prefix}lifecycle"] = str(team_spec.get("lifecycle") or "")
        flat[f"{team_prefix}teammate_mode"] = str(team_spec.get("teammate_mode") or "")
        flat[f"{team_prefix}spawn_mode"] = str(team_spec.get("spawn_mode") or "")
        flat[f"{team_prefix}enable_permissions"] = (
            "true"
            if parse_config_switch_bool(
                team_spec.get("enable_permissions", False),
                key=f"{team_prefix}enable_permissions",
            )
            else "false"
        )
        external_cli_agents = team_spec.get("external_cli_agents")
        flat[f"{team_prefix}external_cli_agents"] = (
            json.dumps(external_cli_agents, ensure_ascii=False)
            if isinstance(external_cli_agents, list)
            else ""
        )

        agents = team_spec.get("agents")
        if not isinstance(agents, dict):
            agents = {}

        leader = team_spec.get("leader")
        if isinstance(leader, dict):
            for key in ("member_name", "display_name", "persona"):
                flat[f"{team_prefix}leader_{key}"] = str(leader.get(key) or "")
        leader_key = str(leader.get("agent_key") or "") if isinstance(leader, dict) else ""
        if not leader_key:
            leader_key = f"{team_name}_leader"
        flat[f"{team_prefix}leader_agent_key"] = add_agent(leader_key, agents.get("leader"))

        teammate_spec = agents.get("teammate")
        if isinstance(teammate_spec, dict):
            teammate = team_spec.get("teammate")
            teammate_key = str(teammate.get("agent_key") or "") if isinstance(teammate, dict) else ""
            if not teammate_key:
                teammate_key = f"{team_name}_teammate"
            flat[f"{team_prefix}teammate_agent_key"] = add_agent(teammate_key, teammate_spec)
        else:
            flat[f"{team_prefix}teammate_agent_key"] = ""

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
                members_out.append({
                    "member_name": member_name,
                    "display_name": str(member.get("display_name") or ""),
                    "persona": str(member.get("persona") or ""),
                    "prompt_hint": str(member.get("prompt_hint") or ""),
                    "agent_key": agent_key,
                })
        flat[f"{team_prefix}predefined_members"] = json.dumps(members_out, ensure_ascii=False)

    for agent_idx, (agent_key, spec) in enumerate(agent_specs.items()):
        if agent_idx >= 10:
            break
        flat[f"agent_name_{agent_idx}"] = agent_key
        flat[f"agent_model_{agent_idx}"] = model_name_from_spec(spec)
        skills = spec.get("skills")
        flat[f"agent_skills_{agent_idx}"] = ",".join(str(item) for item in skills) if isinstance(skills, list) else ""
        flat[f"agent_max_iterations_{agent_idx}"] = str(spec.get("max_iterations") or 200)
        flat[f"agent_completion_timeout_{agent_idx}"] = str(spec.get("completion_timeout") or 600)

    return flat


# --------------------------------------------------------------------------- #
# 外部 CLI 探测（纯函数，subprocess 版本探测）
# --------------------------------------------------------------------------- #
def parse_version_tuple(version: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def external_cli_reference_version(cli_agent: str) -> str:
    if cli_agent == "claude":
        try:
            from claude_agent_sdk._cli_version import __cli_version__

            return str(__cli_version__)
        except Exception:
            return ""
    if cli_agent == "codex":
        try:
            return importlib.metadata.version("openai-codex")
        except importlib.metadata.PackageNotFoundError:
            return ""
    return ""


def external_cli_managed_cli_path(cli_agent: str) -> str:
    """返回内置（托管安装）CLI 可执行文件路径；不可用时返回空串。

    与 external_cli_runtime._validate_staged_runtime 的布局保持一致：
    claude -> claude_agent_sdk/_bundled/claude(.exe)
    codex  -> codex_cli_bin/bin/codex(.exe)
    通过 importlib 定位 site-packages（冻结与非冻结环境均适用）。
    """
    relative = {
        "claude": (
            "claude_agent_sdk",
            "_bundled",
            "claude.exe" if os.name == "nt" else "claude",
        ),
        "codex": (
            "codex_cli_bin",
            "bin",
            "codex.exe" if os.name == "nt" else "codex",
        ),
    }.get(cli_agent)
    if relative is None:
        return ""
    try:
        spec = importlib.util.find_spec(relative[0])
    except Exception:  # noqa: BLE001
        return ""
    if spec is None or not spec.origin:
        return ""
    package_dir = Path(spec.origin).resolve().parent
    candidate = package_dir.joinpath(*relative[1:])
    return str(candidate) if candidate.is_file() else ""


def _resolve_windows_cli_executable_from_path(cli_agent: str) -> str:
    """PATH lookup restricted to real executables.

    npm-style global installs drop `claude`, `claude.cmd` and `claude.ps1`
    side by side; the PATHEXT-driven `shutil.which` resolves the script shim,
    which the detector rejects as unsupported and the path dropdown would
    then offer as a dead entry (#5678). Only an `.exe` is launchable through
    CreateProcess, so scan PATH for that instead. Windows-only: other
    platforms have no `.exe` and their `shutil.which` never resolves the
    script shims.
    """
    if not is_windows_platform():
        return ""
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry.strip():
            continue
        candidate = Path(entry) / f"{cli_agent}.exe"
        if candidate.is_file():
            return str(candidate)
    return ""


def resolve_external_cli_path(cli_agent: str, cli_path: str = "") -> tuple[str, str, str]:
    from jiuwenswarm.common.windows_cli_paths import resolve_preserved_cli_path

    requested = resolve_preserved_cli_path(cli_path.strip())
    if requested:
        resolved = shutil.which(requested)
        if resolved:
            return resolved, "", ""
        candidate = Path(requested).expanduser()
        if candidate.is_file():
            return str(candidate), "", ""
        if candidate.is_dir():
            return "", f"{requested} is a directory", "directory"
        return "", f"{requested} not found", "not_found"

    resolved = shutil.which(cli_agent)
    if resolved and is_windows_platform() and Path(resolved).suffix.lower() in UNSUPPORTED_WINDOWS_CLI_SUFFIXES:
        # The PATHEXT lookup hit a script shim (.cmd/.bat/.ps1) that this
        # detector cannot run; prefer a real executable from the same PATH so
        # the UI does not offer the shim as a dead path option (#5678).
        resolved = _resolve_windows_cli_executable_from_path(cli_agent)
        if not resolved:
            # npm-style installs often ship only the shim without a native
            # .exe; report the known windows-script situation instead of a
            # misleading "not found" so the UI can show the accurate
            # unsupported-shim message (#5678).
            return "", "windows_script", "windows_script"
    if resolved:
        return resolved, "", ""
    return "", f"{cli_agent} not found in PATH", "not_found"


def is_windows_platform() -> bool:
    return os.name == "nt"


def run_external_cli_version_command(cli_agent: str, resolved_path: str) -> tuple[str, str]:
    commands = [["-v"]] if cli_agent == "claude" else [["--version"], ["-V"]]
    errors: list[str] = []
    for args in commands:
        try:
            process = subprocess.run(
                [resolved_path, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                shell=False,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            continue
        output = "\n".join(part for part in (process.stdout, process.stderr) if part).strip()
        if process.returncode == 0:
            return output, ""
        errors.append(output or f"exit code {process.returncode}")
    # Both flag variants usually fail with the same message (e.g. WinError 193
    # for a non-executable path); show it once instead of repeating it.
    unique_errors = list(dict.fromkeys(errors))
    return "", "; ".join(unique_errors)


def detect_external_cli_agent(
    cli_agent: str, cli_path: str = "", use_builtin: bool = False
) -> dict[str, Any]:
    normalized_agent = cli_agent.strip().lower()
    # 每次探测都携带内置（托管安装）CLI 路径：配置本地可执行文件后探测结果与
    # PATH 扫描都不再指向内置路径，前端路径下拉框需要它作为常驻选项，
    # 否则内置路径会从下拉框消失且会被历史清理剪掉（#6647）。
    builtin_path = external_cli_managed_cli_path(normalized_agent)
    if normalized_agent not in EXTERNAL_CLI_AGENT_KINDS and normalized_agent in external_cli_agent_kinds():
        result = _detect_custom_agent_cli(normalized_agent, cli_path)
    elif normalized_agent not in EXTERNAL_CLI_AGENT_KINDS:
        result = {
            "cli_agent": normalized_agent,
            "status": "unavailable",
            "path": "",
            "version": "",
            "reference_version": "",
            "message": f"unsupported cli_agent: {cli_agent}",
        }
    else:
        result = _detect_cli_at(normalized_agent, cli_path, use_builtin)
    result["builtin_path"] = builtin_path
    return result


def _detect_custom_agent_cli(cli_agent: str, cli_path: str) -> dict[str, Any]:
    """Detect the CLI a custom agent will run.

    An explicit path is checked like Claude's and Codex's. Without one the
    agent runs its uploaded CLI when there is one; otherwise the provider
    package picks its CLI itself, which cannot be checked from here.
    """
    requested = cli_path.strip() or _uploaded_cli_path(cli_agent)
    if requested:
        return _detect_cli_at(cli_agent, requested, False)
    return {
        "cli_agent": cli_agent,
        "status": "ok",
        "path": "",
        "version": "",
        "reference_version": "",
        "reason": "provider_managed",
        "message": "",
    }


def _detect_cli_at(normalized_agent: str, cli_path: str, use_builtin: bool = False) -> dict[str, Any]:
    # 内置 agent（claude/codex）的所有探测统一以"内置 SDK 是否可用"为前提
    # （集群模式拉成员依赖 SDK，PATH 上的裸 CLI 不算数——!10678 讨论）：
    # runtime 清单 required_modules 全部可导入 + reference_version 非空，
    # 任一不满足即 missing（卡片出"一键安装"入口）——显式配置的自定义路径
    # 同样受此门控，SDK 缺失时自定义 CLI 单独存在并不能让成员被拉起。
    # SDK 就绪后再按路径来源判 CLI：显式路径 → 校验该路径；无显式路径 →
    # 内置托管 CLI 文件存在。
    # 自定义（上传）agent 不在 runtime 清单里，missing_external_cli_sdk_modules
    # 会对它们抛 ValueError、reference_version 也恒为空——门控只对清单覆盖
    # 的内置 agent 生效，自定义 agent 的可用性由上传 CLI 自身的探测校验
    # （!10678 第二轮检视）。
    reference_version = external_cli_reference_version(normalized_agent)
    if normalized_agent in EXTERNAL_CLI_AGENT_KINDS:
        try:
            missing_modules = missing_external_cli_sdk_modules(normalized_agent)
        except RuntimeError as exc:
            # 清单缺失/损坏/schema 不符是环境级错误，与 _verify_installed_runtime
            # 的验收失败同语义：按"内置 SDK 未就绪"降级为 missing（卡片出
            # 一键安装入口），不让清单错误穿透到探测/保存接口——保存管线只把
            # ValueError 转 BadRequest，RuntimeError 会变成 500（!10678 检视）。
            return {
                "cli_agent": normalized_agent,
                "status": "missing",
                "path": "",
                "version": "",
                "reference_version": reference_version,
                "reason": "builtin_not_installed",
                "message": f"{normalized_agent} builtin sdk not installed: manifest unavailable: {exc}",
            }
        if missing_modules or not reference_version:
            return {
                "cli_agent": normalized_agent,
                "status": "missing",
                "path": "",
                "version": "",
                "reference_version": reference_version,
                "reason": "builtin_not_installed",
                "message": f"{normalized_agent} builtin sdk not installed"
                + (
                    f": missing modules {', '.join(missing_modules)}"
                    if missing_modules
                    else "; reference version unavailable"
                ),
            }
    effective_cli_path = cli_path.strip()
    if normalized_agent in EXTERNAL_CLI_AGENT_KINDS and not effective_cli_path:
        managed = external_cli_managed_cli_path(normalized_agent)
        if not managed:
            return {
                "cli_agent": normalized_agent,
                "status": "missing",
                "path": "",
                "version": "",
                "reference_version": reference_version,
                "reason": "builtin_not_installed",
                "message": f"{normalized_agent} builtin managed cli missing",
            }
        effective_cli_path = managed
    resolved_path, path_error, path_reason = resolve_external_cli_path(
        normalized_agent, effective_cli_path
    )
    if not resolved_path:
        return {
            "cli_agent": normalized_agent,
            "status": "unsupported" if path_reason in ("directory", "windows_script") else "missing",
            "path": "",
            "version": "",
            "reference_version": reference_version,
            "reason": path_reason,
            "message": path_error,
        }

    suffix = Path(resolved_path).suffix.lower()
    if is_windows_platform() and suffix in UNSUPPORTED_WINDOWS_CLI_SUFFIXES:
        return {
            "cli_agent": normalized_agent,
            "status": "unsupported",
            "path": resolved_path,
            "version": "",
            "reference_version": reference_version,
            "reason": "windows_script",
            "suffix": suffix,
            "message": "windows_script",
        }

    version_output, version_error = run_external_cli_version_command(normalized_agent, resolved_path)
    version_match = re.search(r"(\d+\.\d+\.\d+)", version_output)
    version = version_match.group(1) if version_match else ""
    if not version_output:
        return {
            "cli_agent": normalized_agent,
            "status": "unavailable",
            "path": resolved_path,
            "version": "",
            "reference_version": reference_version,
            "message": version_error or "version command failed",
        }

    identity_patterns = {
        "claude": r"\bClaude Code\b",
        "codex": r"\bcodex(?:-cli)?\s+\d",
    }
    identity_pattern = identity_patterns.get(normalized_agent)
    if identity_pattern and not re.search(identity_pattern, version_output, re.IGNORECASE):
        return {
            "cli_agent": normalized_agent,
            "status": "unavailable",
            "path": resolved_path,
            "version": version,
            "reference_version": reference_version,
            "message": f"version output does not identify the selected program as {normalized_agent}",
        }

    status = "ok"
    message = ""
    version_tuple = parse_version_tuple(version)
    reference_tuple = parse_version_tuple(reference_version)
    has_detected_version = bool(version)
    has_reference_version = bool(reference_version)
    has_parsed_versions = version_tuple is not None and reference_tuple is not None
    has_comparable_versions = has_detected_version and has_reference_version and has_parsed_versions
    if has_comparable_versions:
        if version_tuple < reference_tuple:
            status = "warning"
            message = f"version {version} may be incompatible with expected version {reference_version}"
    elif not version:
        status = "warning"
        message = "version output could not be parsed"

    return {
        "cli_agent": normalized_agent,
        "status": status,
        "path": resolved_path,
        "version": version,
        "reference_version": reference_version,
        "message": message,
    }


# --------------------------------------------------------------------------- #
# config.set 写盘管线
# --------------------------------------------------------------------------- #
def build_symphony_config_update(params: dict[str, Any]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for key, (path, value_type, default) in SYMPHONY_CONFIG_SPECS.items():
        if key not in params:
            continue
        value = coerce_config_panel_value(params[key], value_type, default)
        set_nested_config_value(updates, path, value)
    return updates


def build_skill_retrieval_config_update(params: dict[str, Any]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for key, (path, value_type, default) in SKILL_RETRIEVAL_CONFIG_SPECS.items():
        if key not in params:
            continue
        value = coerce_config_panel_value(params[key], value_type, default)
        set_nested_config_value(updates, path, value)
    return updates


def team_payload_requests_codex(params: dict[str, Any]) -> bool:
    teams_raw = params.get("team")
    if not isinstance(teams_raw, list):
        return False
    for team_item in teams_raw:
        if not isinstance(team_item, dict):
            continue
        external_cli_agents = team_item.get("external_cli_agents")
        if not isinstance(external_cli_agents, list):
            continue
        for item in external_cli_agents:
            if item == "codex":
                return True
            if isinstance(item, dict) and item.get("cli_agent") == "codex":
                return True
    return False


def team_item_requests_codex(team_item: dict[str, Any]) -> bool:
    external_cli_agents = team_item.get("external_cli_agents")
    if not isinstance(external_cli_agents, list):
        return False
    for item in external_cli_agents:
        if item == "codex":
            return True
        if isinstance(item, dict) and item.get("cli_agent") == "codex":
            return True
    return False


def inject_external_cli_publish_url(params: dict[str, Any]) -> dict[str, Any]:
    teams_raw = params.get("team")
    if not isinstance(teams_raw, list):
        return params

    publish_url = build_external_cli_publish_url()
    teams: list[Any] = []
    changed = False
    for team_item in teams_raw:
        if isinstance(team_item, dict) and team_item_requests_codex(team_item):
            item = dict(team_item)
            item["external_cli_publish_url"] = publish_url
            teams.append(item)
            changed = True
        else:
            teams.append(team_item)

    if not changed:
        return params
    return {**params, "team": teams}


def external_cli_agent_effective_state(
    cli_agent: str,
    current: dict[str, str],
    params: dict[str, Any],
) -> tuple[bool, bool, str]:
    enabled_key = external_cli_agent_key(cli_agent, "enabled")
    use_builtin_key = external_cli_agent_key(cli_agent, "use_builtin")
    cli_path_key = external_cli_agent_key(cli_agent, "cli_path")
    enabled = parse_config_switch_bool(params.get(enabled_key, current[enabled_key]))
    use_builtin = parse_config_switch_bool(params.get(use_builtin_key, current[use_builtin_key]))
    if use_builtin:
        return enabled, True, ""
    return enabled, False, str(params.get(cli_path_key, current[cli_path_key]) or "").strip()


def external_cli_agents_from_switches(raw: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    """Rebuild the persisted external CLI agent list from switch params.

    Only agents whose config keys are present in this save's params are
    re-validated (path detection) and rebuilt; untouched agents keep their
    persisted entries verbatim, so saving one card never re-detects, rewrites,
    or blocks on the other agent.
    """
    current = flatten_external_cli_agents_for_config_panel(raw)
    persisted = get_nested_config_value(raw, EXTERNAL_CLI_AGENTS_CONFIG_PATH, [])
    untouched_entries: dict[str, dict[str, Any]] = {}
    if isinstance(persisted, list):
        for item in persisted:
            if isinstance(item, dict):
                cli_agent = str(item.get("cli_agent") or "").strip()
                if cli_agent:
                    untouched_entries[cli_agent] = item
            elif isinstance(item, str) and item.strip():
                untouched_entries[item.strip()] = {"cli_agent": item.strip()}
    agents: list[dict[str, Any]] = []
    for cli_agent in external_cli_agent_kinds():
        # A save that only rewrites path histories must not rebuild the
        # entry, so a cleanup write never re-detects a stale cli_path.
        touched_keys = [
            key
            for key in params
            if key.startswith(f"external_cli_agent_{cli_agent}_") and not key.endswith("_path_histories")
        ]
        if not touched_keys:
            untouched = untouched_entries.get(cli_agent)
            if untouched is not None:
                agents.append(dict(untouched))
            continue
        enabled, use_builtin, requested_path = external_cli_agent_effective_state(cli_agent, current, params)
        if not enabled:
            continue
        entry: dict[str, Any] = {"cli_agent": cli_agent}
        uploaded_cli_path = _uploaded_cli_path(cli_agent)
        if use_builtin and uploaded_cli_path:
            entry["cli_path"] = uploaded_cli_path
        elif not use_builtin:
            detection = detect_external_cli_agent(cli_agent, requested_path)
            if detection["status"] not in {"ok", "warning"}:
                raise ValueError(
                    f"{cli_agent} cli_path is not available: {detection.get('message') or detection.get('status')}"
                )
            entry["cli_path"] = str(detection.get("path") or "").strip()
        agents.append(entry)
    return agents


def external_cli_path_histories_from_switches(raw: dict[str, Any], params: dict[str, Any]) -> dict[str, list[str]]:
    """Merge persisted CLI path histories with this save's history params.

    Args:
        raw: The pre-save config snapshot.
        params: The flattened settings params of this save.

    Returns:
        ``cli_agent`` to its merged history paths. Kinds whose history key is
        absent from ``params`` keep their persisted history verbatim. When a
        save switches an agent from one external path to another, the
        previously effective path is appended so switching never loses it;
        the currently effective path stays out of the history because it is
        always the dropdown's first option.
    """
    current = flatten_external_cli_agents_for_config_panel(raw)
    merged: dict[str, list[str]] = {}
    for cli_agent in external_cli_agent_kinds():
        history_key = external_cli_agent_key(cli_agent, "path_histories")
        source = params.get(history_key, current.get(history_key, "[]"))
        history: list[str] = []
        try:
            parsed = json.loads(str(source or "[]"))
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            history = [str(path) for path in parsed if str(path or "").strip()]
        cli_path_key = external_cli_agent_key(cli_agent, "cli_path")
        if cli_path_key in params:
            old_path = str(current.get(cli_path_key, "") or "").strip()
            _, _, new_path = external_cli_agent_effective_state(cli_agent, current, params)
            # Switching to the built-in CLI reports an empty new path; the
            # replaced custom path must still land in the history. An entry
            # that is already recorded moves to the tail instead of staying
            # put: the list is chronological (newest last) and the frontend
            # restore probes the tail first, so re-selecting an old address
            # must refresh its position or the restart restore picks a stale
            # entry (#6753).
            if old_path and old_path != new_path:
                history = [*[path for path in history if path != old_path], old_path]
        if history:
            merged[cli_agent] = history
    return merged


def external_cli_disabled_modes_from_switches(
    raw: dict[str, Any],
    current: dict[str, str],
    params: dict[str, Any],
    agents: list[dict[str, Any]],
) -> dict[str, bool]:
    """Merge the preserved builtin intent of disabled agents for this save.

    Disabled agents keep no ``external_cli_agents`` entry, so their
    ``use_builtin`` choice must be recorded when a save disables one and
    dropped when it comes back; otherwise re-enabling after a reload falls
    back to the path history's local CLI instead of the built-in CLI (#6753).
    Only builtin disables are recorded — a custom-path disable is already
    recoverable through the path history.
    """
    persisted: Any = raw
    for segment in EXTERNAL_CLI_DISABLED_MODES_CONFIG_PATH:
        persisted = persisted.get(segment) if isinstance(persisted, dict) else None
    merged: dict[str, bool] = {}
    supported = set(external_cli_agent_kinds())
    if isinstance(persisted, dict):
        for name, flag in persisted.items():
            # flag 归一：手编 yaml 的字符串 "false" 不得按 truthy 当作内置意图
            # 继承；已卸载/不再支持的 agent 的死键顺手剔除（#6753 检视）。
            if isinstance(name, str) and name.strip() in supported and parse_config_switch_bool(flag):
                merged[name.strip()] = True
    now_enabled = {
        str(item.get("cli_agent") or "").strip()
        for item in agents
        if isinstance(item, dict) and str(item.get("cli_agent") or "").strip()
    }
    for name in now_enabled:
        merged.pop(name, None)
    for cli_agent in external_cli_agent_kinds():
        if cli_agent in now_enabled:
            continue
        enabled_key = external_cli_agent_key(cli_agent, "enabled")
        if enabled_key not in params:
            continue  # Untouched by this save: keep its existing record.
        if parse_config_switch_bool(params[enabled_key]):
            continue
        _, use_builtin_now, _ = external_cli_agent_effective_state(cli_agent, current, params)
        if use_builtin_now:
            merged[cli_agent] = True
        else:
            merged.pop(cli_agent, None)
    return merged


def newly_enabled_external_cli_agents(raw: dict[str, Any], external_cli_agents: list[dict[str, Any]]) -> list[str]:
    """Return the kinds enabled by this save: absent before it, present after."""
    persisted = get_nested_config_value(raw, EXTERNAL_CLI_AGENTS_CONFIG_PATH, [])
    before: set[str] = set()
    if isinstance(persisted, list):
        for item in persisted:
            name = item.get("cli_agent") if isinstance(item, dict) else item
            if isinstance(name, str) and name.strip():
                before.add(name.strip())
    return [
        str(item.get("cli_agent"))
        for item in external_cli_agents
        if isinstance(item, dict) and item.get("cli_agent") and item.get("cli_agent") not in before
    ]


def refresh_external_cli_builtin_models(
    external_cli_agents: list[dict[str, str]],
    *,
    enabled_now: list[str] | None = None,
) -> None:
    """Check the configured built-in model catalogs against the enabled CLIs.

    Runs after the dependency check, so the SDK of every enabled kind is
    installed and its cli_path resolved. A catalog naming a model the CLI
    does not offer would only fail later, when the leader picks it, so the
    facts are corrected here. A kind in ``enabled_now`` lost its catalog when
    it was turned off, so it gets one from the models its CLI reports now.
    Failure never blocks the switch.
    """
    if not external_cli_agents:
        return
    try:
        from jiuwenswarm.common.external_cli_catalog import refresh_external_cli_builtin_models as _refresh

        _refresh(enabled_now=enabled_now or ())
    except Exception as exc:  # noqa: BLE001 - a health check must not fail the switch
        logger.warning("[config.set] external CLI builtin model check failed: %s", exc)


def build_external_cli_publish_url() -> str:
    host = str(os.getenv("WEB_HOST") or DEFAULT_EXTERNAL_CLI_PUBLISH_HOST).strip()
    if host in {"", "0.0.0.0", "::", "[::]"}:
        host = DEFAULT_EXTERNAL_CLI_PUBLISH_HOST
    if ":" in host and not (host.startswith("[") and host.endswith("]")):
        host = f"[{host}]"

    port = str(os.getenv("WEB_PORT") or DEFAULT_EXTERNAL_CLI_PUBLISH_PORT).strip()
    return f"ws://{host}:{port}{EXTERNAL_CLI_PUBLISH_PATH}"


def persist_env_updates(updates: dict[str, str]) -> None:
    """Persist settings atomically; callers must observe disk failures."""
    if not updates:
        return
    from jiuwenswarm.common.config import config_write_lock
    from jiuwenswarm.common.config_persistence import atomic_write, env_content

    with config_write_lock(config_path=ENV_FILE.with_name("config.yaml")):
        original = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else ""
        atomic_write(ENV_FILE, env_content(original, updates).encode())


def parse_config_bool(value: Any) -> bool:
    return parse_kvc_bool(value)


def _fallback_a2ui_config_payload(raw: dict[str, Any] | None = None) -> dict[str, str]:
    """Gateway 等未注册 a2ui provider 时，直接从 yaml/env 解析开关。"""
    enabled = False
    if isinstance(raw, dict):
        section = raw.get("a2ui")
        if isinstance(section, dict):
            enabled = parse_config_switch_bool(section.get("enabled", False))
    env_enabled = os.getenv("JIUWENSWARM_A2UI_ENABLED")
    if env_enabled is not None:
        enabled = parse_config_switch_bool(env_enabled)
    return {"a2ui_enabled": "true" if enabled else "false"}


def _a2ui_config_payload(raw: dict[str, Any]) -> dict[str, str]:
    try:
        return provider("a2ui").get_a2ui_config_payload(raw)
    except Exception:  # noqa: BLE001 — ExternalProviderUnregistered 或装配失败
        return _fallback_a2ui_config_payload(raw)


def _default_a2ui_config_payload() -> dict[str, str]:
    try:
        return dict(provider("a2ui").get_default_a2ui_config_payload())
    except Exception:  # noqa: BLE001
        return _fallback_a2ui_config_payload(None)


def _get_crypto_provider() -> Any:
    """经 common 钩子取 crypto provider（未注册/未就绪返回 None）。

    gateway 进程由 ``extensions.registry`` 在 create_instance 时安装桥接；
    AgentServer 进程无 crypto 扩展时 api_key 以明文落库（与原实现一致）。
    """
    try:
        from jiuwenswarm.common.security.base_crypto import get_crypto_provider

        return get_crypto_provider()
    except Exception:  # noqa: BLE001
        return None


def encrypt_config_params(params: dict[str, Any]) -> dict[str, Any]:
    crypto = _get_crypto_provider()
    if crypto is None:
        return dict(params)
    encrypted = dict(params)
    from jiuwenswarm.common.credentials.resolver import is_reference

    for key, val in list(encrypted.items()):
        if key.endswith("_context_window_tokens"):
            continue
        if "api_key" in key.lower() or "token" in key.lower():
            # exec: references are config declarations, not secrets — encrypting
            # one corrupts it irreversibly; store verbatim.
            if is_reference(str(val or "")):
                continue
            # An empty value means "clear the stored credential" (e.g. the Jev
            # delete flow). Encrypting it would persist a non-empty ciphertext,
            # so the credential would keep looking configured and never clear.
            if val is None or str(val).strip() == "":
                continue
            encrypted[key] = crypto.encrypt(val)
    return encrypted


def front_team_template_ids(params: dict[str, Any]) -> set[str] | None:
    teams_raw = params.get("team")
    if teams_raw is None:
        return None
    if not isinstance(teams_raw, list):
        return set()
    template_ids: set[str] = set()
    for team_raw in teams_raw:
        if not isinstance(team_raw, dict):
            continue
        template_id = str(team_raw.get("team_name") or "").strip()
        if template_id:
            template_ids.add(template_id)
    return template_ids


def preserve_deleted_team_entities(params: dict[str, Any]) -> None:
    next_template_ids = front_team_template_ids(params)
    if next_template_ids is None:
        return

    from jiuwenswarm.common.team_template_config import list_team_template_summaries

    get_team_binding_store = provider("team_binding_store").get_team_binding_store
    ensure_team_entity_for_binding = provider("team_entity_store").ensure_team_entity_for_binding

    config_base = get_config()
    current_template_ids = {
        str(item.get("template_id") or "").strip()
        for item in list_team_template_summaries(config_base)
        if str(item.get("source") or "").startswith("modes.team.")
    }
    deleted_template_ids = current_template_ids - next_template_ids
    if not deleted_template_ids:
        return

    failed_team_names: list[str] = []
    for binding in get_team_binding_store().list():
        if binding.template_id not in deleted_template_ids:
            continue
        if ensure_team_entity_for_binding(binding, config_base=config_base) is None:
            failed_team_names.append(binding.team_name)
    if failed_team_names:
        raise ConfigPanelInternalError(
            "failed to preserve team entity config: " + ", ".join(sorted(failed_team_names))
        )


def apply_config_payload(
    params: dict[str, Any],
    *,
    ensure_codex_dependency: Any = None,
    ensure_claude_dependency: Any = None,
) -> ConfigApplyResult:
    """Apply config.set-style payload to .env/config.yaml without triggering reload.

    ``ensure_codex_dependency`` / ``ensure_claude_dependency``：外部 CLI 依赖安装器
    （gateway 进程注入）。返回非 None 表示安装已启动、需跳过对应写盘；未注入
    （AgentServer/ConfigAdapter 上下文）时视为依赖已可用。
    """
    if "permissions_mode" in params:
        raise ConfigPanelBadRequest("permissions_mode is not writable")
    if "permissions_profile" in params and "permissions_enabled" in params:
        raise ConfigPanelBadRequest(
            "permissions_profile and permissions_enabled are mutually exclusive"
        )
    if "cua_agent_enabled" in params:
        value = params["cua_agent_enabled"]
        if value is not None and not isinstance(value, bool) and value not in ("true", "false"):
            raise ConfigPanelBadRequest("cua_agent_enabled must be true, false or null")
    if "team_leader_goal_enabled" in params:
        value = params["team_leader_goal_enabled"]
        if not isinstance(value, bool) and value not in ("true", "false"):
            raise ConfigPanelBadRequest("team_leader_goal_enabled must be true or false")
    goal_settings: dict[str, bool] = {}
    for key in ("team_scheduled_dispatch_enabled", "team_leader_goal_enabled"):
        if key in params:
            goal_settings[key] = parse_config_bool(params[key])
    if goal_settings:
        raw_team = get_nested_config_value(get_config_raw(), ("modes", "team", "jiuwen_team"), {})
        try:
            resolve_leader_goal_update(
                raw_team,
                scheduled=goal_settings.get("team_scheduled_dispatch_enabled"),
                enabled=goal_settings.get("team_leader_goal_enabled"),
            )
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
    try:
        memory_updates = parse_memory_updates(params)
    except ValueError as exc:
        raise ConfigPanelBadRequest(str(exc)) from exc
    params = {key: value for key, value in params.items() if key not in MEMORY_FIELDS}
    moa_params = {key: value for key, value in params.items() if key in MOA_CONFIG_KEYS}
    if moa_params:
        try:
            # Reject invalid collaboration settings before any .env/YAML mutation.
            build_moa_config_from_frontend(moa_params, get_config_raw(), resolve_value=resolve_env_vars)
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
    # Collaboration writes only its switches and interval; Jev credentials use the shared env fields.
    params = encrypt_config_params({key: value for key, value in params.items() if key not in MOA_CONFIG_KEYS})
    env_updates: dict[str, str] = {}
    yaml_updated: list[str] = []
    cua_agent_just_enabled = False
    codex_dependency_install: dict[str, Any] | None = None
    external_cli_dependency_installs: dict[str, dict[str, Any]] = {}
    canonical_config: dict[str, str] | None = None
    available_model_providers = [provider.value for provider in ProviderType]
    raw = get_config_raw()
    preferred_lang = raw.get("preferred_language", "zh")

    pending_permission_profile: str | None = None
    if "permissions_profile" in params:
        pending_permission_profile = str(params["permissions_profile"]).strip()
        if pending_permission_profile not in PERMISSIONS_PROFILES:
            raise ConfigPanelBadRequest("invalid permissions_profile")
        canonical_config = canonical_permission_facade(pending_permission_profile)
    elif "permissions_enabled" in params:
        pending_permission_profile = (
            "default" if parse_config_bool(params["permissions_enabled"]) else "full_access"
        )
        canonical_config = canonical_permission_facade(pending_permission_profile)

    try:
        normalize_affinity_request(params)
    except ValueError as exc:
        raise ConfigPanelBadRequest(str(exc)) from exc

    for param_key, env_key in CONFIG_SET_ENV_MAP.items():
        if param_key not in params:
            continue
        val = params[param_key]
        if param_key.endswith("_context_window_tokens") and val not in (None, ""):
            parsed_context_window = parse_positive_int(val)
            if parsed_context_window is None:
                raise ConfigPanelBadRequest(
                    f"{param_key} must be a positive integer or a value such as 256K or 1M"
                )
            val = str(parsed_context_window)
        if param_key.endswith("_provider") and val and val not in available_model_providers:
            raise ConfigPanelBadRequest(f"Model provider must in: {available_model_providers} ")
        if val is None:
            env_updates[env_key] = ""
        else:
            env_updates[env_key] = str(val).strip()

    raw = get_config_raw()
    preferred_lang = raw.get("preferred_language", "zh")

    if "agents" in params or "team" in params:
        try:
            skip_team_update = False
            if team_payload_requests_codex(params):
                codex_dependency_install = (
                    ensure_codex_dependency() if ensure_codex_dependency else None
                )
                if codex_dependency_install is not None:
                    skip_team_update = True
            if "team" in params and not skip_team_update:
                preserve_deleted_team_entities(params)
            if not skip_team_update:
                replace_teams_in_config(inject_external_cli_publish_url(params))
                yaml_updated.append("modes.team")
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
        except ConfigPanelInternalError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[config.set] 写回 modes.team 失败: %s", exc)
            raise ConfigPanelInternalError("failed to update modes.team") from exc

    if goal_settings:
        try:
            update_team_goal_settings_in_config(
                scheduled=goal_settings.get("team_scheduled_dispatch_enabled"),
                enabled=goal_settings.get("team_leader_goal_enabled"),
            )
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
        yaml_updated.append("team_leader_goal_enabled")

    external_cli_agents_updated = False
    try:
        from jiuwenswarm.common.design_generation_selection import (
            DesignSelectionError,
            apply_design_generation_config,
        )

        yaml_updated.extend(apply_design_generation_config(params))
    except DesignSelectionError as exc:
        raise ConfigPanelBadRequest(str(exc)) from exc

    for param_key in (*CONFIG_YAML_KEYS, *custom_external_cli_config_keys()):
        if param_key not in params:
            continue
        val = params[param_key]
        parsed = parse_config_bool(val)
        try:
            if param_key == "context_engine_enabled":
                update_context_engine_enabled_in_config(parsed)
            elif param_key == "kv_cache_affinity_enabled":
                continue  # Defer until the remaining payload has passed validation.
            elif param_key == "permissions_enabled":
                continue
            elif param_key == "setup_guide_enabled":
                update_setup_guide_enabled_in_config(parsed)
            elif param_key == "rsi_enabled":
                update_rsi_enabled_in_config(parsed)
            elif param_key == "rea_enabled":
                update_rea_enabled_in_config(parsed)
            elif param_key == "cua_agent_enabled":
                cua_agent_just_enabled = update_cua_agent_enabled_in_config(None if val is None else parsed)
            elif param_key == "enable_free_models":
                update_enable_free_models_in_config(parsed)
            elif param_key == "memory_forbidden_enabled":
                update_memory_forbidden_enabled_in_config(parsed)
            elif param_key == "memory_forbidden_description":
                desc_val = str(val).strip()
                update_memory_forbidden_description_in_config({preferred_lang: desc_val})
            elif param_key == "swarmflow_enabled":
                update_swarmflow_enabled_in_config(parsed)
            elif param_key == "swarmflow_budget":
                update_swarmflow_budget_in_config(str(val).strip())
            elif param_key == "team_scheduled_dispatch_enabled":
                # Dispatch and leader goal were committed together above.
                if not parsed:
                    # Reset the child switches when scheduled dispatch is disabled.
                    update_team_task_verification_in_config(False)
                    yaml_updated.append("team_task_verification_enabled")
                    update_team_member_messaging_in_config(False)
                    yaml_updated.append("team_member_messaging_enabled")
                    update_team_member_subtasks_in_config(False)
                    yaml_updated.append("team_member_subtasks_enabled")
                    update_team_code_todo_reminder_disabled_in_config(False)
                    yaml_updated.append("team_code_todo_reminder_disabled")
            elif param_key == "team_leader_goal_enabled":
                continue
            elif param_key in (
                "team_task_verification_enabled",
                "team_member_messaging_enabled",
                "team_member_subtasks_enabled",
                "team_code_todo_reminder_disabled",
            ):
                scheduled = (
                    parse_config_bool(params["team_scheduled_dispatch_enabled"])
                    if "team_scheduled_dispatch_enabled" in params
                    else flatten_team_dispatch_for_config_panel(raw)["team_scheduled_dispatch_enabled"] == "true"
                )
                if param_key == "team_task_verification_enabled":
                    update_team_task_verification_in_config(parsed and scheduled)
                elif param_key == "team_member_messaging_enabled":
                    update_team_member_messaging_in_config(parsed and scheduled)
                elif param_key == "team_member_subtasks_enabled":
                    update_team_member_subtasks_in_config(parsed and scheduled)
                else:
                    update_team_code_todo_reminder_disabled_in_config(parsed and scheduled)
            elif is_external_cli_agent_config_key(param_key):
                if not external_cli_agents_updated:
                    try:
                        external_cli_agents = external_cli_agents_from_switches(raw, params)
                    except ValueError as exc:
                        raise ConfigPanelBadRequest(str(exc)) from exc
                    # 每个卡片的“一键安装”独立触发：仅当本次保存显式携带了
                    # 该 agent 的配置键时才检查/安装它的依赖，避免动到本次
                    # 未触碰、但此前已启用过的另一个 agent。
                    # Path-history-only keys must not trigger the install gate.
                    codex_touched = any(
                        key.startswith("external_cli_agent_codex_") and not key.endswith("_path_histories")
                        for key in params
                    )
                    claude_touched = any(
                        key.startswith("external_cli_agent_claude_") and not key.endswith("_path_histories")
                        for key in params
                    )
                    if codex_touched and any(item.get("cli_agent") == "codex" for item in external_cli_agents):
                        codex_dependency_install = (
                            ensure_codex_dependency() if ensure_codex_dependency else None
                        )
                        if codex_dependency_install is not None:
                            external_cli_dependency_installs["codex"] = codex_dependency_install
                            external_cli_agents = [
                                item for item in external_cli_agents if item.get("cli_agent") != "codex"
                            ]
                    if claude_touched and any(item.get("cli_agent") == "claude" for item in external_cli_agents):
                        claude_install = (
                            ensure_claude_dependency() if ensure_claude_dependency else None
                        )
                        if claude_install is not None:
                            external_cli_dependency_installs["claude"] = claude_install
                            external_cli_agents = [
                                item for item in external_cli_agents if item.get("cli_agent") != "claude"
                            ]
                    update_external_cli_agents_in_config(
                        external_cli_agents,
                        build_external_cli_publish_url(),
                    )
                    update_external_cli_path_histories_in_config(
                        external_cli_path_histories_from_switches(raw, params)
                    )
                    update_external_cli_disabled_modes_in_config(
                        external_cli_disabled_modes_from_switches(
                            raw,
                            flatten_external_cli_agents_for_config_panel(raw),
                            params,
                            external_cli_agents,
                        )
                    )
                    refresh_external_cli_builtin_models(
                        external_cli_agents,
                        enabled_now=newly_enabled_external_cli_agents(raw, external_cli_agents),
                    )
                    external_cli_agents_updated = True
            elif param_key == "skill_evolution":
                update_skill_evolution_enabled_in_config(parsed)
            elif param_key == "ttse_enabled":
                update_ttse_enabled_in_config(parsed)
            elif param_key.startswith("a2ui_"):
                try:
                    a2ui = provider("a2ui")
                    ok, update, error = a2ui.validate_a2ui_config_update(param_key, val)
                except ExternalProviderUnregistered:
                    # Gateway 拆仓后本进程不注册 a2ui；开关仍可写 yaml。
                    if param_key == "a2ui_enabled":
                        ok, update, error = True, {"enabled": parse_config_bool(val)}, ""
                    else:
                        ok, update, error = False, {}, f"Unknown A2UI config key: {param_key}"
                if not ok:
                    raise ConfigPanelBadRequest(error or "invalid A2UI config")
                update_a2ui_in_config(update)
            elif param_key == "trajectory_ui_diagnosis_enabled":
                update_trajectory_diagnosis_in_config(parsed)
            elif param_key == "progressive_tool_optimize":
                update_progressive_tool_optimize_in_config(parsed)
            elif param_key == "task_full_duplex_enabled":
                update_task_full_duplex_in_config(parsed)
            elif param_key == "team_message_delivery_enabled":
                update_team_message_delivery_in_config(parsed)
            elif param_key == "team_organization_ui_enabled":
                update_team_organization_ui_in_config(parsed)
            elif param_key == "comfyui_workflow_enabled":
                update_comfyui_workflow_enabled_in_config(parsed)
            elif param_key == "acp_session_sidebar_enabled":
                update_acp_session_sidebar_enabled_in_config(parsed)
            elif param_key in TEAM_SESSION_CONTROL_DEFAULTS:
                update_team_session_control_in_config(param_key, parsed)
            elif param_key == "task_asr_enabled":
                update_task_asr_in_config(parsed)
            elif param_key == "topic_recommendation_enabled":
                save_recommendation_switches(topic_enabled=parsed, now=time.time())
            elif param_key == "prompt_suggestion_enabled":
                save_recommendation_switches(prompt_enabled=parsed, now=time.time())
            elif param_key in (
                "proactive_recommendation_enabled",
                "proactive_recommendation_max_recommend_per_day",
                "proactive_recommendation_max_rounds_per_tick",
            ):
                # Ignored: proactive recommendation removed.
                pass
            yaml_updated.append(param_key)
        except ConfigPanelBadRequest:
            # proactive 数值校验等：直接返回前端，不被外层吞成 warning
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("[config.set] 写回 config.yaml 失败 %s: %s", param_key, e)
            if param_key == "cua_agent_enabled":
                raise ConfigPanelInternalError("failed to update cua_agent.enabled") from e
            if param_key == "swarmflow_enabled":
                raise ConfigPanelInternalError("failed to update enable_swarmflow") from e
            if is_external_cli_agent_config_key(param_key):
                raise ConfigPanelInternalError("failed to update external_cli_agents") from e

    if params.get("model_provider") == ASCEND_AFFINITY_PROVIDER:
        try:
            if update_default_model_provider_in_config(
                ASCEND_AFFINITY_PROVIDER
            ):
                yaml_updated.append("models.default_provider")
        except Exception as e:  # noqa: BLE001
            logger.warning("[config.set] 写回默认模型 provider 失败: %s", e)

    symphony_updates = build_symphony_config_update(params)
    if symphony_updates:
        try:
            update_symphony_in_config(symphony_updates)
            yaml_updated.extend(k for k in SYMPHONY_CONFIG_KEYS if k in params)
        except Exception as e:
            logger.warning("[config.set] 写回 symphony 失败: %s", e)

    try:
        skill_retrieval_updates = build_skill_retrieval_config_update(params)
    except ValueError as exc:
        raise ConfigPanelBadRequest(str(exc)) from exc
    if skill_retrieval_updates:
        try:
            update_skill_retrieval_in_config(skill_retrieval_updates)
            yaml_updated.extend(k for k in SKILL_RETRIEVAL_CONFIG_KEYS if k in params)
        except Exception as e:
            logger.warning("[config.set] 写回 skill_retrieval 失败: %s", e)

    if moa_params:
        try:
            save_moa_config_from_frontend(moa_params)
            yaml_updated.extend(moa_params)
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
        except Exception:
            # A crypto provider may include credentials in exception text.
            raise ConfigPanelInternalError("failed to save MoA configuration") from None

    try:
        yaml_updated.extend(save_memory_updates(encrypt_config_params(memory_updates)))
    except Exception:
        raise ConfigPanelInternalError("failed to save memory configuration") from None

    if "kv_cache_affinity_enabled" in params:
        try:
            update_kv_cache_affinity_enabled_in_config(
                parse_config_bool(params["kv_cache_affinity_enabled"])
            )
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
        yaml_updated.append("kv_cache_affinity_enabled")

    if env_updates:
        try:
            persist_env_updates(env_updates)
        except OSError:
            raise ConfigPanelInternalError("failed to save environment settings") from None
        os.environ.update(env_updates)
        logger.info("[config.set] 已更新 .env: %s", list(env_updates.keys()))
    if yaml_updated:
        logger.info("[config.set] 已更新 config.yaml: %s", yaml_updated)

    return ConfigApplyResult(
        env_updates=env_updates,
        yaml_updated=yaml_updated,
        codex_dependency_install=codex_dependency_install,
        external_cli_dependency_installs=external_cli_dependency_installs or None,
        canonical_config=canonical_config,
        pending_permission_profile=pending_permission_profile,
        pending_permission_key=(
            "permissions_profile"
            if "permissions_profile" in params
            else "permissions_enabled"
            if "permissions_enabled" in params
            else None
        ),
        cua_agent_just_enabled=cua_agent_just_enabled,
    )


def commit_pending_permission_profile(apply_result: ConfigApplyResult) -> None:
    profile = apply_result.pending_permission_profile
    if profile is None:
        return
    try:
        update_permissions_profile_in_config(profile)
    except (OSError, ValueError) as exc:
        raise ConfigPanelInternalError("failed to update permissions profile") from exc
    if apply_result.pending_permission_key is not None:
        apply_result.yaml_updated.append(apply_result.pending_permission_key)


async def _clear_agent_config_cache(agent_client=None) -> None:
    """写回 config.yaml 后清除 agent 侧配置缓存，使下次读取时得到最新文件内容。"""
    import uuid as _uuid

    try:
        if agent_client is not None:
            from jiuwenswarm.common.e2a.request_wire import e2a_from_agent_fields
            from jiuwenswarm.common.schema.message import ReqMethod

            env = e2a_from_agent_fields(
                request_id=f"cfg-reload-{_uuid.uuid4().hex[:8]}",
                channel_id="",
                req_method=ReqMethod.AGENT_RELOAD_CONFIG,
            )
            await agent_client.send_request(env)
        else:
            get_config()
    except Exception:  # noqa: BLE001
        pass


async def apply_config_change_set(
    change_set: ConfigChangeSet,
    *,
    on_config_saved: Any = None,
    agent_client: Any = None,
) -> bool:
    """Synchronously apply only the runtime scope affected by a saved config change."""
    if not change_set.changed:
        return True
    if on_config_saved:
        config_payload = get_config()
        callback_result = on_config_saved(
            change_set.updated_keys,
            env_updates=dict(change_set.env_updates),
            config_payload=config_payload,
            reload_options=change_set.reload_options,
        )
        if inspect.isawaitable(callback_result):
            return bool(await callback_result)
        return bool(callback_result)
    await _clear_agent_config_cache(agent_client)
    return True


# --------------------------------------------------------------------------- #
# handler 实现（channel 语义与 app_web_handlers 原实现一致）
# --------------------------------------------------------------------------- #
async def config_get_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: Any,
    session_id: Any,
) -> None:
    """返回 CONFIG_SET_ENV_MAP 里所有键对应的环境变量当前值（Web 契约）。"""
    payload = {
        param_key: os.getenv(env_key) or ""
        for param_key, env_key in CONFIG_SET_ENV_MAP.items()
    }
    payload["embed_enabled"] = payload.get("embed_enabled") or "true"
    payload["app_version"] = get_runtime_version()
    runtime_platform = (os.getenv("JIUWENSWARM_RUNTIME_PLATFORM") or "").strip().lower() or "default"
    payload["runtime_platform"] = runtime_platform
    payload["runtime_os"] = get_runtime_os()
    payload["external_cli_agents_supported"] = "false" if runtime_platform == "harmony" else "true"
    payload.update(cua_backend_settings())
    # 合并 config.yaml 中的配置项
    try:
        raw = get_config_raw()
        setup_guide_cfg = raw.get("setup_guide") or {}
        payload["setup_guide_enabled"] = (
            "true" if setup_guide_cfg.get("enabled", True) else "false"
        )
        rsi_cfg = raw.get("rsi") or {}
        payload["rsi_enabled"] = (
            "true" if coerce_config_bool(rsi_cfg.get("enabled"), True) else "false"
        )
        rea_cfg = raw.get("rea") or {}
        payload["rea_enabled"] = (
            "true" if coerce_config_bool(rea_cfg.get("enabled"), True) else "false"
        )
        crypto_provider = _get_crypto_provider()
        if crypto_provider is not None:
            for key, val in list(payload.items()):
                if "api_key" in key.lower() or "token" in key.lower():
                    payload[key] = crypto_provider.decrypt(val)
        payload.update(flatten_moa_for_config_panel(raw, resolve_value=resolve_env_vars))
        react_cfg = raw.get("react") or {}
        payload["cua_agent_enabled"] = (
            "true" if is_cua_agent_enabled(
                get_nested_config_value(raw, ("react", "subagents", "cua_agent"), {})
            ) else "false"
        )
        ctx_cfg = react_cfg.get("context_engine_config") or {}
        payload["context_engine_enabled"] = "true" if ctx_cfg.get("enabled", False) else "false"
        status = get_affinity_status(resolve_env_vars(raw))
        payload["kv_cache_affinity_enabled"] = str(status["enabled"]).lower()
        payload["kv_cache_affinity_can_enable"] = status["can_enable"]
        payload["kv_cache_affinity_status"] = status
        perm_cfg = raw.get("permissions") or {}
        payload.update(canonical_permission_facade(permission_profile(perm_cfg)))
        # Skill evolution is controlled solely by the canonical nested YAML key.
        evolution_cfg = (raw.get("react") or {}).get("evolution") or {}
        payload["skill_evolution"] = "true" if evolution_cfg.get("skill_evolution", False) else "false"
        ttse_cfg = (raw.get("react") or {}).get("ttse") or {}
        payload["ttse_enabled"] = "true" if ttse_cfg.get("enabled", False) else "false"
        payload.update(flatten_memory_config(raw))
        memory_cfg = (raw.get("memory") or {}).get("forbidden_memory_definition") or {}
        payload["memory_forbidden_enabled"] = "true" if memory_cfg.get("enabled", False) else "false"
        memory_desc = memory_cfg.get("description") or {}
        payload["memory_forbidden_description"] = memory_desc
        payload.update(_a2ui_config_payload(raw))
        trajectory_cfg = raw.get("trajectory_ui") or {}
        payload["trajectory_ui_enabled"] = (
            "true" if trajectory_cfg.get("enabled", False) else "false"
        )
        payload["trajectory_ui_diagnosis_enabled"] = (
            "true" if trajectory_cfg.get("diagnosis_enabled", False) else "false"
        )
        experimental_cfg = raw.get("experimental") or {}
        payload["team_message_delivery_enabled"] = (
            "true" if experimental_cfg.get("team_message_delivery_enabled", False) else "false"
        )
        payload["team_organization_ui_enabled"] = (
            "true" if experimental_cfg.get("team_organization_ui_enabled", False) else "false"
        )
        payload["comfyui_workflow_enabled"] = (
            "true" if experimental_cfg.get("comfyui_workflow_enabled", False) else "false"
        )
        payload["acp_session_sidebar_enabled"] = (
            "true" if parse_config_bool(experimental_cfg.get("acp_session_sidebar_enabled")) else "false"
        )
        payload.update(flatten_team_session_control_for_config_panel(raw))
        payload["progressive_tool_optimize"] = (
            "true" if raw.get("progressive_tool_optimize", False) else "false"
        )
        payload["task_full_duplex_enabled"] = (
            "true" if experimental_cfg.get("task_full_duplex_enabled", False) else "false"
        )
        payload["task_asr_enabled"] = (
            "true" if experimental_cfg.get("task_asr_enabled", False) else "false"
        )
        payload.update(flatten_swarmflow_for_config_panel(raw))
        # swarmflow_allowed / swarmflow_default_enabled 权威门禁信号由 server 层
        # （gateway_adapter/config_adapter）在响应上叠加：R1 零本仓引用不变量
        # 禁止 common 层 import enterprise，解析依赖 enterprise.team 的能力只能
        # 放在持有 ConfigAdapter 的 server 层（见 overlay_swarmflow_gate）。
        payload.update(flatten_team_dispatch_for_config_panel(raw))
        payload.update(flatten_external_cli_agents_for_config_panel(raw))
        payload[EXTERNAL_CLI_CUSTOM_AGENTS_KEY] = custom_agents_config_value()
        payload.update(flatten_symphony_for_config_panel(raw))
        payload.update(flatten_recommendation_for_config_panel(raw))
        if not payload.get("free_search_ddg_enabled"):
            payload["free_search_ddg_enabled"] = "false"
        if not payload.get("free_search_bing_enabled"):
            payload["free_search_bing_enabled"] = "false"
        payload.update(flatten_modes_team_for_config_panel(raw))
        # Proactive recommendation — use resolved config (env vars expanded)
        resolved = get_config()
        models_cfg = resolved.get("models") or {}
        payload["enable_free_models"] = "true" if models_cfg.get("enable_free_models", False) else "false"
        from jiuwenswarm.common.ptc_config import (
            PTC_REQUIRES_FULL_ACCESS_ENFORCED,
            is_ptc_enabled,
        )

        payload["ptc_enabled"] = "true" if is_ptc_enabled(resolved) else "false"
        payload["ptc_requires_full_access"] = (
            "true" if PTC_REQUIRES_FULL_ACCESS_ENFORCED else "false"
        )
        from jiuwenswarm.common.design_generation_selection import saved_generation_config

        payload.update(saved_generation_config())
    except Exception:  # noqa: BLE001
        for key, value in flatten_moa_for_config_panel({}).items():
            payload.setdefault(key, value)
        payload.setdefault("context_engine_enabled", "false")
        payload.setdefault("kv_cache_affinity_enabled", "false")
        payload.setdefault("permissions_enabled", "false")
        payload.setdefault("ptc_enabled", "false")
        payload.setdefault("ptc_requires_full_access", "true")
        payload.setdefault("rea_enabled", "true")
        payload.setdefault("rsi_enabled", "true")
        payload.setdefault("cua_agent_enabled", "true" if is_cua_agent_enabled(None) else "false")
        payload.setdefault("permissions_profile", "full_access")
        payload.setdefault("setup_guide_enabled", "true")
        payload.setdefault("skill_evolution", "false")
        payload.setdefault("ttse_enabled", "false")
        payload.setdefault("memory_forbidden_enabled", "false")
        payload.setdefault("memory_forbidden_description", "")
        payload.setdefault("swarmflow_enabled", "true" if DEFAULT_SWARMFLOW_ENABLED else "false")
        payload.setdefault("team_scheduled_dispatch_enabled", "false")
        payload.setdefault("team_leader_harness", "jiuwen")
        payload.setdefault(
            "team_task_verification_enabled",
            "true" if DEFAULT_TEAM_TASK_VERIFICATION_ENABLED else "false",
        )
        payload.setdefault(
            "team_member_messaging_enabled",
            "true" if DEFAULT_TEAM_MEMBER_MESSAGING_ENABLED else "false",
        )
        payload.setdefault("team_member_subtasks_enabled", "false")
        payload.setdefault("team_code_todo_reminder_disabled", "false")
        payload.setdefault("team_leader_goal_enabled", "false")
        for key, value in _default_a2ui_config_payload().items():
            payload.setdefault(key, value)
        payload.setdefault("trajectory_ui_enabled", "false")
        payload.setdefault("trajectory_ui_diagnosis_enabled", "false")
        payload.setdefault("task_full_duplex_enabled", "false")
        payload.setdefault("team_message_delivery_enabled", "false")
        payload.setdefault("team_organization_ui_enabled", "false")
        payload.setdefault("comfyui_workflow_enabled", "false")
        payload.setdefault("acp_session_sidebar_enabled", "false")
        payload.setdefault("progressive_tool_optimize", "false")
        payload.setdefault("task_asr_enabled", "false")
        for key, default in TEAM_SESSION_CONTROL_DEFAULTS.items():
            payload.setdefault(key, "true" if default else "false")
        for key, (_, value_type, default) in {
            **SYMPHONY_CONFIG_SPECS,
            **SKILL_RETRIEVAL_CONFIG_SPECS,
        }.items():
            if value_type == "bool":
                default_text = "true" if default else "false"
            else:
                default_text = str(default)
            payload.setdefault(key, default_text)
        payload.setdefault("free_search_ddg_enabled", "false")
        payload.setdefault("free_search_bing_enabled", "false")
        payload.setdefault("topic_recommendation_enabled", "false")
        payload.setdefault("prompt_suggestion_enabled", "false")
        payload.setdefault("enable_free_models", "false")
        payload.setdefault("design_generation_video_gen", "")
        payload.setdefault("design_generation_visual_gen", "")
    await channel.send_response(ws, req_id, ok=True, payload={**payload, "config_revision": _config_revision()})


async def config_set_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: Any,
    session_id: Any,
    *,
    on_config_saved: Any = None,
    agent_client: Any = None,
    ensure_codex_dependency: Any = None,
    ensure_claude_dependency: Any = None,
    on_free_models_toggled: Any = None,
) -> None:
    """根据前端消息内容更新配置（支持 .env 与 config.yaml 中的键），并写回对应文件。"""
    if not isinstance(params, dict):
        await channel.send_response(ws, req_id, ok=False, error="params must be object", code="BAD_REQUEST")
        return
    try:
        apply_result = apply_config_payload(
            params,
            ensure_codex_dependency=ensure_codex_dependency,
            ensure_claude_dependency=ensure_claude_dependency,
        )
        commit_pending_permission_profile(apply_result)
    except ConfigPanelBadRequest as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="BAD_REQUEST")
        return
    except ConfigPanelInternalError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")
        return
    env_updates = apply_result.env_updates
    yaml_updated = apply_result.yaml_updated
    change_set = ConfigChangeSet(env_updates, yaml_updated)
    if apply_result.cua_agent_just_enabled:
        await asyncio.to_thread(open_macos_cua_permission_guide)
    try:
        applied_without_restart = await apply_config_change_set(
            change_set,
            on_config_saved=on_config_saved,
            agent_client=agent_client,
        )
    except Exception as exc:
        logger.warning("[config.set] on_config_saved failed: %s", exc)
        applied_without_restart = False

    if "enable_free_models" in apply_result.yaml_updated and on_free_models_toggled is not None:
        try:
            await on_free_models_toggled()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[config.set] zen free-model warmup failed: %s", exc)

    updated_param_keys = [k for k, e in CONFIG_SET_ENV_MAP.items() if e in env_updates] + yaml_updated
    payload = {"updated": updated_param_keys, "applied_without_restart": applied_without_restart}
    if apply_result.codex_dependency_install is not None:
        payload["codex_dependency_install"] = apply_result.codex_dependency_install
    if apply_result.external_cli_dependency_installs is not None:
        payload["external_cli_dependency_installs"] = apply_result.external_cli_dependency_installs
    if apply_result.canonical_config is not None:
        payload["canonical_config"] = apply_result.canonical_config
    await channel.send_response(
        ws, req_id, ok=True,
        payload=payload,
    )


def parse_login_model_settings(raw: Any) -> dict[str, int | None]:
    if not isinstance(raw, dict):
        raise ConfigPanelBadRequest("login_model_settings must be object")
    parsed: dict[str, int | None] = {}
    for name, item in raw.items():
        # Settings are stored under the upstream name, whichever name the list published.
        model_name = strip_login_model_suffix(name)
        if not model_name or not isinstance(item, dict) or "context_window" not in item:
            raise ConfigPanelBadRequest(f"login_model_settings[{name!r}].context_window is required")
        value = item["context_window"]
        if value is None:
            parsed[model_name] = None
            continue
        context_window = parse_positive_int(value)
        if context_window is None:
            raise ConfigPanelBadRequest(f"login_model_settings[{name!r}].context_window must be positive")
        parsed[model_name] = context_window
    return parsed


async def config_save_all_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: Any,
    session_id: Any,
    *,
    on_config_saved: Any = None,
    agent_client: Any = None,
    ensure_codex_dependency: Any = None,
    ensure_claude_dependency: Any = None,
    on_free_models_toggled: Any = None,
) -> None:
    """Batch-save config panel changes and trigger a single hot reload.

    Accepted payload keys:
    - config: config.set-style key/value updates
    - models: complete models.defaults draft list
    - login_model_settings: per-login-model user settings (context window)
    - agents/team: team editor payload
    """
    if not isinstance(params, dict):
        await channel.send_response(ws, req_id, ok=False, error="params must be object", code="BAD_REQUEST")
        return

    expected_revision = params.get("config_revision")
    if isinstance(expected_revision, str) and expected_revision and expected_revision != _config_revision():
        await channel.send_response(
            ws, req_id, ok=False,
            error="configuration changed on disk; refresh and retry",
            code="CONFLICT",
        )
        return

    env_updates: dict[str, str] = {}
    yaml_updated: list[str] = []
    models_count: int | None = None

    try:
        new_models: list[dict[str, Any]] | None = None
        if "models" in params:
            new_models = build_models_defaults_from_frontend(params.get("models"))
            if not new_models and _has_configured_models(get_config_raw()):
                raise ConfigPanelBadRequest(
                    "refusing to replace configured models with an empty list"
                )
        login_model_settings: dict[str, int | None] | None = None
        if "login_model_settings" in params:
            login_model_settings = parse_login_model_settings(params.get("login_model_settings"))

        config_params: dict[str, Any] = {}
        raw_config_params = params.get("config")
        if raw_config_params is not None:
            if not isinstance(raw_config_params, dict):
                raise ConfigPanelBadRequest("config must be object")
            config_params.update(raw_config_params)

        if "agents" in params:
            config_params["agents"] = params.get("agents")
        if "team" in params:
            config_params["team"] = params.get("team")
        _refuse_default_snapshot_overwrite(config_params)

        before_affinity = get_affinity_status(resolve_env_vars(get_config_raw()))
        affinity_value = config_params.pop("kv_cache_affinity_enabled", None)
        affinity_requested = parse_config_bool(affinity_value) if affinity_value is not None else None
        if config_params:
            apply_result = apply_config_payload(
                config_params,
                ensure_codex_dependency=ensure_codex_dependency,
                ensure_claude_dependency=ensure_claude_dependency,
            )
            applied_env = apply_result.env_updates
            env_updates.update(applied_env)
        else:
            apply_result = ConfigApplyResult({}, [])

        try:
            if new_models is not None:
                if affinity_requested is None:
                    update_default_models_in_config(new_models)
                else:
                    update_default_models_in_config(new_models, affinity_enabled=affinity_requested)
                yaml_updated.append("models.defaults")
                models_count = len(new_models)
            elif affinity_requested is not None:
                update_kv_cache_affinity_enabled_in_config(affinity_requested)
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
        if affinity_requested is not None:
            yaml_updated.append("kv_cache_affinity_enabled")

        if login_model_settings:
            update_login_model_settings_in_config(login_model_settings)
            yaml_updated.append("models.login_model_settings")

        status = get_affinity_status(resolve_env_vars(get_config_raw()))
        auto_disabled = (
            before_affinity["requested_enabled"] and not status["requested_enabled"]
            and affinity_requested is None
        )
        if auto_disabled:
            yaml_updated.append("kv_cache_affinity_enabled")

        commit_pending_permission_profile(apply_result)
        yaml_updated.extend(apply_result.yaml_updated)

        if apply_result.cua_agent_just_enabled:
            await asyncio.to_thread(open_macos_cua_permission_guide)
        change_set = ConfigChangeSet(
            env_updates,
            yaml_updated,
            force=bool(env_updates or yaml_updated),
        )
        applied_without_restart = await apply_config_change_set(
            change_set,
            on_config_saved=on_config_saved,
            agent_client=agent_client,
        )

        if "enable_free_models" in yaml_updated and on_free_models_toggled is not None:
            try:
                await on_free_models_toggled()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[config.save_all] zen free-model warmup failed: %s", exc)

        payload = {
            "updated": [k for k, e in CONFIG_SET_ENV_MAP.items() if e in env_updates] + yaml_updated,
            "applied_without_restart": applied_without_restart,
            "models_count": models_count,
            "config_revision": _config_revision(),
        }
        if new_models is not None or affinity_requested is not None:
            payload["kv_cache_affinity_status"] = status
            payload["kv_cache_affinity_auto_disabled"] = auto_disabled
        if apply_result.codex_dependency_install is not None:
            payload["codex_dependency_install"] = apply_result.codex_dependency_install
        if apply_result.external_cli_dependency_installs is not None:
            payload["external_cli_dependency_installs"] = apply_result.external_cli_dependency_installs
        if apply_result.canonical_config is not None:
            payload["canonical_config"] = apply_result.canonical_config

        await channel.send_response(
            ws,
            req_id,
            ok=True,
            payload=payload,
        )
    except ConfigPanelBadRequest as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="BAD_REQUEST")
    except ConfigPanelInternalError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")
    except ModelSelectionError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code, payload=exc.to_payload())
    except Exception as exc:  # noqa: BLE001
        logger.warning("[config.save_all] %s", exc)
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")


def register_config_set_handlers(
    channel: Any,
    *,
    on_config_saved: Any = None,
    agent_client: Any = None,
    ensure_codex_dependency: Any = None,
    ensure_claude_dependency: Any = None,
) -> None:
    """在 channel 上注册 Web 侧 config.set / config.save_all 本地 handler。

    注意：AgentOS 多用户的 E2A 代理分叉由 gateway 侧 ``_register_config_proxy``
    包装；ConfigAdapter 直接本地执行。两侧注册入口各自调用本函数。
    """

    async def _config_get(ws, req_id, params, session_id):
        await config_get_handler(channel, ws, req_id, params, session_id)

    async def _config_set(ws, req_id, params, session_id):
        await config_set_handler(
            channel, ws, req_id, params, session_id,
            on_config_saved=on_config_saved,
            agent_client=agent_client,
            ensure_codex_dependency=ensure_codex_dependency,
            ensure_claude_dependency=ensure_claude_dependency,
        )

    async def _config_save_all(ws, req_id, params, session_id):
        await config_save_all_handler(
            channel, ws, req_id, params, session_id,
            on_config_saved=on_config_saved,
            agent_client=agent_client,
            ensure_codex_dependency=ensure_codex_dependency,
            ensure_claude_dependency=ensure_claude_dependency,
        )

    channel.register_method("config.get", _config_get)
    channel.register_method("config.set", _config_set)
    channel.register_method("config.save_all", _config_save_all)
