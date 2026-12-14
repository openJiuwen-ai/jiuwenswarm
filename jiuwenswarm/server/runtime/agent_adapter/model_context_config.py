# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared model context configuration without importing an Agent adapter."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from openjiuwen.core.context_engine.schema.config import (
    CompressionRecallConfig,
    ContextEngineConfig,
)
from openjiuwen.core.context_engine.token.tokenizer_registry import TokenizerRegistry
from openjiuwen.core.context_engine.token.tokenizer_spec import TokenizerSpec
from openjiuwen.core.kv_cache import KVCacheAffinityConfig
from openjiuwen.core.foundation.llm import Model
from openjiuwen.core.single_agent import ReActAgentConfig
from jiuwenswarm.server.runtime.tokenizer_service import (
    configured_tokenizer_profiles,
    resolve_tokenizer_cache_dir,
)
from jiuwenswarm.common.context_window import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    parse_positive_int,
)
from jiuwenswarm.common.kv_cache_affinity_config import (
    build_kv_cache_affinity_config,
    model_provider,
)

logger = logging.getLogger(__name__)


def parse_int(value: Any, default: int) -> int:
    """Parse integer-like values safely."""
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_bool(value: Any, default: bool = False) -> bool:
    """Parse persisted YAML/API boolean values without truthiness surprises."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on", "enabled"}:
        return True
    if normalized in {"0", "false", "no", "off", "disabled"}:
        return False
    return default


@dataclass(frozen=True)
class _ContextEngineModelState:
    """Model-specific inputs used while building a context configuration."""

    full_config: dict[str, Any] | None = None
    model_name: str | None = None
    model: Any = None
    config_base: dict[str, Any] | None = None


def _build_deep_agent_context_engine_config(
    react_cfg: dict[str, Any] | None,
    model_state: _ContextEngineModelState | None = None,
) -> ContextEngineConfig:
    """Build the agent-core Context Engine configuration.

    仅承接 ContextEngine 自身配置；KV cache affinity 由独立
    Application 级 ``kv_cache_affinity_config`` 管理。

    context_window（模型支持的上下文总长度）由 ``build_model_from_entry`` 放进
    core 的 ``ModelRequestConfig``，再由 ReActAgent 注入当前 ContextEngine 的模型级
    元数据。本函数只承接全局覆盖和显式手工映射；未配置模型值时使用固定的
    JiuwenSwarm 默认窗口，不按模型名查询官方表、OpenRouter 或 core 内置表。
    """
    model_state = model_state or _ContextEngineModelState()
    react_cfg = react_cfg or {}
    cec = react_cfg.get("context_engine_config")
    cec = cec if isinstance(cec, dict) else {}
    cw_tokens = parse_positive_int(cec.get("context_window_tokens"))
    model_context_windows = cec.get("model_context_window_tokens")
    if isinstance(model_context_windows, dict):
        valid_model_context_windows = {}
        for configured_model_name, raw_window in model_context_windows.items():
            if not isinstance(configured_model_name, str):
                continue
            parsed_window = parse_positive_int(raw_window)
            if parsed_window is not None:
                valid_model_context_windows[configured_model_name] = parsed_window
        model_context_windows = valid_model_context_windows
        if not model_context_windows:
            model_context_windows = None
    else:
        model_context_windows = None
    recall = cec.get("compression_recall_config")
    recall = recall if isinstance(recall, dict) else {}
    tokenizer_enabled = _parse_bool(cec.get("enable_tiktoken_counter"), False)
    raw_registry = cec.get("tokenizer_registry")
    tokenizer_registry: list[TokenizerSpec] = []
    if isinstance(raw_registry, list):
        for raw_spec in raw_registry:
            try:
                tokenizer_registry.append(
                    raw_spec
                    if isinstance(raw_spec, TokenizerSpec)
                    else TokenizerSpec.model_validate(raw_spec)
                )
            except (AttributeError, TypeError, ValidationError) as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] invalid tokenizer registry entry: %s",
                    exc,
                )

    # Model profiles may carry their tokenizer declaration next to
    # model_client_config. Copy those declarations into the core registry so
    # the context engine can select the same artifact that the AgentServer
    # prewarmed, including for non-OpenAI providers.
    effective_config = (
        model_state.config_base
        if isinstance(model_state.config_base, dict)
        else model_state.full_config
    )
    if isinstance(effective_config, dict):
        try:
            known_keys: set[tuple[str, str]] = set()
            for registered_spec in tokenizer_registry:
                known_keys.add(
                    (
                        registered_spec.provider.strip().lower(),
                        registered_spec.model.strip().lower(),
                    )
                )
            for profile in configured_tokenizer_profiles(effective_config):
                if not profile.spec:
                    continue
                try:
                    spec = TokenizerSpec.model_validate(profile.spec)
                except (AttributeError, TypeError, ValidationError) as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] invalid model tokenizer spec for %s: %s",
                        profile.model,
                        exc,
                    )
                    continue
                key = (spec.provider.strip().lower(), spec.model.strip().lower())
                if key not in known_keys:
                    tokenizer_registry.append(spec)
                    known_keys.add(key)
        except (AttributeError, ImportError, KeyError, TypeError, ValueError) as exc:
            logger.debug("[JiuWenSwarmDeepAdapter] tokenizer registry enrichment skipped: %s", exc)

    raw_spec = cec.get("tokenizer_spec")
    tokenizer_spec = None
    if raw_spec is not None:
        try:
            if isinstance(raw_spec, str):
                raw_spec = {"id": raw_spec}
            tokenizer_spec = (
                raw_spec
                if isinstance(raw_spec, TokenizerSpec)
                else TokenizerSpec.model_validate(raw_spec)
            )
        except (AttributeError, TypeError, ValidationError) as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] invalid tokenizer_spec: %s", exc)

    tokenizer_cache_dir = None
    try:
        cache_config = (
            effective_config
            if isinstance(effective_config, dict)
            else {"react": react_cfg}
        )
        tokenizer_cache_dir = str(resolve_tokenizer_cache_dir(cache_config))
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        tokenizer_cache_dir = cec.get("tokenizer_cache_dir") or None

    defaults = ReActAgentConfig().context_engine_config
    supported = {
        key: value
        for key, value in cec.items()
        if key in ContextEngineConfig.model_fields
    }
    # 全局值保持可选，以免遮蔽当前模型的 1M 显式配置。没有模型状态时，
    # 使用固定默认值；有模型状态时由下方的模型级 override/map 提供默认。
    supported["context_window_tokens"] = (
        cw_tokens
        if cw_tokens is not None
        else (
            DEFAULT_CONTEXT_WINDOW_TOKENS
            if model_state.model is None and not model_state.model_name
            else None
        )
    )
    if "model_context_window_tokens" in ContextEngineConfig.model_fields:
        supported["model_context_window_tokens"] = model_context_windows
    # 压缩召回：压缩时归档原始消息，供模型按需召回。
    if "compression_recall_config" in ContextEngineConfig.model_fields:
        supported["compression_recall_config"] = CompressionRecallConfig(
            enabled=_parse_bool(recall.get("enabled"), False),
            chunk_size_tokens=parse_int(recall.get("chunk_size_tokens"), 3000),
            chunk_overlap_tokens=parse_int(recall.get("chunk_overlap_tokens"), 300),
        )
    # Preserve tolerant handling for malformed values from YAML/API payloads.
    supported["enable_reload"] = _parse_bool(
        cec.get("enable_reload"), bool(getattr(defaults, "enable_reload", False))
    )
    supported["enable_tiktoken_counter"] = tokenizer_enabled
    supported["tokenizer_spec"] = tokenizer_spec
    supported["tokenizer_registry"] = tokenizer_registry
    supported["tokenizer_cache_dir"] = tokenizer_cache_dir
    # Context creation is deliberately read-only. TokenizerService owns the
    # only download-capable warm-up path before this config is consumed.
    supported["enable_tokenizer_download"] = False
    supported["tokenizer_offline"] = True
    # Model context metadata is fully explicit in JiuwenSwarm. Never enable
    # the core's OpenRouter fetch path, even when an older config still has the
    # legacy flag set to true.
    supported["enable_openrouter_model_context_window_tokens"] = False
    supported["enable_context_debug"] = _parse_bool(
        cec.get("enable_context_debug"), bool(getattr(defaults, "enable_context_debug", False))
    )
    if cec.get("context_debug_dir") not in (None, ""):
        supported["context_debug_dir"] = cec.get("context_debug_dir")

    # Prefer the selected Model object so duplicate AgentOS entries with the
    # same model name cannot borrow another entry's max_tokens value.
    selected_model_name = (
        model_state.model_name.strip()
        if isinstance(model_state.model_name, str)
        else ""
    )
    if not selected_model_name and model_state.model is not None:
        for candidate in (
            getattr(getattr(model_state.model, "model_config", None), "model_name", None),
            getattr(
                getattr(model_state.model, "model_client_config", None),
                "model_name",
                None,
            ),
        ):
            if isinstance(candidate, str) and candidate.strip():
                selected_model_name = candidate.strip()
                break
    if selected_model_name:
        # Context usage/tokenizer selection must follow the model that will
        # actually receive this request.  The old path left these fields at
        # their startup values, so switching models changed the provider call
        # but not the cached context's usage identity.
        supported["model_name"] = selected_model_name
    selected_model_provider = (
        model_provider(model_state.model)
        if model_state.model is not None
        else ""
    )
    selected_tokenizer_provider = selected_model_provider or str(
        cec.get("model_provider") or ""
    ).strip()
    if selected_model_provider:
        supported["model_provider"] = selected_model_provider

    # ``tokenizer_spec`` is an exact call-site override.  When it came from
    # the startup model and a request switches to another model, keeping it
    # would make the new model silently use the old tokenizer.  Move the old
    # spec into the registry so the selected model can resolve its own exact
    # entry (or a safe family entry) instead.
    if tokenizer_spec is not None and selected_model_name:
        explicit_match = TokenizerRegistry([tokenizer_spec]).resolve_match(
            selected_tokenizer_provider,
            selected_model_name,
        )
        if explicit_match is None:
            tokenizer_registry.append(tokenizer_spec)
            tokenizer_spec = None
            supported["tokenizer_spec"] = None
            supported["tokenizer_registry"] = tokenizer_registry
    # Attach only the selected model's explicit value. If it is absent, add a
    # fixed default row so agent-core never falls through to its own model
    # tables. Legacy AgentOS entries may expose the old private value; treat it
    # as a model-level override rather than a global value.
    selected_model_context_window = parse_positive_int(
        getattr(getattr(model_state.model, "model_config", None), "context_window", None)
        if model_state.model is not None
        else None
    )
    if selected_model_context_window is None and model_state.model is not None:
        selected_model_context_window = parse_positive_int(
            getattr(model_state.model, "_agentos_ctx_window", None)
        )
    if selected_model_context_window is not None:
        if "model_context_window_tokens_override" in ContextEngineConfig.model_fields:
            supported["model_context_window_tokens_override"] = selected_model_context_window
    if selected_model_name and "model_context_window_tokens" in ContextEngineConfig.model_fields:
        model_context_windows = dict(model_context_windows or {})
        if selected_model_context_window is None:
            model_context_windows.setdefault(
                selected_model_name,
                DEFAULT_CONTEXT_WINDOW_TOKENS,
            )
        else:
            model_context_windows[selected_model_name] = selected_model_context_window
        supported["model_context_window_tokens"] = model_context_windows

    built = ContextEngineConfig.model_validate({**defaults.model_dump(), **supported})
    logger.debug(
        "[JiuWenSwarmDeepAdapter] effective context_engine_config: %s",
        built.model_dump(),
    )
    return built


def _deep_agent_context_engine_config(
    react_cfg: dict[str, Any] | None,
) -> ContextEngineConfig:
    """Build a context configuration from the static ReAct settings.

    Keep this small compatibility-facing helper limited to the original
    ``react_cfg`` argument.  Model-specific state is supplied through
    :func:`_deep_agent_context_engine_config_for_model` at the model assembly
    and model-switch call sites.
    """
    return _build_deep_agent_context_engine_config(react_cfg)


def _deep_agent_context_engine_config_for_model(
    react_cfg: dict[str, Any] | None,
    *,
    model_state: _ContextEngineModelState | None = None,
) -> ContextEngineConfig:
    """Build context configuration with the currently selected model state."""
    return _build_deep_agent_context_engine_config(react_cfg, model_state)


def _deep_agent_kv_cache_affinity_config(
    application_config: dict[str, Any] | None,
    model: Model | None = None,
) -> KVCacheAffinityConfig:
    """Build the ReActAgent KV cache affinity config from jiuwenswarm config."""
    # 取 model.model_client_config 供新式 extensions.kv_cache.mode 判别；
    # model_provider 兼容旧 AscendAffinity 别名。
    mcc = getattr(model, "model_client_config", None)
    return build_kv_cache_affinity_config(
        application_config,
        provider=model_provider(model),
        model_client_config=mcc,
    )
