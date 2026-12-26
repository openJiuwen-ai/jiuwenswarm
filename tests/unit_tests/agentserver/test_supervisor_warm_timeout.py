# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Warm-timeout recovery: RUNTIME_WARMING must carry recovery_reason and leave
the runtime to the supervise loop (no request-path restart scheduling)."""

from __future__ import annotations

import asyncio
import json

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor


class _WebSocket:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    async def send(self, raw: str) -> None:
        self.frames.append(json.loads(raw))


@pytest.mark.asyncio
async def test_ipc_publish_timeout_returns_recovery_reason(monkeypatch) -> None:
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder(), connect_timeout=0.05)
    ws = _WebSocket()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, asyncio.Lock()

    async def _stall() -> None:
        await asyncio.sleep(1.0)

    async def _no_revision(_request):
        return None

    monkeypatch.setattr(supervisor, "_wait_for_current_ipc", _stall)
    monkeypatch.setattr(supervisor, "_capture_failure_history_revision", _no_revision)

    request = AgentRequest(request_id="r-warm", session_id="s-warm", channel_id="web", params={})
    await supervisor._dispatch_admitted_request(ws, request, asyncio.Lock(), {"warm": True})

    assert supervisor._ipc_ready.is_set() is False, "timeout must clear the IPC-ready latch"
    assert ws.frames, "an error frame must be emitted before returning"
    wire = json.dumps(ws.frames[-1], ensure_ascii=False)
    assert "RUNTIME_WARMING" in wire
    assert "ipc_publish_timeout" in wire
