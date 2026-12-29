# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A task that fails while settling after cancel must not wedge the scheduler (#8058)."""

from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.agents.harness.common.auto_harness.scheduler import Scheduler


class _NoopService:
    def cancel_session_run(self, session_id: str) -> None:
        return None


class _EmptyStore:
    def get_task(self, task_id: str):
        return None

    def get_log_path(self, task_id: str, execution_id: str):
        raise AssertionError("no execution record should be written for this test")


def _failing_runner(gate: asyncio.Event) -> asyncio.Task:
    async def runner() -> None:
        gate.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise RuntimeError("task store write failed while settling")

    return asyncio.create_task(runner())


@pytest.mark.asyncio
async def test_stop_clears_running_executions_when_a_task_fails_after_cancel() -> None:
    scheduler = Scheduler(_NoopService(), _EmptyStore())
    gate = asyncio.Event()
    scheduler._running_executions["t1"] = _failing_runner(gate)
    await gate.wait()
    await asyncio.sleep(0)

    await scheduler.stop()

    assert scheduler._running_executions == {}


@pytest.mark.asyncio
async def test_cancel_execution_drops_the_slot_when_the_task_fails_after_cancel() -> None:
    scheduler = Scheduler(_NoopService(), _EmptyStore())
    gate = asyncio.Event()
    scheduler._running_executions["t1"] = _failing_runner(gate)
    await gate.wait()
    await asyncio.sleep(0)

    assert await scheduler.cancel_execution("t1") is True

    assert "t1" not in scheduler._running_executions
    assert await scheduler.trigger_immediate("t1") is False
