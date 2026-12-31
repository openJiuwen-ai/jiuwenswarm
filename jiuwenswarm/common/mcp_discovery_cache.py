# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Optional, profile-local MCP discovery data. Never an execution authority."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
_MAX_BYTES = 2 * 1024 * 1024
_MAX_AGE = 24 * 3600


def enabled(name: str) -> bool:
    """Only explicitly opted-in connectors are eligible."""
    names = os.environ.get("JIUWENSWARM_MCP_ON_DEMAND", "")
    return bool(name and not name.startswith("jwapp_") and name in {part.strip() for part in names.split(",")})


def signature(cfg: Any) -> str:
    """Include resolved settings but omit the per-connection runtime ID."""
    from jiuwenswarm.common.paths import get_workspace_root_dir

    settings = cfg.model_dump(exclude={"credential_resolver", "server_id"})
    payload = json.dumps([str(get_workspace_root_dir()), settings], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _path(name: str) -> Path:
    from jiuwenswarm.common.paths import get_profile_data_dir

    key = hashlib.sha256(name.encode()).hexdigest()
    return get_profile_data_dir() / "mcp_discovery" / f"{key}.json"


def read(name: str, recipe: str) -> list[dict]:
    """A miss, an old file or a partial/corrupt document means live discovery."""
    try:
        path = _path(name)
        if path.is_symlink() or path.stat().st_size > _MAX_BYTES:
            return []
        from jiuwenswarm.common.extension_cache import load

        data = load("mcp", path, lambda file: json.loads(file.read_bytes()))
        if not isinstance(data, dict) or data["recipe"] != recipe:
            return []
        if not 0 <= time.time() - data["at"] < _MAX_AGE:
            return []
        tools = data["tools"]
        if isinstance(tools, list) and all(
            isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]
            and isinstance(tool.get("description"), str) and isinstance(tool.get("parameters"), dict)
            for tool in tools
        ):
            return tools
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        pass
    return []


def _write(name: str, recipe: str, tools: list[dict]) -> None:
    from jiuwenswarm.common.config_persistence import atomic_write

    data = json.dumps({"recipe": recipe, "at": time.time(), "tools": tools}).encode()
    if len(data) <= _MAX_BYTES:
        atomic_write(_path(name), data)


async def remember(cfg: Any, manager: Any) -> None:
    """Reuse SDK discovery, including during an explicit connect or prewarm."""
    if not enabled(cfg.server_name):
        return
    try:
        from jiuwenswarm.common.edition import is_enterprise

        if is_enterprise() or (cfg.params or {}).get("host_oauth_binding"):
            return
        infos = await asyncio.wait_for(manager.get_mcp_tool_infos(server_id=cfg.server_id), timeout=2)
        allowed = cfg.allowed_tools
        tools = [
            {"name": item.name, "description": item.description or "", "parameters": item.parameters or {}}
            for item in infos if item is not None and (allowed is None or item.name in allowed)
        ]
        await asyncio.to_thread(_write, cfg.server_name, signature(cfg), tools)
    except Exception:
        # A cache write failure must not invalidate a working connector.
        logger.warning("Could not cache MCP discovery for %s", cfg.server_name)
