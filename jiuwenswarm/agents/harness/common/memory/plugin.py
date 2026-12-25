"""Host settings and connections shared by system and Team memory."""

import os
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from agent_gateway.common.mode_matrix import resolve_request_mode

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    LOCAL_MEMORY_DEPENDENCY_ERROR,
    get_jiuwen_builtin_config,
    resolve_jiuwen_memory_mode,
    supports_local_memory,
)
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.memory_config import (
    bundled_memory_enabled,
    external_memory_connection,
    external_memory_enabled,
    uses_personal_memory_service,
)
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.runtime.request import resolve_agent_request_mode


def supported_memory_session(params: dict[str, Any]) -> bool:
    mode = resolve_request_mode(params, resolve_agent_request_mode)
    return (
        mode.manager_mode in {"agent", "code"}
        and not mode.is_team
        and not params.get("team")
        and params.get("sub_mode") != "team"
        and params.get("submode") != "team"
    )


def session_memory_enabled(session_id: str, config: dict[str, Any]) -> bool:
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    if not bundled_memory_enabled():
        return False
    metadata = get_session_metadata(session_id, cache_bust=True, enable_writeback=False) or {}
    default = config.get("memory", {}).get("plugin", {}).get("default_enabled", True)
    return metadata.get("agent_memory_enabled", default) is True


def external_memory_options(host_config: Mapping[str, Any]) -> dict[str, str] | None:
    """Bind one deployment-controlled HTTP connection to the current principal."""
    connection = external_memory_connection(os.getenv("JIUWEN_MEMORY_API_KEY", "").strip())
    if connection is None:
        return None
    url, key = connection
    if is_enterprise():
        from jiuwenswarm.enterprise.tenant.memory import tenant_memory_options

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
    if not bundled_memory_enabled():
        return False
    host = get_config()
    if host.get("memory", {}).get("plugin", {}).get("default_enabled", True) is not True:
        return False
    if external_memory_enabled():
        return external_memory_options(host) is not None
    return uses_personal_memory_service()


async def system_memory_options(config: dict[str, Any]) -> dict[str, Any]:
    import asyncio
    from jiuwenswarm.server.runtime.memory_service import bundled_memory_service

    local = await bundled_memory_service.prepare(config)
    if local is not None:
        settings = get_jiuwen_builtin_config(config)
        routing = {
            name: settings[name] for name in ("user_id", "scope_id", "agent_id", "session_id", "session_end_extract")
            if name in settings
        }
        return {**routing, **local}
    return await asyncio.to_thread(resolve_memory_plugin_options, config)


class ExternalMemoryUnavailable(ValueError):
    """The current principal has no usable external HTTP memory connection."""


def resolve_memory_plugin_options(
    host_config: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve deployment credentials or the live personal listener."""
    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    if external_memory_enabled():
        options = external_memory_options(host_config)
        if options is None:
            raise ExternalMemoryUnavailable("No valid external HTTP memory configuration")
        return options
    if not uses_personal_memory_service():
        raise ValueError("Built-in memory HTTP is unavailable in multi-tenant deployments")
    settings = get_jiuwen_builtin_config(mutable_config(host_config))
    routing = {
        name: settings[name] for name in ("user_id", "scope_id", "agent_id", "session_id", "session_end_extract")
        if name in settings
    }
    if plugin_uses_local_memory(settings):
        if not supports_local_memory():
            raise ValueError(LOCAL_MEMORY_DEPENDENCY_ERROR)
        from .local_connection import ensure_local_memory_connection
        from jiuwenswarm.server.runtime.memory_local_service import local_memory_home

        connection = ensure_local_memory_connection(host_config, settings, home=local_memory_home(settings))
        return {**routing, **connection}
    return {**routing, "mode": "http", **managed_memory_http.connection_options()}


def plugin_uses_local_memory(settings: Mapping[str, Any]) -> bool:
    """Whether the host-selected Provider uses the independent Local service."""
    return resolve_jiuwen_memory_mode(settings) == "local"


def memory_http_server_options(
    host_config: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep legacy model configuration for the server, not client transport settings."""
    options = get_jiuwen_builtin_config(mutable_config(host_config))
    keys = ("sdk", "identity_org", "user_id", "agent_id", "session_id")
    return {name: options[name] for name in keys if name in options}


def mutable_config(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: mutable_config(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [mutable_config(item) for item in value]
    return deepcopy(value)
