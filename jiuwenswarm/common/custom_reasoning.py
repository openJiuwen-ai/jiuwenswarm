"""One explicit reasoning setting per custom Chat Completions or Messages connection."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from jiuwenswarm.common.model_errors import MODEL_REASONING_INVALID, ModelSelectionError
from jiuwenswarm.common.reasoning_config import SUPPORTED_REASONING_LEVELS

if TYPE_CHECKING:
    from openjiuwen.core.foundation.llm.reasoning import ReasoningPlan


PROFILE_KEY = "reasoning_profile"
_PROFILE_FIELDS = {"template", "level", "value"}
_CONNECTION_FIELDS = ("api_base", "model_name", "client_provider", "vendor_key", "plan", "api_mode", "endpoint_profile")
_CONTROLS = ("reasoning", "reasoning_effort", "thinking", "enable_thinking", "thinking_budget", "thinking_strategy")


def invalid_profile() -> ModelSelectionError:
    return ModelSelectionError(
        MODEL_REASONING_INVALID,
        "Invalid or conflicting custom reasoning settings.",
        detail_key="settingsPanel.models.reasoningProfileInvalid",
    )


def _pinned_core_plan(template: str, value: str, disabled: bool) -> ReasoningPlan:
    """Compatibility for Swarm pins predating Core's build_chat_effort_plan."""
    from openjiuwen.core.foundation.llm.reasoning import ReasoningPlan

    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value):
        raise invalid_profile()
    if template == "vllm":
        if not disabled or value != "false":
            raise invalid_profile()
        return ReasoningPlan(extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    if template == "thinking-budget":
        if disabled or not re.fullmatch(r"[1-9][0-9]{0,8}", value):
            raise invalid_profile()
        return ReasoningPlan(extra_body={"thinking_budget": int(value)})
    if template == "string-thinking":
        return ReasoningPlan(extra_body={"thinking": value})
    if template == "openrouter":
        return ReasoningPlan(extra_body={"reasoning": {"effort": value}})
    if template == "openai":
        return ReasoningPlan(sdk_params={"reasoning_effort": value})
    expected = "disabled" if template in ("deepseek", "zai") else "false"
    if disabled and value != expected:
        raise invalid_profile()
    switches = {
        "deepseek": {"thinking": {"type": "enabled"}},
        "zai": {"thinking": {"type": "enabled", "clear_thinking": False}},
        "qwen": {"enable_thinking": not disabled},
        "together": {"reasoning": {"enabled": not disabled}},
    }
    if template not in switches:
        raise invalid_profile()
    if disabled and template in ("deepseek", "zai"):
        return ReasoningPlan(extra_body={"thinking": {"type": "disabled"}})
    effort = {} if disabled else {"reasoning_effort": value}
    return ReasoningPlan(sdk_params=effort, extra_body=switches[template])


def _pinned_anthropic_plan(template: str, value: str, disabled: bool) -> ReasoningPlan:
    """Support Swarm versions pinned to Core before build_anthropic_effort_plan."""
    from openjiuwen.core.foundation.llm.reasoning import ReasoningPlan

    if template == "anthropic-qwen":
        if not disabled or value != "false":
            raise invalid_profile()
        return ReasoningPlan(extra_body={"enable_thinking": False})
    if template == "anthropic-qwen-budget":
        return _pinned_core_plan("thinking-budget", value, disabled)
    if template not in ("anthropic", "anthropic-deepseek", "anthropic-zai", "anthropic-budget"):
        raise invalid_profile()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value):
        raise invalid_profile()
    if disabled:
        if value != "disabled":
            raise invalid_profile()
        return ReasoningPlan(sdk_params={"thinking": {"type": "disabled"}})
    thinking: dict[str, Any] = {"type": "adaptive" if template == "anthropic" else "enabled"}
    if template == "anthropic-budget":
        if not re.fullmatch(r"[1-9][0-9]{0,8}", value) or int(value) < 1024:
            raise invalid_profile()
        thinking["budget_tokens"] = int(value)
        return ReasoningPlan(sdk_params={"thinking": thinking})
    if template == "anthropic-zai":
        return ReasoningPlan(sdk_params={"thinking": thinking}, extra_body={"reasoning_effort": value})
    return ReasoningPlan(sdk_params={"thinking": thinking, "output_config": {"effort": value}})


def is_chat_provider(provider: str) -> bool:
    """Use Core's Chat aliases without rewriting the saved provider or its endpoint profile."""
    if provider == "OpenAI":
        return True
    if not isinstance(provider, str):
        return False
    from openjiuwen.core.foundation.llm.utils.endpoint_profiles import LEGACY_PROVIDER_ALIASES

    alias = LEGACY_PROVIDER_ALIASES.get(provider, {})
    return alias.get("client_provider") == "OpenAI" and alias.get("api_mode", "chat_completions") == "chat_completions"


def profile_plan(profile: Any, provider: str = "OpenAI") -> ReasoningPlan:
    """Build the same credential-free plan for preview, validation and execution."""
    from openjiuwen.core.common.exception.errors import BaseError
    from openjiuwen.core.foundation.llm import reasoning

    if not isinstance(profile, Mapping) or set(profile) != _PROFILE_FIELDS:
        raise invalid_profile()
    if not all(isinstance(item, str) for item in profile.values()):
        raise invalid_profile()
    level = profile["level"]
    if level not in SUPPORTED_REASONING_LEVELS or level == "on":
        raise invalid_profile()
    if provider == "Anthropic":
        if level not in ("off", "low", "medium", "high"):
            raise invalid_profile()
        fallback = _pinned_anthropic_plan
        builder = getattr(reasoning, "build_anthropic_effort_plan", fallback)
    elif is_chat_provider(provider):
        # Also accept existing Chat profiles saved with minimal, xhigh or max.
        fallback = _pinned_core_plan
        builder = getattr(reasoning, "build_chat_effort_plan", fallback)
    else:
        raise invalid_profile()
    try:
        return builder(profile["template"], profile["value"], disabled=level == "off")
    except BaseError as exc:
        # Early builders do not recognize these templates. Keep the same strict validation on older pins.
        if profile["template"] in ("vllm", "anthropic-qwen", "anthropic-qwen-budget"):
            return fallback(profile["template"], profile["value"], disabled=level == "off")
        raise invalid_profile() from exc


def get_profile(client: Mapping[str, Any]) -> Any:
    extensions = client.get("extensions")
    return extensions.get(PROFILE_KEY) if isinstance(extensions, Mapping) else None


def without_null_controls(values: Mapping[str, Any]) -> dict[str, Any]:
    """A YAML null is unset. Keep unrelated nulls and explicit false switches intact."""
    result = dict(values)
    for key in (*_CONTROLS, "output_config", "chat_template_kwargs"):
        if result.get(key) is None:
            result.pop(key, None)
    return result


def _has_controls(values: Mapping[str, Any]) -> bool:
    if any(values.get(key) is not None for key in _CONTROLS):
        return True
    output = values.get("output_config")
    if output is not None and (not isinstance(output, Mapping) or "effort" in output):
        return True
    template = values.get("chat_template_kwargs")
    if template is None:
        return False
    if not isinstance(template, Mapping):
        return True
    return any(key in template for key in _CONTROLS)


def check_no_overrides(request: Any) -> None:
    """Reject ambiguous group, route or legacy controls, including YAML false."""
    if not isinstance(request, Mapping):
        return
    if request.get("reasoning_level") not in (None, "") or _has_controls(request):
        raise invalid_profile()
    extra = request.get("extra_body")
    if extra is not None and (not isinstance(extra, Mapping) or _has_controls(extra)):
        raise invalid_profile()


def client_plan(client: Mapping[str, Any]) -> ReasoningPlan | None:
    profile = get_profile(client)
    if profile is None:
        return None
    provider = client.get("client_provider") or "OpenAI"
    if client.get("vendor_key") or client.get("plan"):
        raise invalid_profile()
    mode = "anthropic_messages" if provider == "Anthropic" else "chat_completions"
    if client.get("api_mode") not in (None, "", mode):
        raise invalid_profile()
    if client.get("auth_mode") == "openai_account_oauth":
        raise invalid_profile()
    check_no_overrides(client["extensions"].get("request_extra_body"))
    return profile_plan(profile, provider)


def prepare_profile_update(
    merged: dict[str, Any], current: dict[str, Any], patch: dict[str, Any],
) -> None:
    """Preserve omitted settings on the same connection. Never recursively merge a profile."""
    client = merged.get("model_client_config") or {}
    old = current.get("model_client_config") or {}
    extensions = client.get("extensions")
    if not isinstance(extensions, dict) or PROFILE_KEY not in extensions:
        return
    supplied = patch.get("extensions") or {}
    if PROFILE_KEY not in supplied:
        if any((client.get(k) or "") != (old.get(k) or "") for k in _CONNECTION_FIELDS):
            extensions.pop(PROFILE_KEY)
        return
    profile = supplied[PROFILE_KEY]
    if profile is None:
        extensions.pop(PROFILE_KEY)
        return
    profile_plan(profile, client.get("client_provider") or "OpenAI")
    # YAML 1.1 readers otherwise turn "off", "false" and budgets into non-strings.
    extensions[PROFILE_KEY] = {key: DoubleQuotedScalarString(value) for key, value in profile.items()}
