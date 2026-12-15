# coding: utf-8
from __future__ import annotations

import re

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
}

LEVEL_MAPPING: dict[ReasoningLevel, ReasoningEffort] = {
    "off": "off",
    "low": "high",
    "medium": "high",
    "high": "high",
}


def _normalize_provider(provider: Any) -> str:
    if isinstance(provider, Enum):
        provider = provider.value
    return str(provider or "").strip().lower()


def _parse_api_base(api_base: str | None):
    value = str(api_base or "").strip()
    if value and "://" not in value:
        value = f"https://{value}"
    return urlparse(value)


# Kimi models reject any other sampling values. Match both official endpoints
# and the model ID because aggregators such as DashScope and Volcengine Ark
# expose Kimi models under their own namespaces.
SAMPLING_OVERRIDE_RULES: dict[str, dict[str, float]] = {
    "api.moonshot.cn": {"temperature": 1.0, "top_p": 0.95},
    "api.kimi.com": {"temperature": 1.0, "top_p": 0.95},
}

# Aggregators do not keep the official "kimi-" spelling: Volcengine Ark hosts
# Kimi under IDs such as "kimi_k2.6", and platform catalogues use "Kimi_K25" /
# "Kimi_K3.1_Pro". Accept "-", "_", "." and whitespace as the separator; the
# host alone is not enough because Ark also serves non-Kimi models.
_KIMI_MODEL_PATTERN = re.compile(r"^kimi(?:[-_.\s]|$)")


def resolve_sampling_override(
    api_base: str | None,
    model_name: str | None = None,
) -> dict[str, float] | None:
    """Return the required sampling parameters for Kimi endpoints/models."""
    host = (_parse_api_base(api_base).hostname or "").lower()
    normalized_model = str(model_name or "").strip().lower().rsplit("/", 1)[-1]
    if host in SAMPLING_OVERRIDE_RULES or _KIMI_MODEL_PATTERN.match(normalized_model):
        return {"temperature": 1.0, "top_p": 0.95}
    return None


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
) -> tuple[ReasoningProviderKind, str] | None:
    provider = _normalize_provider(client_provider)
    if provider not in OPENAI_SDK_REASONING_PROVIDERS:
        return None

    provider_kind = resolve_reasoning_provider_kind(api_base)
    if provider_kind is None:
        return None

    model = str(model_name or "").strip().lower()
    if model not in SUPPORTED_DEEPSEEK_V4_MODELS:
        return None
    return provider_kind, model


__all__ = [
    "LEVEL_MAPPING",
    "OPENAI_SDK_REASONING_PROVIDERS",
    "SAMPLING_OVERRIDE_RULES",
    "SUPPORTED_DEEPSEEK_V4_MODELS",
    "ReasoningEffort",
    "ReasoningLevel",
    "ReasoningProviderKind",
    "normalize_reasoning_level",
    "resolve_reasoning_provider_kind",
    "resolve_reasoning_target",
    "resolve_sampling_override",
]
