# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configuration parsing and P0 entry gates for PTC mode (D-20261202-1105-ptc-mode)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import logging
from typing import Any

try:
    from agent_gateway.common.mode_matrix import is_ptc_mode as _gateway_is_ptc_mode
except (ImportError, AttributeError):
    _gateway_is_ptc_mode = None

from jiuwenswarm.common.ptc_config import (
    PTC_DEFAULT_ENABLED,
    PTC_ENABLED_ENV_VAR,
    PTC_STORE_ENABLED_ENV_VAR,
    PTC_REQUIRES_FULL_ACCESS_ENFORCED,
    is_ptc_enabled,
    is_ptc_permission_satisfied,
    is_ptc_store_enabled,
)

logger = logging.getLogger(__name__)

PTC_MODE_DISABLED = "PTC_MODE_DISABLED"
PTC_GATEWAY_UNAVAILABLE = "PTC_GATEWAY_UNAVAILABLE"
PTC_REQUIRES_FULL_ACCESS = "PTC_REQUIRES_FULL_ACCESS"
PTC_NATIVE_RUNTIME_UNAVAILABLE = "PTC_NATIVE_RUNTIME_UNAVAILABLE"
PTC_NATIVE_UNAVAILABLE_DETAIL_KEY = "chat.ptc.nativeUnavailable"
PTC_NATIVE_UNAVAILABLE_MESSAGE = "The PTC runtime is temporarily unavailable. Please try again later."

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

_TRUE_STRINGS = frozenset({"1", "true", "yes", "on", "enabled"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off", "disabled"})


class PTCRequestGateError(ValueError):
    """Raised when a PTC session create or chat turn violates an entry gate."""

    def __init__(
        self, message: str, *, code: str, status_code: int = 403,
        detail_key: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.detail_key = detail_key

    def wire_fields(self) -> dict[str, str]:
        return {"detail_key": self.detail_key} if self.detail_key else {}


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
    store_enabled: bool = True
    store_max_value_bytes: int = 16_777_216
    store_max_session_bytes: int = 134_217_728
    store_max_key_length: int = 256
    store_max_desc_chars: int = 1_024
    store_reminder_desc_chars: int = 100
    store_reminder_max_entries: int = 64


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
        store_enabled=is_ptc_store_enabled(root),
        store_max_value_bytes=_clamp_int(
            section.get("store_max_value_bytes"),
            default=16_777_216,
            minimum=256 * 1024,
            maximum=32 * 1024 * 1024,
        ),
        store_max_session_bytes=_clamp_int(
            section.get("store_max_session_bytes"),
            default=134_217_728,
            minimum=4 * 1024 * 1024,
            maximum=512 * 1024 * 1024,
        ),
        store_max_key_length=_clamp_int(
            section.get("store_max_key_length"),
            default=256,
            minimum=32,
            maximum=512,
        ),
        store_max_desc_chars=_clamp_int(
            section.get("store_max_desc_chars"),
            default=1_024,
            minimum=64,
            maximum=4_096,
        ),
        store_reminder_desc_chars=_clamp_int(
            section.get("store_reminder_desc_chars"),
            default=100,
            minimum=32,
            maximum=256,
        ),
        store_reminder_max_entries=_clamp_int(
            section.get("store_reminder_max_entries"),
            default=64,
            minimum=8,
            maximum=256,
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


def resolve_ptc_session_config(metadata: Mapping[str, Any]) -> Mapping[str, Any]:
    """Apply the trusted Web session selection to the PTC admission policy."""
    from jiuwenswarm.common.permission_mode import project_permission_profile, read_permission_selection
    from jiuwenswarm.enterprise import is_enterprise

    root = _resolve_root_config(None)
    if metadata.get("channel_id") != "web" or is_enterprise():
        return root
    selection = read_permission_selection(metadata)
    if selection is None:
        return root
    permissions = root.get("permissions")
    return {
        **root,
        "permissions": project_permission_profile(
            dict(permissions) if isinstance(permissions, Mapping) else {}, selection["profile"],
        ),
    }


async def ensure_ptc_runtime_ready(mode: Any) -> None:
    """Wait for the packaged component only after PTC entry has been admitted."""
    if not is_ptc_mode(mode):
        return

    from jiuwenswarm.common.ptc_native import NativePreparationError, prepare_native

    try:
        await prepare_native()
    except NativePreparationError as exc:
        logger.warning("[PTC] native component unavailable at mode admission", exc_info=True)
        raise PTCRequestGateError(
            PTC_NATIVE_UNAVAILABLE_MESSAGE,
            code=PTC_NATIVE_RUNTIME_UNAVAILABLE,
            status_code=503,
            detail_key=PTC_NATIVE_UNAVAILABLE_DETAIL_KEY,
        ) from exc


__all__ = [
    "PTCConfig",
    "PTCRequestGateError",
    "PTC_ENABLED_ENV_VAR",
    "PTC_STORE_ENABLED_ENV_VAR",
    "PTC_DEFAULT_ENABLED",
    "PTC_GATEWAY_SUPPORTED",
    "PTC_GATEWAY_UNAVAILABLE",
    "PTC_MODE_DISABLED",
    "PTC_NATIVE_RUNTIME_UNAVAILABLE",
    "PTC_NATIVE_UNAVAILABLE_DETAIL_KEY",
    "PTC_NATIVE_UNAVAILABLE_MESSAGE",
    "PTC_REQUIRES_FULL_ACCESS",
    "PTC_REQUIRES_FULL_ACCESS_ENFORCED",
    "is_ptc_enabled",
    "is_ptc_store_enabled",
    "is_ptc_permission_satisfied",
    "load_ptc_config",
    "validate_ptc_request_gate",
    "resolve_ptc_session_config",
    "ensure_ptc_runtime_ready",
]
