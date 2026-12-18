# -*- coding: utf-8 -*-
"""_schedule_runtime_state_write 合并写语义回归：在飞期间到达的调用
不得丢弃最新参数，在飞写完成后必须补写一次（检视意见 P2/P3 回归锁）。"""

import asyncio
import time

import pytest

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


@pytest.mark.asyncio
async def test_in_flight_schedule_parks_and_chains_latest_params():
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    writes: list[dict] = []

    def _blocking_write(**kwargs):
        # 首次写人为拖慢，制造在飞窗口；后续写立即返回。
        if len(writes) == 1:
            time.sleep(0.3)
        writes.append(dict(kwargs))

    adapter._write_runtime_state = _blocking_write  # type: ignore[method-assign]

    adapter._schedule_runtime_state_write(
        mode="code", language="cn", channel="web", session_id="s1", project_dir=None,
    )
    first = adapter._runtime_state_write_task
    assert first is not None and not first.done()

    # 在飞期间到达的调用：不新建任务，仅挂起最新参数。
    adapter._schedule_runtime_state_write(
        mode="code", language="en", channel="cli", session_id="s1", project_dir="/p2",
    )
    assert adapter._runtime_state_write_task is first
    assert adapter._runtime_state_pending["language"] == "en"
    assert adapter._runtime_state_pending["channel"] == "cli"

    await first
    # done 回调链式补写最新参数。
    chained = adapter._runtime_state_write_task
    assert chained is not None and chained is not first
    await chained
    assert adapter._runtime_state_write_task is None
    assert adapter._runtime_state_pending is None

    assert len(writes) == 2
    assert writes[0]["language"] == "cn" and writes[0]["channel"] == "web"
    assert writes[1]["language"] == "en" and writes[1]["channel"] == "cli"
    assert writes[1]["project_dir"] == "/p2"


@pytest.mark.asyncio
async def test_no_in_flight_writes_immediately():
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    writes: list[dict] = []
    adapter._write_runtime_state = lambda **kwargs: writes.append(dict(kwargs))  # type: ignore[method-assign]

    adapter._schedule_runtime_state_write(
        mode="code", language="cn", channel="web", session_id="s2", project_dir=None,
    )
    assert adapter._runtime_state_write_task is not None
    await adapter._runtime_state_write_task
    assert len(writes) == 1
    assert adapter._runtime_state_write_task is None
