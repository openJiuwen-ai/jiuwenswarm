# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Prepare the personal Local connection without replacing user configuration."""

from collections.abc import Mapping
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any

from jiuwenswarm.common.config import update_config

if TYPE_CHECKING:
    from jiuwen_memory_entry.local.client import ServiceClient
    from jiuwen_memory_entry.local.discovery import Discovery
    from jiuwen_memory_entry.local.home import MemoryHome

_CONNECT_LOCK = RLock()
_CONNECT_HINT = "run jiuwen-memory connect jiuwenswarm"
_CONSENT_ERROR = (
    "Local memory needs managed: true to create or repair an installation, plus a valid installation ID; "
    + _CONNECT_HINT
)


class LocalMemoryConnectionError(ValueError):
    """A connection diagnostic safe to display without exposing credentials."""


def _persist_connection(connection: dict[str, str]) -> None:
    def mutate(config: dict[str, Any]) -> dict[str, Any] | None:
        settings = config.setdefault("memory", {}).setdefault("builtin", {}).setdefault("jiuwen", {})
        if all(settings.get(key) == value for key, value in connection.items()):
            return None
        settings.update(connection)
        return config

    update_config(mutate)


def _initialize_local_memory_service_home(home: Any, *, managed: bool = False) -> None:
    """Render a fresh service with a lexical index requiring no vector backend."""
    import yaml

    from jiuwen_memory_entry.local.home import ModelSettings, _write_private, init_home

    init_home(
        home, document_root=home.root / ("documents" if managed else "memory"),
        model=ModelSettings(use_hashing_embedder=True),
        swarm_managed=managed,
    )
    settings = yaml.safe_load(home.service_config.read_text(encoding="utf-8"))
    memory_api = settings["memory_api"]
    memory_api["globals"]["vector_enabled"] = False
    # The SQLite index injects its embedder independently of vector_enabled.
    memory_api["shadow_index"]["default"]["params"].pop("embedder", None)
    _write_private(home.service_config, yaml.safe_dump(settings, sort_keys=False, allow_unicode=True))


def _resolve_local_home(settings: Mapping[str, Any]) -> Any:
    from jiuwen_memory_entry.local.home import MemoryHome, resolve_home

    path = settings.get("home")
    return MemoryHome(Path(path).expanduser().resolve()) if path else resolve_home()


def ensure_local_memory_connection(
    host_config: Mapping[str, Any], settings: Mapping[str, Any],
    *, home: Any = None,
) -> dict[str, str]:
    """Validate or connect Local memory and persist its connection fields.

    Call from a worker thread after the memory feature has been enabled. That
    activation authorizes creating a managed Swarm installation and capture grant.
    Service failures propagate; they must not be mistaken for invalid credentials.
    """
    from jiuwen_memory_entry.local.install import (
        connect,
        select_install,
        swarm_installation_credentials_valid,
    )
    from jiuwen_memory_entry.local.locks import file_lock

    home = home or _resolve_local_home(settings)
    raw_id = settings.get("install_id")
    install_id = raw_id.strip() if isinstance(raw_id, str) else ""
    if install_id in {".", ".."} or any(char in install_id for char in "/\\"):
        raise LocalMemoryConnectionError("Invalid Local memory installation ID; " + _CONNECT_HINT)
    host_settings = host_config.get("memory", {}).get("builtin", {}).get("jiuwen", {})
    consent = host_settings.get("managed") is True
    with _CONNECT_LOCK:
        valid = bool(install_id and home.service_config.is_file()
                     and swarm_installation_credentials_valid(home, install_id))
        if not valid:
            if not consent:
                raise LocalMemoryConnectionError(_CONSENT_ERROR)
            # Keep the lock outside the home: even an empty subdirectory is data
            # for the initialization guard, including files left by older versions.
            home.root.parent.mkdir(parents=True, exist_ok=True)
            with file_lock(home.root.parent / f".{home.root.name}.swarm-connect.lock", timeout=120.0):
                if not home.service_config.is_file():
                    if home.root.exists() and (not home.root.is_dir() or any(home.root.iterdir())):
                        raise LocalMemoryConnectionError(
                            "Local memory directory is not empty but service.yaml is missing; "
                            "restore service.yaml or choose an empty JIUWEN_MEMORY_HOME. "
                            "Existing data was preserved."
                        )
                    _initialize_local_memory_service_home(home, managed=True)
                result = connect(
                    home, "jiuwenswarm", project=settings.get("project") or None,
                    confirm=lambda _prompt: True, write_host_config=False, repair_token=True,
                )
                if result.state != "complete":
                    raise LocalMemoryConnectionError("Local memory connection did not complete; " + _CONNECT_HINT)
                install_id = result.install_id
                if not swarm_installation_credentials_valid(home, install_id):
                    raise LocalMemoryConnectionError(
                        "Local memory credentials are invalid after connection; " + _CONNECT_HINT
                    )
        install = select_install(home, "jiuwenswarm", install_id=install_id)
        if install is None:
            raise LocalMemoryConnectionError("Local memory installation is unavailable; " + _CONNECT_HINT)
        connection = {
            "connection": "local", "install_id": install_id,
            "project": str(settings.get("project") or install.project),
        }
        # A resolved workspace or environment default is only valid for this run.
        if host_settings.get("home"):
            connection["home"] = str(home.root)
        _persist_connection(connection)
        return {**connection, "home": str(home.root)}


def local_installation_client(
    home: "MemoryHome", install_id: str, instance: "Discovery",
) -> tuple["ServiceClient", str] | None:
    """Bind an existing Swarm installation to a live instance without starting or repairing it."""
    from jiuwen_memory_entry.local.client import ServiceClient
    from jiuwen_memory_entry.local.install import select_install

    if not install_id or install_id in {".", ".."}:
        return None
    if Path(install_id).name != install_id or "\\" in install_id:
        return None
    install = select_install(home, "jiuwenswarm", install_id=install_id)
    if install is None or install.state != "connected" or not install.connector_id:
        return None
    token = (home.installs_dir / install_id / "token").read_text(encoding="utf-8").strip()
    if not token:
        return None
    return ServiceClient(instance, token), install.connector_id


def sync_local_memory_default_model(
    host_config: dict[str, Any], install_id: str, *, home: Any = None, live_only: bool = False,
) -> None:
    """Publish host defaults without restarting a stopped service during background updates."""
    from jiuwen_memory_entry.local.client import ServiceClient
    from jiuwen_memory_entry.local.discovery import ensure_service
    from jiuwenswarm.server.runtime.managed_memory_http import _default_model_settings
    from jiuwenswarm.server.runtime.managed_memory_models import host_media_defaults

    changes = _default_model_settings(host_config)
    media = host_media_defaults(host_config)
    if not changes and not media:
        return
    settings = host_config.get("memory", {}).get("builtin", {}).get("jiuwen", {})
    home = home or _resolve_local_home(settings)
    if live_only:
        from jiuwen_memory_entry.local.discovery import live_discovery

        instance = live_discovery(home)
        if instance is None:
            return
        binding = local_installation_client(home, install_id, instance)
        if binding is None:
            return
        client, connector_id = binding
        if not client.authenticates_installation(connector_id):
            return
    else:
        token = (home.installs_dir / install_id / "token").read_text(encoding="utf-8").strip()
        if not token:
            return
        client = ServiceClient(ensure_service(home), token)
    if changes:
        client.update_model_defaults(changes)
    if media and callable(getattr(client, "update_media_defaults", None)):
        client.update_media_defaults(media)
