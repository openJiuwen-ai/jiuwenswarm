# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the MCP prewarm readiness report."""

from __future__ import annotations

import pytest

from jiuwenswarm.common import mcp_config

pytestmark = pytest.mark.asyncio


class _FakeState:
    def list_truly_connected_mcps(self):
        return [{"name": "conn-ok"}]

    def list_connecting_mcps(self):
        return [{"name": "conn-broken"}]


class _FakeRegistry:
    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.attempts: list[str] = []

    def settle_connecting_mcp(self, name, *, probe_ok):
        self.attempts.append(name)
        if len(self.attempts) <= self.fail_times:
            raise RuntimeError("registry backend restarted")
        return None


async def test_settle_failure_does_not_report_connected_mcps_unready(monkeypatch):
    registry = _FakeRegistry(fail_times=2)
    probed: list[str] = []

    async def fake_probe(name):
        probed.append(name)
        return True, ""

    monkeypatch.setattr(
        mcp_config, "provider",
        lambda name: registry if name == "mcp_registry" else _FakeState(),
    )
    monkeypatch.setattr(mcp_config, "probe_mcp_live_connection", fake_probe)

    readiness = await mcp_config.prewarm_connected_mcps(
        report_status=True, settle_connecting=True
    )

    assert sorted(probed) == ["conn-broken", "conn-ok"]
    # A failing settle is retried once (2 attempts) and stays scoped to the
    # leftover connecting record.
    assert registry.attempts == ["conn-broken", "conn-broken"]
    # Every connected MCP probed fine; a failing settle for one leftover
    # connecting record is best-effort and must not flip the whole readiness
    # report to False.
    assert readiness is True


async def test_transient_settle_failure_is_retried_to_success(monkeypatch):
    registry = _FakeRegistry(fail_times=1)

    async def fake_probe(name):
        return True, ""

    monkeypatch.setattr(
        mcp_config, "provider",
        lambda name: registry if name == "mcp_registry" else _FakeState(),
    )
    monkeypatch.setattr(mcp_config, "probe_mcp_live_connection", fake_probe)

    readiness = await mcp_config.prewarm_connected_mcps(
        report_status=True, settle_connecting=True
    )

    # First attempt fails, the bounded retry settles the record.
    assert registry.attempts == ["conn-broken", "conn-broken"]
    assert readiness is True
