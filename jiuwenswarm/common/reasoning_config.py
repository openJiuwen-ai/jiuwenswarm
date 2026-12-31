# coding: utf-8
from __future__ import annotations

from enum import Enum
from typing import Any, Literal
from urllib.parse import urlparse


ReasoningProviderKind = Literal["deepseek_official", "dashscope_bailian"]
ReasoningLevel = Literal["off", "low", "medium", "high"]
ReasoningEffort = Literal["off", "high"]

OPENAI_SDK_REASONING_PROVIDERS = {
    "openai",
    "deepseek",
    "dashscope",
}

SUPPORTED_DEEPSEEK_V4_MODELS = {
    "deepseek-v4-pro",
    "deepseek-v4-flash",
    "deepseek-v4-flash-0731",
    "deepseek-v4.1-flash",
    "deepseek-v4.1-flash-1017",
}

LEVEL_MAPPING: dict[ReasoningLevel, ReasoningEffort] = {
    "off": "off",
    "low": "high",
    "medium": "high",
    "high": "high",
}

# ``model_config_obj.reasoning_provider`` 的显式配置别名表（内部字段，注入前剥离）。
# 配置后跳过 host / 模型名白名单，仅按所选厂商形态注入，供自定义网关/模型使用。
REASONING_PROVIDER_ALIASES: dict[str, ReasoningProviderKind] = {
    "deepseek_official": "deepseek_official",
    "deepseek": "deepseek_official",
    "deepseek-official": "deepseek_official",
    "dashscope_bailian": "dashscope_bailian",
    "dashscope": "dashscope_bailian",
    "bailian": "dashscope_bailian",
}


def normalize_reasoning_provider_kind(raw: Any) -> ReasoningProviderKind | None:
    """把显式配置的厂商形态归一到 ``ReasoningProviderKind``；非法/空返回 None。"""
    if raw is None or isinstance(raw, bool):
        return None
    key = str(raw).strip().lower()
    return REASONING_PROVIDER_ALIASES.get(key)


def _normalize_provider(provider: Any) -> str:
    if isinstance(provider, Enum):
        provider = provider.value
    return str(provider or "").strip().lower()


def _parse_api_base(api_base: str | None):
    value = str(api_base or "").strip()
    if value and "://" not in value:
        value = f"https://{value}"
    return urlparse(value)


def resolve_reasoning_provider_kind(
    api_base: str | None,
) -> ReasoningProviderKind | None:
    parsed = _parse_api_base(api_base)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").rstrip("/")

    if host == "api.deepseek.com":
        return "deepseek_official"

    if host == "dashscope.aliyuncs.com" and path.startswith("/compatible-mode"):
        return "dashscope_bailian"

    return None


def normalize_reasoning_level(raw: Any) -> ReasoningLevel | None:
    if raw is None:
        return None

    key = str(raw).strip().lower()
    if key == "":
        return None
    if key in {"off", "none", "false", "disable", "disabled"}:
        return "off"
    if key in {"on", "true", "enable", "enabled", "low"}:
        return "low"
    if key in {"medium", "med", "mid"}:
        return "medium"
    if key == "high":
        return "high"
    return None


def resolve_reasoning_target(
    *,
    client_provider: Any,
    api_base: str | None,
    model_name: str | None,
    explicit_provider: Any = None,
) -> tuple[ReasoningProviderKind, str] | None:
    provider = _normalize_provider(client_provider)
    if provider not in OPENAI_SDK_REASONING_PROVIDERS:
        return None

    model = str(model_name or "").strip().lower()
    explicit_kind = normalize_reasoning_provider_kind(explicit_provider)
    if explicit_kind is not None:
        # 配置化开放：显式声明厂商形态后不再依赖 host / 模型名白名单，
        # 供自定义网关与任意模型名使用。
        return explicit_kind, model

    provider_kind = resolve_reasoning_provider_kind(api_base)
    if provider_kind is None:
        return None

    if model not in SUPPORTED_DEEPSEEK_V4_MODELS:
        return None
    return provider_kind, model


__all__ = [
    "LEVEL_MAPPING",
    "OPENAI_SDK_REASONING_PROVIDERS",
    "REASONING_PROVIDER_ALIASES",
    "SUPPORTED_DEEPSEEK_V4_MODELS",
    "ReasoningEffort",
    "ReasoningLevel",
    "ReasoningProviderKind",
    "normalize_reasoning_level",
    "normalize_reasoning_provider_kind",
    "resolve_reasoning_provider_kind",
    "resolve_reasoning_target",
]
