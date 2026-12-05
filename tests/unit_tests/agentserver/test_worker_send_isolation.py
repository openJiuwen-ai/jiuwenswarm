# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A session's recovery or delivery wait must not stop other Worker output."""

from __future__ import annotations

import asyncio
import json
from contextlib import AbstractAsyncContextManager
from types import SimpleNamespace
from typing import Any

import pytest

from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from e2a.wire_codec import encode_agent_chunk_for_wire
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.ipc.protocol import (
    KIND_REQUEST,
    KIND_REQUEST_DONE,
    KIND_WIRE,
    dump_agent_request,
)
from jiuwenswarm.server.worker import execution_support
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.gateway_bridge import (
    ConnHolder,
    WorkerGatewayBridge,
    begin_request_dispatch,
    end_request_dispatch,
)
from jiuwenswarm.server.ws_send import send_wire_payload


def _request(request_id: str, session_id: str, *, stream: bool = False) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        user_id="owner",
        session_id=session_id,
        req_method=ReqMethod.CHAT_SEND if stream else ReqMethod.CHAT_CANCEL,
        params={"session_id": session_id},
        metadata={"app_id": "default"},
        is_stream=stream,
    )


async def _until(predicate) -> None:
    async with asyncio.timeout(1):
        while not predicate():
            await asyncio.sleep(0.001)


class _Connection:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []
        self.bridge: WorkerGatewayBridge | None = None
        self.block_replay = False
        self.replay_entered = asyncio.Event()
        self.release_replay = asyncio.Event()
        self.held_ack: str | None = None

    async def send(self, frame: dict[str, Any]) -> None:
        if self.block_replay and frame.get("replayed"):
            self.replay_entered.set()
            await self.release_replay.wait()
        self.frames.append(frame)
        if frame.get("requires_ack") and frame.get("request_id") != self.held_ack:
            self.acknowledge(frame)

    def acknowledge(self, frame: dict[str, Any], *, delivered: bool = True) -> None:
        assert self.bridge is not None
        self.bridge.acknowledge({
            "wire_id": frame["wire_id"],
            "generation": frame["generation"],
            "delivered": delivered,
        })

    def wires(self, request_id: str) -> list[dict[str, Any]]:
        return [frame for frame in self.frames
                if frame.get("kind") == KIND_WIRE and frame.get("request_id") == request_id]

    def completion(self, request_id: str) -> dict[str, Any] | None:
        return next((frame for frame in self.frames
                     if frame.get("kind") == KIND_REQUEST_DONE and frame.get("request_id") == request_id), None)


class _Runtime:
    def __init__(self) -> None:
        self.ws: WorkerGatewayBridge | None = None
        self.send_guard: AbstractAsyncContextManager | None = None
        self.sending: dict[str, asyncio.Event] = {}

    def bind_gateway_transport(self, ws, send_guard) -> None:
        self.ws = ws
        self.send_guard = send_guard

    async def dispatch_parsed_request(self, ws, request, send_guard) -> None:
        async with send_guard:
            self.sending.setdefault(request.request_id, asyncio.Event()).set()
            await send_wire_payload(ws, {
                "request_id": request.request_id,
                "body": {"event_type": "chat.interrupt_result", "success": True},
            })

    async def push(self) -> None:
        assert self.send_guard is not None
        async with self.send_guard:
            await send_wire_payload(self.ws, {
                "request_id": "other-push",
                "channel": "web",
                "session_id": "other-session",
                "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True, "user_id": "owner", "app_id": "default"},
                "body": {"event_type": "chat.processing_status", "is_processing": False},
            })


async def _worker():
    connection = _Connection()
    holder = ConnHolder()
    holder.open_session(connection)
    bridge = WorkerGatewayBridge(holder)
    connection.bridge = bridge
    runtime = _Runtime()
    dispatcher = WorkerDispatcher(bridge)
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    return connection, bridge, runtime, dispatcher


async def _submit(dispatcher: WorkerDispatcher, request: AgentRequest) -> None:
    await dispatcher.handle({
        "kind": KIND_REQUEST,
        "generation": 1,
        "dispatch_id": f"dispatch:{request.request_id}",
        "payload": dump_agent_request(request),
    }, dispatcher._bridge.holder.conn)


def _keepalive(runtime: _Runtime, monkeypatch):
    monkeypatch.setattr(execution_support, "_STREAM_KEEPALIVE_INTERVAL_SECONDS", 0.01)
    services = SimpleNamespace(
        capabilities=SimpleNamespace(keepalive=True),
        encode_chunk=encode_agent_chunk_for_wire,
        send=send_wire_payload,
    )
    request = _request("other-keepalive", "other-session", stream=True)
    record = runtime.ws.events.register(request, "keepalive-dispatch")
    record.delivery_generation = runtime.ws.holder.generation
    keepalive = execution_support._StreamKeepalive(
        runtime.ws,
        request,
        runtime.send_guard,
        services=services,
    )
    token = begin_request_dispatch(record.dispatch_id)
    try:
        keepalive.start()
    finally:
        end_request_dispatch(token)
    return keepalive


@pytest.mark.asyncio
async def test_team_replay_preserves_session_order_without_blocking_other_output(monkeypatch) -> None:
    connection, bridge, runtime, dispatcher = await _worker()
    original = _request("team-stream", "team-session", stream=True)
    bridge.events.register(original, "original-team")
    for index in range(2):
        bridge.events.append({"request_id": original.request_id, "is_stream": True,
                              "body": {"event_type": "chat.delta", "index": index}}, "original-team")
    connection.block_replay = True
    replay = asyncio.create_task(dispatcher._subscribe({
        "payload": dump_agent_request(original), "query_id": "team-recovery", "subscribe": True,
    }, connection, 1))
    push = None
    keepalive = None
    try:
        await asyncio.wait_for(connection.replay_entered.wait(), 1)
        await _submit(dispatcher, _request("team-stop", "team-session"))
        await _until(lambda: "team-stop" in runtime.sending)
        await _submit(dispatcher, _request("other-stop", "other-session"))
        push = asyncio.create_task(runtime.push())
        keepalive = _keepalive(runtime, monkeypatch)

        await _until(lambda: connection.completion("other-stop") is not None
                     and connection.wires("other-push") and connection.wires("other-keepalive"))
        assert connection.completion("other-stop")["delivered"] is True
        assert connection.wires("team-stop") == []
        assert connection.completion("team-stop") is None

        connection.release_replay.set()
        await asyncio.wait_for(replay, 1)
        await _until(lambda: connection.completion("team-stop") is not None)
        ordered = [frame for frame in connection.frames if frame.get("kind") == KIND_WIRE
                   and frame.get("request_id") in {"team-stream", "team-stop"}]
        assert [frame["request_id"] for frame in ordered] == ["team-stream", "team-stream", "team-stop"]
        assert [frame["payload"]["body"]["index"] for frame in ordered[:2]] == [0, 1]
        assert connection.completion("team-stop")["delivered"] is True
    finally:
        connection.release_replay.set()
        await asyncio.gather(replay, return_exceptions=True)
        if push is not None:
            await asyncio.gather(push, return_exceptions=True)
        if keepalive is not None:
            await keepalive.stop()
        await dispatcher.drain(timeout=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_pending_delivery_ack_only_delays_its_own_request(monkeypatch, delivered: bool) -> None:
    connection, _bridge, runtime, dispatcher = await _worker()
    connection.held_ack = "team-stop"
    await _submit(dispatcher, _request("team-stop", "team-session"))
    push = None
    keepalive = None
    try:
        await _until(lambda: bool(connection.wires("team-stop")))
        held = connection.wires("team-stop")[0]
        assert held["requires_ack"] is True
        assert connection.completion("team-stop") is None

        await _submit(dispatcher, _request("other-stop", "other-session"))
        push = asyncio.create_task(runtime.push())
        keepalive = _keepalive(runtime, monkeypatch)
        await _until(lambda: connection.completion("other-stop") is not None
                     and connection.wires("other-push") and connection.wires("other-keepalive"))
        assert connection.completion("other-stop")["delivered"] is True
        assert connection.completion("team-stop") is None

        connection.acknowledge(held, delivered=delivered)
        await _until(lambda: connection.completion("team-stop") is not None)
        completed = connection.completion("team-stop")
        assert completed["ok"] is delivered
        assert completed["delivered"] is delivered
    finally:
        for frame in connection.wires("team-stop"):
            connection.acknowledge(frame)
        if push is not None:
            await asyncio.gather(push, return_exceptions=True)
        if keepalive is not None:
            await keepalive.stop()
        await dispatcher.drain(timeout=1)
