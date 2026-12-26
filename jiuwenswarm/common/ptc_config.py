# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Front-safe PTC configuration projections shared by Runtime and Front."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jiuwenswarm.common.permission_mode import permission_profile

PTC_ENABLED_ENV_VAR = "JIUWENSWARM_PTC_ENABLED"
PTC_STORE_ENABLED_ENV_VAR = "JIUWENSWARM_PTC_STORE_ENABLED"
_PTC_MANIFEST = Path(__file__).resolve().parents[1] / "resources" / "ptc-v8-manifest.json"
_PTC_SOURCE_MANIFEST = Path(__file__).resolve().parents[2] / "packages" / "ptc-v8-native" / "Cargo.toml"


def _default_ptc_enabled() -> bool:
    return _PTC_MANIFEST.is_file() or _PTC_SOURCE_MANIFEST.is_file()


PTC_DEFAULT_ENABLED = _default_ptc_enabled()

# P0 hard gate (Plan A): PTC requires full_access until P2 lands.
PTC_REQUIRES_FULL_ACCESS_ENFORCED = True

_TRUE_STRINGS = frozenset({"1", "true", "yes", "on", "enabled"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off", "disabled"})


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


def _resolve_root_config(config: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if config is not None:
        return config
    try:
        from jiuwenswarm.common.config import get_config

        loaded = get_config()
        return loaded if isinstance(loaded, Mapping) else {}
    except Exception:  # noqa: BLE001 - configuration projection fails closed
        return {}


def is_ptc_enabled(config: Mapping[str, Any] | None = None) -> bool:
    """Return whether PTC mode is enabled from env or resolved config."""
    env_raw = os.getenv(PTC_ENABLED_ENV_VAR)
    if env_raw is not None and env_raw.strip():
        return _parse_bool(env_raw, default=False)
    root = _resolve_root_config(config)
    ptc_section = root.get("ptc")
    if isinstance(ptc_section, Mapping):
        return _parse_bool(ptc_section.get("enabled"), default=PTC_DEFAULT_ENABLED)
    return PTC_DEFAULT_ENABLED


def is_ptc_store_enabled(config: Mapping[str, Any] | None = None) -> bool:
    """Return whether PTC ``store``/``load`` primitives are enabled.

    The dedicated environment variable is intentionally a process-level
    ablation switch and takes precedence over ``ptc.store_enabled``.
    """
    env_raw = os.getenv(PTC_STORE_ENABLED_ENV_VAR)
    if env_raw is not None and env_raw.strip():
        return _parse_bool(env_raw, default=False)
    root = _resolve_root_config(config)
    ptc_section = root.get("ptc")
    if isinstance(ptc_section, Mapping):
        return _parse_bool(ptc_section.get("store_enabled"), default=True)
    return True


def apply_ptc_bundle_marker(
    executable: str | os.PathLike[str],
    environ: dict[str, str] | None = None,
) -> bool:
    """Apply packaged PTC defaults from a marker beside a frozen executable.

    Packaged desktop applications launched from Finder do not inherit the shell
    used to build them. The marker enables both PTC switches only when the
    corresponding environment variables are absent or blank, so an explicit
    user override such as ``JIUWENSWARM_PTC_ENABLED=false`` remains effective.
    """
    marker_path = Path(executable).resolve().parent / ".ptc-enabled"
    try:
        marker = marker_path.read_text(encoding="utf-8").strip().lower()
    except (OSError, UnicodeError):
        return False
    # Keep accepted markers, including legacy Windows text, in sync with electron/ptc_runtime.cjs.
    if marker not in _TRUE_STRINGS and marker != "ptc native runtime enabled":
        return False

    target = os.environ if environ is None else environ
    if not target.get(PTC_ENABLED_ENV_VAR, "").strip():
        target[PTC_ENABLED_ENV_VAR] = "true"
    if not target.get(PTC_STORE_ENABLED_ENV_VAR, "").strip():
        target[PTC_STORE_ENABLED_ENV_VAR] = "true"
    return True


def is_ptc_permission_satisfied(config: Mapping[str, Any] | None = None) -> bool:
    """Return whether the current permission profile satisfies PTC's P0 gate."""
    if not PTC_REQUIRES_FULL_ACCESS_ENFORCED:
        return True
    root = _resolve_root_config(config)
    return permission_profile(root.get("permissions")) == "full_access"


__all__ = [
    "PTC_DEFAULT_ENABLED",
    "PTC_ENABLED_ENV_VAR",
    "PTC_REQUIRES_FULL_ACCESS_ENFORCED",
    "PTC_STORE_ENABLED_ENV_VAR",
    "apply_ptc_bundle_marker",
    "is_ptc_enabled",
    "is_ptc_permission_satisfied",
    "is_ptc_store_enabled",
]
