# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Stdio MCP spawn registers the child for Worker-exit reaping."""

import os
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import anyio
import mcp.client.stdio as stdio_mod
import pytest

from jiuwenswarm.server.runtime.mcp import stdio_ownership


@pytest.mark.asyncio
async def test_stdio_client_registers_the_child_pid(monkeypatch):
    recorded = []
    previous_installed = stdio_ownership._INSTALLED
    previous_open = anyio.open_process
    previous_windows = stdio_mod.create_windows_process
    previous_client = stdio_mod.stdio_client

    async def fake_open(*_args, **_kwargs):
        return SimpleNamespace(pid=4242)

    @asynccontextmanager
    async def fake_client(_server, _errlog=sys.stderr):
        process = await anyio.open_process(["cmd"])
        yield process

    monkeypatch.setattr(anyio, "open_process", fake_open)
    monkeypatch.setattr(stdio_mod, "stdio_client", fake_client)
    monkeypatch.setattr(
        stdio_ownership,
        "register_spawned_pid",
        lambda pid, process_group, label: recorded.append((pid, process_group, label)),
    )
    stdio_ownership._INSTALLED = False
    try:
        stdio_ownership.install_stdio_ownership_tracking()
        async with stdio_mod.stdio_client(None) as process:
            assert process.pid == 4242
    finally:
        anyio.open_process = previous_open
        stdio_mod.create_windows_process = previous_windows
        stdio_mod.stdio_client = previous_client
        stdio_ownership._INSTALLED = previous_installed

    assert recorded == [(4242, os.name != "nt", "mcp-stdio")]
