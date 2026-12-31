# coding: utf-8
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jiuwenswarm.common.reasoning_config import (
    LEVEL_MAPPING,
    ReasoningEffort,
    normalize_reasoning_level,
    resolve_reasoning_target,
)

# 内部提示字段：注入前必须剥离，绝不透传 SDK / 厂商请求体。
_REASONING_LEVEL_KEY = "reasoning_level"
_REASONING_PROVIDER_KEY = "reasoning_provider"


def _model_config_to_dict(model_config_obj: Any) -> dict[str, Any]:
    if model_config_obj is None:
        return {}
    if isinstance(model_config_obj, dict):
        return dict(model_config_obj)
    if hasattr(model_config_obj, "model_dump"):
        return model_config_obj.model_dump(exclude_none=True)
    if isinstance(model_config_obj, Mapping):
        return dict(model_config_obj)
    return {}


def _resolve_model_name(model_name: str, model_config_obj: Any) -> str:
    if model_name:
        return str(model_name).strip()
    if isinstance(model_config_obj, Mapping):
        configured_name = model_config_obj.get("model") or model_config_obj.get("model_name")
        return str(configured_name or "").strip()
    return ""


def _copy_extra_body(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return {}


def _runtime_config_copy(model_config_dict: dict[str, Any]) -> dict[str, Any]:
    runtime_model_config = dict(model_config_dict)
    # Internal hints only; must not be sent as raw OpenAI SDK parameters.
    runtime_model_config.pop(_REASONING_LEVEL_KEY, None)
    runtime_model_config.pop(_REASONING_PROVIDER_KEY, None)
    return runtime_model_config


def _merge_reasoning_level_override(
    model_config_dict: dict[str, Any],
    reasoning_level_override: Any,
) -> dict[str, Any]:
    """per-request 档位合并：合法档位覆盖配置值；auto/空/非法视为不覆盖。"""
    if reasoning_level_override is None:
        return model_config_dict
    override_level = normalize_reasoning_level(reasoning_level_override)
    if override_level is None:
        return model_config_dict
    merged = dict(model_config_dict)
    merged[_REASONING_LEVEL_KEY] = override_level
    return merged


def _has_explicit_thinking_fields(model_config: dict[str, Any]) -> bool:
    """True when catalog already carries vendor thinking fields to passthrough.

    OfficeAce / gear sync writes ``extra_body.thinking`` and/or
    ``reasoning_effort`` directly. Those must not be rewritten by the legacy
    ``reasoning_level`` injector.
    """
    if model_config.get("reasoning_effort") is not None:
        return True
    extra_body = model_config.get("extra_body")
    if not isinstance(extra_body, dict):
        return False
    for key in ("thinking", "enable_thinking", "reasoning_effort"):
        if key in extra_body and extra_body[key] is not None:
            return True
    return False


def inject_deepseek_official_payload(
    model_config_obj: dict[str, Any],
    mapped_level: ReasoningEffort,
) -> None:
    model_config_obj.pop("reasoning_effort", None)

    extra_body = _copy_extra_body(model_config_obj.get("extra_body"))
    extra_body["thinking"] = {
        "type": "disabled" if mapped_level == "off" else "enabled",
    }
    model_config_obj["extra_body"] = extra_body

    if mapped_level == "high":
        model_config_obj["reasoning_effort"] = mapped_level


def inject_dashscope_bailian_payload(
    model_config_obj: dict[str, Any],
    mapped_level: ReasoningEffort,
) -> None:
    model_config_obj.pop("reasoning_effort", None)

    extra_body = _copy_extra_body(model_config_obj.get("extra_body"))
    extra_body["enable_thinking"] = mapped_level != "off"
    model_config_obj["extra_body"] = extra_body

    if mapped_level == "high":
        model_config_obj["reasoning_effort"] = mapped_level


def inject_reasoning_params(
    *,
    model_client_config: dict[str, Any],
    model_config_obj: Any,
    reasoning_level_override: Any = None,
) -> dict[str, Any]:
    model_config_dict = _merge_reasoning_level_override(
        _model_config_to_dict(model_config_obj),
        reasoning_level_override,
    )
    runtime_model_config = _runtime_config_copy(model_config_dict)
    # Explicit vendor fields win: strip internal hints only, do not rewrite.
    if _has_explicit_thinking_fields(model_config_dict):
        return runtime_model_config

    level = normalize_reasoning_level(model_config_dict.get(_REASONING_LEVEL_KEY))
    if level is None:
        return runtime_model_config

    target = resolve_reasoning_target(
        client_provider=model_client_config.get("client_provider"),
        api_base=(
            model_client_config.get("api_base")
            or model_client_config.get("base_url")
        ),
        model_name=model_client_config.get("model_name"),
        explicit_provider=model_config_dict.get(_REASONING_PROVIDER_KEY),
    )
    if target is None:
        return runtime_model_config

    provider_kind, _model = target
    mapped_level = LEVEL_MAPPING[level]

    if provider_kind == "deepseek_official":
        inject_deepseek_official_payload(runtime_model_config, mapped_level)
    elif provider_kind == "dashscope_bailian":
        inject_dashscope_bailian_payload(runtime_model_config, mapped_level)

    return runtime_model_config


def _build_model_request_kwargs(
    *,
    model_name: str,
    model_config_obj: Any,
) -> dict[str, Any]:
    request_kwargs = _model_config_to_dict(model_config_obj)
    request_kwargs.pop("model", None)
    request_kwargs.pop("model_name", None)
    request_kwargs.pop(_REASONING_LEVEL_KEY, None)
    request_kwargs.pop(_REASONING_PROVIDER_KEY, None)
    request_kwargs["model"] = _resolve_model_name(model_name, model_config_obj)
    return request_kwargs


def build_reasoning_model_request_kwargs(
    *,
    model_client_config: dict[str, Any],
    model_config_obj: Any,
    model_name: str,
    reasoning_level_override: Any = None,
) -> dict[str, Any]:
    effective_model_name = _resolve_model_name(model_name, model_config_obj)
    reasoning_client_config = dict(model_client_config or {})
    if effective_model_name:
        reasoning_client_config["model_name"] = effective_model_name
    runtime_model_config = inject_reasoning_params(
        model_client_config=reasoning_client_config,
        model_config_obj=model_config_obj,
        reasoning_level_override=reasoning_level_override,
    )
    return _build_model_request_kwargs(
        model_name=effective_model_name,
        model_config_obj=runtime_model_config,
    )


__all__ = [
    "build_reasoning_model_request_kwargs",
    "inject_dashscope_bailian_payload",
    "inject_deepseek_official_payload",
    "inject_reasoning_params",
]
