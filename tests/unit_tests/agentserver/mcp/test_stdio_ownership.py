# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Stdio MCP spawn registers the child for Worker-exit reaping."""

import os
from types import SimpleNamespace

import mcp.client.stdio as stdio_mod
import pytest

from jiuwenswarm.server.runtime.mcp import stdio_ownership


@pytest.mark.asyncio
async def test_stdio_spawn_registers_the_child_pid(monkeypatch):
    recorded = []
    previous_installed = stdio_ownership._INSTALLED
    previous = stdio_mod._create_platform_compatible_process

    async def fake_create(*_args, **_kwargs):
        return SimpleNamespace(pid=4242)

    monkeypatch.setattr(stdio_mod, "_create_platform_compatible_process", fake_create)
    monkeypatch.setattr(
        stdio_ownership,
        "register_spawned_pid",
        lambda pid, process_group, label: recorded.append((pid, process_group, label)),
    )
    stdio_ownership._INSTALLED = False
    try:
        stdio_ownership.install_stdio_ownership_tracking()
        process = await stdio_mod._create_platform_compatible_process()
    finally:
        stdio_mod._create_platform_compatible_process = previous
        stdio_ownership._INSTALLED = previous_installed

    assert process.pid == 4242
    assert recorded == [(4242, os.name != "nt", "mcp-stdio")]
