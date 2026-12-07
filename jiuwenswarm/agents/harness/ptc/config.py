# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configuration parsing and P0 entry gates for PTC mode (D-20261202-1105-ptc-mode)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

try:
    from agent_gateway.common.mode_matrix import is_ptc_mode as _gateway_is_ptc_mode
except (ImportError, AttributeError):
    _gateway_is_ptc_mode = None

from jiuwenswarm.common.permission_mode import permission_profile

PTC_ENABLED_ENV_VAR = "JIUWENSWARM_PTC_ENABLED"
PTC_DEFAULT_ENABLED = False

PTC_MODE_DISABLED = "PTC_MODE_DISABLED"
PTC_GATEWAY_UNAVAILABLE = "PTC_GATEWAY_UNAVAILABLE"
PTC_REQUIRES_FULL_ACCESS = "PTC_REQUIRES_FULL_ACCESS"
PTC_NATIVE_RUNTIME_UNAVAILABLE = "PTC_NATIVE_RUNTIME_UNAVAILABLE"

PTC_GATEWAY_SUPPORTED = _gateway_is_ptc_mode is not None
_PTC_MODE_ALIASES = frozenset(
    {
        "ptc",
        "ptc.work",
        "ptc.code",
        "ptc.work.normal",
        "ptc.work.plan",
        "ptc.code.normal",
        "ptc.code.plan",
    }
)

# P0 hard gate (Plan A): PTC requires full_access until P2 lands
# PermissionFutureHolder in-place approval.
PTC_REQUIRES_FULL_ACCESS_ENFORCED = True

_TRUE_STRINGS = frozenset({"1", "true", "yes", "on", "enabled"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off", "disabled"})


class PTCRequestGateError(ValueError):
    """Raised when a PTC session create or chat turn violates an entry gate."""

    def __init__(self, message: str, *, code: str, status_code: int = 403) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class PTCConfig:
    """Validated PTC runtime configuration with design-clamped bounds."""

    enabled: bool = PTC_DEFAULT_ENABLED
    v8_hard_memory_limit_mb: int = 256
    v8_oom_headroom_mb: int = 16
    default_yield_time_ms: int = 30_000
    max_yield_time_ms: int = 120_000
    script_timeout_seconds: int = 600
    cancel_grace_period_ms: int = 500
    max_tool_result_bytes: int = 4_194_304
    max_subcall_concurrency: int = 8
    approval_max_wait_seconds: int = 1800
    max_output_bytes: int = 24_576


def _parse_bool(value: Any, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_STRINGS:
            return True
        if normalized in _FALSE_STRINGS:
            return False
    return default


def _clamp_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _resolve_root_config(config: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if config is not None:
        return config
    try:
        from jiuwenswarm.common.config import get_config

        loaded = get_config()
        return loaded if isinstance(loaded, Mapping) else {}
    except Exception:  # noqa: BLE001 - config fallback stays safe
        return {}


def is_ptc_mode(mode: Any) -> bool:
    """Recognize PTC modes even when the optional gateway extension is absent."""
    if _gateway_is_ptc_mode is not None:
        return bool(_gateway_is_ptc_mode(mode))
    value = getattr(mode, "value", mode)
    return str(value or "").strip().lower() in _PTC_MODE_ALIASES


def is_ptc_enabled(config: Mapping[str, Any] | None = None) -> bool:
    """Return whether PTC mode is enabled.

    Priority: ``JIUWENSWARM_PTC_ENABLED`` env var > ``config["ptc"]["enabled"]`` > False.
    """
    env_raw = os.getenv(PTC_ENABLED_ENV_VAR)
    if env_raw is not None and env_raw.strip():
        return _parse_bool(env_raw, default=PTC_DEFAULT_ENABLED)
    root = _resolve_root_config(config)
    ptc_section = root.get("ptc")
    if isinstance(ptc_section, Mapping):
        return _parse_bool(ptc_section.get("enabled"), default=PTC_DEFAULT_ENABLED)
    return PTC_DEFAULT_ENABLED


def is_ptc_permission_satisfied(config: Mapping[str, Any] | None = None) -> bool:
    """Return whether the current permission profile satisfies PTC requirements.

    In P0 (Plan A), PTC requires ``full_access`` (``permissions.enabled != True``).
    """
    if not PTC_REQUIRES_FULL_ACCESS_ENFORCED:
        return True
    root = _resolve_root_config(config)
    permissions_cfg = root.get("permissions")
    return permission_profile(permissions_cfg) == "full_access"


def load_ptc_config(config: Mapping[str, Any] | None = None) -> PTCConfig:
    """Parse and clamp all ``ptc.*`` settings from *config* and environment."""
    root = _resolve_root_config(config)
    raw = root.get("ptc")
    section: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    max_yield = _clamp_int(
        section.get("max_yield_time_ms"),
        default=120_000,
        minimum=5_000,
        maximum=300_000,
    )
    default_yield = _clamp_int(
        section.get("default_yield_time_ms"),
        default=30_000,
        minimum=1_000,
        maximum=min(120_000, max_yield),
    )
    return PTCConfig(
        enabled=is_ptc_enabled(root),
        v8_hard_memory_limit_mb=_clamp_int(
            section.get("v8_hard_memory_limit_mb"),
            default=256,
            minimum=64,
            maximum=1024,
        ),
        v8_oom_headroom_mb=_clamp_int(
            section.get("v8_oom_headroom_mb"),
            default=16,
            minimum=4,
            maximum=64,
        ),
        default_yield_time_ms=default_yield,
        max_yield_time_ms=max_yield,
        script_timeout_seconds=_clamp_int(
            section.get("script_timeout_seconds"),
            default=600,
            minimum=30,
            maximum=3600,
        ),
        cancel_grace_period_ms=_clamp_int(
            section.get("cancel_grace_period_ms"),
            default=500,
            minimum=100,
            maximum=5000,
        ),
        max_tool_result_bytes=_clamp_int(
            section.get("max_tool_result_bytes"),
            default=4_194_304,
            minimum=262_144,
            maximum=16_777_216,
        ),
        max_subcall_concurrency=_clamp_int(
            section.get("max_subcall_concurrency"),
            default=8,
            minimum=1,
            maximum=32,
        ),
        approval_max_wait_seconds=_clamp_int(
            section.get("approval_max_wait_seconds"),
            default=1800,
            minimum=60,
            maximum=7200,
        ),
        max_output_bytes=_clamp_int(
            section.get("max_output_bytes"),
            default=24_576,
            minimum=4_096,
            maximum=131_072,
        ),
    )


def validate_ptc_request_gate(
    mode: Any,
    config: Mapping[str, Any] | None = None,
) -> tuple[str, str] | None:
    """Validate PTC enablement and P0 full_access gate for *mode*.

    Returns ``None`` when allowed or when *mode* is not a PTC mode; otherwise
    returns ``(error_code, message)``.
    """
    if not is_ptc_mode(mode):
        return None
    if not PTC_GATEWAY_SUPPORTED:
        return (
            PTC_GATEWAY_UNAVAILABLE,
            "PTC mode is unavailable until the gateway PTC capability is installed.",
        )
    root = _resolve_root_config(config)
    if not is_ptc_enabled(root):
        return (
            PTC_MODE_DISABLED,
            "PTC mode is disabled. Enable JIUWENSWARM_PTC_ENABLED or ptc.enabled to use PTC sessions.",
        )
    if not is_ptc_permission_satisfied(root):
        return (
            PTC_REQUIRES_FULL_ACCESS,
            "PTC mode currently requires full_access permission profile (permissions.enabled=false).",
        )
    return None


__all__ = [
    "PTCConfig",
    "PTCRequestGateError",
    "PTC_ENABLED_ENV_VAR",
    "PTC_DEFAULT_ENABLED",
    "PTC_GATEWAY_SUPPORTED",
    "PTC_GATEWAY_UNAVAILABLE",
    "PTC_MODE_DISABLED",
    "PTC_NATIVE_RUNTIME_UNAVAILABLE",
    "PTC_REQUIRES_FULL_ACCESS",
    "PTC_REQUIRES_FULL_ACCESS_ENFORCED",
    "is_ptc_enabled",
    "is_ptc_permission_satisfied",
    "load_ptc_config",
    "validate_ptc_request_gate",
]
