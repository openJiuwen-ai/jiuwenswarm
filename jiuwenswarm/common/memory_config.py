# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Pure memory configuration readers shared by routing and assembly."""
import os
from typing import Any, Literal
from urllib.parse import urlsplit

from jiuwenswarm.common.edition import is_enterprise


def external_memory_enabled() -> bool:
    """Opt the bundled Work/Code plugin into a deployment-managed HTTP service."""
    return os.getenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", "").strip().lower() == "true"


def uses_personal_memory_service() -> bool:
    """Local and the built-in listener each serve a single personal identity."""
    return not external_memory_enabled() and not is_enterprise()


def bundled_memory_enabled() -> bool:
    """Read the application-wide switch for the bundled memory extension."""
    from jiuwenswarm.common.config import get_config_raw

    config = get_config_raw() or {}
    return config.get("memory", {}).get("plugin", {}).get("enabled", True) is True


def save_bundled_memory_enabled(enabled: bool) -> None:
    from jiuwenswarm.common.config import update_config

    def mutate(config):
        config.setdefault("memory", {}).setdefault("plugin", {})["enabled"] = enabled
        return config

    update_config(mutate)


def team_memory_route(
    config: dict[str, Any], mode: str,
) -> Literal["native", "personal", "external", "disabled"]:
    """Select a Team backend once, keeping an unavailable Jiuwen service off native memory."""
    from agent_gateway.common.mode_matrix import deprecate_mode, is_team_mode

    normalized = deprecate_mode(mode) or ""
    if is_enterprise() and normalized.startswith("team.work."):
        return "external" if external_memory_enabled() else "disabled"
    if not is_team_mode(normalized) or normalized.startswith("team.design"):
        return "native"
    if get_builtin_memory_provider(config) != "jiuwen":
        return "native"
    # The personal Bearer endpoint has no collective membership authority.
    return "personal" if uses_personal_memory_service() else "disabled"


def _valid_memory_url(url: str) -> bool:
    if not url or any(char.isspace() for char in url):
        return False
    try:
        endpoint = urlsplit(url)
        if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.port == 0:
            return False
    except ValueError:
        return False
    return endpoint.username is None and not endpoint.query and not endpoint.fragment


def external_memory_url() -> str | None:
    """Read the deployment endpoint without accepting credentials in the URL."""
    url = os.getenv("JIUWEN_MEMORY_BASE_URL", "").strip().rstrip("/")
    return url if _valid_memory_url(url) else None


def external_memory_connection(key: str) -> tuple[str, str] | None:
    """Validate the deployment URL and the Bearer credential for external HTTP."""
    url = external_memory_url()
    if not url or not key or " " in key:
        return None
    if not key.isascii() or not key.isprintable():
        return None
    return url, key


def get_builtin_memory_provider(config: dict[str, Any] | None) -> str:
    """Read the provider without loading configuration or importing assembly code."""
    memory = (config or {}).get("memory", {}) if isinstance(config, dict) else {}
    builtin = memory.get("builtin", {}) if isinstance(memory, dict) else {}
    provider = builtin.get("provider") if isinstance(builtin, dict) else None
    return str(provider or "").strip()


def is_memory_portal_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return whether the Portal UI is enabled, independently of memory operations."""
    if config is None:
        from jiuwenswarm.common.config import get_config

        config = get_config()
    memory = (config or {}).get("memory", {})
    builtin = memory.get("builtin", {}) if isinstance(memory, dict) else {}
    jiuwen = builtin.get("jiuwen", {}) if isinstance(builtin, dict) else {}
    portal = jiuwen.get("portal", {}) if isinstance(jiuwen, dict) else {}
    value = portal.get("enabled", False) if isinstance(portal, dict) else False
    return value is True or value == "true"
