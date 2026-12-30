"""Locate document files for the connected Local Memory installation."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any


def local_document_binding(config: dict[str, Any]) -> tuple[Path, str]:
    """Read the Local configuration and authenticate the installed host's identity.

    The service must be reloaded after changing its document root. Relative roots
    cannot be resolved reliably from the Swarm process and are rejected.
    """
    from jiuwen_memory.api import ValidationError
    from jiuwen_memory_entry.core.config_loader import load_layer
    from jiuwen_memory_entry.local.discovery import live_discovery

    from jiuwenswarm.common.memory_config import bundled_memory_enabled
    from jiuwenswarm.server.runtime.memory_local_service import resolve_local_memory_home

    from .jiuwen_rail_builder import get_jiuwen_builtin_config, local_memory_install_id
    from .local_connection import local_installation_client

    if not bundled_memory_enabled():
        raise ValueError("The bundled memory plugin is disabled")
    options = get_jiuwen_builtin_config(config)
    install_id = local_memory_install_id(options)
    home = resolve_local_memory_home(options)
    try:
        settings = load_layer(str(home.service_config)).get("memory_api", {})
        stores = settings.get("markdown_store", {}) if isinstance(settings, Mapping) else {}
        store = stores.get("default", {}) if isinstance(stores, Mapping) else {}
        params = store.get("params", {}) if isinstance(store, Mapping) else {}
        root_value = params.get("root") if isinstance(params, Mapping) else None
    except ValidationError as exc:
        raise ValueError("Invalid Local Memory service configuration; check service.yaml") from exc
    if not isinstance(store, Mapping) or store.get("target") != "local":
        raise ValueError("Local Memory requires a configured local markdown document root")
    if not isinstance(root_value, str) or not root_value.strip():
        raise ValueError("Local Memory requires a configured local markdown document root")
    root = Path(root_value).expanduser()
    if not root.is_absolute():
        raise ValueError("Set an absolute Local Memory document root and reload the service")
    instance = live_discovery(home)
    if instance is None:
        raise ValueError("Local Memory service is not running")
    binding = local_installation_client(home, install_id, instance)
    if binding is None:
        raise ValueError("Connect Swarm to Local Memory before managing its documents")
    client, connector_id = binding
    status = client.status()
    if status.get("connector_id") != connector_id or status.get("instance_nonce") != instance.instance_nonce:
        raise ValueError("Connect Swarm to Local Memory before managing its documents")
    if not status.get("collective_document"):
        raise ValueError("The connected Local Memory service does not support document scenes")
    actor = status.get("actor") or {}
    agent = str(actor.get("agent") or options.get("agent_id") or "main_agent")
    return root.resolve(), agent
