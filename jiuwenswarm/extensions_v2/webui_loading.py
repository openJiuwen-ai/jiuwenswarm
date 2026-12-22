# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web-side startup adapter for the prepared system plugin selection."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from agent_gateway.common.extension_packages import STATE_VERSION, builtin_ids, builtin_members
from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.manifest import load_manifest
from openjiuwen.core.extension.schema.manifest import Manifest

from jiuwenswarm.common.extension_config import resolve_extension_data_dir, resolve_install_dir
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI

logger = logging.getLogger(__name__)


def webui_roots(data: dict[str, Any], install_dir: Path) -> list[tuple[Path, Manifest]]:
    """Read only roots accepted into the current installation snapshot."""
    reserved = builtin_ids(data)
    roots = [
        install_dir / item["package_id"] / item["version"] for item in data.get("packages", ())
        if item.get("domain") == DOMAIN_WEBUI and item["package_id"] not in reserved
    ]
    roots.extend(root for root, item in builtin_members(data) if item["domain"] == DOMAIN_WEBUI)
    selected = []
    for root in roots:
        try:
            selected.append((root, load_manifest(root, require_domain=True)))
        except ExtensionFailure:
            logger.warning("Cannot read WebUI package %s", root, exc_info=True)
    return selected


async def publish_webui_packages(data: dict[str, Any]) -> None:
    """Publish a fresh selection, including an empty release after the last removal."""
    from jiuwenswarm.extensions_v2.management.containers import load_webui_installed

    install_dir = resolve_install_dir()
    # Prepared workspaces resolve the current snapshot inside the publication lifecycle.
    roots = None
    if data.get("schema_version") != STATE_VERSION:
        roots = await asyncio.to_thread(webui_roots, data, install_dir)
    await load_webui_installed(install_dir, roots, set(), recovery_dir=resolve_extension_data_dir())
