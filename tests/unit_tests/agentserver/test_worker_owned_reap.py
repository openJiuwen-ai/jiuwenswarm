# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Worker shutdown reaps owned subprocesses only after dispatch has drained."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.server.worker.service import WorkerForceExit, _close_worker


@pytest.mark.asyncio
async def test_close_reaps_owned_processes_after_dispatch_drains(monkeypatch):
    order = []

    async def drain(timeout):
        order.append("drain")
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.worker.service._reap_owned_subprocesses",
        lambda: order.append("reap"),
    )
    server = SimpleNamespace(stop_accepting=AsyncMock())

    await _close_worker(
        SimpleNamespace(drain=drain),
        None,
        {"runtime": None},
        server,
        total_timeout=5,
    )

    assert order == ["drain", "reap"]
    server.stop_accepting.assert_awaited_once()


@pytest.mark.asyncio
async def test_close_reaps_before_force_exit_when_dispatch_does_not_drain(monkeypatch):
    order = []

    async def drain(timeout):
        order.append("drain")
        return False

    monkeypatch.setattr(
        "jiuwenswarm.server.worker.service._reap_owned_subprocesses",
        lambda: order.append("reap"),
    )

    with pytest.raises(WorkerForceExit, match="dispatch still running"):
        await _close_worker(
            SimpleNamespace(drain=drain),
            None,
            {"runtime": None},
            SimpleNamespace(stop_accepting=AsyncMock()),
            total_timeout=5,
        )

    assert order == ["drain", "reap"]
