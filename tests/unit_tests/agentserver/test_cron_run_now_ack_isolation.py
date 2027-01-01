# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Parallel cron run_now calls in one request must not share an ack future (#7413)."""

from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.agents.harness.common.tools.cron import cron_tools as cron_tools_module
from jiuwenswarm.agents.harness.common.tools.cron.cron_tools import (
    CronToolRoute,
    CronTools,
    discard_gateway_run_ack,
    register_gateway_run_ack,
    resolve_gateway_run_ack,
)


@pytest.fixture(autouse=True)
def _clean_acks():
    cron_tools_module._gateway_run_acks.clear()
    yield
    cron_tools_module._gateway_run_acks.clear()


@pytest.mark.asyncio
async def test_second_registration_for_the_same_request_is_refused() -> None:
    first = register_gateway_run_ack("req-1")
    assert first is not None
    assert register_gateway_run_ack("req-1") is None

    resolve_gateway_run_ack("req-1", "run-1")

    assert await first == "run-1"
    assert register_gateway_run_ack("req-1") is not None


@pytest.mark.asyncio
async def test_stale_cleanup_does_not_drop_a_newer_registration() -> None:
    old = register_gateway_run_ack("req-2")
    assert old is not None
    resolve_gateway_run_ack("req-2", "run-old")
    newer = register_gateway_run_ack("req-2")
    assert newer is not None

    discard_gateway_run_ack("req-2", old)

    assert cron_tools_module._gateway_run_acks.get("req-2") is newer
    resolve_gateway_run_ack("req-2", "run-new")
    assert await newer == "run-new"


@pytest.mark.asyncio
async def test_parallel_run_now_calls_in_one_request_do_not_steal_each_others_ack(monkeypatch) -> None:
    tools = CronTools()
    release = asyncio.Event()

    async def _send(action: str, params: dict) -> bool:
        del action, params
        await release.wait()
        return True

    monkeypatch.setattr(tools, "_send", _send)
    token = tools.push_cron_route(CronToolRoute(request_id="req-par"))
    try:
        first = asyncio.create_task(tools.run_now("job-a"))
        for _ in range(50):
            if cron_tools_module._gateway_run_acks.get("req-par") is not None:
                break
            await asyncio.sleep(0)

        second = await tools.run_now("job-b")
        assert second["status"] == "busy"

        resolve_gateway_run_ack("req-par", "run-a")
        release.set()
        result = await asyncio.wait_for(first, timeout=5)
    finally:
        tools.reset_cron_route(token)

    assert result["status"] == "ok"
    assert result["data"]["run_id"] == "run-a"
