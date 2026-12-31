# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Application-level switch of the built-in WebUI packages shipped with the app.

Built-in packages have no record of their own in the install state: the launcher owns
their copies. The switch a user flips on the extension page is therefore kept in the user
configuration, as the switch of the bundled memory extension is, and every selection of the
WebUI publication reads it.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import Any

#: User configuration key: the IDs of built-in WebUI packages that are switched off.
DISABLED_CONFIG_KEY = "builtin_webui_disabled"


def disabled_builtin_webui(config: Mapping[str, Any] | None = None) -> frozenset[str]:
    """Return the IDs of the built-in WebUI packages the user switched off."""
    if config is None:
        try:
            from jiuwenswarm.common.config import get_config

            config = get_config()
        except Exception:  # noqa: BLE001 - a broken config only leaves every package on
            return frozenset()
    extensions = config.get("extensions") if isinstance(config, Mapping) else None
    raw = extensions.get(DISABLED_CONFIG_KEY) if isinstance(extensions, Mapping) else None
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(item.strip() for item in raw if isinstance(item, str) and item.strip())


def builtin_webui_enabled(package_id: str, config: Mapping[str, Any] | None = None) -> bool:
    """A built-in WebUI package is on unless the user switched it off."""
    return package_id not in disabled_builtin_webui(config)


def save_builtin_webui_enabled(package_id: str, enabled: bool) -> None:
    """Remember the switch of one built-in WebUI package for every later start."""
    from jiuwenswarm.common.config import update_config

    package_id = package_id.strip()
    if not package_id:
        raise ValueError("a built-in WebUI package ID is required")

    def mutate(config: dict[str, Any]) -> dict[str, Any]:
        if config.get("extensions") is None:
            config["extensions"] = {}
        extensions = config["extensions"]
        if not isinstance(extensions, MutableMapping):
            raise ValueError("extensions must be a mapping")
        raw = extensions.get(DISABLED_CONFIG_KEY, [])
        if raw is None:
            raw = []
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise ValueError(f"extensions.{DISABLED_CONFIG_KEY} must be a list of package IDs")
        disabled = sorted({item.strip() for item in raw if item.strip()} - {package_id})
        if not enabled:
            disabled = sorted([*disabled, package_id])
        extensions[DISABLED_CONFIG_KEY] = disabled
        return config

    update_config(mutate)
