# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared extension install configuration for every local runtime.

Gateway and AgentServer read the same install root, the same report path and
the same timing values, so both processes observe one installation truth.
Gateway code imports this module only; it never imports
``jiuwenswarm.extensions_v2``.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jiuwenswarm.common import paths as _paths
from jiuwenswarm.common.paths import get_extension_data_dir, get_extension_pkgs_dir

logger = logging.getLogger(__name__)

DEFAULT_EXAMPLES_DIR = "examples"
INSTALL_DIR_ENV = "EXTENSION_INSTALL_DIR"
STORE_DIR_ENV = "EXTENSION_STORE_DIR"
STATE_DIR_ENV = "EXTENSION_STATE_DIR"
DATA_DIR_ENV = "EXTENSION_DATA_DIR"
INSTALL_REPORT_FILENAME = "extension_install_report.yaml"


@dataclass(frozen=True, slots=True)
class InstallReportSettings:
    """Report timing values, converted from product configuration to seconds."""

    poll_interval: float = 0.5
    dependency_timeout: float = 300.0
    lock_timeout: float = 5.0


def resolve_install_dir(config: Mapping[str, Any] | None = None) -> Path:
    """Resolve ``extensions.install_dir`` to an absolute directory.

    Relative paths are anchored at the user workspace, matching the rest of
    JiuwenSwarm. The environment variable is only a fallback when the config
    has no explicit value.
    """

    return _resolve_configured_dir(
        config,
        key="install_dir",
        env_name=INSTALL_DIR_ENV,
        default=str(get_extension_pkgs_dir()),
    )


def get_builtin_package_dirs(config: Mapping[str, Any] | None = None) -> tuple[Path, Path | None]:
    """Resolve the shipped directory (source folders or ZIPs) and an optional ZIP-only directory."""
    source = config if config is not None else _read_config()
    package_root = _paths.find_package_root()
    if package_root is None:
        raise RuntimeError("package root not found")
    shipped = (package_root / "resources" / "builtin_extension_pks").resolve()
    if not (_configured_value(source, "builtin_dir") or os.getenv("EXTENSION_BUILTIN_DIR", "").strip()):
        return shipped, None
    extra = _resolve_configured_dir(source, key="builtin_dir", env_name="EXTENSION_BUILTIN_DIR", default="")
    return shipped, None if extra == shipped else extra


def builtin_exclusions(config: Mapping[str, Any] | None = None) -> frozenset[str]:
    """Exclude only top-level packages shipped by JiuwenSwarm."""
    source = config if config is not None else _read_config()
    raw = _configured_value(source, "builtin_exclude") or os.getenv("EXTENSION_BUILTIN_EXCLUDE", "")
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def resolve_store_dir(config: Mapping[str, Any] | None = None) -> Path:
    """Resolve ``extensions.store_dir`` to an absolute directory."""
    return _resolve_configured_dir(
        config,
        key="store_dir",
        env_name=STORE_DIR_ENV,
        default=str(get_extension_data_dir() / "store"),
    )


def resolve_state_dir(config: Mapping[str, Any] | None = None) -> Path:
    """Resolve ``extensions.state_dir`` to an absolute directory."""
    return _resolve_configured_dir(
        config,
        key="state_dir",
        env_name=STATE_DIR_ENV,
        default=str(get_extension_data_dir() / "state"),
    )


def resolve_extension_data_dir(config: Mapping[str, Any] | None = None) -> Path:
    """Resolve ``extensions.data_dir`` to an absolute directory."""
    return _resolve_configured_dir(
        config,
        key="data_dir",
        env_name=DATA_DIR_ENV,
        default=str(get_extension_data_dir()),
    )


def resolve_install_report_path(config: Mapping[str, Any] | None = None) -> Path:
    """Return the shared installation report path used by every runtime."""
    return resolve_extension_data_dir(config) / INSTALL_REPORT_FILENAME


def resolve_install_report_settings(config: Mapping[str, Any] | None = None) -> InstallReportSettings:
    """Read and validate ``extensions.install_report`` timing values."""
    source = config if config is not None else _read_config()
    extensions = source.get("extensions", {})
    if not isinstance(extensions, Mapping):
        raise ValueError("extensions must be a mapping")
    report = extensions.get("install_report", {})
    if not isinstance(report, Mapping):
        raise ValueError("extensions.install_report must be a mapping")

    def number(key: str, default: float) -> float:
        value = report.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"extensions.install_report.{key} must be a positive finite number")
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"extensions.install_report.{key} must be a positive finite number")
        return float(value)

    return InstallReportSettings(
        number("poll_interval_ms", 500) / 1000,
        number("dependency_timeout_seconds", 300),
        number("lock_timeout_seconds", 5),
    )


def _resolve_configured_dir(
    config: Mapping[str, Any] | None,
    *,
    key: str,
    env_name: str,
    default: str,
) -> Path:
    source = config if config is not None else _read_config()
    raw = _configured_value(source, key)
    if not raw:
        raw = os.getenv(env_name, "").strip() or default

    path = Path(raw).expanduser()
    if not path.is_absolute():
        # 经模块对象限定调用（call-time 查找），测试可对 paths.get_user_workspace_dir
        # 打桩隔离工作区
        path = _paths.get_user_workspace_dir() / path
    return path.resolve()


def _read_config() -> Mapping[str, Any]:
    try:
        # The launchers and Python Web do not need the agent's Symphony runtime.
        from jiuwenswarm.common.config import get_config_without_symphony

        value = get_config_without_symphony()
    except Exception:  # noqa: BLE001 - a broken config only disables the feature
        logger.warning(
            "[Extensions] cannot read the configuration; falling back to environment and default directories",
            exc_info=True,
        )
        return {}
    return value if isinstance(value, Mapping) else {}


def _configured_value(config: Mapping[str, Any], key: str) -> str:
    extensions = config.get("extensions")
    if not isinstance(extensions, Mapping):
        return ""
    value = extensions.get(key)
    return value.strip() if isinstance(value, str) else ""
