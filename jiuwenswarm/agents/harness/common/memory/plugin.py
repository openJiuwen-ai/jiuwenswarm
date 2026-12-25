"""Host-side composition and lifecycle for the bundled memory plugin."""

import os
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from agent_gateway.common.mode_matrix import resolve_request_mode

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    LOCAL_MEMORY_DEPENDENCY_ERROR,
    _build_security_provider,
    get_jiuwen_memory_scope,
    get_jiuwen_builtin_config,
    resolve_jiuwen_memory_mode,
    supports_local_memory,
)
from jiuwenswarm.common.config import _merge_config_dict, get_config
from jiuwenswarm.common.memory_config import (
    external_memory_connection,
    external_memory_enabled,
    team_memory_route,
    uses_personal_memory_service,
)
from jiuwenswarm.common.team_memory_binding import supports_team_memory_binding, uses_jiuwen_team_memory
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.runtime.request import resolve_agent_request_mode

MEMORY_PLUGIN_ID = "agent-memory-plugin"

# Same contract as the AgentGroup shelf marker: the bundled package is seeded
# once per home; an explicit uninstall is recorded so later starts respect it
# instead of silently reinstalling the plugin.


def memory_plugin_builtin_seeded() -> bool:
    """Whether the bundled memory plugin was already seeded in this home."""
    from jiuwenswarm.server.runtime.extension_package_manager import (
        builtin_package_seeded,
        _PLUGIN_PACKAGE_KIND,
    )

    return builtin_package_seeded(_PLUGIN_PACKAGE_KIND, MEMORY_PLUGIN_ID)


def _mark_memory_plugin_seeded() -> None:
    from jiuwenswarm.server.runtime.extension_package_manager import (
        mark_builtin_package_seeded,
        _PLUGIN_PACKAGE_KIND,
    )

    mark_builtin_package_seeded(_PLUGIN_PACKAGE_KIND, MEMORY_PLUGIN_ID)


def ensure_memory_plugin_installed() -> None:
    from jiuwenswarm.server.runtime import extension_package_manager as packages

    if memory_plugin_builtin_seeded():
        return
    if packages.plugin_package_exists(MEMORY_PLUGIN_ID):
        _mark_memory_plugin_seeded()
        return
    root = packages.get_equipment_resources_plugin_packages_dir()
    if root is not None and (root / MEMORY_PLUGIN_ID / "manifest.json").is_file():
        packages.install_plugin_package({"id": MEMORY_PLUGIN_ID})
        _mark_memory_plugin_seeded()


@dataclass(frozen=True)
class HostMemoryContext:
    agent_name: str | None
    project_dir: str | None
    security_provider_factory: Callable[[], Any]
    sdk_media_globals: Callable[[dict[str, Any]], dict[str, Any]]
    team_project: str = ""
    team_binding: Mapping[str, str] | None = None
    team_enabled: Callable[[], bool] | None = None
    team_agent: str = ""
    unified_memory_prompt: bool = False


def host_memory_context(
    config: dict[str, Any], *, agent_name: str | None, project_dir: str | None,
    sdk_media_globals: Callable[[dict[str, Any]], dict[str, Any]],
    unified_memory_prompt: bool = False,
) -> HostMemoryContext:
    scope = get_jiuwen_memory_scope(config)
    return HostMemoryContext(
        agent_name, project_dir, lambda: _build_security_provider(scope["org"], scope["user"]),
        sdk_media_globals,
        unified_memory_prompt=unified_memory_prompt,
    )


def supported_memory_session(params: dict[str, Any]) -> bool:
    mode = resolve_request_mode(params, resolve_agent_request_mode)
    return (
        mode.manager_mode in {"agent", "code"}
        and not mode.is_team
        and not params.get("team")
        and params.get("sub_mode") != "team"
        and params.get("submode") != "team"
    )


def supported_team_memory_session(params: dict[str, Any]) -> bool:
    mode = resolve_request_mode(params, resolve_agent_request_mode)
    return supports_team_memory_binding(mode.canonical_mode) and uses_jiuwen_team_memory(
        get_config(), mode.canonical_mode,
    )


def team_memory_plugin_enabled(session_id: str, config: dict[str, Any], mode: str = "") -> bool:
    from jiuwenswarm.server.runtime.extension_package_manager import is_plugin_allowed
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_equipment

    if not uses_personal_memory_service() and team_memory_route(config, mode) != "external":
        return False
    if not is_plugin_allowed(MEMORY_PLUGIN_ID):
        return False
    saved = get_session_equipment(session_id, cache_bust=True)
    if "plugin_names" in saved:
        return MEMORY_PLUGIN_ID in saved["plugin_names"]
    return (config.get("memory", {}).get("plugin", {}).get("default_enabled", True) is True)


def persist_team_memory_selection(session_id: str, params: dict[str, Any]) -> None:
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_equipment, save_session_equipment

    if "plugin_names" not in params or not supported_team_memory_session(params):
        return
    names = params["plugin_names"]
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("plugin_names must be a list of strings")
    saved = get_session_equipment(session_id, cache_bust=True)
    enabled = MEMORY_PLUGIN_ID in names
    previous = saved.get("plugin_names", [])
    if "plugin_names" in saved and enabled == (MEMORY_PLUGIN_ID in previous):
        return
    selected = [name for name in previous if name != MEMORY_PLUGIN_ID]
    if enabled:
        selected.append(MEMORY_PLUGIN_ID)
    save_session_equipment(
        session_id,
        agent_template_name=saved.get("agent_template_name", ""),
        plugin_names=selected,
        mcp=saved.get("mcp"),
    )


def default_memory_plugins(
    session_id: str | None, params: dict[str, Any], mounted: list[str],
    *, saved_equipment: dict[str, Any] | None = None,
) -> list[str]:
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_equipment

    if not session_id or not supported_memory_session(params):
        return mounted
    saved = get_session_equipment(session_id) if saved_equipment is None else saved_equipment
    if "plugin_names" in saved:
        names = saved["plugin_names"]
        if isinstance(names, list) and MEMORY_PLUGIN_ID in names:
            from jiuwenswarm.server.runtime.extension_package_manager import is_plugin_allowed

            # A saved selection can outlive an explicit uninstall. Do not hand
            # an unavailable package to the equipment mount path.
            if not is_plugin_allowed(MEMORY_PLUGIN_ID):
                return [name for name in names if name != MEMORY_PLUGIN_ID]
        return names
    if memory_plugin_selected_by_default(params):
        return [*mounted, MEMORY_PLUGIN_ID] if MEMORY_PLUGIN_ID not in mounted else mounted
    return [name for name in mounted if name != MEMORY_PLUGIN_ID]


def external_memory_options(host_config: Mapping[str, Any]) -> dict[str, Any] | None:
    """Bind one deployment-controlled HTTP connection to the current principal."""
    connection = external_memory_connection(os.getenv("JIUWEN_MEMORY_API_KEY", "").strip())
    if connection is None:
        return None
    url, key = connection
    if is_enterprise():
        from jiuwenswarm.enterprise.tenant.memory import tenant_memory_options

        # The deployment key is read only when the transport is assembled.
        return tenant_memory_options(url)
    settings = get_jiuwen_builtin_config(mutable_config(host_config))
    org = str(settings.get("identity_org") or "local")
    user = str(settings.get("identity_user") or "developer")
    return {
        "mode": "http", "base_url": url, "api_key": key,
        "identity_org": org, "identity_user": user,
        "scope_id": org, "user_id": user, "agent_id": str(settings.get("agent_id") or "main_agent"),
    }


def memory_plugin_default_enabled() -> bool:
    host = get_config()
    if host.get("memory", {}).get("plugin", {}).get("default_enabled", True) is not True:
        return False
    if external_memory_enabled():
        return external_memory_options(host) is not None
    return uses_personal_memory_service()


def memory_plugin_selected_by_default(params: dict[str, Any]) -> bool:
    from jiuwenswarm.server.runtime.extension_package_manager import is_plugin_allowed

    supported = supported_memory_session(params)
    if not supported:
        mode = resolve_request_mode(params, resolve_agent_request_mode).canonical_mode
        supported = team_memory_route(get_config(), mode) in {"personal", "external"}
    return supported and memory_plugin_default_enabled() and is_plugin_allowed(MEMORY_PLUGIN_ID)


class ExternalMemoryUnavailable(ValueError):
    """The current principal has no usable external HTTP memory connection."""


def resolve_memory_plugin_options(
    host_config: Mapping[str, Any], package_config: Mapping[str, Any], overrides: Mapping[str, Any],
    *, session_id: str = "",
) -> dict[str, Any]:
    """Resolve the live listener for both shipped and previously installed Rails."""
    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    if external_memory_enabled():
        options = external_memory_options(host_config)
        if options is None:
            raise ExternalMemoryUnavailable("No valid external HTTP memory configuration")
        if options.get("space") and session_id:
            options["session_id"] = session_id
        return options
    if not uses_personal_memory_service():
        raise ValueError("Built-in memory HTTP is unavailable in multi-tenant deployments")
    settings = merge_memory_plugin_config(host_config, package_config, overrides)
    routing = {
        name: settings[name] for name in ("user_id", "scope_id", "agent_id", "session_id", "session_end_extract")
        if name in settings
    }
    if plugin_uses_local_memory(settings):
        if not supports_local_memory():
            raise ValueError(LOCAL_MEMORY_DEPENDENCY_ERROR)
        from .local_connection import ensure_local_memory_connection

        return {**routing, **ensure_local_memory_connection(host_config, settings)}
    return {**routing, "mode": "http", **managed_memory_http.connection_options()}


def plugin_uses_local_memory(settings: Mapping[str, Any]) -> bool:
    """Local settings are inactive while the bundled plugin uses HTTP 0.2.2."""
    return resolve_jiuwen_memory_mode(settings) == "local"


def memory_http_server_options(
    host_config: Mapping[str, Any], package_config: Mapping[str, Any], overrides: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep legacy model configuration for the server, not client transport settings."""
    options = merge_memory_plugin_config(host_config, package_config, overrides)
    keys = ("sdk", "identity_org", "user_id", "agent_id", "session_id")
    return {name: options[name] for name in keys if name in options}


def merge_memory_plugin_config(
    host_config: Mapping[str, Any], package_config: Mapping[str, Any], overrides: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge package defaults, host settings, and plugin overrides in that order."""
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
