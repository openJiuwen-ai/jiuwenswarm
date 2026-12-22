# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bind a single-agent conversation to its browser without changing process-wide settings."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from jiuwenswarm.agents.harness.common.electron_sideview import apply_session_sideview_target
from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.common.playwright_mcp_runtime import session_mcp_params

if TYPE_CHECKING:
    from openjiuwen.harness.tools.browser_move.playwright_runtime.config import RuntimeSettings

_SESSION_NAME = re.compile(r"pwc[0-9a-f]{24}")
logger = logging.getLogger(__name__)


def _sessions_root() -> Path:
    return get_workspace_root_dir().resolve() / ".browser-sessions"


def is_managed_session_key(name: str) -> bool:
    """Recognize the namespace reserved for managed single-agent browsers."""
    return _SESSION_NAME.fullmatch(name) is not None


def managed_session_keys() -> tuple[str, ...]:
    """Return only our materialized profiles for an explicit browser settings restart."""
    root = _sessions_root()
    if not root.is_dir():
        return ()
    return tuple(p.name for p in root.iterdir() if is_managed_session_key(p.name) and p.is_dir())


def apply_session_browser_settings(settings: RuntimeSettings, session_id: str) -> RuntimeSettings | None:
    """Use the SDK's per-instance driver, task lock and MCP registry for managed Chrome."""
    session_id = session_id.strip()
    if not session_id:
        return settings
    scoped = apply_session_sideview_target(settings, session_id)
    if scoped is not settings or settings.instance is not None:
        return scoped
    if settings.mcp_cfg.client_type != "stdio" or os.environ.get("BROWSER_DRIVER", "").strip().lower() != "managed":
        return settings
    params = settings.mcp_cfg.params or {}
    env = params.get("env") or {}
    if env.get("PLAYWRIGHT_MCP_EXTENSION") or env.get("PLAYWRIGHT_MCP_CDP_ENDPOINT"):
        return settings
    if any(arg.partition("=")[0] in {"--extension", "--cdp-endpoint"} for arg in (params.get("args") or [])):
        return settings
    if os.environ.get("BROWSER_PROFILE_STORE_PATH", "").strip():
        logger.warning(
            "Cannot register the per-chat managed browser with a global BROWSER_PROFILE_STORE_PATH. "
            "Unset it and restart to enable isolated Chrome sessions."
        )
        return None

    from openjiuwen.harness.tools.browser_move.playwright_runtime.config import BrowserInstanceConfig

    root = _sessions_root()
    identity = f"{os.path.normcase(str(root))}\0{session_id}".encode("utf-8")
    name = "pwc" + hashlib.sha256(identity).hexdigest()[:24]
    # Each service writes a whole profiles.json relative to its cwd. Sharing it
    # would lose another conversation's endpoint on concurrent first launches.
    # Keep Chrome's private data outside the MCP working directory.
    home = root / name
    instance = BrowserInstanceConfig(
        key=name, profile_name=name, driver_mode="managed", user_data_dir=str(home / "chrome"),
    )
    config = settings.mcp_cfg.model_copy(update={
        "params": session_mcp_params(params, home / "runtime"),
        "server_id": f"playwright_managed_{name}",
        # The SDK retries a failed id lookup by *name*. A shared name could
        # resolve another chat's tool while this MCP is disconnected.
        "server_name": name,
    })
    return replace(settings, instance=instance, mcp_cfg=config)
