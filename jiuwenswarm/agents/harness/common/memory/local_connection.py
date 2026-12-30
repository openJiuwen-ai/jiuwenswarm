# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Prepare the personal Local connection without replacing user configuration."""

import logging
from collections.abc import Mapping
from inspect import Parameter, signature
from pathlib import Path
from threading import RLock
from typing import Any

from jiuwenswarm.common.config import update_config

logger = logging.getLogger(__name__)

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


def _supported_connect_options(connect: Any, **options: Any) -> dict[str, Any]:
    """Drop connect() keywords the installed JiuwenMemory version does not accept.

    The shipped wheel can be installed next to an older JiuwenMemory than this
    code was written for: a release pins a commit that predates ``repair_token``,
    and one unknown keyword then aborts plugin mount for every session. Degrade to
    the accepted keyword set instead; the credential check after connecting still
    decides whether the Local service is usable.
    """
    try:
        parameters = signature(connect).parameters
    except (TypeError, ValueError):
        return options
    if any(parameter.kind is Parameter.VAR_KEYWORD for parameter in parameters.values()):
        return options
    supported = {name: value for name, value in options.items() if name in parameters}
    if len(supported) != len(options):
        dropped = ", ".join(sorted(set(options) - set(supported)))
        logger.debug("JiuwenMemory connect() does not accept %s; falling back to defaults", dropped)
    return supported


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
                options = _supported_connect_options(connect, write_host_config=False, repair_token=True)
                result = connect(
                    home, "jiuwenswarm", project=settings.get("project") or None,
                    confirm=lambda _prompt: True, **options,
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
            "home": str(home.root),
        }
        _persist_connection(connection)
        return connection


def sync_local_memory_default_model(host_config: dict[str, Any], install_id: str, *, home: Any = None) -> None:
    """Publish host defaults through the authenticated Local service API."""
    from jiuwen_memory_entry.local.client import ServiceClient
    from jiuwen_memory_entry.local.discovery import ensure_service
    from jiuwenswarm.server.runtime.managed_memory_http import _default_model_settings

    changes = _default_model_settings(host_config)
    if not changes:
        return
    settings = host_config.get("memory", {}).get("builtin", {}).get("jiuwen", {})
    home = home or _resolve_local_home(settings)
    token = (home.installs_dir / install_id / "token").read_text(encoding="utf-8").strip()
    ServiceClient(ensure_service(home), token).update_model_defaults(changes)
