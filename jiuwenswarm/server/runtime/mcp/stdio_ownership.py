# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Remember stdio MCP processes so Worker exit can reap them."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from jiuwenswarm.common.owned_subprocess import register_spawned_pid

_INSTALLED = False
_SPAWNING: ContextVar[bool] = ContextVar("mcp_stdio_spawning", default=False)


def install_stdio_ownership_tracking() -> None:
    """Register every stdio MCP process as it is spawned. Idempotent."""
    global _INSTALLED
    if _INSTALLED:
        return
    import anyio
    import mcp.client.stdio as stdio_mod

    original_open = anyio.open_process
    original_windows = stdio_mod.create_windows_process
    original_client = stdio_mod.stdio_client

    async def open_and_register(*args: Any, **kwargs: Any) -> Any:
        process = await original_open(*args, **kwargs)
        if _SPAWNING.get():
            _remember(process)
        return process

    async def create_windows_and_register(*args: Any, **kwargs: Any) -> Any:
        process = await original_windows(*args, **kwargs)
        _remember(process)
        return process

    @asynccontextmanager
    async def tracked_stdio_client(server: Any, errlog: Any = None) -> AsyncIterator[Any]:
        import sys

        token = _SPAWNING.set(True)
        try:
            streams = original_client(server, sys.stderr if errlog is None else errlog)
            async with streams as result:
                yield result
        finally:
            _SPAWNING.reset(token)

    anyio.open_process = open_and_register
    stdio_mod.create_windows_process = create_windows_and_register
    stdio_mod.stdio_client = tracked_stdio_client
    _INSTALLED = True


def stdio_ownership_installed() -> bool:
    return _INSTALLED


def _remember(process: object) -> None:
    pid = getattr(process, "pid", None)
    if isinstance(pid, bool) or not isinstance(pid, int):
        return
    # The MCP SDK starts Unix servers in a new session. Windows does not.
    register_spawned_pid(pid, process_group=os.name != "nt", label="mcp-stdio")
