# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Collaboration switches and interval; Jev uses the shared model connection."""

from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any, Callable

from jiuwenswarm.common.browser_settings import resolve_jev_connection

DEFAULT_MOA_INTERVAL = 10
DEFAULT_REFERENCE_TIMEOUT = 600.0
DEFAULT_REFERENCE_FIRST_OUTPUT_TIMEOUT = 300.0
DEFAULT_REFERENCE_IDLE_TIMEOUT = 60.0
DEFAULT_REFERENCE_MAX_TOKENS = 64_000
DEFAULT_TRANSIENT_MAX_ATTEMPTS = 3
DEFAULT_REFERENCE_TRANSPORT = "auto"
DEFAULT_REFERENCE_CONTEXT_POLICY = "conversation"
DEFAULT_REFERENCE_CONTEXT_WINDOW = 256_000
DEFAULT_REFERENCE_CONTEXT_BUDGET_RATIO = 0.9
REFERENCE_CONTEXT_POLICY_VERSION = "conversation-v1"

# Paths are relative to experimental; the old top-level moa section is archival.
MOA_CONFIG_SPECS = {
    "multi_model_collaboration_enabled": (("multi_model_collaboration_enabled",), False),
    "moa_jev_enabled": (("multi_model_collaboration", "jev_enabled"), False),
    "moa_verifier_interval": (("multi_model_collaboration", "verifier_interval"), DEFAULT_MOA_INTERVAL),
    "moa_reference_timeout": (("multi_model_collaboration", "reference_timeout"), DEFAULT_REFERENCE_TIMEOUT),
    "moa_reference_first_output_timeout": (
        ("multi_model_collaboration", "reference_first_output_timeout"), DEFAULT_REFERENCE_FIRST_OUTPUT_TIMEOUT,
    ),
    "moa_reference_idle_timeout": (
        ("multi_model_collaboration", "reference_idle_timeout"), DEFAULT_REFERENCE_IDLE_TIMEOUT,
    ),
    "moa_reference_max_tokens": (("multi_model_collaboration", "reference_max_tokens"), DEFAULT_REFERENCE_MAX_TOKENS),
    "moa_transient_max_attempts": (
        ("multi_model_collaboration", "transient_max_attempts"), DEFAULT_TRANSIENT_MAX_ATTEMPTS,
    ),
    "moa_reference_transport": (("multi_model_collaboration", "reference_transport"), DEFAULT_REFERENCE_TRANSPORT),
    "moa_reference_context_policy": (
        ("multi_model_collaboration", "reference_context_policy"), DEFAULT_REFERENCE_CONTEXT_POLICY,
    ),
    "moa_reference_context_window_fallback": (
        ("multi_model_collaboration", "reference_context_window_fallback"), DEFAULT_REFERENCE_CONTEXT_WINDOW,
    ),
    "moa_reference_context_budget_ratio": (
        ("multi_model_collaboration", "reference_context_budget_ratio"), DEFAULT_REFERENCE_CONTEXT_BUDGET_RATIO,
    ),
    "moa_execution_score_threshold": (("multi_model_collaboration", "execution_score_threshold"), 0.5),
    "moa_proposal_score_threshold": (("multi_model_collaboration", "proposal_score_threshold"), 0.7),
    "moa_persist_reference_proposals": (("multi_model_collaboration", "persist_reference_proposals"), True),
}
# Reject obsolete writes explicitly instead of silently storing an unused connection.
_LEGACY_JEV_KEYS = frozenset({
    "moa_jev_api_base", "moa_jev_model_name", "moa_jev_api_key", "moa_jev_api_key_clear",
})
MOA_CONFIG_KEYS = frozenset({*MOA_CONFIG_SPECS, *_LEGACY_JEV_KEYS})

_LEGACY_SWITCH_KEYS = frozenset({"multi_model_collaboration_enabled", "moa_jev_enabled"})
_NULLABLE_RELEASE_KEYS = _LEGACY_SWITCH_KEYS | {"moa_verifier_interval"}


def _section(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _nested(source: dict[str, Any], path: tuple[str, ...], default: Any) -> Any:
    value: Any = source
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return default
        value = value[key]
    return value


def _bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise ValueError(f"{field} must be a boolean")


def _positive_timeout(value: Any, field: str) -> float:
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError()
        timeout = float(value)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError()
        return timeout
    except (ValueError, OverflowError):
        raise ValueError(f"{field} must be a finite positive number") from None


def validate_reference_timeout(value: Any) -> float:
    """Return the shared logical reference budget, including all attempts."""
    return _positive_timeout(value, "moa_reference_timeout")


def validate_reference_first_output_timeout(value: Any) -> float:
    """Return the reference-only first meaningful output budget."""
    return _positive_timeout(value, "moa_reference_first_output_timeout")


def validate_reference_idle_timeout(value: Any) -> float:
    """Return the reference-only meaningful progress idle budget."""
    return _positive_timeout(value, "moa_reference_idle_timeout")


def _positive_integer(value: Any, field: str) -> int:
    text = str(value).strip()
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", text) or int(text) < 1:
        raise ValueError(f"{field} must be a positive integer")
    return int(text)


def validate_reference_max_tokens(value: Any) -> int:
    """Return the shared generation ceiling and context output reserve."""
    return _positive_integer(value, "moa_reference_max_tokens")


def validate_transient_max_attempts(value: Any) -> int:
    """Bound transport attempts, including the first request, to three."""
    attempts = _positive_integer(value, "moa_transient_max_attempts")
    if attempts > 3:
        raise ValueError("moa_transient_max_attempts must be at most 3")
    return attempts


def validate_reference_transport(value: Any) -> str:
    """Normalize the reference-only transport selection."""
    if not isinstance(value, str) or value.strip().lower() not in {"auto", "stream", "invoke"}:
        raise ValueError("moa_reference_transport must be auto, stream or invoke")
    return value.strip().lower()


def validate_reference_context_window(value: Any) -> int:
    """Return the local fallback window in token units."""
    return _positive_integer(value, "moa_reference_context_window_fallback")


def validate_reference_context_budget_ratio(value: Any) -> float:
    """Reserve a positive fraction of the reference model's context window."""
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError()
        ratio = float(value)
        if not math.isfinite(ratio) or not 0 < ratio <= 1:
            raise ValueError()
        return ratio
    except (ValueError, OverflowError):
        raise ValueError("moa_reference_context_budget_ratio must be in (0, 1]") from None


def _panel_bool(value: Any, *, legacy_switch: bool) -> str:
    """Project a stored switch value the same way ``build_moa_config_from_frontend`` reads it.

    Hand-edited or migrated configs can hold ``"true"`` instead of ``True``.
    Legacy switches only treat ``True`` and ``"true"`` as enabled; other
    switches accept the ``"true"``/``"false"`` strings through ``_bool``.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return "true"
        if text == "false" and not legacy_switch:
            return "false"
    return "false"


def flatten_moa_for_config_panel(
    raw: dict[str, Any], *, resolve_value: Callable[[Any], Any] | None = None,
) -> dict[str, str]:
    """Expose experiment settings without reading or exposing old MoA roles."""
    experimental = _section(raw.get("experimental"))
    result = {}
    for key, (path, default) in MOA_CONFIG_SPECS.items():
        value = _nested(experimental, path, default)
        if value is None and key in _NULLABLE_RELEASE_KEYS:
            value = default
        result[key] = (
            _panel_bool(value, legacy_switch=key in _LEGACY_SWITCH_KEYS)
        ) if isinstance(default, bool) else str(value)
    return result


def build_moa_config_from_frontend(
    params: dict[str, Any], raw: dict[str, Any],
    *, resolve_value: Callable[[Any], Any] | None = None,
    validate_connection: bool = True,
) -> dict[str, Any]:
    """Validate collaboration settings against the single shared Jev connection."""
    if _LEGACY_JEV_KEYS.intersection(params):
        raise ValueError("Jev connection settings moved to Models > Jev; update the shared configuration")
    candidate = deepcopy(_section(raw.get("experimental")))
    for key, (path, default) in MOA_CONFIG_SPECS.items():
        stored = _nested(candidate, path, default)
        if stored is None and key in _NULLABLE_RELEASE_KEYS:
            stored = default
        if key in _LEGACY_SWITCH_KEYS and key not in params:
            stored = stored is True or (isinstance(stored, str) and stored.strip().lower() == "true")
        value = params.get(key, stored)
        if key == "moa_verifier_interval":
            text = str(value if value is not None else "").strip()
            if not re.fullmatch(r"[0-9]+", text) or int(text) < 1:
                raise ValueError("moa_verifier_interval must be a positive integer")
            value = int(text)
        elif key == "moa_reference_timeout":
            value = validate_reference_timeout(value)
        elif key == "moa_reference_first_output_timeout":
            value = validate_reference_first_output_timeout(value)
        elif key == "moa_reference_idle_timeout":
            value = validate_reference_idle_timeout(value)
        elif key == "moa_reference_max_tokens":
            value = validate_reference_max_tokens(value)
        elif key == "moa_transient_max_attempts":
            value = validate_transient_max_attempts(value)
        elif key == "moa_reference_transport":
            value = validate_reference_transport(value)
        elif key == "moa_reference_context_window_fallback":
            value = validate_reference_context_window(value)
        elif key == "moa_reference_context_policy":
            if not isinstance(value, str) or value.strip().lower() not in {"legacy", "conversation"}:
                raise ValueError("moa_reference_context_policy must be legacy or conversation")
            value = value.strip().lower()
        elif key == "moa_reference_context_budget_ratio":
            value = validate_reference_context_budget_ratio(value)
        elif isinstance(default, float):
            try:
                if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                    raise ValueError()
                value = float(value)
                if not math.isfinite(value) or not 0 <= value <= 1:
                    raise ValueError()
            except (ValueError, OverflowError):
                raise ValueError(f"{key} must be a finite number in [0, 1]") from None
        elif isinstance(default, bool):
            value = _bool(value, key)
        target = candidate
        for segment in path[:-1]:
            if not isinstance(target.get(segment), dict):
                target[segment] = {}
            target = target[segment]
        target[path[-1]] = value

    settings = candidate["multi_model_collaboration"]
    jev_edit = "moa_jev_enabled" in params
    legacy_switch_edit = bool(_LEGACY_SWITCH_KEYS.intersection(params))
    collaboration_requested = candidate["multi_model_collaboration_enabled"] or jev_edit
    validate_legacy_connection = validate_connection and legacy_switch_edit and settings["jev_enabled"]
    if validate_legacy_connection and collaboration_requested:
        resolve_jev_connection(raw, resolve_value=resolve_value)
    return candidate


def save_moa_config_from_frontend(params: dict[str, Any]) -> None:
    """Write all collaboration fields in one locked transaction."""
    from jiuwenswarm.common.config import resolve_env_vars, update_config

    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        candidate = build_moa_config_from_frontend(params, data, resolve_value=resolve_env_vars)
        data["experimental"] = candidate
        return data

    update_config(mutate)


def redact_moa_credentials(value: Any) -> Any:
    """Redact the write-only key before transport payload debug logging."""
    if isinstance(value, dict):
        return {
            key: "****" if key == "moa_jev_api_key" else redact_moa_credentials(child)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [redact_moa_credentials(child) for child in value]
    return value
