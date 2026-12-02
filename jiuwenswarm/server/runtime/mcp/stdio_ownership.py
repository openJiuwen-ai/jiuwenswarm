# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Remember stdio MCP processes so Worker exit can reap them."""

from __future__ import annotations

import os
from typing import Any

from jiuwenswarm.common.owned_subprocess import register_spawned_pid

_INSTALLED = False


def install_stdio_ownership_tracking() -> None:
    """Register every stdio MCP process as it is spawned. Idempotent."""
    global _INSTALLED
    if _INSTALLED:
        return
    import mcp.client.stdio as stdio_mod

    original = stdio_mod._create_platform_compatible_process

    async def create_and_register(*args: Any, **kwargs: Any) -> Any:
        process = await original(*args, **kwargs)
        pid = getattr(process, "pid", None)
        if isinstance(pid, int) and not isinstance(pid, bool):
            # The MCP SDK starts Unix servers in a new session. Windows does not.
            register_spawned_pid(pid, process_group=os.name != "nt", label="mcp-stdio")
        return process

    stdio_mod._create_platform_compatible_process = create_and_register
    _INSTALLED = True


def stdio_ownership_installed() -> bool:
    return _INSTALLED
