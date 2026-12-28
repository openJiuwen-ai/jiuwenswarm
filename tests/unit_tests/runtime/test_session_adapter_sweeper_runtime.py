# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.runtime.service import AgentRuntime


class _FakeManager:
    def __init__(self) -> None:
        self.agents: dict = {}

    async def cancel_all_inflight_work(self, reason: str, *, exclude_session_ids=None) -> None:
        return None

    async def cleanup(self) -> None:
        return None

    async def create_session(self, channel_id: str = "", session_id: str | None = None) -> str:
        return session_id or "generated"


@pytest.mark.asyncio
async def test_runtime_start_and_close_owns_sweeper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC", "60")
    runtime = AgentRuntime(agent_manager=_FakeManager(), initializer=AsyncMock())

    await runtime.start()
    sweeper = runtime._session_adapter_sweeper
    assert sweeper is not None
    assert sweeper.task is not None
    assert sweeper.task.done() is False

    await runtime.close()
    assert runtime._session_adapter_sweeper is None
    assert sweeper.task is None


@pytest.mark.asyncio
async def test_runtime_start_skips_sweeper_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC", "0")
    runtime = AgentRuntime(agent_manager=_FakeManager(), initializer=AsyncMock())
    await runtime.start()
    try:
        sweeper = runtime._session_adapter_sweeper
        assert sweeper is not None
        assert sweeper.task is None
    finally:
        await runtime.close()
