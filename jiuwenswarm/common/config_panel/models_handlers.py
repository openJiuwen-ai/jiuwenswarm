# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Web 侧 models/config 域 handler 下沉实现（自 gateway app_web_handlers 迁出）。

gateway 拆分：ConfigAdapter（AgentServer 进程）复用这些成熟实现时不再 import
``gateway.channel_manager.web.app_web_handlers``。gateway 侧 ``_register_web_handlers``
通过 ``jiuwenswarm.common.config_panel.models_handlers`` 间接消费同一实现，
保持单一实现源（过渡期 gateway 仓持 common 副本）。

对外入口：
- ``register_models_handlers(channel, *, on_config_saved=None, agent_client=None)``：
  在给定 channel 上注册 ``models.list`` / ``models.replace_all`` /
  ``config.validate_model`` / ``models.validate``（含 AgentOS 多用户 E2A 代理
  分叉语义——由 gateway 侧 ``_register_config_proxy`` 包装，本模块仅提供
  本地 handler）。
- 纯函数（``build_models_defaults_from_frontend`` 等）供单测与 TUI/Web 通道
  模块复用。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx
from openjiuwen.core.foundation.llm import Model, ProviderType
from openjiuwen.core.foundation.llm.schema.config import ModelClientConfig, ModelRequestConfig
from openjiuwen.core.foundation.llm.utils.provider_utils import is_openai_account_provider

from jiuwenswarm.common.auth.model_catalog import is_login_model
from jiuwenswarm.common.config import (
    _ensure_model_business_ids,
    _merge_config_dict,
    _new_business_id,
    resolve_env_vars,
    _normalize_legacy_model_nulls,
    _parse_custom_headers,
    _recover_existing_model_fields,
    coerce_config_bool,
    get_config,
    get_config_raw,
    get_available_models,
    get_default_models,
    raw_model_credential_references_by_id,
    update_default_models_in_config,
)
from jiuwenswarm.common.credentials.resolver import is_reference, resolve_credential_ref
from jiuwenswarm.common.custom_reasoning import (
    PROFILE_KEY,
    get_profile,
    invalid_profile,
    is_chat_provider,
    prepare_profile_update,
    profile_plan,
)
from jiuwenswarm.common.security.security_gateway import (
    MEDIA_MODEL_SECTIONS,
    encrypt_model_api_key,
    get_security_gateway_crypto_provider,
    is_media_model_api_key_reference,
    is_secret_reference,
    resolve_secret_reference,
)
from jiuwenswarm.common.config_panel.decision_model_probe import (
    OPERATION_DECISION,
    config_validate_decision_handler,
)
from jiuwenswarm.common.config_panel.media_model_probe import (
    PROBE_OPERATIONS as MEDIA_PROBE_OPERATIONS,
    config_validate_media_model_handler,
)
from jiuwenswarm.common.context_window import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    parse_positive_int,
)
from jiuwenswarm.common.kv_cache_affinity_config import (
    prepare_model_affinity_update,
    get_affinity_status,
)
from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.model_config_validation import (
    MODEL_STREAM_TIMEOUT_FIELDS,
    MODEL_TIMEOUT_FIELDS,
    parse_model_bool,
    parse_model_timeout,
    probe_model_connection,
    raise_if_invalid,
)
from jiuwenswarm.common.model_error_messages import user_facing_model_error
from jiuwenswarm.common.model_errors import ModelSelectionError
from jiuwenswarm.common.opencode_go import SCOPE_PROBE, inject_session_header
from jiuwenswarm.common.reasoning_config import (
    effective_endpoint_profile,
    validate_reasoning_level_for_model,
)
from jiuwenswarm.common.reasoning_injector import (
    build_reasoning_model_request_kwargs,
    core_has_context_window_field,
)

logger = logging.getLogger(__name__)

_ENV_VAR_PLACEHOLDER_RE = re.compile(r"^\$\{([^:}]+)(?::-([^}]*))?\}$")
_BOOL_SYNC_FIELDS = ("verify_ssl", "supports_vision")
_MODEL_SYNC_CLIENT_FIELDS = (*MODEL_TIMEOUT_FIELDS, *_BOOL_SYNC_FIELDS)


def _models_list_api_key(
    *,
    login_model: bool,
    mcc: dict[str, Any],
    credential_refs: dict[str, Any],
) -> str:
    if login_model:
        return ""
    raw_api_key = credential_refs.get("api_key")
    resolved_api_key = str(mcc.get("api_key") or "")
    if is_secret_reference(raw_api_key):
        # get_config()/get_default_models() 已按 model_id + api_base 绑定校验解析；
        # 解析失败时回空串，绝不把无法验证的 sg:// 引用或错误明文交给调用方。
        # 默认即返回明文，供 Client 本机 replace_all 重新加密进本机 vault；
        # 设置页同样会拿到明文 key。
        return resolved_api_key
    # exec: 等其他引用保持现状：回显引用原文，避免设置页保存时改写引用或泄露明文。
    return raw_api_key if raw_api_key is not None else resolved_api_key


class ConfigPanelBadRequest(ValueError):
    """models/config 域参数校验失败（HTTP 语义 400）。"""


# --------------------------------------------------------------------------- #
# 纯工具函数（自 app_web_handlers 迁出，与 TUI 侧实现保持契约一致）
# --------------------------------------------------------------------------- #
def _is_env_var_placeholder(value: Any) -> bool:
    return isinstance(value, str) and bool(_ENV_VAR_PLACEHOLDER_RE.match(value.strip()))


def _values_match(parsed_val: Any, resolved_val: Any) -> bool:
    """Compare a frontend-sent value against the resolved value of a model entry.

    Numeric and stringified env-var output (e.g. ``${TEMP:-0.95}`` resolves to ``"0.95"``)
    are normalized so that ``0.95 == "0.95"`` is treated as "unchanged".
    """
    if isinstance(parsed_val, bool) or isinstance(resolved_val, bool):
        return bool(parsed_val) == bool(resolved_val)
    if parsed_val is None and resolved_val is None:
        return True
    try:
        return float(parsed_val) == float(resolved_val)
    except (TypeError, ValueError):
        pass
    return str(parsed_val if parsed_val is not None else "") == str(
        resolved_val if resolved_val is not None else ""
    )


def _serialize_reasoning_level(value: Any) -> Any:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString
    # Always emit a quoted YAML string so the same field never round-trips
    # as a mix of plain scalars and quoted scalars.
    return DoubleQuotedScalarString(text)


def reasoning_level_display(value: Any) -> str:
    """Normalize a stored reasoning_level to its canonical string level.

    Legacy YAML entries hold bare ``on``/``off`` scalars which YAML 1.1
    loaders parse into booleans; map them back so the frontend and the
    replace_all change detection never see raw booleans.
    """
    if value is True:
        return "on"
    if value is False:
        return "off"
    return str(value or "").strip()


# 供旧调用方/单测引用的兼容别名（原 app_web_handlers 私有符号）
is_env_var_placeholder = _is_env_var_placeholder  # noqa: F401
values_match = _values_match  # noqa: F401
_reasoning_level_display = reasoning_level_display  # noqa: F401


def normalize_provider_value(value: str) -> str:
    """把任意大小写的 provider 值归一化为 ``ProviderType`` 规范大小写。

    与 TUI 侧 ``tui_connect._normalize_provider_value`` 保持一致：TUI 在
    写入/校验 model_provider 时会做大小写归一化，Web 侧此前没有做，导致同一
    份配置（例如历史数据里 model_provider 大小写不规范）在 TUI 能正常识别，
    但 Web 的"测试"/"保存"因大小写敏感的精确匹配而被误判为非法值。
    """
    normalized = value.strip()
    if not normalized:
        return normalized

    available_model_providers = [provider.value for provider in ProviderType]
    lookup = {provider.lower(): provider for provider in available_model_providers}
    return lookup.get(normalized.lower(), normalized)


def _matches_probe_entry(entry: dict[str, Any], name: str, params: dict[str, Any]) -> bool:
    """Never borrow another connection's profile or headers for a custom draft."""
    client = entry.get("model_client_config") or {}
    if not isinstance(client, dict):
        return False
    matches_name = name in (str(client.get("model_name") or "").strip(), str(entry.get("alias") or "").strip())
    if params.get("vendor_key"):
        return matches_name
    model_id = params.get("model_id")
    if model_id:
        if entry.get("model_id") != model_id:
            return False
        base = str(params.get("api_base") or "").strip().rstrip("/")
        if base and base != str(client.get("api_base") or "").strip().rstrip("/"):
            return False
    elif PROFILE_KEY in params:
        return False
    return matches_name


def resolve_model_config_obj_for_validate(
    model_name: str, params: dict[str, Any]
) -> dict[str, Any]:
    """从热更新后的配置中查找对应模型的 ``model_config_obj``。

    按 ``model_name`` 或 ``alias`` 匹配 ``models.defaults`` 中的条目，
    返回该条目的 ``model_config_obj``；找不到或读取失败时 fallback 到
    空字典（让模型使用自身默认参数，避免 ``temperature=0`` 对部分
    模型不兼容）。前端传入的 ``reasoning_level`` 和 ``max_tokens`` 可覆盖
    配置值；显式 ``max_tokens=null`` 表示在探测时清除已保存的输出限制。
    """
    model_config_obj: dict[str, Any] = {}
    try:
        _cfg = get_config()
        _models = get_default_models(_cfg)
        for entry in _models:
            if not isinstance(entry, dict):
                continue
            mcc = entry.get("model_client_config") or {}
            entry_model_name = str(mcc.get("model_name", "")).strip()
            if _matches_probe_entry(entry, model_name, params or {}):
                obj = entry.get("model_config_obj")
                if isinstance(obj, dict):
                    model_config_obj = dict(obj)
                # context_window（模型支持的上下文总长度）可配在任意模型条目的
                # model_config_obj 里（defaults / agentos / video / audio / vision /
                # image_gen 均可），供 core 从 ModelRequestConfig 取值。是否在出口
                # 清掉取决于 core 是否已把 context_window 加为 ModelRequestConfig
                # 正式字段（见 reasoning_injector.core_has_context_window_field）：
                # - core 未加字段（过渡期）：context_window 进 extra 会被
                #   base_model_client 经 model_dump 透传给厂商 SDK 报 unexpected
                #   keyword argument -> 需清。
                # - core 已加字段：context_window 作正式字段，core 自行 exclude
                #   不发厂商、可读 -> 不清（否则切掉 core 想读的值）。
                # 不再守 _source=="agentos"：所有条目一视同仁，defaults 配了
                # context_window 同样需要过渡期清防发厂商。_source 标记本身由
                # reasoning_injector._build_model_request_kwargs 统一 pop；此处与
                # 公共出口同口径，覆盖绕过 build_model_from_entry 的 validate 路径。
                if not core_has_context_window_field():
                    model_config_obj.pop("context_window", None)
                logger.info(
                    "[config.validate_model] loaded model_config_obj for '%s' "
                    "(matched_by=%s): %s",
                    model_name,
                    "model_name" if entry_model_name == model_name else "alias",
                    model_config_obj,
                )
                break
        else:
            logger.info(
                "[config.validate_model] no model_config_obj found for '%s', using empty default",
                model_name,
            )
    except Exception as exc:
        logger.warning(
            "[config.validate_model] failed to read model_config_obj from config, using default. %s",
            exc,
        )
    if "reasoning_level" in params:
        model_config_obj["reasoning_level"] = params.get("reasoning_level")
    if "max_tokens" in params:
        if params.get("max_tokens") is None:
            model_config_obj.pop("max_tokens", None)
        else:
            model_config_obj["max_tokens"] = params.get("max_tokens")
    return model_config_obj


def resolve_persisted_mcc_for_validate(
    model_name: str, params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从热更新后的配置中查找对应模型的 ``model_client_config``。

    与 :func:`resolve_model_config_obj_for_validate` 同一查找口径
    （``model_name`` 或 ``alias`` 匹配 ``models.defaults``，返回深拷贝），
    但取条目的 mcc 段。``custom_headers`` / ``ssl_cert`` 等配置页未暴露的
    write-only 字段只在持久化条目中存在，探测（「测试连接」）以它们为基线
    才能与保存后的对话路径走同一份配置；找不到或读取失败时返回空 dict，
    探测退化为仅表单字段（历史行为）。
    """
    import copy as _copy

    try:
        _cfg = get_config()
        _models = get_default_models(_cfg)
        for entry in _models:
            if not isinstance(entry, dict):
                continue
            mcc = entry.get("model_client_config")
            if not isinstance(mcc, dict):
                continue
            entry_model_name = str(mcc.get("model_name", "")).strip()
            if _matches_probe_entry(entry, model_name, params or {}):
                logger.info(
                    "[config.validate_model] loaded persisted model_client_config "
                    "for '%s' (matched_by=%s)",
                    model_name,
                    "model_name" if entry_model_name == model_name else "alias",
                )
                return _copy.deepcopy(mcc)
        logger.info(
            "[config.validate_model] no persisted model_client_config found for '%s'",
            model_name,
        )
    except Exception as exc:
        logger.warning(
            "[config.validate_model] failed to read persisted model_client_config, "
            "using draft fields only. %s",
            exc,
        )
    return {}


def resolve_persisted_model_id_for_validate(
    model_name: str, params: dict[str, Any] | None = None
) -> str:
    """Return the stable ``model_id`` for a config.validate_model probe."""
    explicit = str((params or {}).get("model_id") or "").strip()
    if explicit:
        return explicit
    try:
        _cfg = get_config()
        for entry in get_default_models(_cfg):
            if not isinstance(entry, dict):
                continue
            mcc = entry.get("model_client_config")
            if not isinstance(mcc, dict):
                continue
            if _matches_probe_entry(entry, model_name, params or {}):
                return str(entry.get("model_id") or "").strip()
    except Exception as exc:  # noqa: BLE001 - fall back to a broken-reference error
        logger.warning(
            "[config.validate_model] failed to resolve persisted model_id for '%s': %s",
            model_name,
            exc,
        )
    return ""


def resolve_validate_media_section(api_key: str, params: dict[str, Any]) -> str:
    """Identify the media section bound to a canonical sg:// reference."""
    explicit = str((params or {}).get("media_section") or "").strip()
    if explicit:
        return explicit
    for section in MEDIA_MODEL_SECTIONS:
        if is_media_model_api_key_reference(api_key, section):
            return section
    return ""


async def resolve_validate_api_key(
    api_key: str,
    *,
    api_base: str,
    model: str,
    params: dict[str, Any],
) -> str:
    """Resolve echoed api_key references before a connection probe."""
    if is_secret_reference(api_key):
        resolved_api_base = resolve_env_vars(str(api_base or "")) if api_base else ""
        media_section = resolve_validate_media_section(api_key, params)
        if media_section:
            if not is_media_model_api_key_reference(api_key, media_section):
                # Match the config read path: hand-written non-canonical
                # references in media sections use generic resolution.
                return await asyncio.to_thread(
                    resolve_secret_reference,
                    api_key,
                    field_path=f"models.{media_section}.model_client_config.api_key",
                )
            return await asyncio.to_thread(
                resolve_secret_reference,
                api_key,
                field_path=f"models.{media_section}.model_client_config.api_key",
                media_section=media_section,
                expected_api_base=resolved_api_base,
            )
        model_id = resolve_persisted_model_id_for_validate(model, params)
        if not model_id:
            logger.warning(
                "[config.validate_model] cannot resolve an sg:// reference without model_id"
            )
            return ""
        return await asyncio.to_thread(
            resolve_secret_reference,
            api_key,
            field_path="models.*.model_client_config.api_key",
            expected_model_id=model_id,
            expected_api_base=resolved_api_base,
        )
    if is_reference(api_key):
        return await asyncio.to_thread(
            resolve_credential_ref,
            api_key,
            field_path="models.*.model_client_config.api_key",
            probe=True,
        )
    return api_key


def resolve_validate_endpoint_profile(
    params: dict[str, Any],
    persisted_mcc: dict[str, Any],
    api_base: str,
) -> str | None:
    """解析「测试连接」的端点方言：草稿 → host 推断 → 持久化条目兜底。

    持久化兜底与保存合并（``_merge_models_for_replace_all``）同口径：
    条目切到 Anthropic 协议或换用其他供应商预设时，保存会丢弃旧方言，
    探测也不得回退；其余情况表单未携带方言即视为保留持久化值（编辑表单
    不暴露该字段，缺失不代表清空）。``vendor_key`` 由前端透传；旧版
    payload 不带该字段时按"未变更"处理会误用旧方言，因此优先信任
    payload 与持久化的显式比较。
    """
    explicit = params.get("endpoint_profile")
    profile = effective_endpoint_profile(api_base, explicit)
    if profile:
        return profile
    if normalize_provider_value(str(params.get("model_provider") or "")) == "Anthropic":
        return None
    if (params.get("vendor_key") or "") != (persisted_mcc.get("vendor_key") or ""):
        return None
    return str(persisted_mcc.get("endpoint_profile") or "") or None


def _redact_probe_error(message: str, api_key: str) -> str:
    """Remove the probe API key from a user-visible error message.

    FR-003 forbids credentials in error messages; some SDKs echo the request
    key inside transport errors, so the key is replaced before responding.

    Args:
        message: Raw exception text.
        api_key: The probe credential to redact.

    Returns:
        The trimmed message with every key occurrence replaced by ``***``.
    """
    text = str(message or "").strip()
    key = str(api_key or "").strip()
    if not text or not key:
        return text
    return text.replace(key, "***")


def build_probe_model_client_config(
    model_provider: str,
    api_key: str,
    api_base: str,
    *,
    endpoint_profile: str = "",
    verify_ssl: bool | None = None,
    vendor_key: str = "",
    persisted_mcc: dict[str, Any] | None = None,
) -> ModelClientConfig:
    """构造探测用 ``ModelClientConfig``：持久化条目为基线，表单草稿值覆盖。

    对话路径（``interface_deep.build_model_from_entry``）把持久化 mcc 整包传给
    core，``custom_headers`` 等字段自然生效；探测此前只拼表单可见字段，导致
    依赖请求头鉴权的网关「对话正常、测试 401」。此函数让探测与对话共享
    同一份持久化配置：表单字段（用户正在编辑的草稿）始终权威覆盖，探测
    预算（client_id / timeout / max_retries）最后固定，不被条目的
    ``timeout: 1800`` 等运行值污染。

    ``verify_ssl`` 为 None 表示表单未提交该项：保留基线值，基线也没有时
    用 False（探测历史默认，而非 core 的 True——自签证书网关的探测结论
    不因本次修复翻转）。基线含非法字段类型时构造失败，退化为仅表单字段
    （历史行为）并告警，不让脏配置打断探测。
    """

    def _assemble(persisted: dict[str, Any] | None) -> ModelClientConfig:
        probe_fields: dict[str, Any] = dict(persisted or {})
        probe_fields.pop("model_name", None)
        effective_vendor = str(
            vendor_key or probe_fields.get("vendor_key") or ""
        ).strip()
        if effective_vendor:
            probe_fields["vendor_key"] = effective_vendor
        else:
            probe_fields.pop("vendor_key", None)
        probe_fields.update(
            {
                "client_id": "config-validate",
                "client_provider": model_provider,
                "api_key": api_key,
                "api_base": api_base,
                "timeout": 25.0,
                "max_retries": 0,
            }
        )
        if endpoint_profile:
            probe_fields["endpoint_profile"] = endpoint_profile
        elif "endpoint_profile" in probe_fields:
            del probe_fields["endpoint_profile"]
        if verify_ssl is not None:
            probe_fields["verify_ssl"] = verify_ssl
        elif "verify_ssl" not in probe_fields:
            probe_fields["verify_ssl"] = False
        # OpenCode Go needs a stable, dialog-independent session header; the
        # probe always uses the fixed probe scope and never a conversation id.
        inject_session_header(probe_fields, SCOPE_PROBE)
        return ModelClientConfig(**probe_fields)

    try:
        return _assemble(persisted_mcc)
    except Exception:
        logger.warning(
            "[config.validate_model] persisted model_client_config rejected by "
            "ModelClientConfig (invalid field types); probing with draft fields only",
            exc_info=True,
        )
        return _assemble(None)


def _merge_models_for_replace_all(
    parsed: list[dict[str, Any]],
    raw_defaults: list[dict[str, Any]],
    resolved_defaults: list[dict[str, Any]],
    crypto: Any,
) -> list[dict[str, Any]]:
    """Merge the frontend draft with the persisted YAML so that env-var placeholders
    (``${VAR:-default}``) survive when the user edits unrelated fields.

    For each frontend entry that carries an ``origin_index`` pointing at a still-existing
    persisted entry, we deep-copy the raw entry (preserving placeholders, custom_headers,
    etc.) and only overwrite the fields whose value differs from the resolved snapshot
    the frontend was originally shown. New entries (no ``origin_index``) fall back to
    encrypting/storing the frontend payload verbatim.
    """
    import copy as _copy

    out: list[dict[str, Any]] = []
    for item in parsed:
        origin_idx = item.get("origin_index")
        requested_model_id = item.get("model_id")
        model_id = requested_model_id
        if requested_model_id:
            origin_idx = next((i for i, entry in enumerate(raw_defaults)
                               if isinstance(entry, dict) and entry.get("model_id") == requested_model_id), None)
            if origin_idx is None:
                raise ConfigPanelBadRequest(f"unknown model_id: {requested_model_id}")
        if not model_id:
            model_id = _new_business_id("mdl")
        raw_entry = None
        resolved_entry = None
        if isinstance(origin_idx, int) and 0 <= origin_idx < len(raw_defaults):
            raw_entry = raw_defaults[origin_idx]
            if isinstance(raw_entry, dict) and raw_entry.get("model_id"):
                model_id = str(raw_entry["model_id"])
            if 0 <= origin_idx < len(resolved_defaults):
                resolved_entry = resolved_defaults[origin_idx]

        if raw_entry is not None and isinstance(raw_entry, dict):
            new_entry = _copy.deepcopy(raw_entry)
            new_entry["model_id"] = model_id
            # setdefault 对"键存在但值为 null"的脏条目返回 None，归一回空 dict
            new_mcc = new_entry.setdefault("model_client_config", {})
            if not isinstance(new_mcc, dict):
                new_mcc = new_entry["model_client_config"] = {}
            new_mco = new_entry.setdefault("model_config_obj", {})
            if not isinstance(new_mco, dict):
                new_mco = new_entry["model_config_obj"] = {}
            resolved_mcc = (resolved_entry or {}).get("model_client_config", {}) or {}
            resolved_mco = (resolved_entry or {}).get("model_config_obj", {}) or {}

            if not _values_match(item["model_name"], resolved_mcc.get("model_name")):
                new_mcc["model_name"] = item["model_name"]
            if not _values_match(item["api_base"], resolved_mcc.get("api_base")):
                new_mcc["api_base"] = item["api_base"]
            # client_provider: 当 YAML 仍是 ${MODEL_PROVIDER} 占位符时，其解析值会与前端
            # 选择（如 OpenAI）一致而被误判为"未改"，导致首次配置后占位符残留。只要原值是
            # 占位符就用前端值固化它。
            if item["model_provider"] and (
                _is_env_var_placeholder(new_mcc.get("client_provider"))
                or not _values_match(item["model_provider"], resolved_mcc.get("client_provider"))
            ):
                new_mcc["client_provider"] = item["model_provider"]
            if item["temperature"] is None:
                new_mco.pop("temperature", None)
            elif not _values_match(item["temperature"], resolved_mco.get("temperature")):
                new_mco["temperature"] = item["temperature"]
            reasoning_level = str(item.get("reasoning_level") or "").strip()
            # 不能用 _values_match：legacy YAML 1.1 会把裸 on/off 读成布尔，
            # 其布尔分支使 bool("")==bool(False) 成立，「清空档位」会被误判为
            # 未修改而让旧值残留。按规范化后的字符串比较。
            if reasoning_level != reasoning_level_display(resolved_mco.get("reasoning_level")):
                if reasoning_level:
                    new_mco["reasoning_level"] = _serialize_reasoning_level(reasoning_level)
                else:
                    new_mco.pop("reasoning_level", None)
            if item.get("context_window_tokens_provided"):
                new_mco["context_window"] = item["context_window_tokens"]
            if not _values_match(item["alias"], (resolved_entry or {}).get("alias")):
                new_entry["alias"] = item["alias"]
            previous_vendor = str(new_mcc.get("vendor_key") or new_entry.get("vendor_key") or "")
            for key in ("vendor_key", "plan"):
                if key not in item:
                    continue
                if item[key]:
                    new_mcc[key] = item[key]
                else:
                    new_mcc.pop(key, None)
                    new_entry.pop(key, None)
            # endpoint_profile: OpenAI 协议端点方言(deepseek/openrouter/dashscope/...)。
            # 编辑表单不暴露该字段(Anthropic 协议下 core 忽略)，payload 缺失不等于
            # 用户要求清空：仅当切到 Anthropic 协议或换用其他供应商预设时丢弃持久化
            # 值，否则保留(与 TUI 保存路径同口径)，避免静默刷掉手写 YAML 的方言。
            # payload 显式值/保存时 host 推断值始终优先落库。
            if item.get("endpoint_profile"):
                new_mcc["endpoint_profile"] = item["endpoint_profile"]
            elif (
                normalize_provider_value(str(item.get("model_provider") or "")) == "Anthropic"
                or ("vendor_key" in item and (item["vendor_key"] or "") != previous_vendor)
            ):
                new_mcc.pop("endpoint_profile", None)
            new_entry["is_default"] = item["is_default"]
            # api_key: resolved holds the value shown to the frontend.
            # exec: references are stored verbatim: the
            # panel echoes the reference back, and a reference is neither
            # plaintext (would be encrypted, corrupting it) nor ciphertext.
            # Unchanged → keep raw (placeholder/ciphertext/reference);
            # changed → encrypt new plaintext value.
            if is_reference(str(item["api_key"] or "")) or is_secret_reference(item["api_key"]):
                new_mcc["api_key"] = item["api_key"]
            elif item.get("api_key_provided", True) and not _values_match(item["api_key"], resolved_mcc.get("api_key")):
                new_mcc["api_key"] = encrypt_model_api_key(
                    item["api_key"],
                    crypto=crypto,
                    model_id=str(model_id or ""),
                    api_base=str(item.get("api_base") or new_mcc.get("api_base") or ""),
                    field_path="models.defaults.model_client_config.api_key",
                )
        else:
            # New entry — frontend payload is the source of truth.
            new_entry = {
                "model_id": model_id,
                "model_client_config": {
                    "api_base": item["api_base"],
                    "api_key": (
                        item["api_key"]
                        if is_reference(str(item["api_key"] or ""))
                        or is_secret_reference(item["api_key"])
                        else encrypt_model_api_key(
                            item["api_key"],
                            crypto=crypto,
                            model_id=str(model_id or ""),
                            api_base=str(item.get("api_base") or ""),
                            field_path="models.defaults.model_client_config.api_key",
                        )
                    ),
                    "model_name": item["model_name"],
                    "client_provider": item["model_provider"],
                    "timeout": item.get("timeout", 1800),
                    "verify_ssl": item.get("verify_ssl", False),
                    # vendor_key + plan identify the exact registry preset so
                    # the UI can restore the provider selection after reload.
                    **({"vendor_key": item["vendor_key"]} if item.get("vendor_key") else {}),
                    **({"plan": item["plan"]} if item.get("plan") else {}),
                    # endpoint_profile: OpenAI 协议端点方言(透传；Anthropic 时 core 忽略)。
                    **({"endpoint_profile": item["endpoint_profile"]} if item.get("endpoint_profile") else {}),
                },
                "model_config_obj": {
                    "context_window": (
                        item["context_window_tokens"]
                        if item.get("context_window_tokens_provided")
                        else DEFAULT_CONTEXT_WINDOW_TOKENS
                    ),
                    **({"temperature": item["temperature"]} if item["temperature"] is not None else {}),
                    **({"reasoning_level": _serialize_reasoning_level(item.get("reasoning_level"))}
                       if item.get("reasoning_level") else {}),
                },
                "is_default": item["is_default"],
                "alias": item["alias"],
            }
            new_mcc = new_entry["model_client_config"]
            new_mco = new_entry["model_config_obj"]
            resolved_mcc = {}
            resolved_mco = {}

        for key in _MODEL_SYNC_CLIENT_FIELDS:
            if key not in item:
                continue
            value = item[key]
            previous = resolved_mcc.get(key)
            if key in _BOOL_SYNC_FIELDS and previous is not None:
                previous = parse_model_bool(previous)
            if key not in new_mcc or (value is None) != (previous is None) or not _values_match(value, previous):
                new_mcc[key] = value
        if "custom_headers" in item:
            headers = item["custom_headers"]
            previous_headers = resolved_mcc.get("custom_headers")
            if headers != previous_headers or raw_entry is None:
                stored_headers = new_mcc.get("custom_headers")
                raw_headers = stored_headers
                if isinstance(stored_headers, str) and stored_headers.lstrip().startswith("{"):
                    raw_headers = _parse_custom_headers(stored_headers)
                if isinstance(headers, dict) and isinstance(raw_headers, dict) and isinstance(previous_headers, dict):
                    # Keep unedited per-header placeholders when another header changes.
                    headers = {
                        name: raw_headers[name]
                        if name in raw_headers and name in previous_headers and value == previous_headers[name]
                        else value
                        for name, value in headers.items()
                    }
                if isinstance(stored_headers, str) and isinstance(raw_headers, dict) and isinstance(headers, dict):
                    headers = json.dumps(headers, ensure_ascii=False)
                new_mcc["custom_headers"] = headers
        if "max_tokens" in item:
            max_tokens = item["max_tokens"]
            if max_tokens is None:
                new_mco.pop("max_tokens", None)
            elif max_tokens != parse_positive_int(resolved_mco.get("max_tokens")) or "max_tokens" not in new_mco:
                new_mco["max_tokens"] = max_tokens

        patch_client = {}
        if item.get("extensions") is not None:
            if not isinstance(item["extensions"], dict):
                raise ConfigPanelBadRequest("model extensions must be an object")
            patch_client["extensions"] = item["extensions"]
            _merge_config_dict(new_entry["model_client_config"], patch_client)
        try:
            prepare_model_affinity_update(new_entry, raw_entry or {}, {"model_client_config": patch_client})
            prepare_profile_update(new_entry, raw_entry or {}, patch_client)
        except ValueError as exc:
            raise ConfigPanelBadRequest(str(exc)) from exc
        out.append(new_entry)
    return out


merge_models_for_replace_all = _merge_models_for_replace_all  # noqa: F401 — 兼容别名


def _get_crypto_provider() -> Any:
    """Return the model api_key provider.

    A security-gateway-backed provider wins when the feature is enabled; the
    legacy extension bridge is used otherwise.  Tests replace this function
    directly, so the fallback chain stays local to production wiring.
    """
    try:
        provider = get_security_gateway_crypto_provider()
        if provider is not None:
            return provider
        from jiuwenswarm.common.security.base_crypto import get_crypto_provider

        return get_crypto_provider()
    except Exception:  # noqa: BLE001
        return None


def build_models_defaults_from_frontend(raw_models: Any) -> list[dict[str, Any]]:
    """把前端提交的 models 列表解析/校验/合成为 ``models.defaults`` 新值。

    登录送的模型（is_login_model）与 agentos 备份条目不参与替换；带
    ``origin_index`` 的条目按"与解析快照 diff"合并以保留 YAML 占位符；
    新条目原样加密落库。
    """
    if not isinstance(raw_models, list):
        raise ConfigPanelBadRequest("models must be a non-empty list")
    # 登录送的模型是运行时叠加的，前端回传时要去掉，不能写进 config.yaml：
    # 它们的凭据会过期，换账号后模型也该跟着变。
    raw_models = [item for item in raw_models if not is_login_model(item)]
    if not raw_models:
        raise ConfigPanelBadRequest("models must be a non-empty list")

    available_model_providers = [p.value for p in ProviderType]
    parsed: list[dict] = []
    aliases_seen: dict[str, int] = {}
    for idx, item in enumerate(raw_models):
        if not isinstance(item, dict):
            raise ConfigPanelBadRequest(f"models[{idx}] must be object")
        # agentos 备份模型条目不参与 defaults 替换：前端置灰只读展示 agentos，
        # 提交的列表里不应含 agentos；此防御性过滤确保即便误传也不会把
        # agentos 当 defaults 写回 models.defaults（污染 config 结构、丢 _source 标记）
        if item.get("is_agentos") is True:
            continue
        model_name = str(item.get("model_name") or "").strip()
        if not model_name:
            raise ConfigPanelBadRequest(f"models[{idx}].model_name is required")
        origin_index_raw = item.get("origin_index")
        if origin_index_raw is None:
            origin_index = None
        else:
            try:
                origin_index = int(origin_index_raw)
            except (TypeError, ValueError):
                origin_index = None
        api_key = str(item.get("api_key") or "").strip()
        api_base = str(item.get("api_base") or "").strip()
        model_provider = normalize_provider_value(str(item.get("model_provider") or ""))
        # OpenAIAccount uses the token store managed by core OAuth, so it does not
        # carry a user-entered api_key in config.
        if not api_key and origin_index is None and not is_openai_account_provider(model_provider):
            raise ConfigPanelBadRequest(f"models[{idx}].api_key is required")
        if model_provider and model_provider not in available_model_providers:
            raise ConfigPanelBadRequest(
                f"models[{idx}].model_provider must be one of: {available_model_providers}"
            )
        raw_temperature = item.get("temperature")
        if raw_temperature is None or raw_temperature == "":
            temperature = None
        else:
            try:
                temperature = float(raw_temperature)
            except (ValueError, TypeError) as exc:
                raise ConfigPanelBadRequest(
                    f"models[{idx}].temperature must be a number or empty"
                ) from exc
        is_default = bool(item.get("is_default", False))
        alias = str(item.get("alias") or "").strip()
        # 原样透传给共享校验函数：不要用 `or ""` 压平，否则布尔 False
        # （legacy YAML 裸 off / 非前端客户端传的 JSON false）会被当成清空。
        raw_reasoning_level = item.get("reasoning_level")
        context_window_tokens_provided = "context_window_tokens" in item
        context_window_tokens = None
        if context_window_tokens_provided:
            context_window_tokens = parse_positive_int(item.get("context_window_tokens"))
            if context_window_tokens is None:
                raise ConfigPanelBadRequest(
                    f"models[{idx}].context_window_tokens must be a positive integer or a value such as 256K or 1M"
                )
        vendor_key = str(item.get("vendor_key") or "").strip() or None
        plan = str(item.get("plan") or "").strip() or None
        if plan:
            from agent_gateway.common.model_vendor_registry import PlanKind

            try:
                plan = PlanKind(plan).value
            except ValueError as exc:
                raise ConfigPanelBadRequest(
                    f"models[{idx}].plan must be one of: token_plan, coding_plan, custom_api"
                ) from exc
            if not vendor_key:
                raise ConfigPanelBadRequest(f"models[{idx}].vendor_key is required when plan is set")

        try:
            reasoning_level = validate_reasoning_level_for_model(
                raw_level=raw_reasoning_level,
                model_name=model_name,
                model_provider=model_provider,
                api_base=api_base,
                endpoint_profile=item.get("endpoint_profile"),
            )
        except ValueError as reasoning_err:
            raise ConfigPanelBadRequest(f"models[{idx}].{reasoning_err}") from reasoning_err

        if alias:
            if alias in aliases_seen:
                prev_idx = aliases_seen[alias]
                raise ConfigPanelBadRequest(
                    f"Alias '{alias}' is used by both models[{prev_idx}] and models[{idx}]"
                )
            aliases_seen[alias] = idx

        parsed_item = {
            "extensions": item.get("extensions"),
            "model_id": item.get("model_id"),
            "model_name": model_name,
            "api_base": api_base,
            "api_key": api_key,
            "api_key_provided": "api_key" in item,
            "model_provider": model_provider,
            "temperature": temperature,
            "is_default": is_default,
            "alias": alias,
            "reasoning_level": reasoning_level or "",
            "context_window_tokens": context_window_tokens,
            "context_window_tokens_provided": context_window_tokens_provided,
            "origin_index": origin_index,
            # endpoint_profile: OpenAI 协议端点方言(deepseek/openrouter/dashscope/...);
            # opaque passthrough, not validated. Anthropic 协议时 core 忽略此字段。
            # 前端未传时按 api_base host 推断已知自建网关方言(如 vllm)并落库,
            # 否则该类端点的思考开关只会发官方 thinking.type 而被网关忽略。
            "endpoint_profile": effective_endpoint_profile(api_base, item.get("endpoint_profile")),
        }
        for key in _BOOL_SYNC_FIELDS:
            if key not in item:
                continue
            value = item[key]
            flag = parse_model_bool(value) if value is not None else None
            if value is not None and flag is None:
                raise ConfigPanelBadRequest(f"models[{idx}].{key} must be a boolean or null")
            parsed_item[key] = False if key == "verify_ssl" and value is None else flag
        for key in MODEL_TIMEOUT_FIELDS:
            if key in item:
                value = item[key]
                seconds = parse_model_timeout(value)
                if seconds is None and (value is not None or key == "timeout"):
                    suffix = " or null" if key in MODEL_STREAM_TIMEOUT_FIELDS else ""
                    raise ConfigPanelBadRequest(f"models[{idx}].{key} must be a positive finite number{suffix}")
                parsed_item[key] = seconds
        if "custom_headers" in item:
            value = item["custom_headers"]
            headers = _parse_custom_headers(value)
            if value is not None and headers is None:
                raise ConfigPanelBadRequest(
                    f"models[{idx}].custom_headers must be an object, JSON object string or null"
                )
            parsed_item["custom_headers"] = headers
        if "max_tokens" in item:
            value = item["max_tokens"]
            max_tokens = parse_positive_int(value)
            if value is not None and max_tokens is None:
                raise ConfigPanelBadRequest(f"models[{idx}].max_tokens must be a positive integer or null")
            parsed_item["max_tokens"] = max_tokens
        if "vendor_key" in item:
            parsed_item["vendor_key"] = vendor_key
        if "plan" in item:
            parsed_item["plan"] = plan
        parsed.append(parsed_item)

    # alias 与其他条目的 model_name 冲突校验
    for i, p in enumerate(parsed):
        a = p["alias"]
        if not a:
            continue
        for j, q in enumerate(parsed):
            if i == j:
                continue
            if q["model_name"] == a:
                raise ConfigPanelBadRequest(
                    f"Alias '{a}' on models[{i}] conflicts with model_name on models[{j}]"
                )

    crypto = _get_crypto_provider()

    raw_cfg = get_config_raw()
    raw_defaults = (raw_cfg.get("models") or {}).get("defaults") if isinstance(raw_cfg, dict) else None
    if not isinstance(raw_defaults, list):
        raw_defaults = []
    resolved_defaults = get_default_models()

    new_models = _merge_models_for_replace_all(parsed, raw_defaults, resolved_defaults, crypto)
    from jiuwenswarm.common.config import _infer_is_default
    return _infer_is_default(new_models)


# --------------------------------------------------------------------------- #
# 自定义模型发现：按草稿连接拉取远端模型列表（仅供前端下拉建议，失败不阻塞手输）
# --------------------------------------------------------------------------- #
MODEL_LIST_OPERATION = "list_models"
MODEL_LIST_TIMEOUT_SECONDS = 8.0

# Stable reasons reaching the frontend verbatim; the gateway's vendors.fetch_models
# uses the same strings so one translation table covers both.
MODEL_LIST_REASON_FETCH_FAILED = "remote fetch failed or empty"
MODEL_LIST_REASON_UNEXPECTED_BODY = "remote returned unexpected body shape"
MODEL_LIST_REASON_EMPTY = "remote returned empty model list"


class ModelListFetchError(Exception):
    """Remote model list could not be fetched; the message is a stable reason."""


def build_model_list_request(
    api_base: str,
    model_provider: str,
    api_key: str,
) -> tuple[str, dict[str, str]]:
    """Build the model-list URL and headers for a draft connection.

    An OpenAI-compatible base is used as is (``{api_base}/models``). An Anthropic
    base without the ``/v1`` suffix gets it appended, matching how the Anthropic
    API addresses ``/v1/models``.

    Returns:
        The request URL and headers. Authentication headers are only added when
        ``api_key`` is non-empty, because local inference servers often need none.
    """
    base = api_base.strip().rstrip("/")
    anthropic = model_provider.lower() == "anthropic"
    if anthropic and not base.endswith("/v1"):
        url = f"{base}/v1/models"
    else:
        url = f"{base}/models"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
        if anthropic:
            headers["x-api-key"] = api_key
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
    return url, headers


def parse_model_list_ids(payload: Any) -> list[str]:
    """Extract sorted, de-duplicated model IDs from a ``/models`` response.

    Accepts the OpenAI and Anthropic shape (``{"data": [{"id": ...}]}``) and a bare
    array of objects (``id`` or ``name``) or strings.

    Returns:
        The model IDs in lexical order.

    Raises:
        ModelListFetchError: The payload has no usable model list.
    """
    entries = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        raise ModelListFetchError(MODEL_LIST_REASON_UNEXPECTED_BODY)
    model_ids: set[str] = set()
    for entry in entries:
        if isinstance(entry, dict):
            name = entry.get("id") or entry.get("name")
        else:
            name = entry
        if isinstance(name, str) and name.strip():
            model_ids.add(name.strip())
    if not model_ids:
        raise ModelListFetchError(MODEL_LIST_REASON_EMPTY)
    return sorted(model_ids)


def fetch_model_list_sync(url: str, headers: dict[str, str]) -> list[str]:
    """Fetch a model list over HTTP without following redirects.

    Returns:
        The model IDs offered by the endpoint.

    Raises:
        ModelListFetchError: The request failed for any reason. The message is a
            stable reason; response bodies are never surfaced or logged.
    """
    try:
        response = httpx.get(
            url,
            headers=headers,
            timeout=MODEL_LIST_TIMEOUT_SECONDS,
            follow_redirects=False,
        )
    except Exception as exc:  # noqa: BLE001 - every transport error maps to one reason
        logger.debug(
            "[config.validate_model] model list request failed: %s",
            type(exc).__name__,
        )
        raise ModelListFetchError(MODEL_LIST_REASON_FETCH_FAILED) from exc
    if response.status_code != 200:
        raise ModelListFetchError(f"remote returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        raise ModelListFetchError(MODEL_LIST_REASON_UNEXPECTED_BODY) from None
    return parse_model_list_ids(payload)


async def config_list_models_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: dict[str, Any],
) -> None:
    """List the models a draft connection offers, for the model-name suggestions.

    Sent through ``config.validate_model`` with ``operation="list_models"``. A failed
    or empty fetch is reported as ``source="unavailable"`` with a stable ``reason``
    rather than as an error, so the frontend can always fall back to manual input.
    """
    api_base = str(params.get("api_base") or "").strip()
    api_key = str(params.get("api_key") or "").strip()
    model_provider = normalize_provider_value(str(params.get("model_provider") or ""))
    if not api_base.startswith(("http://", "https://")):
        await channel.send_response(
            ws, req_id, ok=False,
            error="api_base must be an http(s) URL",
            code="BAD_REQUEST",
        )
        return
    if model_provider not in {"OpenAI", "Anthropic"}:
        await channel.send_response(
            ws, req_id, ok=False,
            error="model_provider must be one of: OpenAI, Anthropic",
            code="BAD_REQUEST",
        )
        return
    unavailable = {
        "models": [],
        "source": "unavailable",
        "reason": MODEL_LIST_REASON_FETCH_FAILED,
    }
    try:
        # A stored sg:// or exec: reference is resolved here instead of being
        # sent to the provider as a bearer token.
        resolved_api_key = await resolve_validate_api_key(
            api_key,
            api_base=api_base,
            model="",
            params=params,
        )
        url, headers = build_model_list_request(api_base, model_provider, resolved_api_key)
        logger.info("[config.validate_model] listing models from %s", url)
        model_ids = await asyncio.to_thread(fetch_model_list_sync, url, headers)
    except ModelListFetchError as exc:
        unavailable["reason"] = str(exc)
        await channel.send_response(ws, req_id, ok=True, payload=unavailable)
        return
    except Exception:  # noqa: BLE001 - a failed lookup must not block manual input
        logger.warning("[config.validate_model] model list failed", exc_info=True)
        await channel.send_response(ws, req_id, ok=True, payload=unavailable)
        return
    await channel.send_response(
        ws, req_id, ok=True,
        payload={"models": model_ids, "source": "remote"},
    )


# --------------------------------------------------------------------------- #
# handler 实现（channel 语义与 app_web_handlers 原实现一致）
# --------------------------------------------------------------------------- #
async def config_validate_model_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: Any,
    max_tokens_bounds: dict[str, Any] | None = None,
) -> None:
    """Send a minimal chat completion (user message "Hi") using draft default-model fields.

    Tries ``max_tokens=infimum_max_tokens`` first to limit cost. If the API
    rejects it or returns no content, retries with
    ``max_tokens=supremum_max_tokens``.

    With ``operation="list_models"`` no chat completion is sent; the call lists
    the models the draft connection offers instead (see
    :func:`config_list_models_handler`). The ``validate_embed`` and
    ``validate_decision`` operations probe the vector model and browser
    decision model connections instead (see
    :mod:`jiuwenswarm.common.config_panel.media_model_probe` and
    :mod:`jiuwenswarm.common.config_panel.decision_model_probe`).
    """
    if max_tokens_bounds is None:
        max_tokens_bounds = {
            "infimum_max_tokens": 3,
            "supremum_max_tokens": 16,
        }

    if isinstance(max_tokens_bounds, dict):
        infimum_max_tokens = max_tokens_bounds.get("infimum_max_tokens")
        supremum_max_tokens = max_tokens_bounds.get("supremum_max_tokens")
    else:
        infimum_max_tokens = 3
        supremum_max_tokens = 16
    infimum_max_tokens = max(infimum_max_tokens, 3)

    if not isinstance(params, dict):
        await channel.send_response(ws, req_id, ok=False, error="params must be object", code="BAD_REQUEST")
        return
    if params.get("operation") == "preview_reasoning":
        try:
            provider = normalize_provider_value(str(params.get("model_provider") or "OpenAI"))
            plan = profile_plan(params.get(PROFILE_KEY), provider)
        except ModelSelectionError as exc:
            await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code, payload=exc.to_payload())
            return
        await channel.send_response(
            ws, req_id, ok=True, payload={"reasoning_params": {**plan.sdk_params, **plan.extra_body}},
        )
        return
    operation = str(params.get("operation") or "").strip()
    if operation == MODEL_LIST_OPERATION:
        await config_list_models_handler(channel, ws, req_id, params)
        return
    if operation in MEDIA_PROBE_OPERATIONS:
        await config_validate_media_model_handler(channel, ws, req_id, params, operation)
        return
    if operation == OPERATION_DECISION:
        await config_validate_decision_handler(channel, ws, req_id, params)
        return
    api_base = str(params.get("api_base") or "").strip()
    api_key = str(params.get("api_key") or "").strip()
    # An exec: reference echoed from the stored entry resolves before probing:
    # the raw reference is not a usable key, so
    # probing it would always 401 while runtime chat works. probe=True
    # bypasses the failed backoff (explicit user retry intent); a failed
    # resolve degrades to "" and the probe reports an auth error, matching
    # what runtime chat would do with the same broken reference.
    # to_thread: the resolve may run a subprocess for up to 30s — that must
    # never sit on the event loop with every WebSocket connection waiting.
    model = str(params.get("model") or "").strip()
    model_provider = normalize_provider_value(str(params.get("model_provider") or ""))
    original_api_key = api_key
    api_key = await resolve_validate_api_key(
        api_key,
        api_base=api_base,
        model=model,
        params=params,
    )
    needs_api_key = not is_openai_account_provider(model_provider)
    if not all([api_base, model, model_provider]) or (needs_api_key and not api_key):
        # A reference that resolved to empty is a *broken reference*, not a
        # missing field — say so, or the user thinks their api_key vanished.
        if is_reference(original_api_key) and not api_key:
            error = (
                f"the exec: reference in api_key failed to resolve "
                f"(command: {original_api_key[len('exec:'):].strip() or '<empty>'}); "
                f"check the secret-manager command"
            )
        elif is_secret_reference(original_api_key) and not api_key:
            error = (
                "the sg:// reference in api_key failed to resolve; "
                "check the security-gateway vault record and its model_id/api_base binding"
            )
        else:
            error = "api_base, model, model_provider, and api_key for non-OAuth providers are required"
        await channel.send_response(
            ws, req_id, ok=False,
            error=error,
            code="BAD_REQUEST",
        )
        return
    available_model_providers = [provider.value for provider in ProviderType]
    if model_provider not in available_model_providers:
        await channel.send_response(
            ws, req_id, ok=False,
            error=f"Model provider must be one of: {available_model_providers}",
            code="BAD_REQUEST",
        )
        return
    api_base = api_base.rstrip("/")

    verify_ssl: bool | None = None
    if "verify_ssl" in params:
        verify_ssl = coerce_config_bool(params.get("verify_ssl"), False)
    # 探测以持久化条目为基线：custom_headers / ssl_cert 等配置页未暴露的
    # write-only 字段随条目进入探测请求，与保存后的对话路径同口径。
    if params.get("model_id") or PROFILE_KEY in params:
        persisted_mcc = resolve_persisted_mcc_for_validate(model, params)
    else:
        persisted_mcc = resolve_persisted_mcc_for_validate(model)
    # 方言解析：草稿优先；未显式传时按 api_base host 推断已知自建网关(如
    # vllm)；仍未命中且保存会保留持久化值时回退条目方言——保证"测试连接"
    # 与保存后的真实运行走同一条 core 路由。
    endpoint_profile = resolve_validate_endpoint_profile(params, persisted_mcc, api_base)

    model_config_obj = resolve_model_config_obj_for_validate(model, params)

    # A draft's explicit null clears the persisted template for this probe only.
    profile = params.get(PROFILE_KEY)
    if PROFILE_KEY not in params and params.get("model_id"):
        if not params.get("vendor_key") and (model_provider == "Anthropic" or is_chat_provider(model_provider)):
            profile = get_profile(persisted_mcc)
    extensions = persisted_mcc.get("extensions")
    reasoning_mcc = {
        "client_provider": model_provider,
        "endpoint_profile": endpoint_profile,
        "api_base": api_base,
        "vendor_key": params.get("vendor_key"),
        "api_mode": persisted_mcc.get("api_mode"),
        "auth_mode": persisted_mcc.get("auth_mode"),
        "extensions": {
            **(extensions if isinstance(extensions, dict) else {}),
            PROFILE_KEY: profile,
        },
    }
    try:
        model_request_config = ModelRequestConfig(
            **build_reasoning_model_request_kwargs(
                model_client_config=reasoning_mcc,
                model_config_obj=model_config_obj,
                model_name=model,
            )
        )
    except ModelSelectionError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code, payload=exc.to_payload())
        return
    model_client_config = build_probe_model_client_config(
        model_provider,
        api_key,
        api_base,
        endpoint_profile=endpoint_profile,
        verify_ssl=verify_ssl,
        vendor_key=str(params.get("vendor_key") or persisted_mcc.get("vendor_key") or ""),
        persisted_mcc=persisted_mcc,
    )
    # Anthropic-compatible endpoints that send thinking.budget_tokens
    # require max_tokens > budget. Use the actual budget core would emit
    # (effort-mapped or explicit), not a stale 1024 default: many wires
    # (qwen38_anthropic, dashscope_budget) no longer pin 1024, while
    # anthropic_manual maps high → 16384.
    thinking_budget: int | None = None
    try:
        from openjiuwen.core.foundation.llm.reasoning import resolve_reasoning_plan

        # Explicit templates already set the native fields, so the resolver skips them.
        _thinking = getattr(model_request_config, "thinking", None) if profile is not None else None
        if not isinstance(_thinking, dict):
            _plan = resolve_reasoning_plan(
                model_client_config,
                model_request_config,
                request_model=model,
            )
            _thinking = (_plan.sdk_params or {}).get("thinking")
        if isinstance(_thinking, dict):
            _budget = _thinking.get("budget_tokens")
            if isinstance(_budget, int) and _budget > 0:
                thinking_budget = _budget
                if profile is not None:
                    infimum_max_tokens = max(infimum_max_tokens, _budget + 1)
                supremum_max_tokens = max(supremum_max_tokens, _budget + 16)
    except Exception:  # noqa: BLE001
        logger.debug(
            "[config.validate_model] skip budget floor from reasoning plan",
            exc_info=True,
        )
    # Only a saved or draft value is a user-configured output limit. Core can
    # derive max_tokens while constructing the request, and that inferred
    # value must not turn a connection probe into a configuration error.
    configured_max_tokens = model_config_obj.get("max_tokens")
    is_anthropic_provider = model_provider.lower() == "anthropic"
    has_configured_max_tokens = isinstance(configured_max_tokens, int) and not isinstance(
        configured_max_tokens, bool
    )
    has_invalid_thinking_limit = (
        has_configured_max_tokens
        and thinking_budget is not None
        and configured_max_tokens <= thinking_budget
    )
    # Some compatible services reject a probe whose output limit is below the explicit thinking budget.
    if profile is not None:
        extra = getattr(model_request_config, "extra_body", None) or {}
        budget = extra.get("thinking_budget")
        if budget is not None:
            if has_configured_max_tokens and configured_max_tokens <= budget:
                exc = invalid_profile()
                await channel.send_response(
                    ws, req_id, ok=False, error=str(exc), code=exc.code, payload=exc.to_payload(),
                )
                return
            infimum_max_tokens = max(infimum_max_tokens, budget + 1)
            supremum_max_tokens = max(supremum_max_tokens, budget + 16)
            if has_configured_max_tokens:
                infimum_max_tokens = min(infimum_max_tokens, configured_max_tokens)
                supremum_max_tokens = min(supremum_max_tokens, configured_max_tokens)
    if is_anthropic_provider and has_invalid_thinking_limit:
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error=(
                "Anthropic max_tokens must be greater than thinking.budget_tokens "
                f"(max_tokens={configured_max_tokens}, thinking.budget_tokens={thinking_budget})."
            ),
            code="BAD_REQUEST",
        )
        return
    llm = Model(model_config=model_request_config, model_client_config=model_client_config)

    try:
        await probe_model_connection(
            llm,
            token_limits=(infimum_max_tokens, supremum_max_tokens),
            log_context="config.validate_model",
        )
    except Exception as exc:  # noqa: BLE001
        # 原始异常（[181001] ... APIStatusError ...）只留在日志里；回给用户的是
        # 能直接照做的提示，例如账户欠费时明确提示去充值，而不是一串内部报错。
        logger.warning("[config.validate_model] LLM probe failed: %s", exc)
        await channel.send_response(
            ws, req_id, ok=False,
            error=_redact_probe_error(user_facing_model_error(exc, api_base=api_base), api_key),
            code="LLM_ERROR",
        )
        return

    await channel.send_response(
        ws, req_id, ok=True,
        payload={"ok": True, "model_provider": model_provider},
    )


async def models_list_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: Any,
    session_id: Any,
    *,
    zen_rows: list[dict[str, Any]] | None = None,
) -> None:
    """返回已配置的所有默认模型列表（与 config.get 一致，返回解密后的完整值）。

    每条带 ``origin_index`` 指向 ``models.defaults`` 中的位置，配合 replace_all
    在保存时识别"未编辑字段"并保留原 YAML 占位符（如 ``${API_KEY}``）。

    **登录会话 id 必须从这条连接上取。** 免费模型是「这个登录用户」的模型，
    不传的话 ``get_available_models`` 只能退回「当前唯一登录会话」的假设——
    一旦机器上存在两个活跃会话（换个浏览器再登一次就够了），那个假设会拒绝
    猜是谁，于是登录了却一个免费模型都列不出来。

    对非登录条目的 ``sg://`` api_key 默认返回读取配置时已按 model_id/api_base
    绑定校验的明文（解析失败回空串），供本机 replace_all 重新加密进本机 vault；
    设置页也会收到明文 key。登录模型凭据始终为空，``exec:`` 等其他引用仍回显
    引用原文。
    """
    try:
        config = get_config()
        auth_session = getattr(ws, "_jiuwen_auth_session", "") or None
        # 放到线程池里跑：目录缓存过期或凭据要续期时这里会同步请求 APIG（超时 10～15 秒），
        # 在事件循环上跑会让整个 Gateway 的连接陪着等。
        # Without an authenticated browser session there are no per-user
        # models to merge.  Calling the local symbol directly also keeps
        # this handler compatible with callers that replace the configured
        # model provider (notably the Gateway unit-test seam).
        if auth_session is None:
            models = await asyncio.to_thread(get_default_models, config)
        else:
            models = await asyncio.to_thread(get_available_models, config, auth_session)
        # 回显凭据：raw map 仅收 exec: 引用条目（引用原文），其余形态
        # （明文/${VAR}/密文）回落解析链路值——与现状显示一致；${VAR} 原样
        # 下发会让 replace_all 把占位符判成"已修改"而加密损坏。
        raw_credentials = await asyncio.to_thread(raw_model_credential_references_by_id)
        result = []
        active_model = ""
        for idx, entry in enumerate(models):
            # 脏配置防御：YAML 里 `model_config_obj:` 后只跟注释时值为 null，
            # dict.get 的默认值不生效；非 dict 条目（旧版/手改 YAML）直接跳过。
            # 跳过而非删除以保持 origin_index 与 models.defaults 原始位置对齐。
            if not isinstance(entry, dict):
                continue
            mcc = entry.get("model_client_config") or {}
            mco = entry.get("model_config_obj") or {}
            login_model = is_login_model(entry)
            credential_refs = raw_credentials.get(str(entry.get("model_id") or ""), {})
            is_default = entry.get("is_default", False)
            model_name = str(mcc.get("model_name", "") or "").strip()
            result_entry = {
                # 模型稳定 ID（模型组路由依据）；由 _ensure_model_business_ids
                # 迁移/校验后注入，前端据此关联模型组与路由。
                "model_id": entry.get("model_id", ""),
                "model_name": model_name,
                "api_base": str(mcc.get("api_base") or ""),
                # 保持旧设置页的编辑/测试/保存协议；登录模型凭据不可下发。
                # sg:// 引用默认下发读取配置时已按绑定校验解析的明文；
                # exec: 引用仍回显 raw 原文（避免一次保存就把引用改写成明文）；
                # 其余形态回落解析值（与现状一致）。
                "api_key": _models_list_api_key(
                    login_model=login_model,
                    mcc=mcc,
                    credential_refs=credential_refs,
                ),
                "has_api_key": bool(mcc.get("api_key")),
                "model_provider": str(mcc.get("client_provider") or ""),
                "temperature": mco.get("temperature"),
                "reasoning_level": reasoning_level_display(mco.get("reasoning_level")),
                "is_default": is_default,
                # agentos 备份模型标记：由 get_default_models 经 _source=="agentos"
                # 注入。前端据此区分 defaults / agentos，置灰只读展示 agentos、
                # 并让 agentos 进 ModelSelector 下拉（is_default!==false || is_agentos）
                "is_agentos": bool(mco.get("_source") == "agentos"),
                # 免费模型标记：前端据此归进「免费模型」分组、并从设置页的模型配置里滤掉。
                # AgentServer ``append_zen_free_models`` 追加的 Zen 条目使用同一个字段。
                "is_free": bool(entry.get("is_free")),
                "alias": entry.get("alias", ""),
                "origin_index": idx,
                "vendor_key": mcc.get("vendor_key") or entry.get("vendor_key") or "",
                "plan": mcc.get("plan") or entry.get("plan") or "",
                "endpoint_profile": mcc.get("endpoint_profile") or "",
                "extensions": mcc.get("extensions") or {},
            }
            for key in MODEL_TIMEOUT_FIELDS:
                if key not in mcc:
                    continue
                value = mcc[key]
                seconds = parse_model_timeout(value)
                if seconds is not None or (key in MODEL_STREAM_TIMEOUT_FIELDS and value is None):
                    result_entry[key] = seconds
            for key in _BOOL_SYNC_FIELDS:
                value = mcc.get(key)
                flag = parse_model_bool(value) if value is not None else None
                if flag is not None:
                    result_entry[key] = flag
                elif key == "supports_vision" and key in mcc and value is None:
                    # An explicit null clears the switch; an absent key stays absent.
                    result_entry[key] = None
            if not login_model:
                headers = mcc.get("custom_headers")
                header_refs = credential_refs.get("custom_headers", {})
                if isinstance(headers, dict):
                    result_entry["custom_headers"] = {**headers, **header_refs}
                elif header_refs:
                    result_entry["custom_headers"] = header_refs
                elif "custom_headers" in mcc:
                    result_entry["custom_headers"] = None
            # An empty template entry is not a configured model yet; do
            # not surface a synthetic context window until the user saves
            # the model configuration.
            if model_name:
                result_entry["context_window_tokens"] = (
                    parse_positive_int(mco.get("context_window"))
                    or DEFAULT_CONTEXT_WINDOW_TOKENS
                )
            max_tokens = parse_positive_int(mco.get("max_tokens"))
            if max_tokens is not None:
                result_entry["max_tokens"] = max_tokens
            if login_model:
                # 登录送的模型：前端据此置灰编辑
                result_entry.update(source=entry.get("source"), read_only=True)
            result.append(result_entry)
        # Zen 免费模型缓存在 AgentServer。调用方把已经格式化好的公开行传进来
        # （Gateway 经 models.zen_entries 取得）。is_default 保持调用方给的值
        # （通常是 None），使前端把它视为可选模型，同时不会改变首个配置模型
        # 作为 active_model 的既有语义。
        existing_names = {str(item.get("model_name") or "") for item in result}
        for row in zen_rows or []:
            if not isinstance(row, dict):
                continue
            model_name = str(row.get("model_name") or "").strip()
            if not model_name or model_name in existing_names:
                continue
            result.append(row)
            existing_names.add(model_name)

        # active_model 为列表首位的模型（主对话默认）
        active_model = result[0]["model_name"] if result else ""
        await channel.send_response(ws, req_id, ok=True, payload={
            "models": result,
            "model_groups": ModelCatalog(config).list_public_groups(),
            "active_model": active_model,
        })
    except Exception as exc:  # noqa: BLE001
        logger.warning("[models.list] %s", exc)
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")


async def models_replace_all_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: Any,
    session_id: Any,
    *,
    on_config_saved: Any = None,
    agent_client: Any = None,
    user_id: str = "",
) -> None:
    """原子地用提交的列表整体替换 models.defaults。

    前端在保存配置时一次性提交完整的最终列表，避免按 model_name/index 分多步
    save+remove 在同 model_name 多条目场景下出现的位置覆写、漏删等问题。

    每条 entry 可携带 ``origin_index`` 指向 ``models.defaults`` 中的原始位置；
    命中后 raw YAML 中的占位符（如 ``${API_KEY}``）以及 custom_headers 等未在
    前端暴露的字段会被保留，仅当字段值与前端最初看到的解析值不一致时才覆写。
    """
    if not isinstance(params, dict):
        await channel.send_response(ws, req_id, ok=False, error="params must be object", code="BAD_REQUEST")
        return
    try:
        before = get_affinity_status(resolve_env_vars(get_config_raw()))
        new_models = build_models_defaults_from_frontend(params.get("models"))
        # Replace only defaults inside a complete candidate so stable IDs,
        # AgentOS entries and model groups are validated and preserved.
        candidate_models = dict((get_config_raw().get("models") or {}))
        candidate_models["defaults"] = new_models
        _recover_existing_model_fields(candidate_models)
        _normalize_legacy_model_nulls(candidate_models)
        _ensure_model_business_ids(candidate_models)
        raise_if_invalid(candidate_models)
        update_default_models_in_config(candidate_models["defaults"], cron_references_checked=True)

        status = get_affinity_status(resolve_env_vars(get_config_raw()))
        auto_disabled = before["requested_enabled"] and not status["requested_enabled"]
        changed_keys = ["models.defaults"]
        if auto_disabled:
            changed_keys.append("kv_cache_affinity_enabled")
        try:
            applied_without_restart = await _apply_models_change(
                on_config_saved, agent_client, changed_keys=changed_keys, force=True
            )
        except Exception as exc:  # The file was saved even when runtime reload failed.
            logger.warning("[models.replace_all] saved config but reload failed (%s)", type(exc).__name__)
            applied_without_restart = False

        payload = {
            "count": len(new_models),
            "applied_without_restart": applied_without_restart,
        }
        if auto_disabled:
            payload["kv_cache_affinity_auto_disabled"] = True
            payload["kv_cache_affinity_status"] = status
        await channel.send_response(ws, req_id, ok=True, payload=payload)
    except ConfigPanelBadRequest as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="BAD_REQUEST")
    except ModelSelectionError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code, payload=exc.to_payload())
    except Exception as exc:  # noqa: BLE001
        logger.warning("[models.replace_all] %s", exc)
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")


def _models_reload_options(changed_keys: list[str]) -> dict[str, Any]:
    """models 域热更新选项（与原 gateway ``_ConfigChangeSet.reload_options`` 口径一致）。

    ``models.*`` 键映射 model scope，其余退回 agent_runtime；空集时按
    原 force 语义兜底 agent_runtime。
    """
    scopes: set[str] = set()
    for key in changed_keys:
        key_text = str(key)
        if key_text == "models.defaults" or key_text.startswith("models."):
            scopes.add("model")
        else:
            scopes.add("agent_runtime")
    if not scopes:
        scopes.add("agent_runtime")
    return {
        "target_channel_id": "web",
        "reload_scopes": sorted(scopes),
    }


async def _apply_models_change(
    on_config_saved: Any,
    agent_client: Any,
    *,
    changed_keys: list[str],
    force: bool = False,
) -> bool:
    """写回后同步热更新：优先 on_config_saved 回调，无回调时清 agent 配置缓存。"""
    import inspect

    if not changed_keys and not force:
        return True
    if on_config_saved:
        config_payload = get_config()
        callback_result = on_config_saved(
            changed_keys,
            env_updates={},
            config_payload=config_payload,
            reload_options=_models_reload_options(changed_keys),
        )
        if inspect.isawaitable(callback_result):
            return bool(await callback_result)
        return bool(callback_result)
    from jiuwenswarm.common.e2a.request_wire import e2a_from_agent_fields
    from jiuwenswarm.common.schema.message import ReqMethod
    import uuid as _uuid

    try:
        if agent_client is not None:
            env = e2a_from_agent_fields(
                request_id=f"cfg-reload-{_uuid.uuid4().hex[:8]}",
                channel_id="",
                req_method=ReqMethod.AGENT_RELOAD_CONFIG,
            )
            await agent_client.send_request(env)
        else:
            get_config()
    except Exception:  # noqa: BLE001
        return False
    return True


def register_models_handlers(
    channel: Any,
    *,
    on_config_saved: Any = None,
    agent_client: Any = None,
    user_id: str = "",
    agent_request: Any = None,
    selection_validator: Any = None,
) -> None:
    """在 channel 上注册 Web 侧 models/config 域本地 handler。

    注意：AgentOS 多用户的 E2A 代理分叉（单用户本地执行 / 多用户代理到目标
    AgentServer）由 gateway 侧 ``_register_config_proxy`` 包装；ConfigAdapter
    直接本地执行。两侧注册入口各自调用本函数，注册语义保持一致。

    The host supplies request-scoped selection validation without importing
    its edition or effective-configuration implementation into common.
    """

    from jiuwenswarm.common.config_panel.model_resource_handlers import register_model_resource_handlers

    register_model_resource_handlers(
        channel,
        on_config_saved=on_config_saved,
        agent_client=agent_client,
        user_id=user_id,
        agent_request=agent_request,
        selection_validator=selection_validator,
    )

    async def _config_validate_model(ws, req_id, params, session_id):
        await config_validate_model_handler(channel, ws, req_id, params)

    async def _models_validate(ws, req_id, params, session_id):
        """测试指定模型配置是否可用（复用 config.validate_model 逻辑）。"""
        await config_validate_model_handler(channel, ws, req_id, params)

    async def _models_list(ws, req_id, params, session_id):
        await models_list_handler(channel, ws, req_id, params, session_id)

    async def _models_replace_all(ws, req_id, params, session_id):
        await models_replace_all_handler(
            channel, ws, req_id, params, session_id,
            on_config_saved=on_config_saved,
            agent_client=agent_client,
            user_id=user_id,
        )

    channel.register_method("config.validate_model", _config_validate_model)
    channel.register_method("models.validate", _models_validate)
    channel.register_method("models.list", _models_list)
    channel.register_method("models.replace_all", _models_replace_all)
