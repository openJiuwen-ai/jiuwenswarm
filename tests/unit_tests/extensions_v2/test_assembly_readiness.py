# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A management request waits for a starting assembly instead of failing (#8411)."""

from __future__ import annotations

import time

import pytest

from jiuwenswarm.extensions_v2.management.readiness import wait_for_ready


@pytest.mark.asyncio
async def test_ready_probe_returns_without_waiting() -> None:
    started = time.monotonic()

    assert await wait_for_ready(lambda: "manager", timeout=5.0) == "manager"
    assert time.monotonic() - started < 0.05


@pytest.mark.asyncio
async def test_waits_for_an_assembly_that_is_still_activating() -> None:
    probes: list[int] = []

    def probe() -> str | None:
        probes.append(1)
        return "manager" if len(probes) >= 4 else None

    assert await wait_for_ready(probe, timeout=1.0, poll=0.01) == "manager"
    assert len(probes) == 4


@pytest.mark.asyncio
async def test_zero_timeout_answers_at_once_when_nothing_is_starting() -> None:
    started = time.monotonic()

    assert await wait_for_ready(lambda: None, timeout=0.0) is None
    assert time.monotonic() - started < 0.02


@pytest.mark.asyncio
async def test_gives_up_after_the_deadline() -> None:
    started = time.monotonic()

    assert await wait_for_ready(lambda: None, timeout=0.12, poll=0.02) is None
    elapsed = time.monotonic() - started
    assert 0.10 <= elapsed < 0.30


@pytest.mark.asyncio
async def test_negative_timeout_is_treated_as_a_single_probe() -> None:
    started = time.monotonic()

    assert await wait_for_ready(lambda: None, timeout=-1.0) is None
    assert time.monotonic() - started < 0.02