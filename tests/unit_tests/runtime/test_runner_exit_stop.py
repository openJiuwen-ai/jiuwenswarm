# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Process exit gives Runner.stop a deadline, then reaps owned MCP processes."""

import asyncio

import pytest

from jiuwenswarm.runtime.service import _stop_runner_for_exit


@pytest.mark.asyncio
async def test_runner_stop_returns_without_reaping_when_it_finishes(monkeypatch):
    calls = []

    async def stop():
        return True

    monkeypatch.setattr(
        "jiuwenswarm.runtime.service._reap_owned_subprocesses_for_exit",
        lambda: calls.append("reap"),
    )

    assert await _stop_runner_for_exit(stop) is True
    assert calls == []


@pytest.mark.asyncio
async def test_runner_stop_reaps_and_returns_false_when_the_wait_stays_blocked(monkeypatch):
    calls = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def stop():
        started.set()
        await release.wait()
        return True

    monkeypatch.setattr("jiuwenswarm.runtime.service._RUNNER_STOP_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr("jiuwenswarm.runtime.service._RUNNER_STOP_REAP_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(
        "jiuwenswarm.runtime.service._reap_owned_subprocesses_for_exit",
        lambda: calls.append("reap"),
    )

    result = await _stop_runner_for_exit(stop)
    release.set()

    assert result is False
    assert calls == ["reap"]
