# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mount the bundled Work/Code memory plugin on the stable host."""

import logging
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from importlib import util as importlib_util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    get_jiuwen_builtin_config,
)
from jiuwenswarm.common.config import _merge_config_dict
from jiuwenswarm.edition import is_enterprise

logger = logging.getLogger(__name__)
MEMORY_PLUGIN_ID = "agent-memory-plugin"


def bundled_memory_plugin_dir() -> Path | None:
    """Directory of the memory plugin package shipped with this distribution."""
    from jiuwenswarm.server.runtime.extension_package_manager import (
        get_equipment_resources_plugin_packages_dir,
    )

    root = get_equipment_resources_plugin_packages_dir()
    if root is None:
        return None
    package_dir = root / MEMORY_PLUGIN_ID
    return package_dir if (package_dir / "manifest.json").is_file() else None


def load_memory_rail_factory() -> type:
    """Load ``MemoryRailFactory`` from the shipped plugin package."""
    package_dir = bundled_memory_plugin_dir()
    if package_dir is None:
        raise RuntimeError("agent-memory-plugin package is not present in resources")
    rail_file = package_dir / "rails" / "memory_rail.py"
    module_name = "jiuwenswarm_bundled_memory_plugin_rail"
    spec = importlib_util.spec_from_file_location(module_name, rail_file)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load memory rail factory from {rail_file}")
    module = importlib_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    factory = getattr(module, "MemoryRailFactory", None)
    if factory is None:
        raise RuntimeError("memory rail factory class not found in plugin package")
    return factory


@dataclass(frozen=True)
class HostMemoryContext:
    """Host-bound state the plugin rail needs at mount time."""

    project_dir: str | None
    connection: Mapping[str, str] = field(repr=False)


def supported_memory_session(params: object, *, default_mode: str = "") -> bool:
    """Work / Code（单人）主智能体回合才由记忆插件接管。

    dev-stable 的 mode 沿适配器透传字符串（``agent`` / ``code`` 及其子模式），
    team 相关子模式一律不算。
    """
    if not isinstance(params, dict):
        return False
    mode = str(params.get("mode", default_mode) or "").strip().lower()
    return (
        mode.split(".")[0] in {"agent", "code"}
        and "team" not in mode.split(".")
        and not params.get("team")
        and params.get("sub_mode") != "team"
        and params.get("submode") != "team"
    )


def memory_plugin_default_enabled(config: Mapping[str, Any]) -> bool:
    settings = config.get("memory", {}).get("plugin", {})
    return not is_enterprise() and settings.get("default_enabled", True) is True


def resolve_memory_plugin_options(
    host_config: Mapping[str, Any], package_config: Mapping[str, Any], overrides: Mapping[str, Any],
    *, connection: Mapping[str, str],
) -> dict[str, Any]:
    """Use the transport issued under the listener owner lock for this mount."""

    if is_enterprise():
        raise ValueError("Built-in memory HTTP is unavailable in multi-tenant deployments")
    settings = _merge_memory_plugin_config(host_config, package_config, overrides)
    routing = {
        name: settings[name] for name in ("user_id", "scope_id", "agent_id", "session_id", "session_end_extract")
        if name in settings
    }
    return {**routing, "mode": "http", **connection}


def memory_http_server_options(
    host_config: Mapping[str, Any], package_config: Mapping[str, Any], overrides: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep legacy model configuration for the server, not client transport settings."""
    options = _merge_memory_plugin_config(host_config, package_config, overrides)
    return {name: options[name] for name in ("sdk", "identity_org", "identity_user") if name in options}


def _merge_memory_plugin_config(
    host_config: Mapping[str, Any], package_config: Mapping[str, Any], overrides: Mapping[str, Any],
) -> dict[str, Any]:
    options = mutable_config(package_config)
    _merge_config_dict(options, get_jiuwen_builtin_config(mutable_config(host_config)))
    _merge_config_dict(options, mutable_config(overrides))
    return options


def mutable_config(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: mutable_config(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [mutable_config(item) for item in value]
    return deepcopy(value)


@dataclass
class _PluginRuntimeHandle:
    """The factory receives the host context and returns one session-owned rail."""

    profile: str
    host_config: Mapping[str, Any]
    package_config: Mapping[str, Any]
    options: Mapping[str, Any]
    host_context: HostMemoryContext

    def require(self, name: str) -> HostMemoryContext:
        if name != "memory_context":
            raise ValueError(f"unsupported memory plugin service {name!r}")
        return self.host_context

    @staticmethod
    def register_resource(rail: Any) -> Any:
        # The direct mount transfers ownership to the adapter that registers it.
        return rail


def mount_bundled_memory_rail(
    config: dict[str, Any],
    *,
    profile: str,
    host_context: HostMemoryContext,
    options: Mapping[str, Any] | None = None,
) -> Any | None:
    """Build a fresh rail whose lifetime belongs to its session adapter."""
    try:
        factory = load_memory_rail_factory()
        runtime = _PluginRuntimeHandle(profile, config, {}, options or {}, host_context)
        runtime.options = factory.prepare_plugin_context(runtime)
        context = SimpleNamespace(extras={"plugin_runtime": runtime})
        return factory.from_plugin_context(params={}, context=context)
    except Exception as exc:  # noqa: BLE001 - an optional plugin must not abort the turn
        logger.warning("[MemoryPlugin] bundled rail mount failed (%s)", type(exc).__name__)
        return None
