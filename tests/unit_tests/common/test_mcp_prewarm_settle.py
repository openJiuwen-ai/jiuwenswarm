# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""One failing settle must not abort the MCP prewarm (#7991)."""

from __future__ import annotations

import pytest

from jiuwenswarm.common.mcp_config import _settle_connecting_connector


class _RecordingRegistry:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    def settle_connecting_mcp(self, name: str, *, probe_ok: bool) -> None:
        self.calls.append((name, probe_ok))


class _FailingRegistry:
    def settle_connecting_mcp(self, name: str, *, probe_ok: bool) -> None:
        raise RuntimeError("registry exploded")


@pytest.mark.asyncio
async def test_settle_forwards_the_probe_result() -> None:
    registry = _RecordingRegistry()

    await _settle_connecting_connector(registry, "demo", probe_ok=False)

    assert registry.calls == [("demo", False)]


@pytest.mark.asyncio
async def test_a_failing_settle_is_logged_and_swallowed() -> None:
    await _settle_connecting_connector(_FailingRegistry(), "demo", probe_ok=True)
