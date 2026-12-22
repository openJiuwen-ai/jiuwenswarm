# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

import json
import logging
import os
import re
import secrets
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import portalocker
import yaml
from ruamel.yaml import YAML
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, PlainScalarString

from jiuwenswarm.common.context_window import parse_positive_int
from jiuwenswarm.common.cua_config import is_cua_agent_enabled
from jiuwenswarm.common.kv_cache_affinity_config import (
    APPLICATION_KV_CACHE_CONFIG_KEY,
    KV_CACHE_AFFINITY_ENABLED_KEY,
    get_kv_cache_affinity_application_config,
    prepare_model_affinity_update,
    set_affinity_enabled,
    set_default_model_provider_in_entries,
    validate_affinity_invariant,
)
from jiuwenswarm.common.kv_cache_affinity_config import (
    get_default_model_provider as resolve_default_model_provider,
)
from jiuwenswarm.common.model_config_validation import (
    MODEL_TIMEOUT_FIELDS,
    invalid_model_execution_fields,
    is_valid_model_vision_config,
    parse_model_bool,
)
from jiuwenswarm.common.observability_config import migrate_legacy_observability_config
from jiuwenswarm.common.security.security_gateway import (
    MEDIA_MODEL_SECTIONS,
    encrypt_model_api_key,
    get_security_gateway_crypto_provider,
    is_media_model_api_key_reference,
    is_secret_reference,
    resolve_secret_reference,
)
from jiuwenswarm.common.paths import (
    get_config_dir,
    get_config_file,
    get_gateway_config_file,
)
from jiuwenswarm.common.runtime_model_config import apply_runtime_model_config
from jiuwenswarm.common.security.base_crypto import get_crypto_provider
from jiuwenswarm.common.utils import refresh_external_cli_state_sidecar

logger = logging.getLogger(__name__)

# Prefix of an exec: credential reference (see common/credentials/resolver.py).
# Declared locally so the hot resolve_env_vars path needs no credentials
# import to test the prefix; registry/resolver are imported lazily only after
# the prefix matches.
EXEC_PREFIX = "exec:"


def _model_crypto_provider():
    """Provider for model api_key values.

    A security-gateway-backed provider wins when the feature is enabled; the
    legacy extension bridge stays in place for every other field and for
    deployments that have not opted in.
    """
    provider = get_security_gateway_crypto_provider()
    if provider is not None:
        return provider
    return get_crypto_provider()


def _is_model_api_key_leaf(path: str) -> bool:
    return path.endswith(".model_client_config.api_key") or path.endswith(".model_config.api_key")


def _media_model_section_for_path(field_path: str | tuple) -> str:
    path = ".".join(field_path) if isinstance(field_path, tuple) else str(field_path or "")
    if not _is_model_api_key_leaf(path):
        return ""
    for section in MEDIA_MODEL_SECTIONS:
        if path.startswith(f"models.{section}."):
            return section
    return ""


def _is_model_api_key_field_path(field_path: str | tuple) -> bool:
    """Whether a leaf belongs to a bound model section's api_key field.

    ``image_gen`` uses its fixed section name as the binding id because the
    entry has no ``model_id``; callers decrypt it through
    ``_decrypt_media_model_sections`` after ``resolve_env_vars`` defers the
    reference.  The ``model_config`` alias is only recognized for that media
    section; defaults/agentos decrypt only ``model_client_config``.
    """
    path = ".".join(field_path) if isinstance(field_path, tuple) else str(field_path or "")
    if any(path.startswith(f"models.{section}.") for section in ("defaults", "default", "agentos")):
        return path.endswith(".model_client_config.api_key")
    if any(path.startswith(f"models.{section}.") for section in MEDIA_MODEL_SECTIONS):
        return _is_model_api_key_leaf(path)
    return False


def _decrypt_model_api_key(
    value: str,
    *,
    field_path: str = "",
    model_id: str = "",
    api_base: str = "",
    media_section: str = "",
) -> str:
    """Decrypt a stored model api_key without ever returning its reference."""
    if is_secret_reference(value):
        if media_section:
            if not is_media_model_api_key_reference(value, media_section):
                # Older hand-written references in media sections follow the
                # generic sg:// path instead of this section's binding.
                return resolve_secret_reference(value, field_path=field_path)
            resolved_api_base = resolve_env_vars(str(api_base or "")) if api_base else ""
            return resolve_secret_reference(
                value,
                field_path=field_path,
                media_section=media_section,
                expected_api_base=str(resolved_api_base or ""),
            )
        if not model_id:
            logger.warning(
                "Refusing to resolve a model api_key reference without model_id; "
                "the vault binding cannot be verified"
            )
            return ""
        resolved_api_base = resolve_env_vars(str(api_base or "")) if api_base else ""
        return resolve_secret_reference(
            value,
            field_path=field_path,
            expected_model_id=str(model_id or ""),
            expected_api_base=str(resolved_api_base or ""),
        )
    # Non-reference values may be legacy ciphertext; the security-gateway
    # provider only owns sg:// records and must not intercept that path.
    crypto = get_crypto_provider()
    if crypto is None:
        return value
    try:
        return crypto.decrypt(value)
    except Exception:
        logger.warning(
            "Failed to decrypt api_key for model entry; using raw value",
            exc_info=True,
        )
        return value


def _decrypt_media_model_sections(config: dict[str, Any]) -> None:
    """Decrypt bound ``sg://`` references in the media model sections."""
    models = config.get("models")
    if not isinstance(models, dict):
        return
    for section in MEDIA_MODEL_SECTIONS:
        entry = models.get(section)
        if not isinstance(entry, dict):
            continue
        primary_client = entry.get("model_config")
        if not isinstance(primary_client, dict):
            primary_client = entry.get("model_client_config")
        if not isinstance(primary_client, dict):
            continue
        primary_api_base = str(primary_client.get("api_base") or "")
        for client_key in ("model_config", "model_client_config"):
            client = entry.get(client_key)
            if not isinstance(client, dict):
                continue
            key = client.get("api_key")
            if isinstance(key, str) and is_secret_reference(key):
                client["api_key"] = _decrypt_model_api_key(
                    key,
                    field_path=f"models.{section}.{client_key}.api_key",
                    media_section=section,
                    api_base=primary_api_base,
                )


def _encrypt_model_api_key(
    value: str, *, model_id: str = "", api_base: str = "", field_path: str = ""
) -> str:
    """Encrypt a plaintext model api_key via the shared security-gateway helper."""
    return encrypt_model_api_key(
        value,
        crypto=_model_crypto_provider(),
        model_id=model_id,
        api_base=api_base,
        field_path=field_path,
    )


_CONFIG_MODULE_DIR = Path(__file__).parent
CONFIG_YAML_PATH = get_config_file()
SWARMFLOW_ENABLED_CONFIG_PATH = ("modes", "team", "jiuwen_team", "enable_swarmflow")
SWARMFLOW_BUDGET_CONFIG_PATH = ("modes", "team", "jiuwen_team", "swarmflow_budget")
SWARMFLOW_WORKTREE_CONFIG_PATH = ("modes", "team", "jiuwen_team", "worktree", "enabled")
DEFAULT_SWARMFLOW_WORKTREE_ENABLED = False
DEFAULT_SWARMFLOW_ENABLED = False
TEAM_DISPATCH_MODE_CONFIG_PATH = ("modes", "team", "jiuwen_team", "dispatch_mode")
TEAM_TASK_VERIFICATION_CONFIG_PATH = ("modes", "team", "jiuwen_team", "enable_task_verification")
TEAM_MEMBER_MESSAGING_CONFIG_PATH = ("modes", "team", "jiuwen_team", "enable_member_messaging")
TEAM_MEMBER_SUBTASK_DEPTH_CONFIG_PATH = ("modes", "team", "jiuwen_team", "max_subtask_depth")
TEAM_CODE_TODO_REMINDER_DISABLED_CONFIG_PATH = ("modes", "team", "jiuwen_team", "disable_code_todo_reminder")
DEFAULT_TEAM_DISPATCH_MODE = "autonomous"
DEFAULT_TEAM_TASK_VERIFICATION_ENABLED = False
DEFAULT_TEAM_MEMBER_MESSAGING_ENABLED = False
# Depth written when the member-subtask switch is turned on with no depth yet.
DEFAULT_TEAM_MEMBER_SUBTASK_DEPTH = 2
EXTERNAL_CLI_PUBLISH_URL_FRONT_KEY = "external_cli_publish_url"
EXTERNAL_CLI_AGENTS_CONFIG_PATH = ("modes", "team", "jiuwen_team", "external_cli_agents")
EXTERNAL_CLI_PATH_HISTORIES_CONFIG_PATH = ("modes", "team", "jiuwen_team", "external_cli_path_histories")
EXTERNAL_CLI_DISABLED_MODES_CONFIG_PATH = ("modes", "team", "jiuwen_team", "external_cli_disabled_modes")
# Cap per-kind CLI path histories so the config file cannot grow unbounded.
EXTERNAL_CLI_PATH_HISTORY_LIMIT = 10
EXTERNAL_TRANSPORT_CONFIG_PATH = ("modes", "team", "jiuwen_team", "external_transport")
_BUILTIN_EXTERNAL_CLI_AGENTS = ("claude", "codex")
# Keep progressive tool search enabled by default for existing user workspaces
# whose config.yaml predates this switch.
DEFAULT_PROGRESSIVE_TOOL_ENABLED = True
# Opt-in gate for the tool_search retrieval layer: the layer mounts only when
# progressive_tool_enabled (AbilityManager deferred assignment) and this switch
# are both true.
DEFAULT_PROGRESSIVE_TOOL_OPTIMIZE = False
# Check if user workspace exists and use it if configured via env
_user_config = os.getenv("JIUWENSWARM_CONFIG_DIR")
if _user_config:
    _CONFIG_MODULE_DIR = Path(_user_config)
elif get_config_dir().exists():
    _CONFIG_MODULE_DIR = get_config_dir()

# Ensure config directory is in sys.path
if str(_CONFIG_MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(_CONFIG_MODULE_DIR))


def resolve_env_vars(value: Any, *, field_path: str = "") -> Any:
    """递归解析配置中的环境变量替换语法 ${VAR:-default}.

    Args:
        value: 配置值，可能是字符串、字典或列表
        field_path: 当前值在配置树中的点分路径（如
            ``models.defaults.model_client_config.api_key``）。默认空串时
            行为与历史版本完全一致；路径命中凭据注册表且值为 ``exec:``
            引用时查 ``_RESOLVED_SECRETS`` 单例替换（命中即返回，miss
            则投递后台队列并返回空串——分流分支不执行命令）。
            传 tuple 形式（每段一个元素）可避免递归中的路径字符串拼接；
            字符串与 tuple 两种形式等价。

    Returns:
        解析后的值
    """
    if isinstance(value, str):
        # A security-gateway reference is self-describing, so it resolves on
        # any field path — that is what makes the same mechanism usable for
        # future credential fields without a new whitelist.  Model api_keys
        # are the exception: their record is bound to model_id/api_base, so
        # decryption waits for _decrypt_model_entries to supply that context.
        if is_secret_reference(value):
            path = ".".join(field_path) if isinstance(field_path, tuple) else field_path
            # Model api_keys are resolved by _decrypt_model_entries (or
            # _decrypt_media_model_sections for the media sections), which
            # have the model_id/api_base needed to verify the record binding.
            if _is_model_api_key_field_path(path):
                media_section = _media_model_section_for_path(path)
                if media_section and not is_media_model_api_key_reference(value, media_section):
                    # Existing hand-written non-bound references in a media
                    # section keep the old generic resolution behavior.
                    return resolve_secret_reference(value, field_path=path)
                return value
            return resolve_secret_reference(value, field_path=path)
        # Credential exec: references on registered fields resolve via the
        # in-memory store (prewarmed at startup / filled by the save path /
        # the background queue). This branch never runs a subprocess; a miss
        # degrades to "" + a queued background resolve.
        if field_path and value.startswith(EXEC_PREFIX):
            path = ".".join(field_path) if isinstance(field_path, tuple) else field_path
            from jiuwenswarm.common.credentials.registry import is_credential_field

            if is_credential_field(path):
                from jiuwenswarm.common.credentials.resolver import (
                    resolve_credential_ref,
                )

                # A background resolver can fill a missing secret without a file edit.
                scope = _TURN_CONFIG.get()
                if scope is not None:
                    scope.cacheable = False
                return resolve_credential_ref(value, field_path=path)
        if "${" not in value:
            return value
        # 匹配 ${VAR:-default} 格式
        pattern = r'\$\{([^:}]+)(?::-([^}]*))?\}'

        def replace_env(match):
            var_name = match.group(1)
            default = match.group(2)
            current = os.getenv(var_name)
            dependencies = _CONFIG_ENV_READS.get()
            if dependencies is not None:
                dependencies[var_name] = current
            if current and is_secret_reference(current):
                path = ".".join(field_path) if isinstance(field_path, tuple) else field_path
                if not _is_model_api_key_field_path(path):
                    current = resolve_secret_reference(current, field_path=var_name)
                # A model api_key reference from an env var stays a reference
                # so _decrypt_model_entries can verify its binding first.
            else:
                is_need_decrypt = ("api_key" in var_name.lower() or "token" in var_name.lower()) and current
                if is_need_decrypt:
                    try:
                        crypto = get_crypto_provider()
                        if crypto:
                            current = crypto.decrypt(current)
                    except Exception:
                        logger.debug(
                            "Crypto provider unavailable while resolving env var %s; using raw value",
                            var_name,
                            exc_info=True,
                        )
            # Bash: ${VAR:-default} uses default when VAR is unset OR empty.
            # ${VAR} (no :-) keeps getenv behavior; unset -> "".
            if default is not None:
                if current is None or current == "":
                    return default
                return current
            return current if current is not None else ""

        return re.sub(pattern, replace_env, value)
    elif isinstance(value, dict):
        path = tuple(field_path.split(".")) if isinstance(field_path, str) and field_path else tuple(field_path)
        # mcp.servers entries hold ${VAR} placeholders in headers/env that
        # are meant for the CredentialStore (resolved at McpServerConfig build
        # time), NOT for the process env. If resolve_env_vars touches them
        # here, an unset env var collapses ${GITHUB_TOKEN} to "" and the
        # adapter receives ``Authorization: "Bearer "`` — an empty token that
        # httpx rejects as ``Illegal header value b'Bearer '``. Preserve these
        # credential subtrees verbatim on mcp server entries (identified by
        # the transport + name + url/command shape, or the server_id_scope
        # stamp the mcp registry adds).
        mcp_credential_keys = ("headers", "env", "staticHeaders", "static_headers")
        is_mcp_server_entry = (
            "transport" in value
            and "name" in value
            and ("url" in value or "command" in value)
        ) or "server_id_scope" in value
        if is_mcp_server_entry:
            return {
                k: (deepcopy(v) if k in mcp_credential_keys else resolve_env_vars(v, field_path=(*path, str(k))))
                for k, v in value.items()
            }
        if path in (("sandbox",), ("gateway", "adx", "builtin_launch")) and "image_env" in value:
            image_env = value["image_env"]
            if not isinstance(image_env, dict) or any(
                not isinstance(key, str) or not isinstance(item, str) for key, item in image_env.items()
            ):
                raise ValueError("image_env must contain literal string environment values")
            resolved = {
                key: resolve_env_vars(item, field_path=(*path, str(key)))
                for key, item in value.items() if key != "image_env"
            }
            resolved["env"] = {**image_env, **(resolved.get("env") or {})}
            return resolved
        # dict keys extend the field path; list indices are not tracked
        # (the walk keeps its original list comprehension — a glob `*`
        # segment matches both bare and indexed forms). The path is carried
        # as a tuple and joined only at the exec: leaf (see str branch), so
        # non-credential walks pay no per-key string concatenation.
        # Plain scalar leaves cannot contain credentials or substitutions.
        # Avoid building a field path and recursing for every literal on a
        # parsed-YAML cache hit. Containers still get a fresh caller-owned copy.
        return {
            k: v if (
                type(v) in (int, float, bool, bytes, type(None))
                or (
                    isinstance(v, str)
                    and "${" not in v
                    and not v.startswith(EXEC_PREFIX)
                    and not is_secret_reference(v)
                )
            ) else resolve_env_vars(v, field_path=(*path, str(k)))
            for k, v in value.items()
        }
    elif isinstance(value, list):
        # list items keep the parent field_path verbatim (no index segment):
        # the models.defaults list elements produce
        # ``models.defaults.model_client_config.api_key`` inside, which the
        # registry glob already matches — and existing callers that never
        # pass field_path are unaffected (empty default).
        return [resolve_env_vars(item, field_path=field_path) for item in value]
    elif type(value) in (int, float, bool, bytes, type(None)):
        return value
    else:
        return deepcopy(value)


def _normalize_config(config: dict[str, Any] | None) -> None:
    """后处理配置，将需要结构化的字符串字段解析为原生类型。

    例如 custom_headers 在 YAML 中通过环境变量传入时是 JSON 字符串，
    需要统一解析为 dict。
    """
    if config is None:
        return
    models = config.get("models", {})
    if isinstance(models, dict):
        for source, value in models.items():
            entries = value if source in ("defaults", "agentos") and isinstance(value, list) else [value]
            for entry in entries:
                mcc = entry.get("model_client_config") if isinstance(entry, dict) else None
                if not isinstance(mcc, dict):
                    continue
                if "custom_headers" in mcc:
                    mcc["custom_headers"] = _parse_custom_headers(mcc["custom_headers"])
                if source not in ("default", "defaults", "agentos"):
                    continue
                if mcc.get("supports_vision") is not None:
                    supports_vision = parse_model_bool(mcc["supports_vision"])
                    if supports_vision is None:
                        mcc.pop("supports_vision")
                    else:
                        mcc["supports_vision"] = supports_vision
                mco = entry.get("model_config_obj")
                if isinstance(mco, dict):
                    max_tokens = parse_positive_int(mco.get("max_tokens"))
                    if max_tokens is not None:
                        mco["max_tokens"] = max_tokens

    react = config.get("react", {})
    if isinstance(react, dict):
        mcc = react.get("model_client_config")
        if isinstance(mcc, dict) and "custom_headers" in mcc:
            mcc["custom_headers"] = _parse_custom_headers(mcc["custom_headers"])
    kv_cfg = get_kv_cache_affinity_application_config(config)
    if kv_cfg.get(KV_CACHE_AFFINITY_ENABLED_KEY, False):
        valid, failures = validate_affinity_invariant(config)
        if not valid:
            logger.warning(
                "KV cache affinity configuration failed closed: %s",
                "; ".join(failures),
            )
            # Runtime-only normalization: preserve the user's file for
            # diagnosis, but never activate an inconsistent configuration.
            kv_cfg[KV_CACHE_AFFINITY_ENABLED_KEY] = False
    # send_file 工具默认开关：web/feishu/xiaoyi 顶层缺 send_file_allowed 时兜底 True。
    channels = config.get("channels")
    if channels is None:
        channels = {}
        config["channels"] = channels
    for _ch in ("web", "feishu", "xiaoyi"):
        _ch_conf = channels.get(_ch)
        if not isinstance(_ch_conf, dict):
            _ch_conf = {}
            channels[_ch] = _ch_conf
        if _ch_conf.get("send_file_allowed") is None:
            _ch_conf["send_file_allowed"] = True


# Parsed YAML per file path, keyed on the file's identity so an edit — by this
# process or any other — invalidates it. Resolved snapshots additionally carry
# the values of referenced environment variables and crypto-provider identity.
# Runtime model overrides and AgentOS deployment defaults are applied afresh
# after that cache, and callers always receive independent mutable snapshots.
_FileStamp = tuple[int, int, int, int, int]
_YAML_PARSE_CACHE: dict[str, tuple[_FileStamp, dict[str, Any]]] = {}
_YAML_PARSE_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True)
class _ResolvedConfig:
    stamp: _FileStamp
    names: tuple[str, ...]
    values: tuple[str | None, ...]
    crypto_provider: Any
    reader: Any
    config: dict[str, Any]


_RESOLVED_CONFIG_CACHE: dict[str, _ResolvedConfig] = {}


def _config_env_names(value: Any) -> set[str]:
    if isinstance(value, str):
        return {match.group(1) for match in re.finditer(r'\$\{([^:}]+)(?::-([^}]*))?\}', value)}
    values: Iterable[Any]
    if isinstance(value, dict):
        values = value.values()
    elif isinstance(value, list):
        values = value
    else:
        return set()
    names: set[str] = set()
    for item in values:
        names.update(_config_env_names(item))
    return names


def _contains_exec_reference(value: Any) -> bool:
    """Keep asynchronously resolved credentials out of normalized snapshots."""
    if isinstance(value, str):
        return value.startswith(EXEC_PREFIX)
    if isinstance(value, dict):
        return any(_contains_exec_reference(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_exec_reference(item) for item in value)
    return False


def _contains_secret_reference(value: Any) -> bool:
    """Keep vault-resolved values out of normalized snapshots."""
    if isinstance(value, str):
        return is_secret_reference(value)
    if isinstance(value, dict):
        return any(_contains_secret_reference(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_secret_reference(item) for item in value)
    return False


def _has_credential_env_refs(names: Iterable[str]) -> bool:
    """Keep decryption live when a crypto extension changes behind its bridge."""
    return any(
        "api_key" in name.lower()
        or "token" in name.lower()
        or is_secret_reference(os.getenv(name))
        for name in names
    )


def _resolved_config(path: Path | None = None) -> dict[str, Any]:
    """Cache normalization, while every caller retains its own mutable snapshot."""
    path = path or Path(get_config_file())
    key, stamp = str(path), _yaml_file_stamp(path)
    provider = get_crypto_provider()
    reader = _read_with_retry
    with _YAML_PARSE_CACHE_LOCK:
        cached = _RESOLVED_CONFIG_CACHE.get(key)
        parsed = _YAML_PARSE_CACHE.get(key)
    if cached is not None and parsed is not None and stamp is not None:
        current_file = cached.stamp == stamp == parsed[0]
        current_readers = cached.crypto_provider is provider and cached.reader is reader
        reusable_snapshot = (
            current_file and current_readers and not _has_credential_env_refs(cached.names)
        )
        if reusable_snapshot and cached.values == tuple(os.getenv(name) for name in cached.names):
            dependencies = _CONFIG_ENV_READS.get()
            if dependencies is not None:
                dependencies.update(zip(cached.names, cached.values))
            return deepcopy(cached.config)
    base = reader(path)
    names = tuple(sorted(_config_env_names(base)))
    values = tuple(os.getenv(name) for name in names)
    resolved = resolve_env_vars(base)
    _normalize_config(resolved)
    _decrypt_media_model_sections(resolved)
    # Credential resolvers and crypto extensions can recover without any YAML,
    # environment or bridge identity change. Reuse only their parsed YAML.
    live_credentials = (
        _contains_exec_reference(base)
        or _contains_secret_reference(base)
        or _has_credential_env_refs(names)
    )
    if live_credentials and _TURN_CONFIG.get() is not None:
        _TURN_CONFIG.get().cacheable = False
    if stamp is not None and not live_credentials and _yaml_file_stamp(path) == stamp:
        if (values == tuple(os.getenv(name) for name in names)
                and get_crypto_provider() is provider and _read_with_retry is reader):
            with _YAML_PARSE_CACHE_LOCK:
                # Bound snapshots when one process serves changing workspaces.
                if key not in _RESOLVED_CONFIG_CACHE and len(_RESOLVED_CONFIG_CACHE) >= 16:
                    _RESOLVED_CONFIG_CACHE.pop(next(iter(_RESOLVED_CONFIG_CACHE)))
                _RESOLVED_CONFIG_CACHE[key] = _ResolvedConfig(
                    stamp, names, values, provider, reader, deepcopy(resolved))
    return resolved


def _yaml_file_stamp(filepath: Path) -> _FileStamp | None:
    """Return the identity a cached parse of this file is keyed on.

    Args:
        filepath: YAML file to stamp.

    Returns:
        File identity, size and timestamps, or None when the file cannot be stat'd — in which
        case the caller must not use or populate the cache.
    """
    try:
        stat_result = filepath.stat()
    except OSError:
        return None
    return (
        stat_result.st_dev, stat_result.st_ino, stat_result.st_size,
        stat_result.st_mtime_ns, stat_result.st_ctime_ns,
    )


def _read_with_retry(
    filepath: Path, max_attempts: int = 3, *, resolve_environment: bool = False,
) -> dict[str, Any]:
    """读取 YAML，遇解析错误重试（应对跨进程写竞态）。

    解析结果按文件身份（mtime + size）缓存；调用方会就地修改返回值
    （``_normalize_config`` 即是）。环境变量解析会新建返回树，原始读取则返回深拷贝。

    Args:
        filepath: 待读取的 YAML 文件路径。
        max_attempts: 解析失败时的最大尝试次数。
        resolve_environment: 在创建调用方副本的过程中解析环境变量。

    Returns:
        解析后的字典；文件为空时返回空字典。
    """
    stamp = _yaml_file_stamp(filepath)
    cache_key = str(filepath)
    if stamp is not None:
        with _YAML_PARSE_CACHE_LOCK:
            cached = _YAML_PARSE_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            return resolve_env_vars(cached[1]) if resolve_environment else deepcopy(cached[1])

    for attempt in range(max_attempts):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                from jiuwenswarm.common.yaml_utils import safe_yaml_load

                parsed = safe_yaml_load(f) or {}
            if stamp is not None:
                with _YAML_PARSE_CACHE_LOCK:
                    _YAML_PARSE_CACHE[cache_key] = (stamp, deepcopy(parsed))
            return resolve_env_vars(parsed) if resolve_environment else parsed
        except yaml.YAMLError:
            if attempt < max_attempts - 1:
                time.sleep(0.05 * (attempt + 1))
                continue
            raise
    return {}


_CONFIG_WARMED = threading.Event()


def warm_up_config() -> None:
    """Import the Symphony layer and build the config once, off the request path.

    The first ``get_config`` imports ``openjiuwen.symphony`` (tens of seconds on a
    cold cache) and runs the Symphony validation. Startup calls this in a daemon
    thread so the import overlaps service construction instead of blocking the
    event loop when the first settings request arrives.
    """
    if _CONFIG_WARMED.is_set():
        return
    started = time.monotonic()
    try:
        from jiuwenswarm.common import symphony_config  # noqa: F401 - warm the heavy import

        get_config()
    except Exception:  # noqa: BLE001 - a broken config must not stop warm-up retries elsewhere
        logger.warning("[Config] warm-up failed", exc_info=True)
    finally:
        _CONFIG_WARMED.set()
        logger.info("[Config] warm-up finished in %.2fs", time.monotonic() - started)


def start_config_warm_up() -> None:
    """Start the one-shot config warm-up in a daemon thread."""
    threading.Thread(target=warm_up_config, name="config-warmup", daemon=True).start()


def _bind_runtime_sandbox(sandbox: dict | None, deployment: dict) -> dict:
    """Retain static user settings while applying managed node connectivity."""
    managed = deployment.get("managed_connection")
    if not isinstance(managed, dict):
        if "managed_connection" in deployment:
            raise ValueError("managed_connection must be a mapping")
        return {**deployment, **sandbox} if isinstance(sandbox, dict) else deployment
    if not isinstance(sandbox, dict) or str(sandbox.get("type", "")).strip().lower() != deployment.get("type"):
        raise ValueError("AgentOS workspace sandbox requires deployment migration before startup")
    context_file = os.getenv(managed["context_file_env"], "").strip()
    if context_file:
        with open(context_file, encoding="utf-8") as stream:
            node = json.load(stream)
        ingress = node.get("ingress_url")
    else:
        ingress = os.getenv(managed["url_env"], "").strip()
    if not isinstance(ingress, str) or not ingress:
        raise ValueError("Managed sandbox requires a launcher-injected node endpoint")
    return _bind_sandbox_connection(sandbox, ingress, context_file, managed,
                                   deployment.get("launcher_config"))


def _bind_sandbox_connection(sandbox: dict, ingress: str, context_file: str, managed: dict,
                            launcher_config: dict | None = None) -> dict:
    parsed = urlsplit(ingress)
    has_http_endpoint = parsed.scheme in ("http", "https") and bool(parsed.hostname)
    has_credentials = bool(parsed.username or parsed.password)
    has_resource = parsed.path not in ("", "/") or bool(parsed.query or parsed.fragment)
    if not has_http_endpoint or has_credentials or has_resource:
        raise ValueError("Managed sandbox ingress must be an HTTP(S) origin")
    result = deepcopy(sandbox)
    connection = result.get("connection") or {}
    if not isinstance(connection, dict):
        raise ValueError("sandbox.connection must be a mapping")
    connection = {key: value for key, value in connection.items()
                  if key not in managed.get("replace_connection_fields", [])}
    use_tls = parsed.scheme == "https"
    connection.update(use_tls=use_tls, verify_tls=use_tls)
    result.update(url=ingress, connection=connection)
    result.pop("endpoint_file", None)
    if context_file:
        result["endpoint_file"] = context_file
    if isinstance(result.get("env"), dict):
        credential_fields = managed.get("credential_fields") or []
        result["env"] = {key: value for key, value in result["env"].items()
                         if key not in credential_fields}
    if launcher_config is not None:
        result["launcher_config"] = deepcopy(launcher_config)
    return result


@dataclass
class TurnConfigSnapshot:
    """Own validated YAML until the stream closes, independent of the consuming task."""

    cacheable: bool = field(default=True, init=False)
    snapshot: tuple[Path, _FileStamp, dict[str, str | None], dict[str, Any]] | None = field(
        default=None, init=False, repr=False,
    )

    @classmethod
    def for_stream(cls) -> "TurnConfigSnapshot":
        """Seed a separate stream lifetime from the current admission read."""
        parent = _TURN_CONFIG.get()
        child = cls()
        if parent is not None and parent.cacheable:
            # The snapshot is private. get_config copies its tree and checks
            # the path, stamp and environment before applying model overrides.
            child.snapshot = parent.snapshot
        return child

    @contextmanager
    def bind(self) -> Iterator[None]:
        """Bind only while advancing the stream, never across a yield."""
        token = _TURN_CONFIG.set(self)
        try:
            yield
        finally:
            _TURN_CONFIG.reset(token)

    def close(self) -> None:
        """Revoke the snapshot even for detached tasks inheriting this context."""
        self.cacheable = False
        self.snapshot = None


_TURN_CONFIG: ContextVar[TurnConfigSnapshot | None] = ContextVar("turn_config", default=None)
_CONFIG_ENV_READS: ContextVar[dict[str, str | None] | None] = ContextVar("config_env_reads", default=None)


@contextmanager
def turn_config_scope() -> Iterator[None]:
    """Share validated YAML during assembly or a stream advance, including awaited I/O."""
    current = _TURN_CONFIG.get()
    if current is not None and current.cacheable:
        yield
        return
    with closing(TurnConfigSnapshot()) as scope, scope.bind():
        yield


def _validated_turn_config(scope: TurnConfigSnapshot, path: Path, stamp: _FileStamp) -> dict[str, Any] | None:
    """Borrow the private snapshot for a scalar read or a defensive copy."""
    previous = scope.snapshot
    if previous is not None and previous[:2] == (path, stamp) and all(
        os.getenv(key) == value for key, value in previous[2].items()
    ):
        return previous[3]
    return None


def configured_language() -> str | None:
    """Read only the language without duplicating the whole model and tool tree."""
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    scope = _TURN_CONFIG.get()
    has_cache_scope = scope is not None and scope.cacheable and scope.snapshot is not None
    if has_cache_scope and not is_agentos_runtime():
        path = get_config_file()
        stamp = _yaml_file_stamp(path)
        if stamp is not None:
            config = _validated_turn_config(scope, path, stamp)
            if config is not None:
                return config.get("preferred_language")
    return (get_config() or {}).get("preferred_language")


def get_config() -> dict[str, Any]:
    """Return a private configuration with this caller's model overrides."""
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    path = get_config_file()
    scope = _TURN_CONFIG.get()
    # Managed sandbox connectivity can change via an external context file.
    if scope is None or not scope.cacheable or is_agentos_runtime():
        return apply_runtime_model_config(_load_config(path))

    stamp = _yaml_file_stamp(path)
    if stamp is None:
        return apply_runtime_model_config(_load_config(path))
    previous = _validated_turn_config(scope, path, stamp)
    if previous is not None:
        return apply_runtime_model_config(deepcopy(previous))

    environment: dict[str, str | None] = {}
    token = _CONFIG_ENV_READS.set(environment)
    try:
        config = _load_config(path)
    finally:
        _CONFIG_ENV_READS.reset(token)
    if scope.cacheable:
        scope.snapshot = (path, stamp, environment, deepcopy(config))
    return apply_runtime_model_config(config)


_validated_symphony: tuple[Path, str] | None = None


def _validate_symphony(config: dict[str, Any]) -> None:
    """Memoize successful validation only. Runtime consumers still resolve live paths."""
    from jiuwenswarm.common.paths import get_agent_workspace_dir
    from jiuwenswarm.common.symphony_config import load_symphony_config

    global _validated_symphony
    raw = config["symphony"]
    try:
        encoded = json.dumps(raw, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        load_symphony_config(config)
        return
    # Nested expansion and relative paths may depend on the ambient process.
    if any(marker in encoded for marker in ("$", "%", "~")):
        load_symphony_config(config)
        return
    key = (get_agent_workspace_dir(), encoded)
    if _validated_symphony != key:
        load_symphony_config(config)
        _validated_symphony = key


def _load_config(path: Path) -> dict[str, Any]:
    """读取并解析 config.yaml（锁保护 + 跨进程降级重试）。"""
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    config_base = _resolved_config(path)

    if is_agentos_runtime():
        for section, env_key in (
            ("code_graph", "JIUWENSWARM_AGENTOS_CODE_GRAPH_CONFIG"),
            ("sandbox", "JIUWENSWARM_AGENTOS_SANDBOX_CONFIG"),
        ):
            try:
                defaults = json.loads(os.getenv(env_key, "{}"))
            except (ValueError, TypeError):
                logger.warning("Ignoring malformed AgentOS %s deployment config", section)
                continue
            if isinstance(defaults, dict) and defaults:
                local = config_base.get(section)
                if section == "sandbox":
                    if defaults.get("type") == "adx-environment" and "managed_connection" not in defaults:
                        raise ValueError("AgentOS ADX deployment requires managed_connection")
                    config_base[section] = _bind_runtime_sandbox(local, defaults)
                else:
                    config_base[section] = {**defaults, **local} if isinstance(local, dict) else defaults

    if "symphony" in config_base:
        from jiuwenswarm.common.symphony_config import migrate_legacy_symphony_config
        if isinstance(config_base["symphony"], dict):
            config_base["symphony"] = migrate_legacy_symphony_config(config_base["symphony"])
        _validate_symphony(config_base)
    return config_base


def get_config_without_symphony() -> dict[str, Any]:
    """Resolve config.yaml without the Symphony layer.

    The startup supervisor and the system-plugin recovery sidecar only read a
    few non-Symphony sections. Resolving Symphony imports
    ``openjiuwen.symphony`` (tens of MB of heap and seconds on a cold cache),
    which those processes never use, so they take this lighter path instead.
    """
    return apply_runtime_model_config(_resolved_config())


def get_configured_read_image_multimodal(
    config: dict[str, Any] | None = None,
) -> bool | None:
    """Return the explicit native-image policy, or ``None`` for auto mode."""

    resolved = config if isinstance(config, dict) else get_config()
    react = resolved.get("react")
    value = (
        react.get("enable_read_image_multimodal")
        if isinstance(react, dict)
        else None
    )
    return value if isinstance(value, bool) else None


def get_config_raw():
    """读 config.yaml 原始内容（不解析环境变量），供局部更新后写回。"""
    return _read_with_retry(CONFIG_YAML_PATH)


def _resolve_updater_config_path() -> Path:
    """Resolve the active updater config file, preferring Gateway's config-gateway.yaml."""
    gateway_config = get_gateway_config_file()
    if gateway_config.is_file():
        return gateway_config
    return CONFIG_YAML_PATH


def get_updater_config_raw() -> dict[str, Any]:
    """Read raw config for updater settings from config-gateway.yaml when present.

    Falls back to ``config/config.yaml`` if ``config-gateway.yaml`` exists but
    omits or empties its ``updater`` mapping.
    """
    target = _resolve_updater_config_path()
    if target == CONFIG_YAML_PATH:
        return get_config_raw()
    gateway_raw = _read_with_retry(target)
    if (
        isinstance(gateway_raw, dict)
        and isinstance(gateway_raw.get("updater"), dict)
        and gateway_raw["updater"]
    ):
        return gateway_raw
    legacy_raw = get_config_raw()
    if (
        isinstance(legacy_raw, dict)
        and isinstance(legacy_raw.get("updater"), dict)
        and legacy_raw["updater"]
    ):
        return legacy_raw
    return gateway_raw


def get_default_model_provider(config: dict[str, Any] | None) -> str:
    return resolve_default_model_provider(config)


def validate_persisted_kv_cache_affinity() -> tuple[bool, list[str]]:
    """Validate the persisted KVC invariant after a config write."""
    raw = get_config_raw()
    return validate_affinity_invariant(resolve_env_vars(raw))


def set_config(config):
    with open(CONFIG_YAML_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)


def _get_evolution_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Return the canonical ``react.evolution`` mapping.

    Evolution settings deliberately have one source of truth.  In particular,
    the historical top-level ``evolution`` mapping and the old environment
    overrides are not consulted here; this keeps a stale deployment variable
    from changing a running agent's capability set.
    """
    if not isinstance(config, dict):
        return {}
    react_config = config.get("react")
    if not isinstance(react_config, dict):
        return {}
    evolution_config = react_config.get("evolution")
    return evolution_config if isinstance(evolution_config, dict) else {}


def get_skill_evolution_enabled(config: dict[str, Any] | None) -> bool:
    """Return the canonical ``react.evolution.skill_evolution`` switch."""
    return _get_evolution_config(config).get("skill_evolution") is True


def get_symphony_evolution_enabled(config: dict[str, Any] | None) -> bool:
    """Read the persisted Discover SkillPack setting without deployment overrides."""

    from jiuwenswarm.common.symphony_config import load_symphony_config
    resolved = load_symphony_config(config or {})
    return resolved.orchestration.experience.enabled


def coerce_config_bool(value: Any, default: bool) -> bool:
    """Parse yaml/json/env booleans; treat ``"false"`` / ``"0"`` as False."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
    return default


def _get_ttse_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Return the TTSE config block from a full yaml or a react-section cache."""
    if not isinstance(config, dict):
        return {}
    react_config = config.get("react")
    if isinstance(react_config, dict) and isinstance(react_config.get("ttse"), dict):
        return react_config["ttse"]
    ttse_config = config.get("ttse")
    if isinstance(ttse_config, dict):
        return ttse_config
    return {}


def get_ttse_enabled(config: dict[str, Any] | None) -> bool:
    """Return whether TTSE (FACT/TIP) rail should be mounted.

    Opt-in: missing / unset ``enabled`` is False.
    Reads ``react.ttse.enabled`` first, then top-level ``ttse.enabled``.
    """
    return coerce_config_bool(_get_ttse_config(config).get("enabled"), False)


def get_ttse_embedding_config(config: dict[str, Any] | None) -> dict[str, str]:
    """Return normalized ``react.ttse.embedding`` fields for TTSE retrieval.

    Expects ``api_key`` / ``base_url`` / ``model``. Returns an empty dict when
    the block is missing or any required field is blank after strip (caller
    should leave embedding disabled and fall back to BM25 / whole-bank paths).
    """
    ttse = _get_ttse_config(config)
    raw = ttse.get("embedding")
    if not isinstance(raw, dict):
        return {}
    api_key = str(raw.get("api_key") or "").strip()
    base_url = str(raw.get("base_url") or "").strip()
    model = str(raw.get("model") or "").strip()
    if not (api_key and base_url and model):
        return {}
    return {"api_key": api_key, "base_url": base_url, "model": model}


def is_subagent_runtime_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return ``react.subagent_runtime.enabled`` for persistent subagent tools."""
    cfg = config or get_config()
    react = cfg.get("react") if isinstance(cfg, dict) else None
    runtime_cfg = react.get("subagent_runtime") if isinstance(react, dict) else None
    if not isinstance(runtime_cfg, dict):
        return False
    return coerce_config_bool(runtime_cfg.get("enabled"), False)


def get_progressive_tool_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return whether the ProgressiveToolRail is enabled for an agent.

    The switch is the top-level ``progressive_tool_enabled`` key in
    ``config.yaml``.  A missing key keeps the historical enabled-by-default
    behavior for workspaces initialized before this setting was introduced.
    """
    if not isinstance(config, dict):
        return DEFAULT_PROGRESSIVE_TOOL_ENABLED

    value = config.get("progressive_tool_enabled", DEFAULT_PROGRESSIVE_TOOL_ENABLED)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
    return bool(value)


def get_progressive_tool_optimize(config: dict[str, Any] | None = None) -> bool:
    """Return the top-level ``progressive_tool_optimize`` switch.

    Opt-in companion to ``progressive_tool_enabled``: the ``tool_search``
    retrieval layer requires both switches so AbilityManager's deferred
    assignment can stay armed while the retrieval layer stays off.
    """
    if not isinstance(config, dict):
        return DEFAULT_PROGRESSIVE_TOOL_OPTIMIZE

    value = config.get("progressive_tool_optimize", DEFAULT_PROGRESSIVE_TOOL_OPTIMIZE)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
    return bool(value)


def is_tool_retrieval_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return whether the ``tool_search`` progressive disclosure is enabled.

    True only when both top-level switches are true: ``progressive_tool_enabled``
    (AbilityManager deferred assignment) and ``progressive_tool_optimize`` (the
    retrieval layer itself). ``true`` mounts ``tool_search`` and hides deferred tools until discovered.
    ``false`` disables it and every tool stays direct.
    """

    return get_progressive_tool_enabled(config) and get_progressive_tool_optimize(config)


def update_progressive_tool_optimize_in_config(enabled: bool) -> None:
    """Atomically update the top-level ``progressive_tool_optimize`` switch."""

    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        data["progressive_tool_optimize"] = bool(enabled)
        return data

    update_config(mutator)


def get_endpoint_profile_overrides(config: dict[str, Any] | None = None) -> dict[str, str]:
    """Return the user-configured ``api_base host -> endpoint_profile`` map.

    Read from the top-level ``endpoint_profile_overrides`` key in
    ``config.yaml``. Used for self-hosted gateways whose thinking-control
    dialect (e.g. DashScope-style ``enable_thinking``) cannot be inferred
    from the host name; no host is built into the source code. Hosts are
    normalized to lowercase; blank entries are dropped.
    """
    cfg = config if isinstance(config, dict) else get_config()
    raw = cfg.get("endpoint_profile_overrides")
    if not isinstance(raw, dict):
        return {}
    overrides: dict[str, str] = {}
    for host, profile in raw.items():
        host_key = str(host or "").strip().lower()
        profile_value = str(profile or "").strip()
        if host_key and profile_value:
            overrides[host_key] = profile_value
    return overrides


def get_evolution_review_feedback_min_confidence(config: dict[str, Any] | None) -> float:
    """Return the minimum confidence required for reviewer-driven evolution."""

    raw = _get_evolution_config(config).get("review_feedback_min_confidence", 0.7)
    try:
        return max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return 0.7


def get_evolution_auto_save_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return the evolution auto-save policy implied by the permission profile."""
    permissions = config.get("permissions") if isinstance(config, dict) else None
    return isinstance(permissions, dict) and permissions.get("enabled") is False


def _ensure_evolution_config(data: dict[str, Any]) -> dict[str, Any]:
    react = data.get("react")
    if not isinstance(react, dict):
        react = {}
        data["react"] = react
    evolution = react.get("evolution")
    if not isinstance(evolution, dict):
        evolution = {}
        react["evolution"] = evolution
    return evolution


def update_skill_evolution_enabled_in_config(enabled: bool) -> None:
    """Atomically update the canonical evolution capability switch."""

    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        _ensure_evolution_config(data)["skill_evolution"] = bool(enabled)
        return data

    update_config(mutator)


def update_ttse_enabled_in_config(enabled: bool) -> None:
    """Atomically update the canonical ``react.ttse.enabled`` switch."""

    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        react = data.get("react")
        if not isinstance(react, dict):
            react = {}
            data["react"] = react
        ttse = react.get("ttse")
        if not isinstance(ttse, dict):
            ttse = {}
            react["ttse"] = ttse
        ttse["enabled"] = bool(enabled)
        return data

    update_config(mutator)


def set_auto_memory_enabled(enabled: bool) -> None:
    """Set auto-memory enabled status in config.

    Args:
        enabled: True to enable, False to disable.
    """
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    data["auto_memory_enabled"] = enabled
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def load_yaml_round_trip(config_path: Path):
    """ruamel 加载 config，保留注释与格式。"""
    rt = YAML()
    rt.preserve_quotes = True
    # Windows readers deny replacement while their file handle is open. Parsing
    # ruamel's full document can outlive the writer's retry window, so release
    # the handle after taking a complete snapshot, before constructing YAML nodes.
    return rt.load(config_path.read_text(encoding="utf-8"))


def dump_yaml_round_trip(config_path: Path, data: Any) -> None:
    """ruamel 写回 config，保留注释与格式（原子写入：临时文件 + os.replace）。"""
    rt = YAML()
    rt.preserve_quotes = True
    rt.default_flow_style = False
    rt.indent(mapping=2, sequence=4, offset=2)
    rt.width = 4096
    tmp = config_path.with_name(f"{config_path.stem}.{uuid.uuid4().hex}.yaml.tmp")
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime
    mode = config_path.stat().st_mode & 0o777 if is_agentos_runtime() and config_path.exists() else None
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            if mode is not None:
                # Prepared AgentOS configuration can contain private business credentials.
                os.fchmod(f.fileno(), mode)
            rt.dump(data, f)
        _atomic_replace(tmp, config_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    # config.yaml 的唯一写出口：落盘后同步三方 agent 状态旁路，覆盖所有更新
    # 路径（agents/histories/prune/teams/builtin_models/reset）。仅对主配置
    # 文件生效——其它 yaml 落盘不含该配置节，镜像空态会覆盖旁路。
    # 旁路刷新的首参是要读取的 config.yaml 路径，workspace 取其上两级
    # （config/config.yaml → 数据目录），不能传数据目录本身（!10406 检视）。
    if Path(config_path) == Path(CONFIG_YAML_PATH):
        refresh_external_cli_state_sidecar(config_path, Path(config_path).parent.parent)


def _atomic_replace(src: Path, dst: Path, max_attempts: int = 10) -> None:
    """os.replace 重试：应对 Windows 下目标文件被并发占用导致的 PermissionError。

    max_attempts 为总尝试次数（含首次），非重试次数；至少尝试 1 次。
    """
    for attempt in range(max(1, max_attempts)):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == max(1, max_attempts) - 1:
                raise
            time.sleep(0.002 * (attempt + 1))


# 进程内不可重入锁。portalocker 文件锁同样不可同进程重入，
# update_config 和 migrate_config_from_template 均会获取此锁。持锁期间
# （包括 update_config 的 mutator）不得调用它们，或任何再次获取此锁的函数
# （如 ensure_defaults_list_in_config / update_default_models_in_config），
# 否则同进程二次获取锁会死锁。展示用数据请在事务外、另起独立事务读取。
_CONFIG_WRITE_LOCK = threading.Lock()


def _config_lock_path(config_path: Path) -> Path:
    """锁文件路径跟随当前 CONFIG_YAML_PATH，避免模块加载时静态绑定。"""
    return config_path.with_name(f"{config_path.stem}.lock")


@contextmanager
def config_write_lock(*, lock_timeout: float = 10.0, config_path: Path | None = None):
    """Share the Global write boundary with layered permission transactions."""
    if not _CONFIG_WRITE_LOCK.acquire(timeout=lock_timeout):
        raise TimeoutError("config write lock timed out")
    try:
        with portalocker.Lock(
            str(_config_lock_path(config_path or CONFIG_YAML_PATH)), timeout=lock_timeout
        ):
            from jiuwenswarm.common.config_persistence import (
                recover_multimodal_transaction,
            )

            recover_multimodal_transaction(config_path or CONFIG_YAML_PATH)
            yield
    finally:
        _CONFIG_WRITE_LOCK.release()


def update_config(mutator, *, lock_timeout: float = 10.0) -> Any:
    """跨进程互斥地读-改-写 config.yaml。

    portalocker 文件锁防跨进程并发（AgentServer+Gateway 两个 PID 同时写），
    threading.Lock 防同进程多线程。整个 load→mutate→dump 在锁内为原子临界区。

    警告：双层锁均不可重入。mutator 内不得调用任何会再次进入 update_config
    的函数（ensure_defaults_list_in_config、update_default_models_in_config 等），
    否则同进程二次获取锁将死锁。如需在写盘后读取展示数据，请在 update_config
    返回后另起一次独立调用（此时锁已释放，安全）。
    """
    with config_write_lock(lock_timeout=lock_timeout):
        data = load_yaml_round_trip(CONFIG_YAML_PATH)
        if data is None:
            data = {}
        new_data = mutator(data)
        if new_data is None:
            return data
        dump_yaml_round_trip(CONFIG_YAML_PATH, new_data)
        return new_data


# Backward-compat aliases — downstream modules import the underscore-prefixed names
_CONFIG_YAML_PATH = CONFIG_YAML_PATH
_load_yaml_round_trip = load_yaml_round_trip
_dump_yaml_round_trip = dump_yaml_round_trip


def update_health_check_in_config(payload: dict[str, Any]) -> None:
    """只更新 health_check 段并写回。"""
    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        current = data.get("health_check")
        if not isinstance(current, dict):
            current = {}
            data["health_check"] = current
        for key in ("every", "target", "active_hours"):
            if key in payload:
                current[key] = payload[key]
        return data

    update_config(_mutate)


def migrate_legacy_heartbeat_probe_config() -> bool:
    """Move legacy probe keys to health_check without touching heartbeat.jobs."""
    changed = False
    probe_keys = ("every", "target", "active_hours")

    def _mutate(data: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal changed
        legacy = data.get("heartbeat")
        if not isinstance(legacy, dict):
            return None
        present = [key for key in probe_keys if key in legacy]
        if not present:
            return None
        current = data.get("health_check")
        if not isinstance(current, dict):
            current = {}
            data["health_check"] = current
        for key in present:
            current.setdefault(key, legacy[key])
            legacy.pop(key, None)
        if not legacy:
            data.pop("heartbeat", None)
        changed = True
        return data

    update_config(_mutate)
    return changed


def update_channel_in_config(channel_id: str, conf: dict[str, Any]) -> None:
    """只更新 channels[channel_id] 并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "channels" not in data:
        data["channels"] = {}
    channels = data["channels"]
    if channel_id not in channels:
        channels[channel_id] = {}
    section = channels[channel_id]
    for k, v in conf.items():
        section[k] = v
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


_CHANNEL_CONFIG_SYNC_SECTIONS = frozenset({"feishu", "dingtalk", "welink"})
_CHANNEL_APP_LIST_SYNC_SECTIONS = frozenset({"xiaoyi"})


def apply_channel_config_snapshot(channels: Any) -> bool:
    """Merge a Gateway channel snapshot into the local AgentServer config."""
    if not isinstance(channels, dict) or not channels:
        return False

    changed = False

    def _mutate(data: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal changed
        current = data.get("channels")
        if not isinstance(current, dict):
            current = {}
            data["channels"] = current
        for channel_id, section in channels.items():
            if not isinstance(channel_id, str) or not isinstance(section, dict):
                continue
            if channel_id == "feishu_enterprise":
                # feishu_enterprise is a dynamic bot map. Keep only bots present
                # in the snapshot, while preserving local fields on retained bots.
                previous = current.get(channel_id)
                previous = previous if isinstance(previous, dict) else {}
                merged = {}
                for bot_id, bot_conf in section.items():
                    old_bot = previous.get(bot_id)
                    if isinstance(old_bot, dict) and isinstance(bot_conf, dict):
                        bot_conf = {**deepcopy(old_bot), **deepcopy(bot_conf)}
                    else:
                        bot_conf = deepcopy(bot_conf)
                    merged[bot_id] = bot_conf
                current[channel_id] = merged
                changed = True
            elif channel_id in _CHANNEL_CONFIG_SYNC_SECTIONS or channel_id in _CHANNEL_APP_LIST_SYNC_SECTIONS:
                # Gateway owns the app list. Replace apps as a whole; preserve
                # local-only fields such as dingtalk file settings unless the
                # snapshot explicitly provides a replacement.
                target = current.get(channel_id)
                if not isinstance(target, dict):
                    target = {}
                    current[channel_id] = target
                if "apps" in section:
                    target["apps"] = deepcopy(section["apps"])
                elif channel_id in _CHANNEL_CONFIG_SYNC_SECTIONS:
                    target.pop("apps", None)
                for key, value in section.items():
                    if key != "apps":
                        target[key] = deepcopy(value)
                changed = True
            elif "send_file_allowed" in section:
                target = current.get(channel_id)
                if not isinstance(target, dict):
                    target = {}
                    current[channel_id] = target
                target["send_file_allowed"] = deepcopy(section["send_file_allowed"])
                changed = True
        return data if changed else None

    update_config(_mutate)
    return changed


def _as_plain_yaml_str(value: Any) -> Any:
    """字符串写成无引号 plain scalar，避免顶层/apps 因旧值风格（如 ``''``）不一致。"""
    if isinstance(value, str):
        return PlainScalarString(value)
    return value


def update_xiaoyi_runtime_in_config(
    conf: dict[str, Any],
    *,
    api_id: str = "",
    agent_id: str = "",
) -> None:
    """更新 ``channels.xiaoyi`` 运行时身份，并在存在 ``push_id`` 时同步写入 ``apps[]``。

    顶层字段（``last_session_id`` / ``last_task_id`` / ``push_id`` 等）供 cron 等读；
    ``apps[].push_id`` 供频道重启后 ``XiaoyiChannelConfig`` 加载。一次 IO 写完，避免不一致。

    ``apps`` 匹配优先级：``api_id`` → ``agent_id`` → ``is_default`` → 唯一 app。
    """
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "channels" not in data:
        data["channels"] = {}
    channels = data["channels"]
    if "xiaoyi" not in channels or not isinstance(channels["xiaoyi"], dict):
        channels["xiaoyi"] = {}
    section = channels["xiaoyi"]
    for k, v in conf.items():
        section[k] = _as_plain_yaml_str(v)

    push_id = conf.get("push_id")
    if push_id:
        plain_push_id = _as_plain_yaml_str(str(push_id))
        apps = section.get("apps")
        if isinstance(apps, list) and apps:
            target: dict[str, Any] | None = None
            api_id = str(api_id or "").strip()
            agent_id = str(agent_id or "").strip()
            if api_id:
                for app in apps:
                    if isinstance(app, dict) and str(app.get("api_id") or "").strip() == api_id:
                        target = app
                        break
            if target is None and agent_id:
                for app in apps:
                    if isinstance(app, dict) and str(app.get("agent_id") or "").strip() == agent_id:
                        target = app
                        break
            if target is None:
                for app in apps:
                    if isinstance(app, dict) and app.get("is_default", False):
                        target = app
                        break
            if target is None and len(apps) == 1 and isinstance(apps[0], dict):
                target = apps[0]
            if target is not None:
                target["push_id"] = plain_push_id

    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_channel_subsection_in_config(
    channel_id: str,
    subsection_id: str,
    conf: dict[str, Any] | list[Any] | Any,
) -> None:
    """更新 channels[channel_id][subsection_id] 并写回。

    若 ``conf`` 为 dict，则合并（partial update）到现有 subsection 中；
    若为 list 或其他非 dict 类型，则整体替换 subsection。
    """
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "channels" not in data:
        data["channels"] = {}
    channels = data["channels"]
    if channel_id not in channels:
        channels[channel_id] = {}
    section = channels[channel_id]

    if isinstance(conf, dict):
        # 合并（partial update）—— 用于 feishu_enterprise 按 bot 维度保存状态等场景
        if subsection_id not in section:
            section[subsection_id] = {}
        for k, v in conf.items():
            section[subsection_id][k] = v
    else:
        # 整体替换 —— 用于 apps 列表等非 dict 类型
        section[subsection_id] = conf
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def replace_channel_subsection_with_cleanup(
    channel_id: str,
    subsection_id: str,
    conf: dict[str, Any] | list[Any] | Any,
    keep_keys: set[str],
) -> None:
    """整体替换 channels[channel_id][subsection_id] 并清理旧字段，一次 IO 完成。

    写入 subsection 后，删除 channels[channel_id] 下不在 ``keep_keys`` 中的字段。
    用于多应用模式下替换 apps 并清理旧平铺字段，避免两套数据源不一致。
    """
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "channels" not in data:
        data["channels"] = {}
    channels = data["channels"]
    if channel_id not in channels:
        channels[channel_id] = {}
    section = channels[channel_id]

    section[subsection_id] = conf

    for k in list(section.keys()):
        if k not in keep_keys:
            del section[k]

    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_channel_app_field(
    channel_id: str,
    app_identifier: str,
    field_values: dict[str, Any],
    *,
    app_id_key: str = "app_id",
) -> bool:
    """更新 ``channels[channel_id].apps`` 列表中某个 app 条目的字段。

    用于多应用模式下运行时状态（如 ``last_chat_id``、``bot_open_id``）写回
    对应 app 条目，避免所有 app 争抢同一个平铺字段。

    Args:
        channel_id: 通道 ID，如 ``"feishu"`` / ``"xiaoyi"``。
        app_identifier: app 标识值，如 ``"cli_a"``。
        field_values: 要更新的字段 dict，如 ``{"last_chat_id": "oc_xxx"}``。
        app_id_key: 匹配 app 条目的键名，默认 ``"app_id"``。

    Returns:
        ``True`` 表示更新成功，``False`` 表示未找到匹配 app。
    """
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    apps = data.get("channels", {}).get(channel_id, {}).get("apps", [])
    if not isinstance(apps, list):
        return False
    for app in apps:
        if isinstance(app, dict) and app.get(app_id_key) == app_identifier:
            app.update(field_values)
            dump_yaml_round_trip(CONFIG_YAML_PATH, data)
            return True
    return False


def update_preferred_language_in_config(lang: str) -> None:
    """只更新顶层 preferred_language 并写回。仅接受已归一的 ``zh`` / ``en``。"""
    normalized = str(lang or "").strip().lower()
    if normalized not in ("zh", "en"):
        raise ValueError(f"preferred_language must be zh or en, got {lang!r}")
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    data["preferred_language"] = normalized
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def set_preferred_language_in_config_file(config_path: Path, lang: str) -> None:
    """将 preferred_language 写入指定 config.yaml（用于 init 等尚未绑定全局路径的场景）。"""
    normalized = str(lang or "").strip().lower()
    if normalized not in ("zh", "en"):
        raise ValueError(f"preferred_language must be zh or en, got {lang!r}")
    if not config_path.exists():
        return
    data = load_yaml_round_trip(config_path)
    if data.get("preferred_language") == normalized:
        return
    data["preferred_language"] = normalized
    dump_yaml_round_trip(config_path, data)


def update_browser_in_config(updates: dict[str, Any]) -> None:
    """只更新 browser 段（如 chrome_path）并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "browser" not in data:
        data["browser"] = {}
    section = data["browser"]
    for k, v in updates.items():
        section[k] = v
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_browser_decision_in_config(updates: dict[str, Any]) -> None:
    """只更新 browser.decision 中给定的字段，保留阈值等其余字段。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if not isinstance(data.get("browser"), dict):
        data["browser"] = {}
    if not isinstance(data["browser"].get("decision"), dict):
        data["browser"]["decision"] = {}
    for key, value in updates.items():
        data["browser"]["decision"][key] = value
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_context_engine_enabled_in_config(value: bool) -> None:
    """更新 react.context_engine_config.enabled（上下文压缩开关）并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "react" not in data:
        data["react"] = {}
    react = data["react"]
    if "context_engine_config" not in react:
        react["context_engine_config"] = {}
    react["context_engine_config"]["enabled"] = value
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def reconcile_model_affinity(data: dict[str, Any], *, explicit_enable: bool = False) -> None:
    """Validate a complete candidate inside the caller's config write boundary."""
    valid, failures = validate_affinity_invariant(resolve_env_vars(deepcopy(data)))
    if valid:
        return
    if explicit_enable:
        raise ValueError("Cannot enable KV cache affinity: " + "; ".join(failures))
    set_affinity_enabled(data, False)


def update_kv_cache_affinity_enabled_in_config(value: bool) -> None:
    """Reject incompatible activation before writing any configuration."""
    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        set_affinity_enabled(data, value)
        reconcile_model_affinity(data, explicit_enable=value)
        return data
    update_config(_mutate)


def _merge_config_dict(target: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in patch.items():
        if isinstance(value, dict):
            child = target.get(key)
            if not isinstance(child, dict):
                child = {}
                target[key] = child
            _merge_config_dict(child, value)
        else:
            target[key] = value


def update_symphony_in_config(updates: dict[str, Any]) -> None:
    """更新 symphony 配置段并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "symphony" not in data or data["symphony"] is None:
        data["symphony"] = {}
    symphony = data["symphony"]
    _merge_config_dict(symphony, updates)
    from jiuwenswarm.common.symphony_config import load_symphony_config
    load_symphony_config(data)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_skill_retrieval_in_config(updates: dict[str, Any]) -> None:
    """更新 symphony.retrieval 配置段并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "symphony" not in data or data["symphony"] is None:
        data["symphony"] = {}
    symphony = data["symphony"]
    if "retrieval" not in symphony or symphony["retrieval"] is None:
        symphony["retrieval"] = {}
    section = symphony["retrieval"]
    _merge_config_dict(section, updates)
    from jiuwenswarm.common.symphony_config import load_symphony_config
    load_symphony_config(data)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_permissions_enabled_in_config(value: bool) -> None:
    """Persist the legacy permission switch as a canonical manual profile."""
    update_permissions_profile_in_config("default" if value else "full_access")


def update_permissions_profile_in_config(profile: str) -> None:
    """Atomically persist permissions and the derived evolution auto-save value."""
    from jiuwenswarm.common.permission_mode import PERMISSION_PROFILES

    try:
        enabled, mode = PERMISSION_PROFILES[profile]
    except KeyError as exc:
        raise ValueError(f"invalid permissions_profile: {profile}") from exc

    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        permissions = data.get("permissions")
        if not isinstance(permissions, dict):
            permissions = {}
            data["permissions"] = permissions
        permissions["enabled"] = enabled
        permissions["mode"] = mode
        _ensure_evolution_config(data)["auto_save"] = get_evolution_auto_save_enabled(data)
        return data

    update_config(_mutate)


def update_a4p_in_config(updates: dict[str, Any]) -> None:
    """更新 a4p 配置段并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "a4p" not in data or data["a4p"] is None:
        data["a4p"] = {}
    _merge_config_dict(data["a4p"], updates)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_auto_recap_enabled_in_config(value: bool) -> None:
    """更新 auto_recap.enabled（自动回顾开关）并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "auto_recap" not in data:
        data["auto_recap"] = {}
    data["auto_recap"]["enabled"] = value
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_setup_guide_enabled_in_config(value: bool) -> None:
    """原子更新 setup_guide.enabled（Web 首次配置引导开关）。"""
    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        section = data.get("setup_guide")
        if not isinstance(section, dict):
            section = {}
            data["setup_guide"] = section
        section["enabled"] = value
        return data

    update_config(mutator)


def update_rsi_enabled_in_config(value: bool) -> None:
    """原子更新 rsi.enabled（Web RSI 实验入口开关）。"""
    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        section = data.get("rsi")
        if not isinstance(section, dict):
            section = {}
            data["rsi"] = section
        section["enabled"] = value
        return data

    update_config(mutator)


def update_rea_enabled_in_config(value: bool) -> None:
    """原子更新 rea.enabled（Web REA 逆向入口开关）。"""

    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        section = data.get("rea")
        if not isinstance(section, dict):
            section = {}
            data["rea"] = section
        section["enabled"] = value
        return data

    update_config(mutator)


def update_cua_agent_enabled_in_config(value: bool | None) -> bool:
    """Persist the desktop preference and report a transition to enabled."""
    if value is not None and not isinstance(value, bool):
        raise ValueError("cua_agent.enabled must be true, false or null")

    just_enabled = False

    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        nonlocal just_enabled
        current = data
        for key in ("react", "subagents", "cua_agent"):
            if not isinstance(current.get(key), dict):
                current[key] = {}
            current = current[key]
        was_enabled = is_cua_agent_enabled(current)
        current["enabled"] = value
        just_enabled = is_cua_agent_enabled(current) and not was_enabled
        return data

    update_config(mutator)
    return just_enabled


def update_enable_free_models_in_config(value: bool) -> None:
    """原子更新 models.enable_free_models（历史兼容；前端已不再暴露此开关）。"""
    def mutator(data: dict[str, Any]) -> dict[str, Any]:
        section = data.get("models")
        if not isinstance(section, dict):
            section = {}
            data["models"] = section
        section["enable_free_models"] = value
        return data

    update_config(mutator)


def update_proactive_recommendation_in_config(updates: dict[str, Any]) -> None:
    """No-op: proactive recommendation settings removed."""
    _ = updates


def update_trajectory_ui_in_config(enabled: bool) -> None:
    """Update the trajectory UI feature switch and persist config.yaml."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "trajectory_ui" not in data or data["trajectory_ui"] is None:
        data["trajectory_ui"] = {}
    data["trajectory_ui"]["enabled"] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_trajectory_diagnosis_in_config(enabled: bool) -> None:
    """Update the trajectory diagnosis feature switch and persist config.yaml.

    The standalone trajectory UI switch and chat/trajectory tabs were removed;
    the diagnosis switch drives the diagnosis entry and the data-plane
    ``enabled`` flag so recording stays aligned with the single user-facing
    control.
    """
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "trajectory_ui" not in data or data["trajectory_ui"] is None:
        data["trajectory_ui"] = {}
    flag = bool(enabled)
    data["trajectory_ui"]["diagnosis_enabled"] = flag
    data["trajectory_ui"]["enabled"] = flag
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_team_message_delivery_in_config(enabled: bool) -> None:
    """Persist the opt-in team message delivery switch."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "experimental" not in data or data["experimental"] is None:
        data["experimental"] = {}
    data["experimental"]["team_message_delivery_enabled"] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_team_organization_ui_in_config(enabled: bool) -> None:
    """Persist the experimental Organization UI switch without changing runtime capabilities."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "experimental" not in data or data["experimental"] is None:
        data["experimental"] = {}
    data["experimental"]["team_organization_ui_enabled"] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_acp_session_sidebar_enabled_in_config(enabled: bool) -> None:
    """Persist the experimental ACP session sidebar switch."""
    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        experimental = data.get("experimental")
        if not isinstance(experimental, dict):
            experimental = {}
            data["experimental"] = experimental
        experimental["acp_session_sidebar_enabled"] = enabled
        return data

    update_config(mutate)


def update_team_session_control_in_config(key: str, enabled: bool) -> None:
    """Persist one session control switch under ``experimental``.

    Args:
        key: A key of ``TEAM_SESSION_CONTROL_DEFAULTS``.
        enabled: New switch value.
    """
    from jiuwenswarm.common.team_session_control import TEAM_SESSION_CONTROL_DEFAULTS

    if key not in TEAM_SESSION_CONTROL_DEFAULTS:
        raise ValueError(f"Unknown team session control key: {key}")
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "experimental" not in data or data["experimental"] is None:
        data["experimental"] = {}
    data["experimental"][key] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_comfyui_workflow_enabled_in_config(enabled: bool) -> None:
    """Persist the experimental ComfyUI workflow import switch."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "experimental" not in data or data["experimental"] is None:
        data["experimental"] = {}
    data["experimental"]["comfyui_workflow_enabled"] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_task_full_duplex_in_config(enabled: bool) -> None:
    """Update the Task-chat Full-duplex entry switch in config.yaml."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "experimental" not in data or data["experimental"] is None:
        data["experimental"] = {}
    data["experimental"]["task_full_duplex_enabled"] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_task_asr_in_config(enabled: bool) -> None:
    """Update the task-chat speech transcription switch in config.yaml."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "experimental" not in data or data["experimental"] is None:
        data["experimental"] = {}
    data["experimental"]["task_asr_enabled"] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_updater_in_config(updates: dict[str, Any]) -> None:
    """只更新 updater 段并写回（优先写入 Gateway 专属 config-gateway.yaml）。"""
    target = _resolve_updater_config_path()
    if target != CONFIG_YAML_PATH:
        from agent_gateway.common.config import (
            config_write_lock as gateway_config_write_lock,
        )
        from agent_gateway.common.config import (
            dump_yaml_round_trip as gateway_dump_yaml_round_trip,
        )
        from agent_gateway.common.config import (
            load_yaml_round_trip as gateway_load_yaml_round_trip,
        )

        lock_ctx = gateway_config_write_lock(config_path=target)
        loader = gateway_load_yaml_round_trip
        dumper = gateway_dump_yaml_round_trip
    else:
        lock_ctx = config_write_lock(config_path=target)
        loader = load_yaml_round_trip
        dumper = dump_yaml_round_trip

    with lock_ctx:
        data = loader(target)
        if not isinstance(data, dict):
            logger.warning(
                "Config file %s had non-mapping root (%s); resetting to empty mapping before updating updater section",
                target,
                type(data).__name__,
            )
            data = {}
        if "updater" not in data or not isinstance(data.get("updater"), dict):
            data["updater"] = {}
        section = data["updater"]
        for key, value in updates.items():
            section[key] = value
        dumper(target, data)


def update_memory_enabled_in_config(mode: str, value: bool) -> None:
    """更新 memory.enabled（记忆系统开关）并写回。"""
    _update_memory_in_modes_config(mode, "enabled", value)


def update_proactive_memory_in_config(mode: str, value: bool) -> None:
    """更新 memory.proactive_memory（主动记忆开关）并写回。"""
    _update_memory_in_modes_config(mode, "is_proactive", value)


def _update_memory_in_modes_config(mode: str, item: str, value: bool) -> None:
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "modes" not in data:
        data["modes"] = {}
    if "claw" not in data["modes"]:
        data["modes"]["claw"] = {}
    if mode not in data["modes"]["claw"]:
        data["modes"]["claw"][mode] = {}
    if "memory" not in data["modes"]["claw"][mode]:
        data["modes"]["claw"][mode]["memory"] = {}
    data["modes"]["claw"][mode]["memory"][item] = value
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


# ---------- 数字分身相关配置 ----------

def get_permissions_owner_scopes() -> dict[str, Any]:
    """读取 permissions.owner_scopes 及 deny_guidance_message."""
    cfg = get_config() or {}
    perm = cfg.get("permissions", {})
    return {
        # 模板把该键留空以躲开 _deep_merge 的裁剪，读到的可能是 None。
        "owner_scopes": perm.get("owner_scopes") or {},
        "deny_guidance_message": perm.get("deny_guidance_message", ""),
    }


def update_permissions_owner_scopes_in_config(
    owner_scopes: dict[str, Any],
    deny_guidance_message: str | None = None,
) -> None:
    """更新 permissions.owner_scopes（及可选 deny_guidance_message）并写回。"""
    def _mutate(data):
        if "permissions" not in data:
            data["permissions"] = {}
        data["permissions"]["owner_scopes"] = owner_scopes
        if deny_guidance_message is not None:
            data["permissions"]["deny_guidance_message"] = deny_guidance_message
        return data

    update_config(_mutate)


def get_permissions_deny_guidance() -> str:
    """读取 permissions.deny_guidance_message."""
    cfg = get_config() or {}
    return cfg.get("permissions", {}).get("deny_guidance_message", "")


def update_permissions_deny_guidance_in_config(msg: str) -> None:
    """更新 permissions.deny_guidance_message 并写回。"""
    def _mutate(data):
        if "permissions" not in data:
            data["permissions"] = {}
        data["permissions"]["deny_guidance_message"] = msg
        return data

    update_config(_mutate)


# ---------- Web UI：permissions.tools / rules / approval_overrides ----------

_VALID_PERM_LEVEL = frozenset({"allow", "ask", "deny"})
_VALID_RULE_SEVERITY = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
_RULE_MUTABLE_KEYS = frozenset({"tools", "pattern", "severity", "action", "description", "match_type"})


def get_permissions_tools() -> dict[str, Any]:
    """返回 ``permissions.tools``（原始结构，可能含 legacy dict）。"""
    cfg = get_config() or {}
    tools = (cfg.get("permissions") or {}).get("tools")
    if not isinstance(tools, dict):
        return {"tools": {}}
    return {"tools": dict(tools)}


def replace_permissions_tools_in_config(tools: Any) -> None:
    """整表替换 ``permissions.tools``；值仅允许 ``allow|ask|deny``（或 legacy ``{\"*\": level}``）。"""
    normalized = _validate_tools_map(tools)

    def _mutate(data):
        if "permissions" not in data:
            data["permissions"] = {}
        data["permissions"]["tools"] = normalized
        return data

    update_config(_mutate)


def update_permissions_tool_in_config(tool_name: str, level: Any) -> dict[str, Any]:
    """合并单条工具级别到 ``permissions.tools`` 并写回 YAML。

    Args:
        tool_name: 工具名（如 ``mcp_exec_command``），与 ``permissions.tools`` 键一致。
        level: ``allow`` / ``ask`` / ``deny`` 字符串，或 legacy ``{\"*\": level}``。

    Returns:
        ``{\"tools\": {...}}`` 更新后的完整 tools 映射（便于前端刷新）。
    """
    name = str(tool_name).strip()
    if not name:
        raise ValueError("tool name must be non-empty")
    piece = _validate_tools_map({name: level})
    result = False

    def _mutate(data):
        nonlocal result
        if "permissions" not in data:
            data["permissions"] = {}
        existing = data["permissions"].get("tools")
        if not isinstance(existing, dict):
            existing = {}
        merged = {str(k): v for k, v in existing.items()}
        merged[name] = piece[name]
        data["permissions"]["tools"] = merged
        result = {"tools": dict(merged)}
        return data

    update_config(_mutate)
    return result


def delete_permissions_tool_in_config(tool_name: str) -> bool:
    """从 ``permissions.tools`` 中删除一个键；不存在则返回 False。"""
    name = str(tool_name).strip()
    if not name:
        raise ValueError("tool name must be non-empty")
    result = False

    def _mutate(data):
        nonlocal result
        if "permissions" not in data:
            return None
        tools = data["permissions"].get("tools")
        if not isinstance(tools, dict):
            return None
        key_to_drop = None
        for k in tools:
            if str(k).strip() == name:
                key_to_drop = k
                break
        if key_to_drop is None:
            return None
        new_tools = {k: v for k, v in tools.items() if k != key_to_drop}
        data["permissions"]["tools"] = new_tools
        result = True
        return data

    update_config(_mutate)
    return result


def _validate_tools_map(tools: Any) -> dict[str, str]:
    if not isinstance(tools, dict):
        raise ValueError("tools must be an object")
    out: dict[str, str] = {}
    for k, v in tools.items():
        name = str(k).strip()
        if not name:
            raise ValueError("tool name must be non-empty")
        if isinstance(v, dict) and isinstance(v.get("*"), str):
            level = str(v["*"]).strip().lower()
        elif isinstance(v, str):
            level = v.strip().lower()
        else:
            raise ValueError(f"tools[{name!r}]: value must be allow|ask|deny or object {{'*': level}}")
        if level not in _VALID_PERM_LEVEL:
            raise ValueError(f"tools[{name!r}]: invalid level {level!r}")
        out[name] = level
    return out


def get_permissions_rules() -> dict[str, Any]:
    """返回 ``permissions.rules`` 列表（仅 dict 项）。"""
    cfg = get_config() or {}
    rules = (cfg.get("permissions") or {}).get("rules")
    if not isinstance(rules, list):
        return {"rules": []}
    return {"rules": [r for r in rules if isinstance(r, dict)]}


def get_permissions_approval_overrides() -> dict[str, Any]:
    """返回 ``permissions.approval_overrides`` 列表（仅 dict 项）。"""
    cfg = get_config() or {}
    raw = (cfg.get("permissions") or {}).get("approval_overrides")
    if not isinstance(raw, list):
        return {"approval_overrides": []}
    return {"approval_overrides": [x for x in raw if isinstance(x, dict)]}


def create_permissions_rule_in_config(rule: dict[str, Any]) -> dict[str, Any]:
    """追加一条 ``permissions.rules`` 项，返回落盘后的规则（含 ``id``）。"""
    if not isinstance(rule, dict):
        raise ValueError("rule must be an object")
    rid = str(rule.get("id") or "").strip() or f"ui_rule_{uuid.uuid4().hex[:12]}"
    stored: dict[str, Any] = {"id": rid}
    for key in _RULE_MUTABLE_KEYS:
        if key in rule and rule[key] is not None:
            stored[key] = rule[key]
    if "tools" not in stored or "pattern" not in stored:
        raise ValueError("tools and pattern are required")
    stored["tools"] = _normalize_rule_tools(stored["tools"])
    stored["pattern"] = str(stored["pattern"]).strip()
    if not stored["tools"]:
        raise ValueError("tools must be a non-empty list")
    if not stored["pattern"]:
        raise ValueError("pattern must be non-empty")
    _normalize_rule_severity_action(stored)

    result = False

    def _mutate(data):
        nonlocal result
        if "permissions" not in data:
            data["permissions"] = {}
        rules = data["permissions"].get("rules")
        if not isinstance(rules, list):
            rules = []
        if any(isinstance(r, dict) and str(r.get("id") or "").strip() == rid for r in rules):
            raise ValueError(f"rule id already exists: {rid}")
        rules.append(stored)
        data["permissions"]["rules"] = rules
        result = stored
        return data

    update_config(_mutate)
    return result


def update_permissions_rule_in_config(rule_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """按 ``id`` 合并更新一条 rule。"""
    rid = str(rule_id or "").strip()
    if not rid:
        raise ValueError("id is required")
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")

    result = False

    def _mutate(data):
        nonlocal result
        if "permissions" not in data:
            data["permissions"] = {}
        rules = data["permissions"].get("rules")
        if not isinstance(rules, list):
            rules = []
        idx: int | None = None
        for i, r in enumerate(rules):
            if isinstance(r, dict) and str(r.get("id") or "").strip() == rid:
                idx = i
                break
        if idx is None:
            raise ValueError(f"rule not found: {rid}")

        merged: dict[str, Any] = dict(rules[idx])
        for k, v in patch.items():
            if k == "id":
                continue
            if k not in _RULE_MUTABLE_KEYS:
                continue
            if v is None:
                merged.pop(k, None)
            else:
                merged[k] = v
        merged["id"] = rid
        if "tools" in merged:
            merged["tools"] = _normalize_rule_tools(merged["tools"])
        if "pattern" in merged:
            merged["pattern"] = str(merged["pattern"]).strip()
        if not merged.get("tools"):
            raise ValueError("tools must be a non-empty list")
        if not merged.get("pattern"):
            raise ValueError("pattern must be non-empty")
        _normalize_rule_severity_action(merged)
        rules[idx] = merged
        data["permissions"]["rules"] = rules
        result = merged
        return data

    update_config(_mutate)
    return result


def delete_permissions_rule_in_config(rule_id: str) -> bool:
    """删除 ``permissions.rules`` 中指定 ``id``；若未找到返回 False。"""
    rid = str(rule_id or "").strip()
    if not rid:
        raise ValueError("id is required")
    result = False

    def _mutate(data):
        nonlocal result
        if "permissions" not in data:
            return None
        rules = data["permissions"].get("rules")
        if not isinstance(rules, list):
            return None
        new_rules = [r for r in rules if not (isinstance(r, dict) and str(r.get("id") or "").strip() == rid)]
        if len(new_rules) == len(rules):
            return None
        data["permissions"]["rules"] = new_rules
        result = True
        return data

    update_config(_mutate)
    return result


def delete_permissions_approval_override_in_config(override_id: str) -> bool:
    """按 ``id`` 删除 ``approval_overrides`` 中一项；若未找到返回 False。"""
    oid = str(override_id or "").strip()
    if not oid:
        raise ValueError("id is required")
    result = False

    def _mutate(data):
        nonlocal result
        if "permissions" not in data:
            return None
        ov = data["permissions"].get("approval_overrides")
        if not isinstance(ov, list):
            return None
        new_ov = [x for x in ov if not (isinstance(x, dict) and str(x.get("id") or "").strip() == oid)]
        if len(new_ov) == len(ov):
            return None
        data["permissions"]["approval_overrides"] = new_ov
        result = True
        return data

    update_config(_mutate)
    return result


def _normalize_rule_tools(raw: Any) -> list[str]:
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if isinstance(x, str) and str(x).strip()]
    raise ValueError("tools must be a string or array of strings")


def _normalize_rule_severity_action(rule: dict[str, Any]) -> None:
    if "severity" in rule:
        sev = str(rule["severity"]).strip().upper()
        if sev not in _VALID_RULE_SEVERITY:
            raise ValueError(f"invalid severity {sev!r}")
        rule["severity"] = sev
    if "action" in rule:
        act = str(rule["action"]).strip().lower()
        if act not in _VALID_PERM_LEVEL:
            raise ValueError(f"invalid action {act!r}")
        rule["action"] = act


def _parse_custom_headers(value: Any) -> dict[str, Any] | None:
    """解析 custom_headers 配置，支持 JSON 字符串格式或已解析的字典。

    Args:
        value: 环境变量值，可以是 None、空字符串、JSON 字符串或已解析的字典

    Returns:
        解析后的字典，如果输入为空或解析失败则返回 None
    """
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        result = json.loads(value)
        if isinstance(result, dict):
            return result
        logger.warning("custom_headers must be a JSON object, got: %s", type(result).__name__)
        return None
    except json.JSONDecodeError as e:
        logger.warning("custom_headers JSON parse failed: %s", e)
        return None


def _infer_is_default(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """为模型条目列表推断 is_default 字段。

    规则：
    - 同 model_name 组内仅一个条目 → 未显式声明 is_default 时推断为 True；
      显式 false 原样保留，调用方可以新增模型而不把它设成该组的默认（#6853）
    - 同 model_name 组内多个条目 → 第一个为 True，其余为 False
    - 已有 is_default 字段且为 True 的条目保留，同组内其余置 False
    """
    import copy
    from collections import OrderedDict

    result = copy.deepcopy(entries)

    groups: OrderedDict[str, list[int]] = OrderedDict()
    for i, entry in enumerate(result):
        if not isinstance(entry, dict):
            # 非 dict 的脏条目不参与分组，但保留原位置以维持下标稳定
            continue
        name = (entry.get("model_client_config") or {}).get("model_name", "")
        if name not in groups:
            groups[name] = []
        groups[name].append(i)

    for name, indices in groups.items():
        if len(indices) == 1:
            single = result[indices[0]]
            # Explicit false is a caller decision, not something to normalise away:
            # model selection falls back to the first usable entry when a group has
            # no default (select_default_model_entry).
            if "is_default" not in single:
                single["is_default"] = True
            continue

        has_explicit = False
        for idx in indices:
            if result[idx].get("is_default") is True:
                has_explicit = True
                break

        if has_explicit:
            first_true = True
            for idx in indices:
                if result[idx].get("is_default") is True and first_true:
                    result[idx]["is_default"] = True
                    first_true = False
                else:
                    result[idx]["is_default"] = False
        else:
            for j, idx in enumerate(indices):
                result[idx]["is_default"] = j == 0

    return result


def _normalize_legacy_model_nulls(models: dict[str, Any]) -> bool:
    """Repair empty YAML nodes without changing configured model identities."""
    changed = False
    for source in ("defaults", "agentos", "groups"):
        entries = models.get(source)
        if source in models and entries is None:
            models[source] = []
            changed = True
        elif isinstance(entries, list):
            # Empty YAML list items have no configuration or identity to retain.
            if any(entry is None for entry in entries):
                entries[:] = [entry for entry in entries if entry is not None]
                changed = True
            if source != "groups":
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    for key in ("model_client_config", "model_config_obj"):
                        if key in entry and entry[key] is None:
                            entry[key] = {}
                            changed = True
    return changed


def _models_for_write(data: dict[str, Any]) -> dict[str, Any]:
    """Recover existing model fields under the config lock, backing up invalid data."""
    if data.get("models") is None:
        data["models"] = {}
    models = _require_dict(data["models"], "models")
    if _recover_existing_model_fields(models):
        # Preserve the exact original, including comments and invalid values.
        # A failed backup must abort the write rather than lose user data.
        backup = CONFIG_YAML_PATH.with_name(f"{CONFIG_YAML_PATH.name}.models-{uuid.uuid4().hex}.bak")
        shutil.copy2(CONFIG_YAML_PATH, backup)
        logger.warning("Recovered invalid model fields; original configuration saved to %s", backup)
    _normalize_legacy_model_nulls(models)
    return models


def _recover_model_fields(entry: dict[str, Any]) -> bool:
    """Make old model objects editable; return whether non-null data was repaired."""
    recovered = False
    for key in ("model_client_config", "model_config_obj", "model_detail"):
        value = entry.get(key)
        if key in entry and not isinstance(value, dict):
            entry[key] = {}
            recovered = recovered or value is not None
    client = entry.get("model_client_config")
    request = entry.get("model_config_obj")
    for section, key in invalid_model_execution_fields(
        client if isinstance(client, dict) else {}, request if isinstance(request, dict) else {},
    ):
        entry[section].pop(key)
        recovered = True
    if isinstance(client, dict):
        for key in ("model_name", "api_base", "api_key", "client_provider"):
            value = client.get(key)
            if value is not None and not isinstance(value, str):
                client[key] = ""
                recovered = True
        headers = client.get("custom_headers")
        if headers is not None and not isinstance(headers, (str, dict)):
            client["custom_headers"] = {}
            recovered = True
        if not is_valid_model_vision_config(client.get("supports_vision")):
            client.pop("supports_vision")
            recovered = True
    detail = entry.get("model_detail")
    if isinstance(detail, dict):
        for key in ("fallback_tag", "model_description"):
            value = detail.get(key)
            if value is not None and not isinstance(value, str):
                detail[key] = ""
                recovered = True
    return recovered


def _recover_existing_model_fields(models: dict[str, Any]) -> bool:
    """Recover persisted model entries only, never an incoming model submission."""
    recovered = False
    for source in ("defaults", "agentos", "groups"):
        entries = models.get(source)
        if not isinstance(entries, list):
            continue
        if any(entry is not None and not isinstance(entry, dict) for entry in entries):
            entries[:] = [entry for entry in entries if entry is None or isinstance(entry, dict)]
            recovered = True
        for entry in entries:
            if source != "groups" and isinstance(entry, dict):
                recovered = _recover_model_fields(entry) or recovered
    return recovered


def _decrypt_model_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """解密模型条目中的 api_key 字段，返回深拷贝不改变原始数据。同时推断 is_default。"""
    import copy

    result = copy.deepcopy(entries)

    for index, entry in enumerate(result):
        if not isinstance(entry, dict):
            continue
        if _recover_model_fields(entry):
            logger.warning("Ignoring invalid field types in model entry %d; edit the model in Settings", index)
        if entry.get("model_config_obj") is None:
            entry["model_config_obj"] = {}
        mcc = entry.get("model_client_config")
        if isinstance(mcc, dict):
            if mcc.get("api_key"):
                mcc["api_key"] = _decrypt_model_api_key(
                    mcc["api_key"],
                    field_path=f"models.entries.{index}.model_client_config.api_key",
                    model_id=str(entry.get("model_id") or ""),
                    api_base=str(mcc.get("api_base") or ""),
                )
            if "custom_headers" in mcc:
                mcc["custom_headers"] = _parse_custom_headers(mcc["custom_headers"])

    result = _infer_is_default(result)
    return result


def get_agentos_models(config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """读取 models.agentos 备份模型列表，返回带标记的条目。

    与 ``get_default_models`` 的 defaults 条目并列、同等可选可切换，但：
    - ``is_default`` 始终为 ``False``：绝不抢启动主对话默认（``_create_model``
      选默认时只取 ``is_default=True`` 的条目作为 ``self._model``）。
    - ``model_config_obj._source = "agentos"``：仅供前端 ``is_agentos`` 置灰只读
      展示用。``context_window``（模型支持的上下文总长度）每个模型条目均可配
      （defaults / agentos / video / audio / vision / image_gen 均可），放进 core 的
      ``ModelRequestConfig`` 供 core 人员取值。是否在 jiuwenswarm 出口 pop 由
      ``reasoning_injector.core_has_context_window_field`` 自动适配 core 字段状态：
      core 未加 context_window 正式字段时 pop 防发厂商，加字段后停止 pop 留给 core。

    仅当 ``models.agentos`` 是 list 且每条 ``model_client_config.model_name`` 非空
    （即用户已手动在 config.yaml 填入凭证）时才追加；非 list 视为未配置返回空。
    config.yaml 模板不预置 agentos 字段，需用户手动添加——此函数即"运行时检测
    config.yaml 是否有 agentos 字段"的落点。
    """
    if config is None:
        config = get_config()
    models = _require_dict(config.get("models") or {}, "models")
    agentos_raw = models.get("agentos")
    agentos_list = agentos_raw if isinstance(agentos_raw, list) else []
    entries: list[dict[str, Any]] = []
    for agentos_block in agentos_list:
        if not isinstance(agentos_block, dict):
            continue
        mcc = agentos_block.get("model_client_config")
        if not (isinstance(mcc, dict) and mcc.get("model_name")):
            # model_name 为空 = 该条未配置，跳过不入缓存
            continue
        agentos_entry = deepcopy(agentos_block)
        if _recover_model_fields(agentos_entry):
            logger.warning("Ignoring invalid fields in AgentOS model entry; edit config.yaml to repair it")
        agentos_client = agentos_entry.get("model_client_config")
        if isinstance(agentos_client, dict) and agentos_client.get("api_key"):
            agentos_client["api_key"] = _decrypt_model_api_key(
                agentos_client["api_key"],
                field_path="models.agentos.model_client_config.api_key",
                model_id=str(agentos_entry.get("model_id") or ""),
                api_base=str(agentos_client.get("api_base") or ""),
            )
        agentos_entry["is_default"] = False
        # _source 注入到 model_config_obj 内部，仅供前端 is_agentos 置灰只读展示
        # （不再参与 context_window 出口判断——所有条目一视同仁）。context_window
        # 每个模型条目均可配，随之进入 kwargs，是否由 reasoning_injector
        # _build_model_request_kwargs 公共出口 pop 取决于 core 是否已把 context_window
        # 加为 ModelRequestConfig 正式字段（core_has_context_window_field 自动适配）：
        # core 未加字段时 pop 防发厂商，加字段后停止 pop，context_window 留在
        # ModelRequestConfig 供 core 读取。
        agentos_mco = agentos_entry.get("model_config_obj")
        if agentos_mco is None:
            agentos_mco = {}
        agentos_mco = _require_dict(agentos_mco, "models.agentos.model_config_obj")
        agentos_mco["_source"] = "agentos"
        agentos_entry["model_config_obj"] = agentos_mco
        entries.append(agentos_entry)
    return entries


def _new_business_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _ensure_model_business_ids(models: dict[str, Any]) -> bool:
    """Add missing stable IDs in-place. Return whether anything changed."""
    changed = False
    for source in ("defaults", "agentos"):
        entries = models.get(source)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and not str(entry.get("model_id") or "").strip():
                entry["model_id"] = _new_business_id("mdl")
                changed = True
    groups = models.get("groups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            if not str(group.get("model_group_id") or "").strip():
                group["model_group_id"] = _new_business_id("mgp")
                changed = True
            routes = group.get("routes")
            if isinstance(routes, list):
                for route in routes:
                    if isinstance(route, dict) and not str(route.get("route_id") or "").strip():
                        route["route_id"] = _new_business_id("rte")
                        changed = True
    return changed


def migrate_model_business_ids() -> bool:
    """Idempotently add IDs and atomically persist only a valid candidate config."""
    changed = False

    def _mutate(data: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal changed
        before = deepcopy(data.setdefault("models", {}))
        models = _models_for_write(data)
        changed = _ensure_model_business_ids(models) or before != models
        from jiuwenswarm.common.model_config_validation import raise_if_invalid
        raise_if_invalid(models)
        return data if changed else None

    update_config(_mutate)
    return changed


def load_models_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return an ID-indexed, decrypted snapshot without mutating persisted config."""
    # Defaults, AgentOS entries and groups each copy their own mutable
    # subtree below. Copying the entire application config here doubled
    # that cost on every model selection, including Minimal admission.
    config = config if config is not None else get_config()
    models = _require_dict(config.get("models") or {}, "models")
    defaults = _decrypt_model_entries(models.get("defaults") or [])
    agentos = get_agentos_models(config)
    groups = [deepcopy(group) for group in models.get("groups") or [] if isinstance(group, dict)]
    by_id: dict[str, dict[str, Any]] = {}
    for source, entries in (("defaults", defaults), ("agentos", agentos)):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry["model_detail"] = {
                **(entry.get("model_detail") or {}),
                "fallback_tag": (entry.get("model_client_config") or {}).get("model_name"),
            }
            model_id = str(entry.get("model_id") or "").strip()
            if model_id:
                by_id[model_id] = {"source": source, "entry": entry}
    return {"defaults": defaults, "agentos": agentos, "groups": groups, "by_id": by_id}


def save_models_candidate(models: dict[str, Any]) -> dict[str, Any]:
    """Validate and atomically replace only the models section."""
    candidate = deepcopy(models)
    _normalize_legacy_model_nulls(candidate)
    _ensure_model_business_ids(candidate)
    from jiuwenswarm.common.model_config_validation import raise_if_invalid
    raise_if_invalid(candidate)

    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        data["models"] = candidate
        return data

    update_config(_mutate)
    return candidate


def _normalize_model_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Convert a flat frontend-style model entry into the nested config format.

    If the entry already has a ``model_client_config`` dict, assume it is already
    normalized and return as-is.  Otherwise promote flat fields into the nested
    structure the rest of the system expects.
    """
    saved = deepcopy(_require_dict(entry, "model"))
    for key in ("model_client_config", "model_config_obj", "model_detail"):
        if saved.get(key) is not None:
            _require_dict(saved[key], f"model.{key}")
    for key in ("model_name", "api_base", "api_key", "client_provider", "model_provider"):
        value = saved.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"model.{key} must be a string")
    if isinstance(saved.get("model_client_config"), dict):
        return saved
    mcc: dict[str, Any] = {}
    mco: dict[str, Any] = dict(saved.get("model_config_obj") or {})
    if "model_name" in saved:
        mcc["model_name"] = str(saved.pop("model_name") or "")
    if "api_base" in saved:
        mcc["api_base"] = str(saved.pop("api_base") or "")
    if "api_key" in saved:
        mcc["api_key"] = saved.pop("api_key") or ""
    provider = str(saved.pop("model_provider", saved.pop("client_provider", "")) or "")
    if provider:
        mcc["client_provider"] = provider
    for key in MODEL_TIMEOUT_FIELDS:
        if key in saved:
            mcc[key] = saved.pop(key)
    if "verify_ssl" in saved:
        mcc["verify_ssl"] = coerce_config_bool(saved.pop("verify_ssl"), False)
    for key in ("endpoint_profile", "vendor_key", "plan"):
        if key not in saved:
            continue
        value = saved.pop(key)
        if value or value in (None, ""):
            mcc[key] = str(value) if value else value
    temp = saved.pop("temperature", None)
    # An empty string means "unset" (same as models.replace_all); float("") raises.
    if temp is not None and not (isinstance(temp, str) and not temp.strip()):
        mco["temperature"] = float(temp)
    if "max_tokens" in saved:
        mco["max_tokens"] = saved.pop("max_tokens")
    rl = saved.pop("reasoning_level", None)
    if rl is not None and str(rl).strip():
        mco["reasoning_level"] = str(rl).strip()
    if mcc:
        saved["model_client_config"] = mcc
    if mco:
        saved["model_config_obj"] = mco
    return saved


def _merge_model_update(current: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """Merge an editable DTO while preserving omitted/write-only settings."""
    merged = deepcopy(current)
    for key, value in update.items():
        if key in {"source", "is_agentos", "read_only", "write_only_fields"}:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_model_update(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _remove_initial_model_placeholder(models: dict[str, Any], saved: dict[str, Any]) -> None:
    """Remove the shipped example when a real model is added."""
    from jiuwenswarm.common.model_config_validation import (
        PLACEHOLDER_API_BASES,
        PLACEHOLDER_API_KEYS,
        PLACEHOLDER_MODEL_NAMES,
        is_placeholder_model_entry,
    )

    client = resolve_env_vars(saved.get("model_client_config") or {})
    if not str(client.get("model_name") or "").strip() or is_placeholder_model_entry(client):
        return

    referenced_ids = set()
    for group in models.get("groups") or []:
        if not isinstance(group, dict):
            continue
        for route in group.get("routes") or []:
            if isinstance(route, dict):
                referenced_ids.add(str(route.get("model_id") or "").strip())

    remaining = []
    removed_default = False
    # Unset template variables resolve to empty strings.
    placeholder_api_bases = PLACEHOLDER_API_BASES | {""}
    placeholder_api_keys = PLACEHOLDER_API_KEYS | {""}
    for current in models["defaults"]:
        # Preserve existing model group routes, even if they point at the example.
        if current is saved or current.get("model_id") in referenced_ids:
            remaining.append(current)
            continue
        raw_client = current.get("model_client_config")
        if not isinstance(raw_client, dict):
            remaining.append(current)
            continue
        config = resolve_env_vars(raw_client)
        model_name = str(config.get("model_name") or "").strip()
        api_base = str(config.get("api_base") or "").strip()
        api_key = str(config.get("api_key") or "").strip()
        if (
            model_name in PLACEHOLDER_MODEL_NAMES
            and api_base in placeholder_api_bases
            and api_key in placeholder_api_keys
        ):
            removed_default = removed_default or current.get("is_default") is True
        else:
            remaining.append(current)

    if len(remaining) != len(models["defaults"]):
        models["defaults"] = remaining
        if removed_default and not any(current.get("is_default") is True for current in remaining):
            saved["is_default"] = True


def _clears_temperature(entry: dict[str, Any]) -> bool:
    """Return whether the payload explicitly clears ``temperature`` (#6856).

    An empty string means "unset", matching ``models.replace_all``, which
    normalises a blank ``temperature`` to null instead of persisting ``""``.
    """
    model_config = entry.get("model_config_obj")
    if isinstance(model_config, dict) and "temperature" in model_config:
        value = model_config["temperature"]
    else:
        value = entry.get("temperature")
    return isinstance(value, str) and not value.strip()


def _credential_field_error(
    message: str,
    *,
    credential_field: str,
    detail_key: str,
    detail_params: dict[str, Any] | None = None,
) -> Any:
    """Build the localizable field error without importing fields at module load."""
    from jiuwenswarm.common.credentials.fields import CredentialFieldError

    return CredentialFieldError(
        message, field=credential_field, detail_key=detail_key, detail_params=detail_params
    )


def _consume_model_credential_action(entry: dict[str, Any]) -> str | None:
    """Pop ``api_key_action`` from a model payload and normalize it.

    Accepts the action at the model top level or inside
    ``model_client_config``; the action field itself never reaches the model
    configuration or persistence.
    """
    from jiuwenswarm.common.credentials.fields import normalize_credential_action

    raw = entry.pop("api_key_action", None)
    client = entry.get("model_client_config")
    if isinstance(client, dict) and "api_key_action" in client:
        raw = client.pop("api_key_action") if raw is None else raw
        client.pop("api_key_action", None)
    if raw is None:
        return None
    return normalize_credential_action(raw, field="model.api_key")


def _require_new_model_credential(saved: dict[str, Any], api_key_action: str | None) -> None:
    """Reject a new model record whose required credential is missing.

    A new record has no stored declaration to inherit, so an empty value or
    a display placeholder must not pass validation. OAuth account providers
    manage their credential in the token store and are exempt.
    """
    from jiuwenswarm.common.credentials.fields import LEGACY_CREDENTIAL_MASKS
    from openjiuwen.core.foundation.llm.utils.provider_utils import is_openai_account_provider

    client = saved.get("model_client_config") or {}
    provider = str(client.get("client_provider") or saved.get("model_provider") or "")
    if is_openai_account_provider(provider):
        return
    key_value = str(client.get("api_key") or "").strip()
    if key_value and key_value not in LEGACY_CREDENTIAL_MASKS:
        return
    raise _credential_field_error(
        "model.api_key is required for a new model",
        credential_field="model.api_key",
        detail_key="config.errors.credentialRequired",
        detail_params={"field": "model.api_key"},
    )


def upsert_model_resource(entry: dict[str, Any]) -> dict[str, Any]:
    entry = dict(entry or {})
    api_key_action = _consume_model_credential_action(entry)
    from jiuwenswarm.common.credentials.fields import LEGACY_CREDENTIAL_MASKS as _LEGACY_CREDENTIAL_MASKS

    # Copy nested containers before popping, so the caller's payload dict is
    # never mutated as a side effect of the keep / clear consumption.
    client_value = entry.get("model_client_config")
    if isinstance(client_value, dict):
        entry["model_client_config"] = dict(client_value)
    incoming_client = entry.get("model_client_config") if isinstance(entry.get("model_client_config"), dict) else {}
    incoming_key = str(incoming_client.get("api_key") or entry.get("api_key") or "").strip()
    if api_key_action == "keep":
        if incoming_key and incoming_key not in _LEGACY_CREDENTIAL_MASKS:
            raise _credential_field_error(
                "model.api_key_action is 'keep' but a new value was provided",
                credential_field="model.api_key",
                detail_key="config.errors.credentialActionValueConflict",
                detail_params={"field": "model.api_key"},
            )
        incoming_client.pop("api_key", None)
        entry.pop("api_key", None)
    elif api_key_action == "replace":
        if not incoming_key or incoming_key in _LEGACY_CREDENTIAL_MASKS:
            raise _credential_field_error(
                "model.api_key_action is 'replace' but no new credential value was provided",
                credential_field="model.api_key",
                detail_key="config.errors.credentialRequired",
                detail_params={"field": "model.api_key"},
            )
    elif api_key_action == "clear":
        incoming_client.pop("api_key", None)
        entry.pop("api_key", None)
    saved = _normalize_model_entry(entry)
    clear_temperature = _clears_temperature(entry)
    clear_max_tokens = (
        isinstance(saved.get("model_config_obj"), dict)
        and "max_tokens" in saved["model_config_obj"]
        and saved["model_config_obj"]["max_tokens"] is None
    )
    model_config = saved.get("model_config_obj")
    if isinstance(model_config, dict) and "reasoning_level" in model_config:
        from jiuwenswarm.common.reasoning_config import normalize_reasoning_level

        raw_level = model_config["reasoning_level"]
        level = normalize_reasoning_level(raw_level)
        if raw_level is not None and str(raw_level).strip() and level is None:
            raise ValueError("Invalid reasoning_level")
        # PyYAML reads unquoted on/off as booleans; keep the editable DTO stable.
        model_config["reasoning_level"] = DoubleQuotedScalarString(level or "")
    saved.setdefault("model_id", _new_business_id("mdl"))
    # Only an explicit empty value in the incoming payload clears a field.
    client_update = saved.get("model_client_config") or {}

    def _mutate(data):
        nonlocal saved
        candidate = _models_for_write(data)
        _require_editable_model(candidate, saved["model_id"])
        defaults = candidate.setdefault("defaults", [])
        for index, current in enumerate(defaults):
            if current.get("model_id") == saved["model_id"]:
                _protect_model_key(saved, current)
                saved = _merge_model_update(current, saved)
                if api_key_action == "clear":
                    # Explicit clear deletes the stored declaration only;
                    # external environment variables / reference sources stay.
                    saved.get("model_client_config", {}).pop("api_key", None)
                prepare_model_affinity_update(saved, current, entry)
                defaults[index] = saved
                break
        else:
            # New record — no stored declaration to inherit: a required
            # credential must not pass validation via a placeholder.
            if api_key_action == "keep":
                raise _credential_field_error(
                    "model.api_key_action is 'keep' but the model has no stored credential",
                    credential_field="model.api_key",
                    detail_key="config.errors.credentialKeepWithoutStored",
                )
            _require_new_model_credential(saved, api_key_action)
            prepare_model_affinity_update(saved, {}, entry)
            defaults.append(saved)
            _remove_initial_model_placeholder(candidate, saved)
            _protect_model_key(saved, {})
        if clear_max_tokens:
            saved_model_config = saved.get("model_config_obj")
            if isinstance(saved_model_config, dict):
                # A null max_tokens is the resource API's explicit "unlimited"
                # signal. Omission still preserves an existing user setting.
                saved_model_config.pop("max_tokens", None)
        if clear_temperature:
            saved_model_config = saved.get("model_config_obj")
            if isinstance(saved_model_config, dict):
                # A blank temperature is "unset", never a literal empty string,
                # so the response and persisted YAML stay numeric-or-absent.
                saved_model_config.pop("temperature", None)
        for key in ("vendor_key", "plan"):
            if key in client_update and client_update[key] in (None, ""):
                saved.pop(key, None)
                saved["model_client_config"].pop(key, None)
        if entry.get("is_default") is True:
            for current in candidate["defaults"]:
                current["is_default"] = current["model_id"] == saved["model_id"]
        _validate_model_candidate(candidate)
        reconcile_model_affinity(data)
        return data

    update_config(_mutate)
    return saved


def _require_editable_model(models: dict[str, Any], model_id: str) -> None:
    from jiuwenswarm.common.model_errors import (
        MODEL_SELECTION_FORBIDDEN,
        ModelSelectionError,
    )

    if any(entry.get("model_id") == model_id for entry in models.get("agentos") or []):
        raise ModelSelectionError(MODEL_SELECTION_FORBIDDEN, "AgentOS models are read-only")


def credential_identity_value(stored_api_key: str) -> str:
    """Stored api_key in the in-process identity form for equality checks.

    Reference -> returned verbatim (the reference IS the declaration, and is
    stable across the raw/resolved link split); ciphertext -> decrypted when
    a provider is installed; plaintext -> verbatim; empty -> empty. This is
    the only transformation comparison/delete/runtime/probe logic may
    consume — resolved plaintext drifts with the background resolve and the
    display projection (``public_api_key``) is a mask, so neither can serve
    as identity.
    """
    key = str(stored_api_key or "")
    if not key:
        return ""
    from jiuwenswarm.common.credentials.resolver import is_reference

    if is_reference(key):
        return key
    crypto = get_crypto_provider()
    if crypto is not None:
        try:
            return crypto.decrypt(key)
        except Exception:
            return key
    return key


def credential_stored_value_matches(stored: str, incoming: str) -> bool:
    """Whether an incoming write exactly re-states the stored declaration.

    Exact-match rules only (never "contains an asterisk"): equal to the
    stored raw value, or equal to its in-process identity form — older TUI
    surfaces echoed ciphertext as its decrypted plaintext. Unconfigured
    stored declarations never match.
    """
    stored_text = str(stored or "")
    incoming_text = str(incoming or "")
    if not stored_text or not incoming_text:
        return False
    if stored_text == incoming_text:
        return True
    return credential_identity_value(stored_text) == incoming_text


def _identity_api_key(mcc: dict[str, Any] | None) -> str:
    """api_key in identity form for equality checks.

    Thin adapter over :func:`credential_identity_value` for the
    model_client_config container. Every code path that compares api_key for
    entry identity (duplicate detection, delete matching) must use this form
    — never the display mask.
    """
    return credential_identity_value(str((mcc or {}).get("api_key") or ""))


def _duplicate_api_key_matches(stored_mcc: dict[str, Any] | None, incoming_mcc: dict[str, Any] | None) -> bool | None:
    """Whether two entries' api_keys denote the same credential for dedup.

    Returns tri-state:
    - None — at least one side resolves to empty; api_key cannot
      discriminate, the caller must decide by the other fields (model_name,
      api_base). This keeps an unset ``${KEY_A}`` from colliding with an
      unset ``${KEY_B}``.
    - True/False — the resolved credential values are identical/different.
      ``${VAR}`` forms are expanded before comparing (``${API_KEY}`` and its
      expanded value are the same credential); ciphertext compares by its
      decrypted plaintext; an exec:/sg:// reference compares by its
      declaration string — two different references are different entries
      even if they resolve to the same secret (different rotation semantics),
      and the reference itself never resolves here.
    """
    from jiuwenswarm.common.credentials.resolver import is_reference

    def _form(mcc: dict[str, Any] | None) -> tuple[str, bool]:
        stored = str((mcc or {}).get("api_key") or "")
        if not stored:
            return "", False
        if is_reference(stored) or is_secret_reference(stored):
            return stored, True
        return resolve_env_vars(credential_identity_value(stored)), False

    stored_form, stored_is_ref = _form(stored_mcc)
    incoming_form, incoming_is_ref = _form(incoming_mcc)
    if not stored_form or not incoming_form:
        return None
    if stored_is_ref or incoming_is_ref:
        # A reference only ever equals the same reference string; a reference
        # never equals a plaintext key even if it resolves to the same value.
        return stored_is_ref == incoming_is_ref and stored_form == incoming_form
    return stored_form == incoming_form


def public_api_key(stored_api_key: str) -> str:
    """api_key in the external display form shown to any caller.

    Unconfigured -> empty string; configured -> the fixed ``****`` mask. The
    mask never shows first/last characters, ciphertext, an environment
    variable expression, an ``exec:`` / ``sg://`` command or vault
    reference or a nested auth header value, and this projection never
    decrypts ciphertext or resolves a reference. Callers that need the
    configured / reference status use ``project_credential`` from
    ``common.credentials.fields``. Identity comparisons (duplicate
    detection, delete matching) must use :func:`credential_identity_value`
    — never this masked display form.
    """
    from jiuwenswarm.common.credentials.fields import CREDENTIAL_MASK, project_credential

    projection = project_credential(stored_api_key)
    if not projection["available"]:
        return ""
    return CREDENTIAL_MASK if projection["configured"] else ""


def raw_api_key_by_model_id(model_id: str) -> str | None:
    """Stored exec:/sg:// reference for ``model_id``, or None for any other form.

    Only references need the raw file: get_config() has already replaced
    them with resolved plaintext, so echoing the resolved chain leaks the
    secret and a later save would overwrite the reference.
    Plaintext / ${VAR} / ciphertext entries keep the resolved-chain display
    they always had — mapping them raw would show a literal ${VAR}
    placeholder and (worse) make a re-save compare as "changed" against the
    resolved snapshot, encrypting the placeholder into ciphertext.
    Login/free models have no defaults entry on disk; callers treat None as
    "no raw override" and use the resolved value.
    """
    target = str(model_id or "").strip()
    if not target:
        return None
    return raw_api_keys_by_model_id().get(target)


def raw_api_keys_by_model_id() -> dict[str, str]:
    """Batch form of raw_api_key_by_model_id for list endpoints.

    One file read builds the model_id -> reference-string map (references
    only; see raw_api_key_by_model_id). Covers defaults/default/agentos so
    an agentos reference does not fall back to its resolved plaintext.
    """
    return {
        model_id: fields["api_key"]
        for model_id, fields in raw_model_credential_references_by_id().items()
        if "api_key" in fields
    }


def raw_model_credential_references_by_id() -> dict[str, dict[str, Any]]:
    """Collect stored exec:/sg:// references so responses never return resolved values."""
    result: dict[str, dict[str, Any]] = {}
    for model_id, fields in _stored_model_credentials_by_id().items():
        references: dict[str, Any] = {}
        key = fields.get("api_key")
        if isinstance(key, str) and (key.startswith(EXEC_PREFIX) or is_secret_reference(key)):
            references["api_key"] = key
        headers = fields.get("custom_headers")
        if isinstance(headers, dict):
            header_refs = {
                name: value for name, value in headers.items()
                if isinstance(value, str) and value.startswith(EXEC_PREFIX)
            }
            if header_refs:
                references["custom_headers"] = header_refs
        if references:
            result[model_id] = references
    return result


def stored_model_credential_values_by_id() -> dict[str, dict[str, Any]]:
    """Raw stored api_key declaration (any form) per model_id.

    Unlike :func:`raw_model_credential_references_by_id` (references only),
    this map carries every stored declaration form — plaintext, ``${VAR}``
    expression, ciphertext or ``exec:`` / ``sg://`` reference — so display
    projection can report configured / is_reference status without
    decrypting ciphertext or resolving references.
    """
    return {
        model_id: {"api_key": fields["api_key"]}
        for model_id, fields in _stored_model_credentials_by_id().items()
        if "api_key" in fields
    }


def _stored_model_credentials_by_id() -> dict[str, dict[str, Any]]:
    """One raw-file walk collecting stored api_key / custom_headers per model."""
    raw = get_config_raw()
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for section in ("defaults", "default", "agentos"):
        entries = models.get(section)
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            # Damaged legacy YAML can hold a non-dict model_client_config
            # (recovery repairs it only on write, not on read) — skip instead
            # of letting `.get` raise inside models.list.
            client = entry.get("model_client_config")
            if not isinstance(client, dict):
                continue
            model_id = str(entry.get("model_id") or "").strip()
            if not model_id:
                continue
            fields: dict[str, Any] = {}
            key = client.get("api_key")
            if isinstance(key, str):
                fields["api_key"] = key
            headers = client.get("custom_headers")
            if isinstance(headers, dict):
                fields["custom_headers"] = {
                    name: value for name, value in headers.items()
                    if isinstance(name, str)
                }
            if fields:
                result[model_id] = fields
    return result


def _protect_model_key(update: dict[str, Any], current: dict[str, Any]) -> None:
    """Preserve omitted credentials; encrypt changed keys with the installed provider."""
    client = update.get("model_client_config") or {}
    if "api_key" not in client:
        return
    key = client["api_key"]
    previous = (current.get("model_client_config") or {}).get("api_key")
    if key == previous or not key:
        return
    from jiuwenswarm.common.credentials.fields import LEGACY_CREDENTIAL_MASKS
    from jiuwenswarm.common.credentials.resolver import is_reference

    # A display mask echoed back by a client means "unchanged" — drop it from
    # the update so the merge preserves the stored declaration; never persist
    # the mask as a credential value.
    if str(key) in LEGACY_CREDENTIAL_MASKS:
        del client["api_key"]
        return
    # A reference is a declaration, not a secret: exec: runs a command and
    # sg:// reads a vault record. Re-encrypting either would corrupt it.
    if is_reference(key) or is_secret_reference(key):
        return
    crypto = _model_crypto_provider()
    if crypto is not None:
        resolved = _decrypt_model_entries([current])[0]
        previous_plaintext = (resolved.get("model_client_config") or {}).get("api_key")
        if previous and key == previous_plaintext:
            client["api_key"] = previous
        else:
            current_client = current.get("model_client_config") or {}
            client["api_key"] = _encrypt_model_api_key(
                key,
                model_id=str(update.get("model_id") or current.get("model_id") or ""),
                api_base=str(client.get("api_base") or current_client.get("api_base") or ""),
                field_path="models.defaults.model_client_config.api_key",
            )


def _validate_model_candidate(candidate: dict[str, Any]) -> None:
    from jiuwenswarm.common.model_config_validation import raise_if_invalid

    _ensure_model_business_ids(candidate)
    raise_if_invalid(candidate)


def upsert_model_group_resource(group: dict[str, Any]) -> dict[str, Any]:
    from jiuwenswarm.common.model_errors import MODEL_GROUP_INVALID, ModelSelectionError

    saved = deepcopy(group)
    saved.setdefault("model_group_id", _new_business_id("mgp"))
    # Keep per-group timeouts; legacy routing strategies remain inactive in model-pool mode.
    routing = saved.pop("routing", None)
    if isinstance(routing, dict):
        timeouts = {
            key: routing[key]
            for key in ("timeout_seconds", "stream_first_chunk_timeout", "stream_idle_timeout")
            if key in routing
        }
        if timeouts:
            saved["routing"] = timeouts
    for route in saved.get("routes") or []:
        if isinstance(route, dict):
            route.setdefault("route_id", _new_business_id("rte"))

    def _mutate(data):
        candidate = _models_for_write(data)
        groups = candidate.setdefault("groups", [])
        for index, current in enumerate(groups):
            if current.get("model_group_id") == saved["model_group_id"]:
                groups[index] = saved
                break
        else:
            groups.append(saved)
        if saved.get("is_default"):
            for current in groups:
                current["is_default"] = current["model_group_id"] == saved["model_group_id"]
        _validate_model_candidate(candidate)
        if saved.get("enabled", True) and not any(route.get("enabled", True) for route in saved["routes"]):
            raise ModelSelectionError(MODEL_GROUP_INVALID, "enabled model group must contain an enabled route")
        return data

    update_config(_mutate)
    return saved


def delete_model_resource(resource_type: str, resource_id: str, *, cron_references_checked: bool = False) -> bool:
    key = "groups" if resource_type == "model_group" else "defaults"
    id_key = "model_group_id" if resource_type == "model_group" else "model_id"
    deleted = False

    def _mutate(data):
        nonlocal deleted
        candidate = _models_for_write(data)
        if resource_type == "model":
            _require_editable_model(candidate, resource_id)
        entries = candidate.get(key) or []
        filtered = [entry for entry in entries if entry.get(id_key) != resource_id]
        if len(filtered) == len(entries):
            return None
        if resource_type == "model":
            # Drop routes that still point at this model so delete does not fail
            # validation with raw mgp_/mdl_ ids in the UI (#5477). Groups left
            # with no routes are removed.
            next_groups = []
            for group in candidate.get("groups") or []:
                if not isinstance(group, dict):
                    continue
                routes = [
                    route
                    for route in (group.get("routes") or [])
                    if not (isinstance(route, dict) and str(route.get("model_id") or "") == resource_id)
                ]
                if not routes:
                    continue
                next_group = dict(group)
                next_group["routes"] = routes
                next_groups.append(next_group)
            candidate["groups"] = next_groups
        candidate[key] = filtered
        _validate_model_candidate(candidate)
        reconcile_model_affinity(data)
        deleted = True
        return data

    update_config(_mutate)
    return deleted


def get_default_models(config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """获取默认模型列表，兼容新旧格式。

    优先级：models.defaults（列表） > models.default（单对象） > 环境变量回退
    返回的 api_key 已解密。每个条目可能含顶层 alias 字段。

    无论走哪个分支，最后都会追加 ``models.agentos`` 备份模型条目（若有）。
    agentos 与 defaults 并列、同等可选可切换，但 ``is_default=False`` 不抢启动默认。
    """
    if config is None:
        config = get_config()
    models = _require_dict(config.get("models") or {}, "models")

    # 新格式：已有 defaults 列表
    if "defaults" in models and isinstance(models["defaults"], list) and models["defaults"]:
        entries = _decrypt_model_entries(models["defaults"])
        entries.extend(get_agentos_models(config))
        return entries

    # 旧格式：单个 default 对象 → 包装为列表
    if "default" in models and isinstance(models["default"], dict):
        entries = _decrypt_model_entries([models["default"]])
        entries.extend(get_agentos_models(config))
        return entries

    # 回退：从环境变量构造（env var 已在 resolve_env_vars 中解密）
    alias = os.getenv("MODEL_ALIAS", "")
    entry: dict[str, Any] = {
        "model_client_config": {
            "api_base": os.getenv("API_BASE", ""),
            "api_key": os.getenv("API_KEY", ""),
            "model_name": os.getenv("MODEL_NAME", ""),
            "client_provider": os.getenv("MODEL_PROVIDER", ""),
            # endpoint_profile：仅 OpenAI 协议生效的端点方言；Anthropic 时忽略。
            "endpoint_profile": os.getenv("ENDPOINT_PROFILE", "") or "",
            # vendor_key：供应商方言标识（如 opencode-go），仅少数网关需要。
            "vendor_key": os.getenv("VENDOR_KEY", "") or "",
            "custom_headers": _parse_custom_headers(os.getenv("CUSTOM_HEADERS", None)),
            "timeout": 1800,
            "verify_ssl": False,
        },
        "model_config_obj": {},
    }
    if alias:
        entry["alias"] = alias
    entries = [entry]
    entries.extend(get_agentos_models(config))
    return entries


def configured_selection_names(entries: list[dict[str, Any]]) -> set[str]:
    """Return every name that picks a configured entry: its model name and its alias."""
    names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        names.add(str((entry.get("model_client_config") or {}).get("model_name") or "").strip())
        names.add(str(entry.get("alias") or "").strip())
    return names - {""}


def selects_login_model(
    model_name: str | None, *, has_login_auth: bool, config: dict[str, Any] | None = None
) -> bool:
    """Whether a requested name picks a login model instead of a configured one.

    The Gateway attaches login credentials by name, so a configured model that shares
    its name with a login model carries them too; the bare name still means that model.
    """
    from jiuwenswarm.common.auth.login_credentials import bare_model_name
    from jiuwenswarm.common.login_model_name import is_qualified_login_model_name

    if is_qualified_login_model_name(model_name):
        return True
    bare_name = bare_model_name(model_name)
    if not has_login_auth or not bare_name:
        return False
    # ``name#index`` picks a configured entry, and a configured name may itself contain ``#``.
    requested_names = {str(model_name).strip(), bare_name}
    return requested_names.isdisjoint(configured_selection_names(get_default_models(config)))


def _qualified_login_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Copy a login entry under its ``#login`` selection name, keeping the display name."""
    from jiuwenswarm.common.login_model_name import qualify_login_model_name

    model_name = str(entry["model_client_config"]["model_name"]).strip()
    return {
        **entry,
        "model_client_config": {
            **entry["model_client_config"],
            "model_name": qualify_login_model_name(model_name),
        },
        "alias": entry.get("alias") or model_name,
    }


def get_available_models(
    config: dict[str, Any] | None = None, session_id: str | None = None
) -> list[dict[str, Any]]:
    """配置的模型 + 登录后自动获得的模型。

    ``get_default_models`` 只读 config.yaml，是「写」的唯一真源；登录送的模型是
    运行时叠加的一层，永远不落 config.yaml（凭据会过期、换账号会变）。所有**读**
    模型清单的地方（模型缓存、models.list）都该用这个函数，**写**的地方仍用
    ``get_default_models``。

    登录模块不可用或未登录时，行为与 ``get_default_models`` 完全一致。

    ``session_id`` 是**哪个用户**的登录会话。只有 Gateway 这类有请求上下文的调用方
    （``models.list``，会话 id 在 WS 握手时拿到）才传；不传就只有配置的模型——
    登录模型的凭据是按用户的，进程级的模型缓存（AgentServer）不能持有它们，
    AgentServer 靠 Gateway 随请求带下来的凭据现造（见 common/auth/passthrough.py）。
    """
    configured = get_default_models(config)
    if not session_id:
        return configured
    # 登录送的模型始终叠加进列表（不再受 enable_free_models / Opencode Zen 开关约束；
    # Zen 已停用，免费模型来源就是登录）。
    try:
        from jiuwenswarm.common.auth.model_catalog import list_login_model_entries_bounded

        # The wait must be bounded: a stalled login service would time out the
        # whole list, including the user's own configured models.
        login_entries = list_login_model_entries_bounded(session_id)
    except Exception as exc:  # noqa: BLE001 — 登录模型拿不到不该影响已配置模型
        logger.debug("Skip login-provided models: %s", exc)
        return configured
    if not login_entries:
        return configured

    # 与自配的模型名或别名同名时两个都要列出来：裸名归用户自配的，登录送的换成带 ``#login`` 的选择名，否则按
    # 名字选模的各层分不清，点了免费的却走自配的 Key。按**原样**比较，不做大小写归一：
    # ``GLM-5.2``（自配）和 ``glm-5.2``（登录送的）本来就分得开。
    configured_names = configured_selection_names(configured)
    extra = [
        _qualified_login_entry(entry)
        if str(entry["model_client_config"]["model_name"]).strip() in configured_names
        else entry
        for entry in login_entries
    ]
    # 登录模型只能追加在配置的模型**之后**：models.list 的 origin_index 就是这里的下标，
    # 保存设置时拿它回查 models.defaults；排到前面会让配置模型的下标错开、保存时写串。
    return [*configured, *extra]


def update_default_models_in_config(
    models_list: list[dict[str, Any]], *, cron_references_checked: bool = False,
    affinity_enabled: bool | None = None,
) -> None:
    def _mutate(data):
        models = _models_for_write(data)
        for entry in models_list:
            if isinstance(entry, dict) and isinstance(entry.get("alias"), str):
                entry["alias"] = DoubleQuotedScalarString(entry["alias"])
        models["defaults"] = models_list
        if "default" in models:
            del models["default"]
        _validate_model_candidate(models)
        if affinity_enabled is not None:
            set_affinity_enabled(data, affinity_enabled)
        reconcile_model_affinity(data, explicit_enable=affinity_enabled is True)
        return data
    update_config(_mutate)


def update_login_model_settings_in_config(context_windows: dict[str, int | None]) -> None:
    from jiuwenswarm.common.auth.model_catalog import LOGIN_MODEL_SETTINGS_KEY

    def _mutate(data):
        if "models" not in data:
            data["models"] = {}
        models = data["models"]
        settings = models.get(LOGIN_MODEL_SETTINGS_KEY)
        if not isinstance(settings, dict):
            settings = {}
        for name, context_window in context_windows.items():
            own = settings.get(name)
            if context_window is None:
                if isinstance(own, dict):
                    own.pop("context_window", None)
                    if not own:
                        del settings[name]
                continue
            if not isinstance(own, dict):
                own = {}
                settings[name] = own
            own["context_window"] = context_window
        if settings:
            models[LOGIN_MODEL_SETTINGS_KEY] = settings
        else:
            models.pop(LOGIN_MODEL_SETTINGS_KEY, None)
        return data
    update_config(_mutate)


def update_default_model_provider_in_config(provider: str) -> bool:
    """Update only the default model provider in config.yaml.

    Returns True when a persisted model entry was changed. The default entry is
    the first entry with ``is_default: true``; if none is marked, the first
    ``models.defaults`` entry is used. This intentionally does not rewrite
    non-default models or agent-specific model bindings.
    """
    normalized_provider = str(provider or "").strip()
    if not normalized_provider:
        return False

    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    models = data.get("models")
    if not isinstance(models, dict):
        return False

    defaults = models.get("defaults")
    if isinstance(defaults, list) and defaults:
        changed = set_default_model_provider_in_entries(
            defaults,
            normalized_provider,
        )
        if changed:
            dump_yaml_round_trip(CONFIG_YAML_PATH, data)
        return changed

    default_entry = models.get("default")
    if isinstance(default_entry, dict):
        mcc = default_entry.setdefault("model_client_config", {})
        if not isinstance(mcc, dict):
            mcc = {}
            default_entry["model_client_config"] = mcc
        if mcc.get("client_provider") == normalized_provider:
            return False
        mcc["client_provider"] = normalized_provider
        dump_yaml_round_trip(CONFIG_YAML_PATH, data)
        return True

    return False


def ensure_defaults_list_in_config() -> list[dict[str, Any]]:
    def _mutate(data):
        models = data.get("models") or {}
        if not isinstance(models, dict):
            models = {}
        defaults = models.get("defaults")
        if isinstance(defaults, list) and defaults:
            return None
        default_entry = models.get("default")
        if isinstance(default_entry, dict):
            if "is_default" not in default_entry:
                default_entry["is_default"] = True
            defaults_list = [default_entry]
        else:
            defaults_list = [{
                "model_client_config": {
                    "api_base": "${API_BASE}",
                    "api_key": "${API_KEY}",
                    "model_name": "${MODEL_NAME}",
                    "client_provider": "${MODEL_PROVIDER}",
                    "endpoint_profile": "${ENDPOINT_PROFILE:-openai}",
                },
                "model_config_obj": {},
                "is_default": True,
            }]
        models["defaults"] = defaults_list
        data["models"] = models
        if "default" in data["models"]:
            del data["models"]["default"]
        return data

    result = update_config(_mutate)
    defs = (result.get("models") or {}).get("defaults")
    return defs if isinstance(defs, list) else []


def _require_dict(value: Any, field_name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an object")
    return value


def _require_non_empty_string(value: Any, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field_name} must be non-empty")
    return text


def _transform_front_team_model_config(model_raw: dict[str, Any]) -> dict[str, Any]:
    model_client_config: dict[str, Any] = {}
    model_request_config: dict[str, Any] = {}

    # 从 models.defaults 列表中按 #index 查找完整配置
    model_value = model_raw.get("model")
    if model_value and isinstance(model_value, str) and "#" in model_value:
        sep = model_value.rfind("#")
        model_name_part = model_value[:sep]
        index_part = model_value[sep + 1:]
        try:
            target_index = int(index_part)
        except ValueError:
            target_index = None
        if target_index is not None:
            defaults_list = get_config_raw().get("models", {}).get("defaults")
            if isinstance(defaults_list, list) and 0 <= target_index < len(defaults_list):
                entry = defaults_list[target_index]
                if isinstance(entry, dict):
                    mcc = entry.get("model_client_config")
                    if isinstance(mcc, dict):
                        model_client_config.update({
                            k: v for k, v in mcc.items()
                            if k not in ("model_name",) and v is not None
                        })
                        model_request_config["model"] = resolve_env_vars(str(mcc.get("model_name", model_name_part)))
                    mco = entry.get("model_config_obj")
                    if isinstance(mco, dict):
                        model_request_config.update(mco)

    # 前端字段覆盖（优先级高于 #index 解析）
    if "provider" in model_raw and model_raw["provider"] is not None:
        model_client_config["client_provider"] = model_raw["provider"]
    if "api_base" in model_raw and model_raw["api_base"] is not None:
        model_client_config["api_base"] = model_raw["api_base"]
    if "api_key" in model_raw and model_raw["api_key"] is not None:
        model_client_config["api_key"] = model_raw["api_key"]
    if "model" in model_raw and model_raw["model"] is not None:
        # 若包含 #index，提取纯 model_name
        raw_model = model_raw["model"]
        if isinstance(raw_model, str) and "#" in raw_model:
            model_request_config["model"] = raw_model[:raw_model.rfind("#")]
        else:
            model_request_config["model"] = raw_model

    if model_request_config:
        from jiuwenswarm.common.reasoning_injector import (
            build_reasoning_model_request_kwargs,
        )

        model_request_config = build_reasoning_model_request_kwargs(
            model_client_config=model_client_config,
            model_config_obj=model_request_config,
            model_name=str(
                model_request_config.get("model")
                or model_client_config.get("model_name")
                or ""
            ),
        )

    transformed: dict[str, Any] = {}
    if model_client_config:
        model_client_config.setdefault("timeout", 1800)
        model_client_config.setdefault("verify_ssl", False)
        model_client_config.setdefault("custom_headers", {})
        transformed["model_client_config"] = model_client_config
    if model_request_config:
        transformed["model_request_config"] = model_request_config
    return transformed


def _transform_front_team_agent_spec(agent_key: str, agent_raw: Any) -> dict[str, Any]:
    agent_config = _require_dict(agent_raw, f"agents.{agent_key}")
    transformed: dict[str, Any] = {}

    if "model" in agent_config:
        model_raw = _require_dict(agent_config.get("model"), f"agents.{agent_key}.model")
        transformed_model = _transform_front_team_model_config(model_raw)
        if transformed_model:
            transformed["model"] = transformed_model

    for field_name in ("skills", "workspace", "max_iterations", "completion_timeout"):
        if field_name in agent_config:
            transformed[field_name] = deepcopy(agent_config[field_name])

    return transformed


def _resolve_front_team_agent_spec(
    agents_raw: dict[str, Any],
    agent_key: Any,
    *,
    field_name: str,
) -> dict[str, Any]:
    resolved_key = _require_non_empty_string(agent_key, field_name)
    if resolved_key not in agents_raw:
        raise ValueError(f"{field_name} references unknown agent_key: {resolved_key}")
    return _transform_front_team_agent_spec(resolved_key, agents_raw[resolved_key])


def _build_modes_team_mapping(front_payload: dict[str, Any]) -> dict[str, Any]:
    agents_raw = _require_dict(front_payload.get("agents"), "agents")
    teams_raw = front_payload.get("team")
    if teams_raw is None:
        return {}
    if not isinstance(teams_raw, list):
        raise ValueError("team must be an array")

    team_mapping: dict[str, Any] = {}
    seen_team_names: set[str] = set()

    for team_index, team_item in enumerate(teams_raw):
        team_raw = _require_dict(team_item, f"team[{team_index}]")
        team_name = _require_non_empty_string(team_raw.get("team_name"), f"team[{team_index}].team_name")
        if team_name in seen_team_names:
            raise ValueError(f"duplicate team_name: {team_name}")
        seen_team_names.add(team_name)

        transformed_team: dict[str, Any] = {}
        for key, value in team_raw.items():
            if key in {"leader", "teammate", "predefined_members", EXTERNAL_CLI_PUBLISH_URL_FRONT_KEY}:
                continue
            transformed_team[key] = value
        transformed_team["team_name"] = team_name
        _normalize_external_cli_team_config(
            transformed_team,
            publish_url=team_raw.get(EXTERNAL_CLI_PUBLISH_URL_FRONT_KEY),
            field_name=f"team[{team_index}].external_cli_agents",
        )

        leader_raw = _require_dict(team_raw.get("leader"), f"team[{team_index}].leader")
        transformed_team["leader"] = {
            key: leader_raw[key]
            for key in ("member_name", "display_name", "persona")
            if key in leader_raw
        }
        transformed_team["leader"]["agent_key"] = leader_raw.get("agent_key", "")
        leader_agent_spec = _resolve_front_team_agent_spec(
            agents_raw,
            leader_raw.get("agent_key"),
            field_name=f"team[{team_index}].leader.agent_key",
        )

        teammate_raw = team_raw.get("teammate")
        teammate_agent_spec: dict[str, Any] | None = None
        if teammate_raw is not None:
            teammate_raw = _require_dict(teammate_raw, f"team[{team_index}].teammate")
            teammate_agent_spec = _resolve_front_team_agent_spec(
                agents_raw,
                teammate_raw.get("agent_key"),
                field_name=f"team[{team_index}].teammate.agent_key",
            )
            transformed_team["teammate"] = {"agent_key": teammate_raw.get("agent_key", "")}

        predefined_members_raw = team_raw.get("predefined_members", [])
        if predefined_members_raw is None:
            predefined_members_raw = []
        if not isinstance(predefined_members_raw, list):
            raise ValueError(f"team[{team_index}].predefined_members must be an array")

        transformed_members: list[dict[str, Any]] = []
        transformed_agents: dict[str, Any] = {"leader": leader_agent_spec}
        seen_member_names: set[str] = set()

        for member_index, member_item in enumerate(predefined_members_raw):
            member = _require_dict(
                member_item,
                f"team[{team_index}].predefined_members[{member_index}]",
            )
            member_name = _require_non_empty_string(
                member.get("member_name"),
                f"team[{team_index}].predefined_members[{member_index}].member_name",
            )
            if member_name in seen_member_names:
                raise ValueError(
                    f"duplicate member_name in team[{team_index}]: {member_name}"
                )
            seen_member_names.add(member_name)
            transformed_member = {
                key: member[key]
                for key in ("member_name", "display_name", "role_type", "persona", "prompt_hint", "agent_key")
                if key in member
            }
            transformed_member["member_name"] = member_name
            transformed_members.append(transformed_member)

            member_agent_spec = _resolve_front_team_agent_spec(
                agents_raw,
                member.get("agent_key"),
                field_name=f"team[{team_index}].predefined_members[{member_index}].agent_key",
            )
            transformed_agents[member_name] = member_agent_spec

        if transformed_members:
            transformed_team["predefined_members"] = transformed_members

        if teammate_agent_spec is not None:
            transformed_agents["teammate"] = deepcopy(teammate_agent_spec)

        transformed_team["agents"] = transformed_agents
        team_mapping[team_name] = transformed_team

    return team_mapping


def _normalize_external_cli_team_config(
    transformed_team: dict[str, Any],
    *,
    publish_url: Any,
    field_name: str,
) -> None:
    external_cli_agents = transformed_team.get("external_cli_agents")
    normalized_cli_agents = _normalize_external_cli_agents(external_cli_agents, field_name)
    if normalized_cli_agents:
        transformed_team["external_cli_agents"] = normalized_cli_agents
    else:
        transformed_team.pop("external_cli_agents", None)

    if not _requires_external_transport(normalized_cli_agents):
        transformed_team.pop("external_transport", None)
        return

    if isinstance(transformed_team.get("external_transport"), dict):
        external_transport = transformed_team["external_transport"]
    else:
        external_transport = {}

    transport_type = str(external_transport.get("type") or "").strip()
    params = external_transport.get("params")
    params = dict(params) if isinstance(params, dict) else {}
    if transport_type and transport_type != "hybrid":
        raise ValueError(f"{field_name} needs a cross-process agent but external_transport.type must be hybrid")

    if not params.get("external_publish_url"):
        url = str(publish_url or "").strip()
        if not url:
            raise ValueError(f"{field_name} needs a cross-process agent but external_cli_publish_url is empty")
        params["external_publish_url"] = url

    transformed_team["external_transport"] = {"type": "hybrid", "params": params}


def _normalize_builtin_models(value: Any, field_name: str) -> list[dict[str, Any]]:
    """Normalize the built-in model catalog of one external CLI agent.

    The catalog lists the models a CLI offers on its own login (a
    subscription), which the team leader may pick per member through
    ``spawn_teammate(external_cli={"builtin_model": ...})`` / ``set_member_model``. It is
    carried through verbatim to ``ExternalCliAgentSpec.builtin_models``, so
    dropping unknown keys here would silently disable the capability.

    Args:
        value: Raw ``builtin_models`` value from the config or the frontend.
        field_name: Config path used in error messages.

    Returns:
        The normalized catalog; empty when nothing is declared.
    """
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be an array")

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"{field_name}[{index}] must be an object")
        name = str(item.get("name") or "").strip()
        if not name:
            raise ValueError(f"{field_name}[{index}].name must be a non-empty string")
        if name in seen:
            continue
        seen.add(name)
        entry: dict[str, Any] = {"name": name}
        description = str(item.get("description") or "").strip()
        if description:
            entry["description"] = description
        efforts_raw = item.get("efforts")
        if efforts_raw is not None:
            if not isinstance(efforts_raw, list):
                raise ValueError(f"{field_name}[{index}].efforts must be an array")
            efforts = [str(effort).strip() for effort in efforts_raw if str(effort).strip()]
            if efforts:
                entry["efforts"] = efforts
        default_effort = str(item.get("default_effort") or "").strip()
        if default_effort:
            if default_effort not in entry.get("efforts", []):
                raise ValueError(f"{field_name}[{index}].default_effort must be one of its efforts")
            entry["default_effort"] = default_effort
        normalized.append(entry)
    return normalized


def _allowed_external_cli_agents() -> tuple[str, ...]:
    """Return Claude, Codex and every installed custom agent."""
    from jiuwenswarm.common.custom_agent_runtime import custom_agent_names

    return (*_BUILTIN_EXTERNAL_CLI_AGENTS, *custom_agent_names())


def _requires_external_transport(agents: list[dict[str, Any]]) -> bool:
    """Return whether an enabled agent reaches the team from another process.

    Claude mounts its team tools in process. Codex and custom agents run a
    team MCP server or messenger outside this process, which needs the hybrid
    transport and its publish URL.
    """
    return any(item["cli_agent"] != "claude" for item in agents)


def _normalize_external_cli_agents(value: Any, field_name: str) -> list[dict[str, Any]]:
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be an array")

    allowed_agents = _allowed_external_cli_agents()
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if isinstance(item, str):
            cli_agent = item.strip()
        elif isinstance(item, dict):
            cli_agent = str(item.get("cli_agent") or "").strip()
        else:
            raise ValueError(f"{field_name}[{index}] must be an object or string")
        if not cli_agent:
            continue
        if cli_agent not in allowed_agents:
            allowed = ", ".join(allowed_agents)
            raise ValueError(f"{field_name}[{index}].cli_agent must be one of: {allowed}")
        if cli_agent in seen:
            continue
        seen.add(cli_agent)
        normalized_item: dict[str, Any] = {"cli_agent": cli_agent}
        if isinstance(item, dict):
            cli_path = str(item.get("cli_path") or "").strip()
            legacy_codex_bin = str(item.get("codex_bin") or "").strip()
            from jiuwenswarm.common.windows_cli_paths import resolve_preserved_cli_path

            if cli_path:
                normalized_item["cli_path"] = resolve_preserved_cli_path(cli_path)
            elif cli_agent == "codex" and legacy_codex_bin:
                normalized_item["cli_path"] = resolve_preserved_cli_path(legacy_codex_bin)
            builtin_models = _normalize_builtin_models(
                item.get("builtin_models"),
                f"{field_name}[{index}].builtin_models",
            )
            if builtin_models:
                normalized_item["builtin_models"] = builtin_models
        normalized.append(normalized_item)
    return normalized


def _build_front_agent_registry(front_payload: dict[str, Any]) -> dict[str, Any]:
    agents_raw = _require_dict(front_payload.get("agents"), "agents")
    registry: dict[str, Any] = {}
    for agent_key, agent_raw in agents_raw.items():
        resolved_key = _require_non_empty_string(agent_key, f"agents.{agent_key}")
        registry[resolved_key] = _transform_front_team_agent_spec(resolved_key, agent_raw)
    return registry


def prune_external_cli_path_histories_in_config(cli_agent: str, remove_paths: list[str]) -> list[str]:
    """Drop confirmed-missing paths from one kind's persisted history.

    The prune is computed against the on-disk history right before writing,
    so entries appended by a concurrent save (e.g. a just-replaced cli_path)
    can never be rolled back by a stale frontend snapshot: only the
    intersection of the stored history and ``remove_paths`` is removed.

    Args:
        cli_agent: History kind ("claude" / "codex" / custom agent name).
        remove_paths: Paths confirmed missing by ``external_cli.validate_paths``.

    Returns:
        The surviving history for the kind after the prune.
    """
    name = str(cli_agent).strip()
    remove_set = {
        value
        for value in (str(path or "").strip() for path in (remove_paths or []))
        if value
    }
    surviving: list[str] = []
    if not name or not remove_set:
        return surviving

    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    path_so_far: list[str] = []
    for segment in EXTERNAL_CLI_PATH_HISTORIES_CONFIG_PATH[:-1]:
        path_so_far.append(segment)
        current = _ensure_config_object(current, segment, ".".join(path_so_far))
    key = EXTERNAL_CLI_PATH_HISTORIES_CONFIG_PATH[-1]
    histories = current.get(key)
    if not isinstance(histories, dict) or not isinstance(histories.get(name), list):
        return surviving
    seen: set[str] = set()
    for path in histories[name]:
        value = str(path or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        if value not in remove_set:
            surviving.append(value)
    if surviving == [str(path or "").strip() for path in histories[name] if str(path or "").strip()]:
        return surviving  # Nothing to drop: leave the file untouched.
    if surviving:
        histories[name] = surviving
    else:
        histories.pop(name, None)
    if not histories:
        current.pop(key, None)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)
    return surviving


def replace_teams_in_config(front_payload: dict[str, Any]) -> None:
    """Replace ``modes.team`` using the frontend team-editor payload.

    Keep legacy top-level ``team`` config intact for backward compatibility.

    If team array is empty, delete ``modes.team`` from config.
    """
    if not isinstance(front_payload, dict):
        raise ValueError("payload must be an object")

    teams_raw = front_payload.get("team")
    data = _load_yaml_round_trip(_CONFIG_YAML_PATH)

    panel_cfg_modified = False
    agent_registry = None
    if "agents" in front_payload:
        agent_registry = _build_front_agent_registry(front_payload)
        panel_cfg = data.get("web_config_panel")
        if not isinstance(panel_cfg, dict):
            panel_cfg = {}
            data["web_config_panel"] = panel_cfg
        if agent_registry:
            panel_cfg["agent_team_agents"] = agent_registry
        else:
            panel_cfg.pop("agent_team_agents", None)
        panel_cfg_modified = True

    # 空数组：删除 modes.team 配置项
    if isinstance(teams_raw, list) and not teams_raw:
        if "modes" in data and isinstance(data["modes"], dict) and "team" in data["modes"]:
            del data["modes"]["team"]
        _dump_yaml_round_trip(_CONFIG_YAML_PATH, data)
        return

    # 非空数组：正常构建并保存
    team_mapping = _build_modes_team_mapping(front_payload)

    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    # Merge web_config_panel back into reloaded data (it was written earlier in this function)
    if panel_cfg_modified:
        if "web_config_panel" not in data or not isinstance(data.get("web_config_panel"), dict):
            data["web_config_panel"] = {}
        if agent_registry:
            data["web_config_panel"]["agent_team_agents"] = agent_registry
        else:
            data.get("web_config_panel", {}).pop("agent_team_agents", None)
    if "modes" not in data or not isinstance(data["modes"], dict):
        data["modes"] = {}
    # Keep settings owned by other panels and built-in CLI model catalogs
    # when the team editor replaces the team mapping.
    existing_teams = data["modes"].get("team")
    if isinstance(existing_teams, dict):
        reminder_team, reminder_key = TEAM_CODE_TODO_REMINDER_DISABLED_CONFIG_PATH[-2:]
        for team_name, transformed_team in team_mapping.items():
            existing_team = existing_teams.get(team_name)
            if not isinstance(existing_team, dict):
                continue
            if team_name == reminder_team and reminder_key in existing_team:
                transformed_team.setdefault(reminder_key, existing_team[reminder_key])
            agents = transformed_team.get("external_cli_agents")
            if isinstance(agents, list):
                _carry_over_builtin_models(agents, existing_team.get("external_cli_agents"))
    # The team-editor payload carries no path histories. The key lives under
    # modes.team, so a plain replace would silently drop history appended by
    # config.set between two team saves — carry the current value over.
    default_team = team_mapping.get("jiuwen_team")
    if isinstance(default_team, dict) and "external_cli_path_histories" not in default_team:
        if isinstance(existing_teams, dict) and isinstance(existing_teams.get("jiuwen_team"), dict):
            histories = existing_teams["jiuwen_team"].get("external_cli_path_histories")
            if histories:
                default_team["external_cli_path_histories"] = histories
    # Same for the builtin-mode intent of disabled external CLI agents
    # (#6753): dropping it makes the next re-enable fall back to the path
    # history's local CLI instead of the built-in CLI.
    if isinstance(default_team, dict) and "external_cli_disabled_modes" not in default_team:
        if isinstance(existing_teams, dict) and isinstance(existing_teams.get("jiuwen_team"), dict):
            disabled_modes = existing_teams["jiuwen_team"].get("external_cli_disabled_modes")
            if disabled_modes:
                default_team["external_cli_disabled_modes"] = disabled_modes
    data["modes"]["team"] = team_mapping
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def _ensure_config_object(parent: dict[str, Any], key: str, path: str) -> dict[str, Any]:
    value = parent.get(key)
    if value is None:
        value = {}
        parent[key] = value
    if not isinstance(value, dict):
        raise ValueError(f"{path} config must be an object")
    return value


def update_swarmflow_enabled_in_config(enabled: bool) -> None:
    """Update ``modes.team.jiuwen_team.enable_swarmflow`` in config.yaml."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    path_so_far: list[str] = []
    for segment in SWARMFLOW_ENABLED_CONFIG_PATH[:-1]:
        path_so_far.append(segment)
        current = _ensure_config_object(current, segment, ".".join(path_so_far))
    current[SWARMFLOW_ENABLED_CONFIG_PATH[-1]] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def _set_config_path(path: tuple[str, ...], value: Any) -> None:
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    path_so_far: list[str] = []
    for segment in path[:-1]:
        path_so_far.append(segment)
        current = _ensure_config_object(current, segment, ".".join(path_so_far))
    current[path[-1]] = value
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_team_goal_settings_in_config(
    *, scheduled: bool | None, enabled: bool | None,
) -> None:
    """Commit dispatch mode and leader goal together under the config lock."""
    from jiuwenswarm.common.team_goal_config import resolve_leader_goal_update

    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        modes = _ensure_config_object(data, "modes", "modes")
        teams = _ensure_config_object(modes, "team", "modes.team")
        team = _ensure_config_object(teams, "jiuwen_team", "modes.team.jiuwen_team")
        mode, goal = resolve_leader_goal_update(team, scheduled=scheduled, enabled=enabled)
        leader = _ensure_config_object(team, "leader", "modes.team.jiuwen_team.leader")
        team["dispatch_mode"] = mode
        leader["goal"] = goal
        return data

    update_config(mutate)


def update_team_scheduled_dispatch_in_config(enabled: bool) -> None:
    """Update ``modes.team.jiuwen_team.dispatch_mode`` (scheduled / autonomous)."""
    _set_config_path(TEAM_DISPATCH_MODE_CONFIG_PATH, "scheduled" if enabled else "autonomous")


def update_team_task_verification_in_config(enabled: bool) -> None:
    """Update ``modes.team.jiuwen_team.enable_task_verification`` in config.yaml."""
    _set_config_path(TEAM_TASK_VERIFICATION_CONFIG_PATH, bool(enabled))


def update_team_member_messaging_in_config(enabled: bool) -> None:
    """Update ``modes.team.jiuwen_team.enable_member_messaging`` in config.yaml."""
    _set_config_path(TEAM_MEMBER_MESSAGING_CONFIG_PATH, bool(enabled))


def get_team_code_todo_reminder_disabled(config: dict[str, Any]) -> bool:
    """Read the scheduled Code team reminder preference, defaulting to false."""
    value: Any = config
    for segment in TEAM_CODE_TODO_REMINDER_DISABLED_CONFIG_PATH:
        value = value.get(segment) if isinstance(value, dict) else None
    return coerce_config_bool(value, default=False)


def update_team_code_todo_reminder_disabled_in_config(disabled: bool) -> None:
    """Persist the scheduled Code team reminder preference."""
    _set_config_path(TEAM_CODE_TODO_REMINDER_DISABLED_CONFIG_PATH, disabled)


def coerce_subtask_depth(value: Any) -> int:
    """Read ``max_subtask_depth`` leniently: a non-negative int, anything else is 0 (off)."""
    if isinstance(value, bool):
        return 0
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return 0
    return max(depth, 0)


def update_team_member_subtasks_in_config(enabled: bool) -> None:
    """Switch member subtasks via ``modes.team.jiuwen_team.max_subtask_depth``.

    The depth doubles as the switch (core F_128: ``0`` = off). Turning it on
    keeps a depth the user already configured and writes
    ``DEFAULT_TEAM_MEMBER_SUBTASK_DEPTH`` otherwise; turning it off writes 0.
    """
    if not enabled:
        _set_config_path(TEAM_MEMBER_SUBTASK_DEPTH_CONFIG_PATH, 0)
        return
    current: Any = get_config_raw()
    for segment in TEAM_MEMBER_SUBTASK_DEPTH_CONFIG_PATH:
        current = current.get(segment) if isinstance(current, dict) else None
    depth = coerce_subtask_depth(current) or DEFAULT_TEAM_MEMBER_SUBTASK_DEPTH
    _set_config_path(TEAM_MEMBER_SUBTASK_DEPTH_CONFIG_PATH, depth)


def _carry_over_builtin_models(agents: list[dict[str, Any]], existing: Any) -> None:
    """Keep the configured built-in model catalog of each CLI kind.

    Args:
        agents: Normalized entries about to be written; mutated in place.
        existing: The ``external_cli_agents`` value currently in the config.
    """
    if not isinstance(existing, list):
        return
    catalogs: dict[str, Any] = {}
    for item in existing:
        if not isinstance(item, dict):
            continue
        cli_agent = str(item.get("cli_agent") or "").strip()
        builtin_models = item.get("builtin_models")
        if cli_agent and builtin_models:
            catalogs[cli_agent] = builtin_models
    for entry in agents:
        if "builtin_models" in entry:
            continue
        carried = catalogs.get(entry["cli_agent"])
        if carried:
            entry["builtin_models"] = carried


def update_external_cli_agents_in_config(agents: list[str | dict[str, Any]], publish_url: str | None = None) -> None:
    """Update the external CLI agent switches for the default team."""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    path_so_far: list[str] = []
    for segment in EXTERNAL_CLI_AGENTS_CONFIG_PATH[:-1]:
        path_so_far.append(segment)
        current = _ensure_config_object(current, segment, ".".join(path_so_far))

    normalized_agents = _normalize_external_cli_agents(agents, "external_cli_agents")
    # The switch payload only names the CLI kinds, so the built-in model
    # catalog already configured for a kind must survive the rewrite.
    _carry_over_builtin_models(normalized_agents, current.get(EXTERNAL_CLI_AGENTS_CONFIG_PATH[-1]))
    if normalized_agents:
        current[EXTERNAL_CLI_AGENTS_CONFIG_PATH[-1]] = normalized_agents
    else:
        current.pop(EXTERNAL_CLI_AGENTS_CONFIG_PATH[-1], None)

    if _requires_external_transport(normalized_agents):
        external_transport = current.get(EXTERNAL_TRANSPORT_CONFIG_PATH[-1])
        if isinstance(external_transport, dict):
            transport_type = str(external_transport.get("type") or "").strip()
            params = external_transport.get("params")
            params = dict(params) if isinstance(params, dict) else {}
        else:
            transport_type = ""
            params = {}
        if transport_type and transport_type != "hybrid":
            raise ValueError(
                "external_cli_agents needs a cross-process agent but external_transport.type must be hybrid"
            )
        if not params.get("external_publish_url"):
            url = str(publish_url or "").strip()
            if not url:
                raise ValueError(
                    "external_cli_agents needs a cross-process agent but external_cli_publish_url is empty"
                )
            params["external_publish_url"] = url
        current[EXTERNAL_TRANSPORT_CONFIG_PATH[-1]] = {"type": "hybrid", "params": params}
    else:
        current.pop(EXTERNAL_TRANSPORT_CONFIG_PATH[-1], None)

    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_external_cli_path_histories_in_config(histories: dict[str, list[str]]) -> None:
    """Persist per-kind external CLI path histories for the default team.

    Args:
        histories: ``cli_agent`` to its history paths; kinds with an empty
            list are dropped, and an empty mapping removes the whole key.
    """
    normalized: dict[str, list[str]] = {}
    for cli_agent, paths in histories.items():
        name = str(cli_agent).strip()
        if not name or not isinstance(paths, list):
            continue
        deduped: list[str] = []
        for path in paths:
            value = str(path or "").strip()
            if value and value not in deduped:
                deduped.append(value)
        if deduped:
            # The caller appends the most recent path at the end, so keep the
            # tail window: dropping from the front would evict the path that
            # was replaced last, the one the dropdown most needs to keep.
            normalized[name] = deduped[-EXTERNAL_CLI_PATH_HISTORY_LIMIT:]

    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    path_so_far: list[str] = []
    for segment in EXTERNAL_CLI_PATH_HISTORIES_CONFIG_PATH[:-1]:
        path_so_far.append(segment)
        current = _ensure_config_object(current, segment, ".".join(path_so_far))
    if normalized:
        current[EXTERNAL_CLI_PATH_HISTORIES_CONFIG_PATH[-1]] = normalized
    else:
        current.pop(EXTERNAL_CLI_PATH_HISTORIES_CONFIG_PATH[-1], None)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_external_cli_disabled_modes_in_config(modes: dict[str, bool]) -> None:
    """Persist the builtin-mode intent of currently disabled external CLI agents.

    Disabled agents keep no ``external_cli_agents`` entry, so their
    ``use_builtin`` choice would otherwise be lost and re-enabling after a
    reload falls back to the path history's local CLI. Only true (builtin)
    entries are stored; an empty mapping removes the whole key.
    """
    normalized: dict[str, bool] = {}
    for cli_agent, use_builtin in modes.items():
        name = str(cli_agent).strip()
        if name and use_builtin:
            normalized[name] = True

    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    path_so_far: list[str] = []
    for segment in EXTERNAL_CLI_DISABLED_MODES_CONFIG_PATH[:-1]:
        path_so_far.append(segment)
        current = _ensure_config_object(current, segment, ".".join(path_so_far))
    if normalized:
        current[EXTERNAL_CLI_DISABLED_MODES_CONFIG_PATH[-1]] = normalized
    else:
        current.pop(EXTERNAL_CLI_DISABLED_MODES_CONFIG_PATH[-1], None)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_external_cli_builtin_models_in_config(catalogs: dict[str, list[dict[str, Any]]]) -> None:
    """Replace the built-in model catalog of the named CLI kinds.

    Args:
        catalogs: ``cli_agent`` to its corrected catalog; an empty catalog
            removes the key, leaving that kind on the CLI's default model.
    """
    if not catalogs:
        return
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    for segment in EXTERNAL_CLI_AGENTS_CONFIG_PATH[:-1]:
        nested = current.get(segment) if isinstance(current, dict) else None
        if not isinstance(nested, dict):
            return
        current = nested
    entries = current.get(EXTERNAL_CLI_AGENTS_CONFIG_PATH[-1])
    if not isinstance(entries, list):
        return

    changed = False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        catalog = catalogs.get(str(entry.get("cli_agent") or "").strip())
        if catalog is None:
            continue
        if catalog:
            entry["builtin_models"] = catalog
        else:
            entry.pop("builtin_models", None)
        changed = True
    if changed:
        dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def reset_external_cli_agents_in_config() -> None:
    """Disable all external CLI agents and clear their transport configuration."""
    def _mutate(data: dict[str, Any]) -> dict[str, Any] | None:
        current = data
        for segment in EXTERNAL_CLI_AGENTS_CONFIG_PATH[:-1]:
            nested = current.get(segment)
            if not isinstance(nested, dict):
                return None
            current = nested

        agents_removed = current.pop(EXTERNAL_CLI_AGENTS_CONFIG_PATH[-1], None) is not None
        transport_removed = current.pop(EXTERNAL_TRANSPORT_CONFIG_PATH[-1], None) is not None
        return data if agents_removed or transport_removed else None

    update_config(_mutate)


def update_swarmflow_budget_in_config(budget: str) -> None:
    """Update ``modes.team.jiuwen_team.swarmflow_budget`` in config.yaml.

    Pass an empty string or ``"none"`` to remove the budget ceiling.
    """
    clear_budget = not budget or budget.strip().lower() in ("none", "null")
    if clear_budget:
        data = load_yaml_round_trip(CONFIG_YAML_PATH)
        current = data
        for segment in SWARMFLOW_BUDGET_CONFIG_PATH[:-1]:
            if segment not in current or not isinstance(current, dict):
                return  # path doesn't exist, nothing to clear
            current = current[segment]
        current.pop(SWARMFLOW_BUDGET_CONFIG_PATH[-1], None)
        dump_yaml_round_trip(CONFIG_YAML_PATH, data)
        return

    try:
        value = int(budget)
    except (ValueError, TypeError):
        raise ValueError(f"swarmflow_budget must be a positive integer, got {budget!r}") from None
    if value <= 0:
        raise ValueError(f"swarmflow_budget must be a positive integer, got {value}")
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    current = data
    for segment in SWARMFLOW_BUDGET_CONFIG_PATH[:-1]:
        current = _ensure_config_object(current, segment, ".".join(SWARMFLOW_BUDGET_CONFIG_PATH))
    current[SWARMFLOW_BUDGET_CONFIG_PATH[-1]] = value
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def _normalize_mcp_server_enabled(server: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with an existing ``enabled`` field normalized to bool."""
    normalized = dict(server)
    if "enabled" in normalized:
        normalized["enabled"] = coerce_config_bool(normalized["enabled"], False)
    return normalized


def get_mcp_servers() -> list[dict[str, Any]]:
    """合并 config.yaml mcp.servers（command.mcp/TUI 手填）+ mcp/state.json（连接器）。

    两套事实源永久并存（非迁移期重叠）：
    - config.yaml mcp.servers 是 command.mcp（TUI channel）手动管理 MCP 的
      事实源；add/remove/enable/disable 经 agent_ws_server 的 command.mcp
      handler 直接读写 config.yaml。这条链路不动。
    - mcp/state.json 是MCP（marketplace + custom）的事实源；
      connect/disconnect/enable/disable 经 mcp handler 写 state.json。
    """
    # A. config.yaml — 手填 MCP（raw, no env resolve）.
    servers_yaml = get_config_yaml_mcp_servers()

    # B. mcp/state.json — 已连接 MCP（state==connected）.
    state_mcps: list[dict[str, Any]] = []
    try:
        from jiuwenswarm.common.external_providers import provider
        mcp_state = provider("mcp_state")
        mcp_registry = provider("mcp_registry")
        for rec in mcp_state.list_connected_mcps():
            name = rec.get("name", "")
            if not name or mcp_registry.is_stale_marketplace_record(name, rec):
                continue
            entry = mcp_state.record_to_mcp_entry(name, rec)
            # skill-only MCPs return None
            if entry is not None:
                state_mcps.append(entry)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[config] failed to merge mcp state.json: %s", exc)

    # Merge: state.json wins on name conflict (dedup by name, state first).
    state_names = {s["name"] for s in state_mcps}
    merged = [s for s in servers_yaml if s.get("name") not in state_names]
    merged.extend(state_mcps)
    return [_normalize_mcp_server_enabled(item) for item in merged]


def get_config_yaml_mcp_servers() -> list[dict[str, Any]]:
    """只读 config.yaml 的 mcp.servers（TUI/command.mcp 手配）。"""
    data = get_config_raw()
    mcp_cfg = data.get("mcp", {})
    if not isinstance(mcp_cfg, dict):
        return []
    servers = mcp_cfg.get("servers")
    if not isinstance(servers, list):
        return []
    return [item for item in servers if isinstance(item, dict)]


def get_default_equipment_mcp_names() -> list[str]:
    """Effective global default MCP set for fresh web sessions.

    The default equipment's single source of truth is the ``is_default`` flag
    on state.json MCP records (runtime UI toggles), filtered to live
    (connected/connecting) records by ``list_default_mcps``. ``mcp.servers``
    config.yaml registrations are already visible to every session by design
    and need no default mechanism. Any provider failure degrades to ``[]``:
    default equipment must never break chat.send. Read by
    ``restore_chat_send_equipment_params`` when a session has no equipment
    snapshot yet; an empty list simply means the feature is off (per-session
    manual selection behavior).
    """
    try:
        from jiuwenswarm.common.external_providers import provider

        names = provider("mcp_state").list_default_mcps()
        return sorted(
            {
                name.strip()
                for name in names
                if isinstance(name, str) and name.strip()
            }
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[config] failed to read state.json default mcps: %s", exc)
        return []


def upsert_mcp_server_in_config(server: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """新增或更新 mcp.servers 条目，返回（条目, 是否创建）。"""
    name = str(server.get("name", "")).strip()
    if not name:
        raise ValueError("MCP server name is required")
    # Direct RPC/TUI updates replace the YAML entry verbatim, so parse the
    # flag here too; otherwise a string "false" is persisted and the startup
    # filter (which used to apply bool()) would treat it as enabled.
    if "enabled" in server:
        server = {
            **server,
            "enabled": coerce_config_bool(server.get("enabled"), False),
        }
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "mcp" not in data or not isinstance(data["mcp"], dict):
        data["mcp"] = {}
    mcp_cfg = data["mcp"]
    servers = mcp_cfg.get("servers")
    if not isinstance(servers, list):
        servers = []
        mcp_cfg["servers"] = servers

    created = True
    for idx, item in enumerate(servers):
        if not isinstance(item, dict):
            continue
        if str(item.get("name", "")).strip() != name:
            continue
        servers[idx] = server
        created = False
        break
    else:
        servers.append(server)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)
    return server, created


def set_mcp_server_enabled_in_config(name: str, enabled: bool) -> dict[str, Any]:
    """切换 mcp.servers 指定 name 的 enabled 状态并返回更新后的条目。"""
    target = str(name or "").strip()
    if not target:
        raise ValueError("MCP server name is required")
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "mcp" not in data or not isinstance(data["mcp"], dict):
        raise KeyError(f"MCP server '{target}' not found")
    servers = data["mcp"].get("servers", [])
    if not isinstance(servers, list):
        raise KeyError(f"MCP server '{target}' not found")
    for item in servers:
        if not isinstance(item, dict):
            continue
        if str(item.get("name", "")).strip() != target:
            continue
        item["enabled"] = bool(enabled)
        dump_yaml_round_trip(CONFIG_YAML_PATH, data)
        return dict(item)
    raise KeyError(f"MCP server '{target}' not found")


def get_mcp_server_config(name: str) -> dict[str, Any] | None:
    """按名称读取单个 mcp server 配置，``enabled`` 已归一化为布尔值。"""
    target = str(name or "").strip()
    if not target:
        return None
    for item in get_mcp_servers():
        if str(item.get("name", "")).strip() == target:
            return item
    return None


def remove_mcp_server_in_config(name: str) -> dict[str, Any]:
    """删除指定 mcp server 配置并返回被删除的条目。"""
    target = str(name or "").strip()
    if not target:
        raise ValueError("MCP server name is required")
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    mcp_cfg = data.get("mcp")
    if not isinstance(mcp_cfg, dict):
        raise KeyError(f"MCP server '{target}' not found")
    servers = mcp_cfg.get("servers", [])
    if not isinstance(servers, list):
        raise KeyError(f"MCP server '{target}' not found")
    for idx, item in enumerate(servers):
        if not isinstance(item, dict):
            continue
        if str(item.get("name", "")).strip() != target:
            continue
        removed = dict(item)
        del servers[idx]
        dump_yaml_round_trip(CONFIG_YAML_PATH, data)
        return removed
    raise KeyError(f"MCP server '{target}' not found")


def _mcp_name_in_state(name: str) -> bool:
    """Whether state.json has a record for ``name`` (any state)."""
    try:
        from jiuwenswarm.common.external_providers import provider
        return provider("mcp_state").get_mcp_record(name) is not None
    except Exception:  # noqa: BLE001
        return False


def _mcp_name_in_config_yaml(name: str) -> bool:
    """Whether config.yaml mcp.servers has an entry for ``name``."""
    return any(str(s.get("name", "")).strip() == name
               for s in get_config_yaml_mcp_servers())


def upsert_mcp_server(
    server: dict[str, Any], *, state: str = "connected"
) -> tuple[dict[str, Any], bool]:
    """Upsert a TUI-managed MCP by source: config.yaml (legacy stock) is
    updated in place; otherwise the record is created/updated in state.json.

    ``state`` defaults to ``connected``; the command.mcp add/update handlers
    pass ``"connecting"`` so a live-connect probe can validate reachability
    before the record is flipped to ``connected``. Returns ``(entry, created)``.
    Raises ``ValueError`` if no name.
    """
    name = str(server.get("name", "")).strip()
    if not name:
        raise ValueError("MCP server name is required")
    # config.yaml entries carry no connection_state (treated as live when
    # present), so ``state`` only routes through to state.json.
    if _mcp_name_in_config_yaml(name):
        return upsert_mcp_server_in_config(server)
    # Else state.json is the creation/update home for TUI MCPs.
    from jiuwenswarm.common.external_providers import provider
    mcp_state = provider("mcp_state")
    prior = _mcp_name_in_state(name)
    enabled = coerce_config_bool(server.get("enabled"), False) if "enabled" in server else None
    rec = mcp_state.upsert_mcp_record(name, server, state=state,
                            integration_type=_integration_type_for(server),
                            enabled=enabled)
    # Shape a config-like entry for the response (carries enabled through).
    entry = dict(rec)
    entry["name"] = name
    if "enabled" not in entry:
        entry["enabled"] = coerce_config_bool(server.get("enabled", True), False)
    return entry, (not prior)


def set_mcp_server_enabled(name: str, enabled: bool) -> dict[str, Any]:
    """Flip a TUI-managed MCP's ``enabled`` flag, routing by source: state.json
    first (TUI-created / web-connected), then config.yaml (legacy stock).

    Only the TUI channel reads ``enabled``; web ignores it. Raises
    ``KeyError`` if the name is in neither source.
    """
    target = str(name or "").strip()
    if not target:
        raise ValueError("MCP server name is required")
    if _mcp_name_in_state(target):
        from jiuwenswarm.common.external_providers import provider
        mcp_state = provider("mcp_state")
        mcp_state.set_mcp_enabled(target, enabled=enabled)
        rec = mcp_state.get_mcp_record(target) or {}
        entry = dict(rec)
        entry["name"] = target
        return entry
    # Legacy stock in config.yaml.
    return set_mcp_server_enabled_in_config(target, enabled)


def remove_mcp_server(name: str) -> dict[str, Any]:
    """Remove a TUI-managed MCP, routing by source: state.json first, then
    config.yaml (legacy stock). Returns the removed entry. Raises
    ``KeyError`` if the name is in neither source.
    """
    target = str(name or "").strip()
    if not target:
        raise ValueError("MCP server name is required")
    if _mcp_name_in_state(target):
        from jiuwenswarm.common.external_providers import provider
        removed = provider("mcp_state").remove_mcp_record(target) or {}
        entry = dict(removed)
        entry["name"] = target
        return entry
    # Legacy stock in config.yaml.
    return remove_mcp_server_in_config(target)


def _integration_type_for(server: dict[str, Any]) -> str:
    """Derive the state.json integration_type from a TUI payload's transport."""
    t = str(server.get("transport", "")).strip().lower()
    if t == "stdio":
        return "stdio-mcp"
    if t in {"sse", "http", "streamable-http", "streamable_http"}:
        return "remote-mcp"
    return "remote-mcp"


# ---------------------------------------------------------------------------
# react.subagents 段操作
# ---------------------------------------------------------------------------


def upsert_subagent_in_config(name: str, enabled: bool = True) -> None:
    """在 react.subagents.<name> 中添加或更新 agent 启用状态。

    自动创建不存在的 react / subagents 段。
    保留已有的其他 subagent 配置键（如 max_iterations 等）。
    """
    target = str(name or "").strip()
    if not target:
        raise ValueError("subagent name is required")
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "react" not in data or not isinstance(data["react"], dict):
        data["react"] = {}
    react = data["react"]
    if "subagents" not in react or not isinstance(react["subagents"], dict):
        react["subagents"] = {}
    subagents = react["subagents"]
    if target not in subagents or not isinstance(subagents[target], dict):
        subagents[target] = {}
    subagents[target]["enabled"] = bool(enabled)
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def remove_subagent_from_config(name: str) -> bool:
    """从 react.subagents.<name> 中删除 agent 条目。

    Returns:
        True: 找到并删除
        False: 条目不存在
    """
    target = str(name or "").strip()
    if not target:
        raise ValueError("subagent name is required")
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    react = data.get("react")
    if not isinstance(react, dict):
        return False
    subagents = react.get("subagents")
    if not isinstance(subagents, dict):
        return False
    if target not in subagents:
        return False
    del subagents[target]
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)
    return True


def update_memory_forbidden_enabled_in_config(value: bool) -> None:
    """更新 memory.forbidden_memory_definition.enabled（记忆系统敏感信息过滤开关）并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "memory" not in data:
        data["memory"] = {}
    if "forbidden_memory_definition" not in data["memory"]:
        data["memory"]["forbidden_memory_definition"] = {}
    data["memory"]["forbidden_memory_definition"]["enabled"] = value
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_memory_forbidden_description_in_config(description: dict[str, str]) -> None:
    """更新 memory.forbidden_memory_definition.description（禁止记忆内容描述）并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "memory" not in data:
        data["memory"] = {}
    if "forbidden_memory_definition" not in data["memory"]:
        data["memory"]["forbidden_memory_definition"] = {}
    if "description" not in data["memory"]["forbidden_memory_definition"]:
        data["memory"]["forbidden_memory_definition"]["description"] = {}
    # 合并描述，保留其他语言的描述
    current_desc = data["memory"]["forbidden_memory_definition"]["description"] or {}
    if isinstance(current_desc, dict):
        data["memory"]["forbidden_memory_definition"]["description"] = {**current_desc, **description}
    else:
        data["memory"]["forbidden_memory_definition"]["description"] = description
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_memory_forbidden_in_config(updates: dict[str, Any]) -> None:
    """更新 memory.forbidden_memory_definition 并写回。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "memory" not in data:
        data["memory"] = {}
    if "forbidden_memory_definition" not in data["memory"]:
        data["memory"]["forbidden_memory_definition"] = {}
    section = data["memory"]["forbidden_memory_definition"]
    for k, v in updates.items():
        if k == "description" and isinstance(v, dict) and isinstance(section.get("description"), dict):
            section["description"] = {**section["description"], **v}
        else:
            section[k] = v
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def update_a2ui_in_config(updates: dict[str, Any]) -> None:
    """更新 a2ui 配置段并写回 config.yaml。"""
    data = _load_yaml_round_trip(_CONFIG_YAML_PATH)
    if "a2ui" not in data:
        data["a2ui"] = {}
    section = data["a2ui"]
    for key, value in updates.items():
        section[key] = value
    _dump_yaml_round_trip(_CONFIG_YAML_PATH, data)


# Recursion bound for :func:`_deep_merge`. This exists only to stop runaway
# recursion on pathological input; it is deliberately far deeper than any real
# config tree. The previous bound of 4 silently truncated *both* halves of the
# merge: template keys nested deeper than four levels were never added, and
# user keys nested deeper than four levels were never pruned, so whether a key
# was touched at all depended on how deeply it happened to sit.
_MERGE_MAX_DEPTH = 32


def _deep_merge(
    template: dict[str, Any],
    user: dict[str, Any],
    depth: int = 0,
    *,
    prune: bool = False,
    _path: tuple[str, ...] = (),
    _dropped: list[str] | None = None,
) -> int:
    """Merge template defaults into ``user`` **in place**.

    Rules:
    - Add: keys present only in the template (new config options).
    - Keep: user values for keys present in both (user settings win).
    - Keep: keys present only in the user config. A template is a sample
      document, not a schema -- it ships open-ended maps that exist precisely
      to be filled in by the operator -- so absence from the template does not
      make a key deprecated. Such keys are removed only when ``prune=True``,
      and every removal is then logged at WARNING with its full dotted path.

    The user mapping is updated in place rather than rebuilt into a fresh
    ``dict`` so that ruamel round-trip data (comments, quoting, anchors)
    survives the merge; rebuilding discarded every comment in the file on
    each write.

    Args:
        template: Template config mapping with default values.
        user: User config mapping, mutated in place.
        depth: Current recursion depth.
        prune: Remove keys present only in the user config.
        _path: Internal -- dotted path of ``user`` within the document.
        _dropped: Internal -- accumulator of pruned dotted paths.

    Returns:
        The number of changes applied (additions plus prunes).
    """
    outermost = _dropped is None
    if outermost:
        _dropped = []

    changes = 0

    if depth < _MERGE_MAX_DEPTH:
        for key, template_value in template.items():
            if key not in user:
                user[key] = template_value
                changes += 1
            elif isinstance(template_value, dict) and isinstance(user.get(key), dict):
                changes += _deep_merge(
                    template_value,
                    user[key],
                    depth + 1,
                    prune=prune,
                    _path=_path + (str(key),),
                    _dropped=_dropped,
                )

        if prune:
            for key in [k for k in user if k not in template]:
                _dropped.append(".".join(_path + (str(key),)))
                del user[key]
                changes += 1

    if outermost and _dropped:
        for dotted_path in _dropped:
            logger.warning(
                "config merge: removing user config key absent from template: %s",
                dotted_path,
            )
        logger.warning(
            "config merge: removed %d user config key(s) absent from template",
            len(_dropped),
        )

    return changes



_LEGACY_AGENT_SUBMODE_KEYS: tuple[str, ...] = ("plan", "fast", "agent.plan", "agent.fast")
_SYMPHONY_GRAPH_MIGRATION_PENDING = "_symphony_graph_migration_pending"
_LEGACY_SYMPHONY_SECTIONS = ("enabled", "paths", "fingerprint", "build", "evolution", "skill_retrieval")
_LEGACY_SYMPHONY_ORCHESTRATION_FIELDS = ("mode", "top_k", "max_depth")


def _migrate_legacy_symphony_config(
    user_data: dict[str, Any],
    template_data: dict[str, Any],
) -> bool:
    """Convert the Symphony section before merging defaults."""
    symphony = user_data.get("symphony")
    if not isinstance(symphony, dict):
        return False

    # Importing Core Symphony can initialize file logging during workspace setup.
    orchestration = symphony.get("orchestration")
    has_legacy_orchestration = isinstance(orchestration, dict) and any(
        key in orchestration for key in _LEGACY_SYMPHONY_ORCHESTRATION_FIELDS
    )
    if not has_legacy_orchestration and not any(key in symphony for key in _LEGACY_SYMPHONY_SECTIONS):
        return False

    from jiuwenswarm.common.symphony_config import (
        load_symphony_config,
        migrate_legacy_symphony_config,
    )

    converted = migrate_legacy_symphony_config(symphony, template=template_data.get("symphony"))
    if converted == symphony:
        return False

    load_symphony_config({"symphony": converted})
    user_data["symphony"] = converted
    return True


def _backup_legacy_symphony_config(user_config_path: Path) -> None:
    backup = user_config_path.with_name(f"{user_config_path.name}.symphony-legacy.bak")
    if backup.exists():
        backup = backup.with_name(f"{backup.stem}.{uuid.uuid4().hex}.bak")
    shutil.copy2(user_config_path, backup)
    logger.warning(
        "Migrated legacy Symphony settings; original configuration is in %s. "
        "Old indexes need rebuilding; retired builder model/cache options are not used by the Runtime.",
        backup,
    )


def _has_pre_profile_skill_binding(symphony: dict[str, Any]) -> bool:
    """Keep same-version startups lightweight unless a moved Skill binding exists."""
    from jiuwenswarm.common import paths

    storage = symphony.get("storage", {})
    if not isinstance(storage, dict):
        return False
    override = resolve_env_vars(storage.get("artifact_root"))
    if override and not isinstance(override, str):
        return False
    try:
        workspace = paths.get_user_workspace_dir()
        root = Path(os.path.expandvars(override)).expanduser() if override else paths.get_symphony_dir() / "runtime"
        marker = root / "runtime.json"
        if marker.is_symlink() or not marker.is_file():
            return False
        identity = json.loads(marker.read_text(encoding="utf-8"))
        old_skills = workspace.resolve() / paths.PERSONAL_SKILLS_RELATIVE_PATH
    except (OSError, RuntimeError, ValueError):
        return False
    return isinstance(identity, dict) and identity.get("capability_root") == str(old_skills)


def _migrate_symphony_graph_on_upgrade(
    user_data: dict[str, Any],
    previous_version: object,
    current_version: str,
    legacy_symphony: dict[str, Any] | None,
) -> int:
    """Attempt the upgrade import and track interrupted work separately from config_version."""
    from jiuwenswarm.common.paths import get_symphony_dir
    from jiuwenswarm.common.version_source import is_newer_runtime_version_label

    pending = user_data.get(_SYMPHONY_GRAPH_MIGRATION_PENDING)
    pending_version = pending.get("version") if isinstance(pending, dict) else None
    binding_only = False
    if isinstance(pending_version, str):
        if current_version != pending_version and not is_newer_runtime_version_label(current_version, pending_version):
            return 0
        old_graph_dir = pending.get("legacy_graph_dir")
    elif previous_version is None or previous_version == "":
        if legacy_symphony is None:
            return 0
        old_graph_dir = None
    elif isinstance(previous_version, str) and is_newer_runtime_version_label(current_version, previous_version):
        old_graph_dir = None
    elif previous_version == current_version and _has_pre_profile_skill_binding(user_data["symphony"]):
        # The layout may already have moved and config_version may already be current.
        binding_only = True
        old_graph_dir = None
    else:
        return 0

    if legacy_symphony is not None:
        legacy_paths = legacy_symphony.get("paths")
        graph_dir = resolve_env_vars(legacy_paths.get("graph_dir")) if isinstance(legacy_paths, dict) else None
        old_graph_dir = graph_dir.strip() if isinstance(graph_dir, str) and graph_dir.strip() else str(
            get_symphony_dir() / "graph"
        )

    next_pending = None
    try:
        from openjiuwen.core.common.exception.errors import BaseError

        from jiuwenswarm.common.legacy_graph_migration import migrate_legacy_graph
        from jiuwenswarm.common.symphony_config import load_symphony_config
    except ImportError:
        logger.warning("Symphony graph upgrade skipped: required Core APIs are unavailable", exc_info=True)
    else:
        try:
            source = Path(old_graph_dir).expanduser().resolve() if isinstance(old_graph_dir, str) else None
            migrate_legacy_graph(load_symphony_config(user_data), legacy_graph_dir=source, binding_only=binding_only)
        except (OSError, BaseError, json.JSONDecodeError, UnicodeDecodeError):
            # A damaged runtime.json can be restored. Retain the import source until the binding is readable.
            logger.warning("Symphony graph upgrade did not finish; will retry on the next startup", exc_info=True)
            if not binding_only:
                next_pending = {"version": current_version, "legacy_graph_dir": old_graph_dir}
        except ValueError:
            logger.warning("Symphony graph upgrade skipped: incompatible configuration or storage", exc_info=True)

    if next_pending is not None and next_pending != pending:
        user_data[_SYMPHONY_GRAPH_MIGRATION_PENDING] = next_pending
        return 1
    if next_pending is None and _SYMPHONY_GRAPH_MIGRATION_PENDING in user_data:
        del user_data[_SYMPHONY_GRAPH_MIGRATION_PENDING]
        return 1
    return 0


def _migrate_legacy_agent_submode_memory(user_data: dict[str, Any]) -> None:
    modes = user_data.get("modes")
    if not isinstance(modes, dict):
        return
    agent_node = modes.get("agent")
    if not isinstance(agent_node, dict):
        return

    legacy_enabled_values: list[bool] = []
    for key in _LEGACY_AGENT_SUBMODE_KEYS:
        sub_node = agent_node.get(key)
        if isinstance(sub_node, dict):
            sub_memory = sub_node.get("memory")
            if isinstance(sub_memory, dict) and "enabled" in sub_memory:
                legacy_enabled_values.append(bool(sub_memory["enabled"]))

    if not legacy_enabled_values:
        return

    flat_memory = agent_node.get("memory")
    if not isinstance(flat_memory, dict):
        flat_memory = {}
        agent_node["memory"] = flat_memory

    if "enabled" not in flat_memory:
        flat_memory["enabled"] = all(legacy_enabled_values)


def _migrate_legacy_kv_cache_affinity_config(user_data: dict[str, Any]) -> None:
    """Move the former ReAct-local KVC switch to Application scope."""
    react = user_data.get("react")
    if not isinstance(react, dict):
        return
    legacy = react.pop(APPLICATION_KV_CACHE_CONFIG_KEY, None)
    canonical = user_data.get(APPLICATION_KV_CACHE_CONFIG_KEY)
    if isinstance(canonical, dict):
        if (
            KV_CACHE_AFFINITY_ENABLED_KEY not in canonical
            and isinstance(legacy, dict)
            and KV_CACHE_AFFINITY_ENABLED_KEY in legacy
        ):
            canonical[KV_CACHE_AFFINITY_ENABLED_KEY] = legacy[
                KV_CACHE_AFFINITY_ENABLED_KEY
            ]
    elif isinstance(legacy, dict):
        user_data[APPLICATION_KV_CACHE_CONFIG_KEY] = deepcopy(legacy)


def _has_local_team_config(config: dict[str, Any]) -> bool:
    """Check that the instance uses local team defaults or explicit local settings."""
    team = config.get("team", {})
    if not isinstance(team, dict):
        return False
    for section, key, local_value in (("runtime", "mode", "local"), ("transport", "type", "inprocess")):
        settings = team.get(section, {})
        if not isinstance(settings, dict) or str(settings.get(key, local_value)).strip().lower() != local_value:
            return False
    return True


def migrate_config_from_template(
    template_path: Path,
    user_config_path: Path,
    *,
    prune: bool = False,
) -> bool:
    """Sync user config with template structure, preserving user values.

    AgentOS configuration is managed by deployment and skips this migration.

    Merge:
    - Add: new fields from template (new config options)
    - Keep: user values for fields that exist in template
    - Keep: fields present only in the user config, unless ``prune=True``

    Keys the operator added are preserved by default. The template is a sample
    document rather than a schema, so it cannot distinguish a field the project
    has retired from one the operator legitimately added -- the template itself
    ships open-ended maps that exist to be filled in. Removing user keys is
    therefore opt-in via ``prune``, and each removal is logged at WARNING.

    This preserves user settings like:
    - models.*.model_config_obj.temperature
    - react.context_engine_config.enabled
    - react.context_engine_config.message_summary_offloader_config.*

    Args:
        template_path: Path to template config.yaml
        user_config_path: Path to user config.yaml
        prune: Remove user config keys that are absent from the template.

    Returns:
        True if migration was performed, False otherwise.
    """
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    if is_agentos_runtime():
        return False

    if not user_config_path.exists():
        return False

    if not template_path.exists():
        return False

    template_data = load_yaml_round_trip(template_path)
    if not isinstance(template_data, dict):
        return False

    with config_write_lock(config_path=user_config_path):
        if not user_config_path.exists():
            return False
        user_data = load_yaml_round_trip(user_config_path)
        if user_data is None:
            user_data = {}
        previous_version = user_data.get("config_version")
        previous_symphony = user_data.get("symphony")

        # 结构性迁移：plan/fast 子模式 memory 配置 -> 合并后的 modes.agent.memory
        # 必须在 _deep_merge 之前执行，否则旧子节点会被静默丢弃而非迁移。
        _migrate_legacy_agent_submode_memory(user_data)
        _migrate_legacy_kv_cache_affinity_config(user_data)
        legacy_symphony_migrated = _migrate_legacy_symphony_config(user_data, template_data)
        # team_observability / agent_observability（以及旧的两个 team/agent 开关）
        # -> observability.enabled
        # 必须在 _deep_merge 之前执行：合并会先按模板塞入默认的 observability 段，
        # 旧段里用户改过的 exporter / endpoint 等就会被模板默认值挡住。
        legacy_observability_migrated = migrate_legacy_observability_config(user_data)

        # Deep merge: template provides defaults, user values preserved.
        # user_data is updated in place, which keeps comments and formatting.
        changes = 0
        sandbox_template = template_data.get("sandbox")
        if isinstance(sandbox_template, dict) and "sandbox" in user_data:
            # Missing keys in an existing section can select a different backend or authentication mode.
            sandbox = deepcopy(user_data["sandbox"])
            # Internal Windows JiuwenBox requires authentication even on loopback.
            windows_internal_sandbox = (
                sys.platform == "win32"
                and isinstance(sandbox, dict)
                and str(sandbox.get("startup_mode") or "").strip().lower() == "internal"
                and not str(sandbox.get("token") or "").strip()
                and "use_random_token" not in sandbox
            )
            if windows_internal_sandbox and sandbox_template.get("use_random_token") is True:
                sandbox["use_random_token"] = True
            template_data["sandbox"] = sandbox
        template_extensions = template_data.get("extensions")
        local_extension_dirs = "${EXTENSION_DIRS:-};jiuwenswarm/extensions"
        if (
            isinstance(template_extensions, dict)
            and template_extensions.get("extension_dirs") == local_extension_dirs
            and _has_local_team_config(user_data)
        ):
            extensions = user_data.get("extensions")
            if "extensions" in user_data and extensions is None:
                # Environment-driven markers can resolve differently after a child reloads its dotenv files.
                user_data["extensions"] = {}
            elif isinstance(extensions, dict) and extensions.get("extension_dirs") in (
                "${EXTENSION_DIRS:-}",
                "${EXTENSION_DIRS:-jiuwenswarm/extensions}",
            ):
                extensions["extension_dirs"] = local_extension_dirs
                changes += 1
        changes += _deep_merge(template_data, user_data, prune=prune)
        if legacy_observability_migrated:
            changes += 1
        if legacy_symphony_migrated:
            changes += 1

        # Guard against an empty result overwriting a valid user config
        if not user_data:
            return False

        # The template still syncs every startup. The version gates artifact upgrades only.
        from jiuwenswarm.common.version import get_runtime_version_label

        version_label = get_runtime_version_label()
        if isinstance(user_data.get("symphony"), dict) and user_config_path.resolve() == get_config_file().resolve():
            changes += _migrate_symphony_graph_on_upgrade(
                user_data, previous_version, version_label,
                previous_symphony if legacy_symphony_migrated else None,
            )
        if user_data.get("config_version") != version_label:
            user_data["config_version"] = version_label
            changes += 1

        # Only write if there are actual changes
        if changes:
            if legacy_symphony_migrated:
                _backup_legacy_symphony_config(user_config_path)
            dump_yaml_round_trip(user_config_path, user_data)
            return True

        return False


# ---------- 模型配置管理 ----------
def get_model_names() -> list[str]:
    """获取可切换的模型名称列表。优先从 models.defaults 列表读取。

    与web端一致：允许同名 model_name 多次出现（不同 api_key/api_base 即为不同配置）。
    """
    data = get_config_raw()
    models = data.get("models", {})
    defaults_list = models.get("defaults")
    if isinstance(defaults_list, list) and defaults_list:
        names: list[str] = []
        name_count: dict[str, int] = {}
        for entry in defaults_list:
            if not isinstance(entry, dict):
                continue
            model_name = (entry.get("model_client_config") or {}).get("model_name", "")
            alias = entry.get("alias", "")
            resolved_alias = resolve_env_vars(str(alias)) if alias else ""
            resolved_name = resolve_env_vars(str(model_name)) if model_name else ""
            display = resolved_alias or resolved_name
            if display:
                count = name_count.get(display, 0) + 1
                name_count[display] = count
                names.append(display)
        return names
    skip = {"default", "defaults", "login_model_settings"}
    return [k for k, v in models.items() if isinstance(v, dict) and k not in skip]


def add_or_update_model_in_config(name: str, model_config: dict[str, Any]) -> None:
    """新增或更新一个模型配置，写入 config.yaml 的 models.<name> 节点。"""
    data = load_yaml_round_trip(CONFIG_YAML_PATH)
    if "models" not in data:
        data["models"] = {}
    if name not in data["models"]:
        data["models"][name] = model_config
    else:
        existing = data["models"][name]
        for k, v in model_config.items():
            if v is None and k in existing:
                del existing[k]
            else:
                existing[k] = v
    dump_yaml_round_trip(CONFIG_YAML_PATH, data)


def _get_agentos_model(models: dict[str, Any], name: str) -> dict[str, Any] | None:
    """在 models.agentos 备份模型中按 model_name/alias 查找。

    仅 AgentOS 运行时生效：那类部署会把可用模型放在 models.agentos；
    其他部署里该段只是只读备份，不参与按名校验。
    """
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    if not is_agentos_runtime():
        return None
    agentos = models.get("agentos")
    if not isinstance(agentos, list) or not name:
        return None
    for entry in agentos:
        if not isinstance(entry, dict):
            continue
        mcc = entry.get("model_client_config") or {}
        entry_name = str(resolve_env_vars(mcc.get("model_name")) or "").strip()
        alias = str(resolve_env_vars(entry.get("alias")) or "").strip()
        if name in (entry_name, alias):
            return entry
    return None



def get_model_config(name: str, index: int | None = None) -> dict[str, Any] | None:
    """获取指定模型的原始配置（不解析环境变量）。

    优先从 models.defaults 列表中按 model_name 查找；AgentOS 运行时未命中时
    回退到 models.agentos（该部署把可用模型放在这里，仅扫 defaults 会让 cron
    等按名校验的调用方误报 Unknown model）。
    当存在同名模型时，可通过 index 参数指定第几个匹配项（0-based）。
    若 index 为 None，返回 is_default=True 的条目；若无则返回第一个匹配。
    """
    data = get_config_raw()
    models = data.get("models", {})
    defaults_list = models.get("defaults")
    if isinstance(defaults_list, list):
        matches: list[tuple[int, dict]] = []
        for i, entry in enumerate(defaults_list):
            if not isinstance(entry, dict):
                continue
            entry_name = (entry.get("model_client_config") or {}).get("model_name", "")
            if resolve_env_vars(str(entry_name)) == name:
                matches.append((i, entry))
        if not matches:
            # 按 alias 查找（alias 全局唯一，index 无意义）
            for entry in defaults_list:
                if not isinstance(entry, dict):
                    continue
                alias = entry.get("alias", "")
                if alias and resolve_env_vars(str(alias)) == name:
                    return entry
            agentos_entry = _get_agentos_model(models, name)
            if agentos_entry is not None:
                return agentos_entry
            return models.get(name) if name in models else None
        if index is not None:
            for pos, entry in matches:
                if pos == index:
                    return entry
            return None
        for _, entry in matches:
            if entry.get("is_default") is True:
                return entry
        return matches[0][1]
    agentos_entry = _get_agentos_model(models, name)
    if agentos_entry is not None:
        return agentos_entry
    return models.get(name) if name in models else None


# =====================================================================
# Sandbox runtime config
#
# 字段挂在 ``sandbox`` 顶层 (与 ``url`` / ``type`` / ``startup_mode`` /
# ``policy_file`` / ``preserve_file_sharing_mode`` 并列):
#
#   sandbox:
#     url: ...
#     enabled: true
#     excluded_commands: [...]
#     files: { allow: [...], deny: [...] }
#     idle_ttl_seconds: 600         # 可选, 默认 None = 不进行 idle 驱逐
#     idle_check_interval: 60       # 可选, 默认 None = 让 jiuwenbox 端用自身默认值
#     fallback_on_failure: false    # jiuwenbox exec 异常时回退本地 (见 agent-core jiuwenbox provider)
#     token: "..."                  # 可选, jiuwenswarm↔jiuwenbox Bearer token (与 use_random_token 互斥)
#     use_random_token: false       # 可选, internal 模式下随机生成 token (不落盘)
#
# ``get_sandbox_runtime`` 把这些 key 读出来填默认值;
# ``update_sandbox_runtime`` 写回时也只动这几个 key, 不动 endpoint / token 字段。
#
# ``idle_ttl_seconds`` / ``idle_check_interval`` 透传给
# ``create_sandbox_sysop_card`` 作为同名参数, 最终在 jiuwenbox provider 里通过
# ``PUT /api/v1/timeout`` 写到 jiuwenbox server 根 policy 上 (per-sandbox policy
# 的 ``timeout`` 子段不驱动 reaper, 必须改根 policy 才能让空闲淘汰生效)。
# =====================================================================

_SANDBOX_RUNTIME_DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "excluded_commands": [],
    "files": {"allow": [], "deny": []},
    "idle_ttl_seconds": None,
    "idle_check_interval": None,
    "fallback_on_failure": False,
}

# 受 ``get_sandbox_runtime`` / ``update_sandbox_runtime`` 管辖的 sandbox 字段。
# ``token`` / ``use_random_token`` 故意不在这里: 它们是 endpoint 级凭据, 不该被
# ``/sandbox`` runtime patch 整表刷盘。
_SANDBOX_RUNTIME_KEYS: tuple[str, ...] = tuple(_SANDBOX_RUNTIME_DEFAULTS.keys())

# Shared with jiuwenbox server / CLI / provider HTTP client.
JIUWENBOX_API_TOKEN_ENV = "JIUWENBOX_API_TOKEN"

# Process-lifetime cache for ``sandbox.use_random_token=true``. Must stay stable
# across bootstrap and later ``/sandbox enable`` so parent env and the already
# spawned jiuwenbox subprocess keep the same Bearer token. Cleared only on
# process restart (or explicitly in unit tests via
# :func:`_clear_sandbox_api_token_cache_for_tests`).
_random_sandbox_api_token_cache: str | None = None


def _clear_sandbox_api_token_cache_for_tests() -> None:
    """Reset the random-token cache. Unit tests only."""
    global _random_sandbox_api_token_cache
    _random_sandbox_api_token_cache = None


def _coerce_optional_positive_int(
    value: Any, *, field_name: str, allow_zero: bool = False
) -> Optional[int]:
    """把 yaml/json 来的 idle 配置值归一化为 ``Optional[int]``.

    - ``None`` / 缺失 / 空字符串 → ``None``。
    - ``int`` / 数字字符串 → ``int(value)``; ``allow_zero=False`` 时 ``<= 0``
      也归一化为 ``None`` (避免后续负值流到 jiuwenbox 端引发歧义)。
    - 其它 (``bool`` / 不可解析字符串等) → ``ValueError``。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        # bool 是 int 子类, 必须先排掉; ``True`` -> 1 这种隐式转换在配置文件里
        # 几乎肯定是误写, 不要静默放行。
        raise ValueError(f"{field_name} must be a number, not a boolean")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = int(text)
        except ValueError:
            try:
                number = int(float(text))
            except ValueError as exc:
                raise ValueError(
                    f"{field_name} must parse as an integer of seconds, got {value!r}"
                ) from exc
    elif isinstance(value, (int, float)):
        number = int(value)
    else:
        raise ValueError(
            f"{field_name} must be number or string, got {type(value).__name__}"
        )
    if not allow_zero and number <= 0:
        return None
    return number


def _ensure_sandbox_runtime_shape(runtime: Any) -> dict[str, Any]:
    """填充 sandbox runtime 缺省字段，返回归一化后的 dict（不写盘）。"""
    base = {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
            for k, v in _SANDBOX_RUNTIME_DEFAULTS.items()}
    if not isinstance(runtime, dict):
        return base
    out = dict(base)
    if "enabled" in runtime:
        out["enabled"] = bool(runtime["enabled"])
    if "fallback_on_failure" in runtime:
        out["fallback_on_failure"] = bool(runtime["fallback_on_failure"])
    raw_excluded = runtime.get("excluded_commands")
    if isinstance(raw_excluded, list):
        out["excluded_commands"] = [
            str(p) for p in raw_excluded if str(p).strip()
        ]
    files = runtime.get("files")
    if isinstance(files, dict):
        allow = files.get("allow")
        deny = files.get("deny")
        out["files"] = {
            "allow": list(allow) if isinstance(allow, list) else [],
            "deny": list(deny) if isinstance(deny, list) else [],
        }
    if "idle_ttl_seconds" in runtime:
        # ``<= 0`` 归一化成 ``None`` (= 禁用淘汰), 与 jiuwenbox server 端
        # ``TimeoutPolicy.idle_timeout`` 的语义对齐。
        out["idle_ttl_seconds"] = _coerce_optional_positive_int(
            runtime["idle_ttl_seconds"], field_name="sandbox.idle_ttl_seconds",
        )
    if "idle_check_interval" in runtime:
        out["idle_check_interval"] = _coerce_optional_positive_int(
            runtime["idle_check_interval"], field_name="sandbox.idle_check_interval",
        )
    return out


def resolve_sandbox_enabled(sandbox: Any) -> bool:
    """Resolve host-owned sandbox enablement without mutating configuration."""

    if not isinstance(sandbox, dict):
        return False
    if _normalize_sandbox_startup_mode(sandbox.get("startup_mode")) == "dll":
        return sandbox.get("enabled") is True
    if "enabled" in sandbox:
        return bool(sandbox["enabled"])
    return (
        str(sandbox.get("type") or "").strip().lower() in {"jiuwenbox", "jiuwenbox-conch"}
        and bool(str(sandbox.get("url") or "").strip())
        and bool(str(sandbox.get("control_token_path") or "").strip())
    )


def get_sandbox_runtime(*, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """返回 sandbox runtime 当前内容 (含缺省字段填充)。

    直接从 ``sandbox.<key>`` 扁平字段读。``enabled`` 缺失时从已配置的
    JiuwenBox 端点推导，其他字段缺失时用 ``_SANDBOX_RUNTIME_DEFAULTS``。
    传入 config 时使用调用方已有的快照。
    """
    cfg = (get_config() if config is None else config) or {}
    sandbox = cfg.get("sandbox")
    if not isinstance(sandbox, dict):
        return _ensure_sandbox_runtime_shape(None)
    raw = {key: sandbox[key] for key in _SANDBOX_RUNTIME_KEYS if key in sandbox}
    if "enabled" not in raw:
        raw["enabled"] = resolve_sandbox_enabled(sandbox)
    return _ensure_sandbox_runtime_shape(raw)


def get_sandbox_team_fail_closed() -> bool:
    """Read ``sandbox.team_fail_closed`` (default False).

    When True, a distributed teammate whose local sandbox is unavailable is
    rejected at bootstrap instead of degrading to LOCAL execution (design
    D-20261105-1041 KD7): security-sensitive deployments refuse unsandboxed
    remote members rather than warning.
    """
    cfg = get_config() or {}
    sandbox = cfg.get("sandbox")
    if not isinstance(sandbox, dict):
        return False
    return coerce_config_bool(sandbox.get("team_fail_closed"), False)


def get_sandbox_network_mode() -> str:
    """Read ``sandbox.network_mode`` (default empty = do not forward).

    When set (e.g. ``host``), the sandbox card's client policy fragment
    carries ``network.mode`` explicitly: jiuwenbox's append-merge only keeps
    fields present in the fragment, so a root-policy-only network mode is
    lost after merge and creation falls back to isolated networking — which
    needs ``ip netns`` privileges the host may not have.
    """
    cfg = get_config() or {}
    sandbox = cfg.get("sandbox")
    if not isinstance(sandbox, dict):
        return ""
    return str(sandbox.get("network_mode") or "").strip().lower()


# ``preserve_file_sharing_mode`` 当前合法取值集合 = ``{"mount"}``; 空值表示
# "未配置, 按默认走"。
_VALID_PRESERVE_FILE_SHARING_MODES = ("mount",)
_DEFAULT_PRESERVE_FILE_SHARING_MODE = "mount"


def _normalize_preserve_file_sharing_mode(value: Any) -> str | None:
    """归一化 ``sandbox.preserve_file_sharing_mode``.

    - ``None`` / 空字符串 → 返回 ``None`` (表示 "未配置", 调用方按默认值处理).
    - ``"mount"`` (大小写不敏感, 前后空格) → 返回 ``"mount"``.
    - 其它任何取值 → 抛 ``ValueError``, 让调用方拒绝该 yaml / API 输入。
    """
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text not in _VALID_PRESERVE_FILE_SHARING_MODES:
        raise ValueError(
            f"sandbox.preserve_file_sharing_mode must be one of "
            f"{_VALID_PRESERVE_FILE_SHARING_MODES}, got {value!r}"
        )
    return text


_VALID_SANDBOX_STARTUP_MODES = ("internal", "external", "dll")
_DEFAULT_SANDBOX_STARTUP_MODE = "internal"
_DEFAULT_SANDBOX_POLICY_FILE = "windows-policy.yaml" if sys.platform == "win32" else "code-agent-policy.yaml"

# Public re-exports for callers that need to fall back to / advertise defaults
# (e.g. agent_ws_server 把缺省值持久化到 config.yaml, 让重启后 get_sandbox_endpoint
# 能直接读到, 而不必每次再走一遍 fallback 逻辑)。
DEFAULT_SANDBOX_STARTUP_MODE = _DEFAULT_SANDBOX_STARTUP_MODE
DEFAULT_SANDBOX_POLICY_FILE = _DEFAULT_SANDBOX_POLICY_FILE




def _normalize_sandbox_startup_mode(value: Any) -> str:
    """归一化 ``sandbox.startup_mode``; 非法或空值回落到默认 ``internal``."""
    text = str(value or "").strip().lower()
    if text not in _VALID_SANDBOX_STARTUP_MODES:
        return _DEFAULT_SANDBOX_STARTUP_MODE
    return text


def get_sandbox_startup_mode() -> str:
    """返回 ``sandbox.startup_mode``: ``internal`` (agent-server 拉起 jiuwenbox)
    、``external`` (用户自己启动 jiuwenbox) 或 ``dll`` (Windows 本机 Guard)。

    未配置时默认 ``internal`` (当前 code-agent 模式预期行为)。
    """
    cfg = get_config() or {}
    sandbox = cfg.get("sandbox") or {}
    return _normalize_sandbox_startup_mode(sandbox.get("startup_mode"))


def get_sandbox_startup_mode_explicit() -> str | None:
    """Return a valid startup mode explicitly written in config.yaml."""
    cfg = get_config() or {}
    sandbox = cfg.get("sandbox") or {}
    raw = sandbox.get("startup_mode")
    if not isinstance(raw, str):
        return None
    text = raw.strip().lower()
    if text not in _VALID_SANDBOX_STARTUP_MODES:
        return None
    return text


def is_dll_sandbox_enabled() -> bool:
    """Check whether the configuration explicitly enables local DLL Guard."""
    sandbox = (get_config() or {}).get("sandbox")
    return (
        isinstance(sandbox, dict)
        and _normalize_sandbox_startup_mode(sandbox.get("startup_mode")) == "dll"
        and sandbox.get("enabled") is True
    )


def is_internal_jiuwenbox_startup_enabled() -> bool:
    """Check whether this instance should start and wait for its own JiuwenBox."""
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return False
    sandbox = (get_config() or {}).get("sandbox")
    if not isinstance(sandbox, dict):
        return False
    return (
        str(sandbox.get("startup_mode") or "").strip().lower() == "internal"
        # Legacy configs opted in by setting startup_mode without an enabled key.
        and bool(sandbox.get("enabled", True))
        and str(sandbox.get("type") or "").strip().lower() != "adx-environment"
    )


def get_sandbox_token_config() -> tuple[str, bool]:
    """返回 ``(sandbox.token, sandbox.use_random_token)`` 的归一化结果。

    - ``token``: 去空白后的字符串; 缺失 / 空串 → ``""``。
    - ``use_random_token``: 缺省 ``False``。
    """
    cfg = get_config() or {}
    sandbox = cfg.get("sandbox")
    if not isinstance(sandbox, dict):
        sandbox = {}
    token = str(sandbox.get("token") or "").strip()
    use_random = coerce_config_bool(sandbox.get("use_random_token", False), False)
    return token, use_random


def resolve_sandbox_api_token(*, startup_mode: str | None = None) -> str | None:
    """解析 jiuwenswarm ↔ jiuwenbox 之间使用的 Bearer token。

    规则:
    - ``sandbox.token`` 非空且 ``use_random_token=true`` → ``ValueError`` (互斥)。
    - ``use_random_token=true`` 且 ``startup_mode=external`` → ``ValueError``
      (随机值无法注入用户自行拉起的进程)。
    - 仅 ``token`` 非空 → 返回该值。
    - 仅 ``use_random_token=true`` → 返回进程内缓存的随机值 (首次生成后复用,
      **不写回** ``sandbox.token``)。
    - 两者都未启用 → ``None`` (关闭认证, 与旧行为一致)。

    Args:
        startup_mode: 调用方已知的模式; ``None`` 时回落到
            :func:`get_sandbox_startup_mode`。
    """
    global _random_sandbox_api_token_cache

    token, use_random = get_sandbox_token_config()
    if token and use_random:
        raise ValueError(
            "sandbox.token 与 sandbox.use_random_token 不能同时配置: "
            "请只保留其中一个"
        )

    mode = (
        _normalize_sandbox_startup_mode(startup_mode)
        if startup_mode is not None
        else get_sandbox_startup_mode()
    )
    if use_random and mode == "external":
        raise ValueError(
            "sandbox.use_random_token=true 仅适用于 startup_mode=internal: "
            "external 模式下无法把随机 token 注入用户自行拉起的 jiuwenbox"
        )

    if token:
        return token
    if use_random:
        if _random_sandbox_api_token_cache is None:
            _random_sandbox_api_token_cache = secrets.token_urlsafe(32)
        return _random_sandbox_api_token_cache
    return None


def sync_sandbox_api_token_environ(token: str | None) -> None:
    """把解析出的 token 同步到当前进程的 ``JIUWENBOX_API_TOKEN``。

    agent-server 派生的子进程 (MCP server / hybrid shell 宿主侧编排 /
    jiuwenbox CLI 等) 会继承该环境变量, 以便现有 provider HTTP 客户端无需改
    签名即可带上 ``Authorization: Bearer``。无 token 时显式 ``pop``, 避免继承
    到过期值。
    """
    if token:
        os.environ[JIUWENBOX_API_TOKEN_ENV] = token
    else:
        os.environ.pop(JIUWENBOX_API_TOKEN_ENV, None)


def _update_sandbox_fields(fields: dict[str, Any]) -> None:
    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        sandbox = data.get("sandbox")
        if not isinstance(sandbox, dict):
            sandbox = {}
            data["sandbox"] = sandbox
        sandbox.update(fields)
        return data

    update_config(mutate)


def update_sandbox_startup_mode(mode: str) -> str:
    """写入 ``sandbox.startup_mode`` 到 config.yaml; 返回归一化后的值。"""
    normalized = _normalize_sandbox_startup_mode(mode)
    if str(mode or "").strip().lower() not in _VALID_SANDBOX_STARTUP_MODES:
        raise ValueError(
            f"startup_mode must be one of {_VALID_SANDBOX_STARTUP_MODES}, got {mode!r}",
        )
    _update_sandbox_fields({"startup_mode": normalized})
    return normalized


def _looks_like_bare_filename(value: str) -> bool:
    """``True`` 表示参数应该被解释为 ``jiuwenbox/configs/`` 下的文件名。

    判据: 不含任何路径分隔符 (``/`` 或 ``os.sep``); 含分隔符或绝对路径一律按整路径处理。
    """
    if not value:
        return False
    return "/" not in value and "\\" not in value and not Path(value).is_absolute()


def _jiuwenbox_configs_dir() -> Path | None:
    """Locate the policy templates shipped by openjiuwen-security."""
    try:
        configs = Path(distribution("openjiuwen-security").locate_file("jiuwenbox/configs"))
    except PackageNotFoundError:
        return None
    return configs if configs.is_dir() else None


def resolve_sandbox_policy_path(value: str | None) -> Path | None:
    r"""把 ``sandbox.policy_file`` 的取值解析为宿主机绝对路径。

    - ``None`` / 空字符串 → 返回 None, 由调用方决定是否落到 jiuwenbox 自身默认 policy;
    - 仅文件名 (不含路径分隔符) → 在 ``jiuwenbox/configs/`` 下拼接;
      ``configs/`` 探测不到时返回 None (调用方应当报错并提示给绝对路径);
    - 含 ``/`` ``\\`` 或绝对路径 → 展开 ``~`` / ``$VAR`` 后按整路径返回 (不强校验是否存在,
      留给上游 ``_load_policy_file`` / jiuwenbox 自己做存在性检查并给出明确错误)。
    """
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    expanded = os.path.expandvars(os.path.expanduser(text))
    if _looks_like_bare_filename(expanded):
        configs_dir = _jiuwenbox_configs_dir()
        if configs_dir is None:
            return None
        return (configs_dir / expanded).resolve()
    return Path(expanded).resolve()


def get_sandbox_policy_file() -> str:
    """返回 ``sandbox.policy_file`` 原始字符串 (空表示未配置, 由调用方走默认)。"""
    cfg = get_config() or {}
    sandbox = cfg.get("sandbox") or {}
    return str(sandbox.get("policy_file") or "").strip()


def get_sandbox_policy_path() -> Path | None:
    """返回 ``sandbox.policy_file`` 解析后的绝对路径。

    未配置时使用平台默认模板 (Windows 为 ``windows-policy.yaml``，Linux 为 ``code-agent-policy.yaml``);
    解析失败 (例如仅给文件名但 ``configs/`` 不可达) 返回 None。
    """
    raw = get_sandbox_policy_file() or _DEFAULT_SANDBOX_POLICY_FILE
    return resolve_sandbox_policy_path(raw)


def update_sandbox_policy_file(value: str) -> str:
    """写入 ``sandbox.policy_file`` (仅文件名或绝对路径) 到 config.yaml; 返回归一化后的字符串。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError("policy_file must be non-empty")
    _update_sandbox_fields({"policy_file": text})
    return text


def get_sandbox_endpoint(*, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """返回 ``sandbox.url`` / ``sandbox.type`` / ``sandbox.preserve_file_sharing_mode``
    / ``sandbox.startup_mode`` / ``sandbox.policy_file``。

    ``preserve_file_sharing_mode`` 缺省或为空时返回空串, 由调用方决定默认值
    (当前只有 ``"mount"``)。 ``startup_mode`` 未配置时回落到 ``internal``;
    ``policy_file`` 未配置时返回空串 (由调用方决定默认 policy)。
    传入 config 时使用调用方已有的快照。

    Raises:
        ValueError: yaml 里 ``preserve_file_sharing_mode`` 写了非法值时, 直接
            把 :func:`_normalize_preserve_file_sharing_mode` 的异常向上抛, 由
            调用方决定要不要兜底 (例如 TUI 命令层会回执给用户看明确错误)。
    """
    cfg = (get_config() if config is None else config) or {}
    sandbox = cfg.get("sandbox") or {}
    startup_mode = _normalize_sandbox_startup_mode(sandbox.get("startup_mode"))
    if startup_mode == "dll":
        return {
            "url": "",
            "type": "",
            "preserve_file_sharing_mode": "",
            "startup_mode": startup_mode,
            "policy_file": "",
        }
    mode = _normalize_preserve_file_sharing_mode(sandbox.get("preserve_file_sharing_mode"))
    sandbox_type = str(sandbox.get("type") or "").strip().lower()
    if sandbox_type == "yuanrong":
        raise ValueError("sandbox.type=yuanrong requires deployment migration to adx-environment")
    url = str(sandbox.get("url") or "").strip()
    result: dict[str, Any] = {
        "url": url,
        "type": sandbox_type,
        "preserve_file_sharing_mode": mode or "",
        "startup_mode": _normalize_sandbox_startup_mode(sandbox.get("startup_mode")),
        "policy_file": str(sandbox.get("policy_file") or "").strip(),
    }
    if sandbox_type == "adx-environment":
        for key in ("image", "rootfs", "runtime", "workdir", "mounts", "cpu", "cpu_limit",
                    "memory", "mem_limit", "idle_timeout", "idle_action", "pause_policy", "failover",
                    "user", "group", "network", "connection",
                    "env", "create_timeout", "schedule_timeout", "endpoint_file", "restart_policy"):
            if key in sandbox:
                result[key] = sandbox[key]
    if sandbox_type == "jiuwenbox-conch":
        for key in ("template_name", "user", "group", "conch"):
            if key in sandbox:
                result[key] = sandbox[key]
    return result


def update_sandbox_endpoint(
    url: str,
    sandbox_type: str,
    *,
    preserve_file_sharing_mode: str | None = None,
    startup_mode: str | None = None,
    policy_file: str | None = None,
    executor: str | None = None,
    image: str | None = None,
    workdir: str | None = None,
    mounts: list | None = None,
    cpu: int | None = None,
    cpu_limit: int | None = None,
    memory: int | None = None,
    mem_limit: int | None = None,
    rootfs: dict | None = None,
) -> dict[str, Any]:
    """写入 ``sandbox.url`` / ``sandbox.type`` 以及可选的
    ``preserve_file_sharing_mode`` / ``startup_mode`` / ``policy_file``
    及工具资源参数到 config.yaml; 返回实际写入的字段集合
    (没有改动的字段不在返回里)。

    所有 ``None`` 入参表示"本次不修改该字段, 保留 config.yaml 中既有值",
    以方便 ``_handle_sandbox_enable`` 在不同阶段分批落盘。
    """
    url_value = str(url or "").strip()
    type_value = str(sandbox_type or "").strip()
    if not url_value or not type_value:
        raise ValueError("sandbox url and type must be non-empty")
    mode_value = _normalize_preserve_file_sharing_mode(preserve_file_sharing_mode)

    startup_value: str | None = None
    if startup_mode is not None:
        raw_startup = str(startup_mode).strip().lower()
        if raw_startup not in _VALID_SANDBOX_STARTUP_MODES:
            raise ValueError(
                f"startup_mode must be one of {_VALID_SANDBOX_STARTUP_MODES}, "
                f"got {startup_mode!r}",
            )
        startup_value = raw_startup

    policy_value: str | None = None
    if policy_file is not None:
        policy_text = str(policy_file).strip()
        if not policy_text:
            raise ValueError("policy_file must be non-empty when provided")
        policy_value = policy_text

    executor_value: str | None = None
    if executor is not None:
        executor_value = str(executor).strip()

    result: dict[str, Any] = {"url": url_value, "type": type_value}
    if mode_value is not None:
        result["preserve_file_sharing_mode"] = mode_value
    if startup_value is not None:
        result["startup_mode"] = startup_value
    if policy_value is not None:
        result["policy_file"] = policy_value
    if executor_value is not None:
        result["executor"] = executor_value

    if image is not None:
        result["image"] = str(image).strip()
    if workdir is not None:
        result["workdir"] = str(workdir).strip()
    if mounts is not None:
        if not isinstance(mounts, list):
            raise ValueError("mounts must be a list")
        result["mounts"] = mounts
    if cpu is not None:
        result["cpu"] = int(cpu)
    if cpu_limit is not None:
        result["cpu_limit"] = int(cpu_limit)
    if memory is not None:
        result["memory"] = int(memory)
    if mem_limit is not None:
        result["mem_limit"] = int(mem_limit)
    if rootfs is not None:
        if not isinstance(rootfs, dict):
            raise ValueError("rootfs must be a dict")
        result["rootfs"] = rootfs
    _update_sandbox_fields(result)
    return result


def get_sandbox_preserve_file_sharing_mode() -> str | None:
    """返回 ``sandbox.preserve_file_sharing_mode`` (当前仅 ``"mount"``).

    未配置返回 ``None`` (调用方按默认走)。 非法取值不在这里兜底, 直接由
    :func:`_normalize_preserve_file_sharing_mode` 抛 ``ValueError``。
    """
    cfg = get_config() or {}
    sandbox = cfg.get("sandbox") or {}
    return _normalize_preserve_file_sharing_mode(sandbox.get("preserve_file_sharing_mode"))


def resolve_preserve_file_sharing_mode_default() -> str:
    """返回当前可用的 ``preserve_file_sharing_mode``.

    优先取 yaml 已配置的值, 否则用默认 (``"mount"``)。 当前合法值只有
    ``"mount"`` 一个, 函数保留是为了将来若引入新模式时调用点不必再改一遍。
    """
    configured = get_sandbox_preserve_file_sharing_mode()
    return configured or _DEFAULT_PRESERVE_FILE_SHARING_MODE


def update_sandbox_preserve_file_sharing_mode(mode: str) -> str:
    """写入 ``sandbox.preserve_file_sharing_mode``; 返回归一化后的值.

    空值与非法值都会抛 ``ValueError``——写入路径不允许 "保留旧值" 语义, 必须
    给出明确的合法 mode (当前仅 ``"mount"``)。
    """
    normalized = _normalize_preserve_file_sharing_mode(mode)
    if normalized is None:
        raise ValueError(
            f"preserve_file_sharing_mode must be one of {_VALID_PRESERVE_FILE_SHARING_MODES}"
        )
    _update_sandbox_fields({"preserve_file_sharing_mode": normalized})
    return normalized


def update_sandbox_runtime(patch: dict[str, Any]) -> dict[str, Any]:
    """合并 patch 到 sandbox runtime 字段, 写回 YAML, 返回合并后的完整 runtime.

    持久化位置: ``sandbox`` 顶层 (扁平形式), 与 ``url`` / ``type`` /
    ``startup_mode`` / ``policy_file`` / ``preserve_file_sharing_mode`` 并列。

    Args:
        patch: 部分字段更新；支持顶层键 ``enabled`` / ``excluded_commands``
            / ``files`` / ``idle_ttl_seconds`` / ``idle_check_interval``
            / ``fallback_on_failure``。
            ``files`` 字典若提供则整体替换；其余键按值合并。 ``idle_*`` 字段
            接受整数秒数 (``<= 0`` 归一化为 ``None`` = 禁用淘汰) 或 ``None``。
    """
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")

    merged: dict[str, Any] = {}

    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        merged.update(get_sandbox_runtime())
        if "enabled" in patch:
            merged["enabled"] = bool(patch["enabled"])
        if "fallback_on_failure" in patch:
            merged["fallback_on_failure"] = bool(patch["fallback_on_failure"])
        if "excluded_commands" in patch:
            value = patch["excluded_commands"]
            if not isinstance(value, list):
                raise ValueError("excluded_commands must be a list")
            merged["excluded_commands"] = [str(p) for p in value if str(p).strip()]
        if "files" in patch:
            files = patch["files"] or {}
            if not isinstance(files, dict):
                raise ValueError("files must be an object")
            allow = files.get("allow")
            deny = files.get("deny")
            merged["files"] = {
                "allow": list(allow) if isinstance(allow, list) else merged["files"]["allow"],
                "deny": list(deny) if isinstance(deny, list) else merged["files"]["deny"],
            }
        if "idle_ttl_seconds" in patch:
            merged["idle_ttl_seconds"] = _coerce_optional_positive_int(
                patch["idle_ttl_seconds"], field_name="sandbox.idle_ttl_seconds",
            )
        if "idle_check_interval" in patch:
            merged["idle_check_interval"] = _coerce_optional_positive_int(
                patch["idle_check_interval"], field_name="sandbox.idle_check_interval",
            )

        sandbox = data.get("sandbox")
        if not isinstance(sandbox, dict):
            sandbox = {}
            data["sandbox"] = sandbox
        # Persist enabled only when explicitly set, since it can be derived.
        for key in _SANDBOX_RUNTIME_KEYS:
            if key != "enabled" or "enabled" in patch:
                sandbox[key] = merged[key]
        return data

    update_config(mutate)
    return merged
