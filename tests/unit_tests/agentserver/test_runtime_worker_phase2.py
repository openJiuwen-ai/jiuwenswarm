# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Phase 2: Runtime Worker IPC, supervisor routing, stream, and cancel."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from agent_gateway.routing.keys import AgentRef
from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from jiuwenswarm.common.schema.agent import AgentRequest, PermissionContext
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.admission import ExecutionAdmission
from jiuwenswarm.server.ipc.client import connect, endpoint_is_listening
from jiuwenswarm.server.ipc.protocol import (
    KIND_CANCEL,
    KIND_GATEWAY_ATTACH,
    KIND_GATEWAY_DETACH,
    KIND_REQUEST,
    KIND_REQUEST_DONE,
    KIND_SHUTDOWN,
    KIND_WIRE,
    decode_frame,
    dump_agent_request,
    encode_frame,
    load_agent_request,
)
from jiuwenswarm.server.ipc.server import IpcServer
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState
from jiuwenswarm.server.supervisor.affinity import SessionAffinity
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.gateway_bridge import ConnHolder, WorkerGatewayBridge
from jiuwenswarm.server.worker.service import (
    WorkerForceExit,
    _close_worker,
    _read_session,
    _retire_session,
    _runtime_for_shutdown,
)


def _socket_path() -> str:
    return f"/tmp/jwcw-{os.getpid()}-{uuid.uuid4().hex[:8]}.sock"


def _request(method: ReqMethod, *, is_stream: bool = False) -> AgentRequest:
    return AgentRequest(
        request_id=uuid.uuid4().hex,
        channel_id="web",
        session_id="sess-1",
        req_method=method,
        params={"query": "hello"},
        is_stream=is_stream,
        permission_context=PermissionContext(principal_user_id="owner", channel_id="web"),
        agent_ref=AgentRef(mode="agent", id="default"),
        user_id="user-1",
    )


class _Capture:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    async def send(self, payload: dict, *, ws: object = None, send_lock: object = None) -> bool:
        _ = ws, send_lock
        self.frames.append(payload)
        return True


class _FakeRuntime:
    def __init__(self) -> None:
        self.requests: list[AgentRequest] = []
        self.attached = False
        self.detached: object = None
        self.disconnects: list[object] = []

    async def attach_gateway_connection(
        self,
        ws: object,
        send_lock: asyncio.Lock,
    ) -> None:
        _ = ws, send_lock
        self.attached = True

    async def on_gateway_disconnect(self, ws: object, remote: object) -> None:
        _ = ws
        self.detached = remote
        self.disconnects.append(remote)

    async def dispatch_parsed_request(
        self, ws: object, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        _ = send_lock
        self.requests.append(request)
        await ws.send(json.dumps({"request_id": request.request_id, "ok": True, "is_stream": request.is_stream, "method": request.req_method.value if request.req_method else ""}))


def test_frame_and_request_roundtrip() -> None:
    request = _request(ReqMethod.CHAT_SEND, is_stream=True)
    encoded = encode_frame({"kind": KIND_REQUEST, "payload": dump_agent_request(request)})
    decoded = decode_frame(encoded[4:])
    restored = load_agent_request(decoded["payload"])
    assert restored.request_id == request.request_id
    assert restored.req_method is ReqMethod.CHAT_SEND
    assert restored.is_stream is True
    assert restored.permission_context is not None
    assert restored.permission_context.principal_user_id == "owner"
    assert restored.agent_ref == AgentRef(mode="agent", id="default")
    assert restored.user_id == "user-1"


def test_session_affinity_pins_primary_worker() -> None:
    affinity = SessionAffinity()
    assert affinity.worker_for("alpha") == "primary"
    assert affinity.worker_for("alpha") == "primary"
    assert affinity.worker_for("") == "primary"
    affinity.forget("alpha")
    assert affinity.worker_for("beta") == "primary"


def test_rewarm_blocks_until_next_agent_ready() -> None:
    readiness = Readiness()
    readiness.mark_transport_ready()
    readiness.mark_control_ready()
    readiness.mark_runtime_warming()
    readiness.mark_agent_ready()
    readiness.mark_runtime_warming()
    assert readiness.state is ReadinessState.RUNTIME_WARMING
    assert readiness.snapshot()["agent_ready"] is False


@pytest.mark.asyncio
async def test_rewarm_wait_does_not_return_ready() -> None:
    readiness = Readiness()
    readiness.mark_agent_ready()
    readiness.mark_runtime_warming()
    assert await readiness.wait_agent_ready(0.05) is False
    readiness.mark_agent_ready()
    assert await readiness.wait_agent_ready(0.05) is True


@pytest.mark.asyncio
async def test_ipc_request_stream_and_cancel() -> None:
    path = _socket_path()
    server = IpcServer(path)
    await server.start()
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    runtime = _FakeRuntime()

    async def _serve() -> None:
        conn = await server.accept()
        holder.open_session(conn)
        try:
            await dispatcher.bind_runtime(runtime)
            await dispatcher.mark_ready()
            while True:
                message = await conn.recv()
                if not await dispatcher.handle(message, conn):
                    break
        finally:
            await conn.close()

    serve_task = asyncio.create_task(_serve())
    client = None
    try:
        client = await connect(path)
        request = _request(ReqMethod.CHAT_SEND, is_stream=True)
        await client.send({"kind": KIND_REQUEST, "payload": dump_agent_request(request)})
        wire = await asyncio.wait_for(client.recv(), 2)
        done = await asyncio.wait_for(client.recv(), 2)
        assert wire["kind"] == KIND_WIRE
        assert wire["generation"] == 1
        assert wire["payload"]["method"] == "chat.send"
        assert done["kind"] == KIND_REQUEST_DONE
        assert done["generation"] == wire["generation"]
        assert done["ok"] is True
        # Stream delivery is acknowledged independently of dispatch completion.
        assert "delivered" in done

        await client.send(
            {
                "kind": KIND_CANCEL,
                "request_id": "cancel-1",
                "session_id": "sess-1",
                "channel_id": "web",
            }
        )
        cancel_wire = await asyncio.wait_for(client.recv(), 2)
        await client.send({"kind": "wire.ack", "wire_id": cancel_wire["wire_id"],
                           "generation": cancel_wire["generation"], "delivered": True})
        cancel_done = await asyncio.wait_for(client.recv(), 2)
        assert cancel_wire["payload"]["method"] == ReqMethod.CHAT_CANCEL.value
        assert cancel_done["ok"] is True
        assert runtime.requests[-1].req_method is ReqMethod.CHAT_CANCEL
        await client.send({"kind": "shutdown"})
        await asyncio.wait_for(serve_task, 2)
    finally:
        if not serve_task.done():
            serve_task.cancel()
            await asyncio.gather(serve_task, return_exceptions=True)
        if client is not None:
            await client.close()
        if holder.conn is not None:
            await holder.conn.close()
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("startup_delay", [0, 10], ids=["normal", "slow-start"])
async def test_supervisor_stub_dispatches_stream_and_cancel(monkeypatch, startup_delay) -> None:
    from jiuwenswarm.server.supervisor.worker_process import WorkerProcess

    original_spawn = WorkerProcess.spawn

    async def spawn(process):
        await asyncio.sleep(startup_delay)
        await original_spawn(process)

    monkeypatch.setattr(WorkerProcess, "spawn", spawn)
    # Admission forwards warming requests directly to the Supervisor, so its
    # IPC wait and the outer startup wait must share the cold-start budget.
    startup_timeout = 30
    path = _socket_path()
    capture = _Capture()
    readiness = Readiness()
    readiness.mark_runtime_warming()
    supervisor = RuntimeSupervisor(
        readiness,
        forwarder=capture,  # type: ignore[arg-type]
        socket_path=path,
        stub=True,
        stub_ready_delay=0.2,
        max_restarts=0,
        connect_timeout=startup_timeout,
    )
    admission = ExecutionAdmission(
        readiness, forwarder=capture, wait_seconds=startup_timeout,  # type: ignore[arg-type]
    )
    admission.attach_backend(supervisor)
    boot = asyncio.create_task(supervisor.run_until_ipc_ready())
    chat = _request(ReqMethod.CHAT_SEND, is_stream=True)
    queued = asyncio.create_task(admission.dispatch(object(), chat, asyncio.Lock()))
    try:
        await asyncio.wait_for(boot, startup_timeout)
        await asyncio.wait_for(queued, 5)
        assert readiness.state is ReadinessState.AGENT_READY, capture.frames
        assert supervisor.worker_for_session(chat.session_id) == "primary"
        assert supervisor.registry.get("primary") is not None
        assert supervisor.registry.get("primary").ready is True
        joined = json.dumps(capture.frames)
        assert "runtime.warming" in joined
        assert any(
            frame.get("request_id") == chat.request_id and frame.get("echo") == ReqMethod.CHAT_SEND.value
            for frame in capture.frames
        ), capture.frames

        capture.frames.clear()
        cancel = _request(ReqMethod.CHAT_CANCEL)
        cancel.session_id = chat.session_id
        await supervisor.dispatch_parsed_request(object(), cancel, asyncio.Lock())
        assert any(
            frame.get("request_id") == cancel.request_id and frame.get("echo") == ReqMethod.CHAT_CANCEL.value
            for frame in capture.frames
        ), capture.frames
    finally:
        await supervisor.stop(terminate_worker=True)


@pytest.mark.asyncio
async def test_worker_crash_fails_inflight_request() -> None:
    path = _socket_path()
    capture = _Capture()
    readiness = Readiness()
    readiness.mark_runtime_warming()
    supervisor = RuntimeSupervisor(
        readiness,
        forwarder=capture,  # type: ignore[arg-type]
        socket_path=path,
        stub=True,
        stub_exit_on_request=True,
        max_restarts=0,
    )
    try:
        # Allow cold interpreter/import startup on loaded CI runners; crash handling stays bounded below.
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 30)
        await asyncio.wait_for(readiness.wait_agent_ready(2), 3)
        request = _request(ReqMethod.CHAT_RESUME)
        await asyncio.wait_for(
            supervisor.dispatch_parsed_request(object(), request, asyncio.Lock()),
            5,
        )
        joined = json.dumps(capture.frames)
        assert "WORKER_CLOSED" in joined
        for _ in range(50):
            if readiness.state is ReadinessState.FAILED:
                break
            await asyncio.sleep(0.02)
        assert readiness.state is ReadinessState.FAILED
    finally:
        await supervisor.stop(terminate_worker=True)


class _QueueConn:
    def __init__(self, messages: list[dict]) -> None:
        self._messages = list(messages)

    async def recv_frame(self, *, forwarding: bool = False) -> tuple[dict, int]:
        if not self._messages:
            raise ConnectionError("ipc closed")
        return self._messages.pop(0), 0

    async def close(self) -> None:
        return None


class _FailOnceForwarder:
    def __init__(self) -> None:
        self.calls = 0
        self.frames: list[dict] = []

    async def send(self, payload: dict, *, ws: object = None, send_lock: object = None) -> bool:
        _ = ws, send_lock
        self.calls += 1
        if self.calls == 1:
            raise ConnectionError("gateway websocket closed")
        self.frames.append(payload)
        return True


@pytest.mark.asyncio
async def test_forward_failure_does_not_end_worker_session() -> None:
    forwarder = _FailOnceForwarder()
    supervisor = RuntimeSupervisor(
        Readiness(),
        forwarder=forwarder,  # type: ignore[arg-type]
        socket_path=_socket_path(),
        max_restarts=0,
    )
    supervisor._peer_generation = 1
    supervisor._conn = _QueueConn(  # type: ignore[assignment]
        [
            {"kind": KIND_WIRE, "generation": 1, "request_id": "r1", "payload": {"event": "first"}},
            {"kind": KIND_WIRE, "generation": 1, "request_id": "r2", "payload": {"event": "second"}},
        ]
    )
    supervisor._routes["r1"] = (object(), asyncio.Lock())
    supervisor._routes["r2"] = (object(), asyncio.Lock())
    supervisor._gateway_ws = object()
    supervisor._gateway_lock = asyncio.Lock()
    with pytest.raises(ConnectionError, match="ipc closed"):
        await supervisor._pump()
    assert forwarder.calls == 2
    assert forwarder.frames == [{"event": "second"}]
    assert supervisor._restart_count == 0


def _server_push(request_id: str) -> dict:
    return {
        "kind": KIND_WIRE,
        "generation": 1,
        "request_id": request_id,
        "payload": {
            "request_id": request_id,
            "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True},
        },
    }


@pytest.mark.asyncio
async def test_unrouted_request_wire_does_not_reach_current_gateway() -> None:
    forwarder = _Capture()
    supervisor = RuntimeSupervisor(
        Readiness(),
        forwarder=forwarder,  # type: ignore[arg-type]
        socket_path=_socket_path(),
        max_restarts=0,
    )
    supervisor._peer_generation = 1
    supervisor._gateway_ws = object()
    supervisor._gateway_lock = asyncio.Lock()
    supervisor._conn = _QueueConn(  # type: ignore[assignment]
        [
            {"kind": KIND_WIRE, "generation": 1, "request_id": "old", "payload": {"event": "stale"}},
            {"kind": KIND_WIRE, "generation": 2, "request_id": "old", "payload": {"event": "other-generation"}},
            _server_push("zen-models-ready"),
        ]
    )
    with pytest.raises(ConnectionError, match="ipc closed"):
        await supervisor._pump()
    assert forwarder.frames == [
        {"request_id": "zen-models-ready", "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True}}
    ]


class _RecordingConn:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, message: dict) -> None:
        self.sent.append(message)

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_forward_queue_routes_duplicate_request_ids_and_acknowledges_delivery() -> None:
    targets: list[object] = []

    class Capture(_Capture):
        async def send(self, payload: dict, *, ws: object = None, send_lock: object = None) -> bool:
            targets.append(ws)
            return await super().send(payload, ws=ws, send_lock=send_lock)

    class Connection(_QueueConn):
        def __init__(self, messages: list[dict]) -> None:
            super().__init__(messages)
            self.sent: list[dict] = []

        async def send(self, message: dict) -> None:
            self.sent.append(message)

    capture = Capture()
    supervisor = RuntimeSupervisor(Readiness(), forwarder=capture)
    supervisor._peer_generation = 1
    first, second = object(), object()
    supervisor._routes = {"dispatch-a": (first, asyncio.Lock()), "dispatch-b": (second, asyncio.Lock())}
    supervisor._pending = {
        key: asyncio.get_running_loop().create_future() for key in supervisor._routes
    }
    messages = []
    for dispatch_id in supervisor._routes:
        messages.append({"kind": KIND_WIRE, "generation": 1, "request_id": "same-request-id",
                         "dispatch_id": dispatch_id, "wire_id": dispatch_id, "requires_ack": True,
                         "payload": {"request_id": "same-request-id", "dispatch": dispatch_id}})
        messages.append({"kind": KIND_REQUEST_DONE, "generation": 1, "request_id": "same-request-id",
                         "dispatch_id": dispatch_id, "ok": True, "delivered": True})
    conn = Connection(messages)
    supervisor._conn = conn
    with pytest.raises(ConnectionError, match="ipc closed"):
        await supervisor._pump()
    assert targets == [first, second]
    assert [frame["dispatch"] for frame in capture.frames] == ["dispatch-a", "dispatch-b"]
    assert all(future.result()["ok"] for future in supervisor._pending.values())
    assert [frame["wire_id"] for frame in conn.sent] == ["dispatch-a", "dispatch-b"]
    assert all(frame["delivered"] is True for frame in conn.sent)
    assert supervisor._forward_queue is None


def test_push_forward_failure_preserves_an_unrelated_pending_dispatch() -> None:
    async def check() -> None:
        supervisor = RuntimeSupervisor(Readiness())
        future = asyncio.get_running_loop().create_future()
        supervisor._pending["unrelated-dispatch"] = future
        supervisor._fail_forwarding("server-push", "Gateway forwarding failed")
        assert not future.done()

    asyncio.run(check())


class _BlockingRuntime:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False

    async def attach_gateway_connection(
        self,
        ws: object,
        send_lock: asyncio.Lock,
    ) -> None:
        _ = ws, send_lock

    async def dispatch_parsed_request(
        self, ws: object, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        _ = send_lock
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        send = getattr(ws, "send")
        await send(json.dumps({"request_id": request.request_id, "event": "late"}))


@pytest.mark.asyncio
async def test_reconnect_keeps_execution_but_rejects_stale_unary_reply() -> None:
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    runtime = _BlockingRuntime()
    first = _RecordingConn()
    second = _RecordingConn()
    holder.open_session(first)
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    request = _request(ReqMethod.CHAT_SEND, is_stream=True)
    dispatcher._spawn(dispatcher._run_request(request, holder.generation), holder.generation)
    await asyncio.wait_for(runtime.started.wait(), 1)
    old = holder.close_session()
    await dispatcher.retire_generation(old)
    holder.open_session(second)
    runtime.release.set()
    await asyncio.gather(*list(dispatcher._tasks))
    assert runtime.cancelled is False
    assert second.sent == []
    assert first.sent == []


@pytest.mark.asyncio
async def test_stale_generation_output_stays_off_the_new_connection() -> None:
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    runtime = _BlockingRuntime()
    first = _RecordingConn()
    second = _RecordingConn()
    holder.open_session(first)
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    request = _request(ReqMethod.CHAT_SEND, is_stream=True)
    task = asyncio.create_task(dispatcher._run_request(request, 1))
    await asyncio.wait_for(runtime.started.wait(), 1)
    holder.open_session(second)
    runtime.release.set()
    await task
    assert runtime.cancelled is False
    assert first.sent == []
    assert second.sent == []


@pytest.mark.asyncio
async def test_shutdown_stops_dispatch_before_runtime_shutdown() -> None:
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    order: list[str] = []
    task: asyncio.Task[None] | None = None

    class _Runtime:
        async def dispatch_parsed_request(
            self, ws: object, request: AgentRequest, send_lock: asyncio.Lock
        ) -> None:
            _ = ws, request, send_lock
            order.append("dispatch")
            await asyncio.Event().wait()

        async def shutdown(self) -> None:
            assert task is not None and task.done()
            order.append("runtime-shutdown")

    class _Server:
        async def close(self) -> None:
            order.append("ipc-close")

    runtime = _Runtime()
    holder.open_session(_RecordingConn())
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    dispatcher._spawn(dispatcher._run_request(_request(ReqMethod.CHAT_SEND), 1), 1)
    task = next(iter(dispatcher._tasks))
    for _ in range(50):
        if order:
            break
        await asyncio.sleep(0.01)
    assert order == ["dispatch"]
    await _close_worker(dispatcher, None, {"runtime": runtime}, _Server(), dispatch_timeout=1)
    assert order == ["dispatch", "runtime-shutdown", "ipc-close"]


@pytest.mark.asyncio
async def test_drain_timeout_skips_runtime_shutdown() -> None:
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    order: list[str] = []
    release = asyncio.Event()

    class _Runtime:
        async def dispatch_parsed_request(
            self, ws: object, request: AgentRequest, send_lock: asyncio.Lock
        ) -> None:
            _ = ws, request, send_lock
            order.append("dispatch")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                order.append("swallowed-cancel")
                await release.wait()

        async def shutdown(self) -> None:
            order.append("runtime-shutdown")

    class _Server:
        async def close(self) -> None:
            order.append("ipc-close")

    runtime = _Runtime()
    holder.open_session(_RecordingConn())
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    dispatcher._spawn(dispatcher._run_request(_request(ReqMethod.CHAT_SEND), 1), 1)
    task = next(iter(dispatcher._tasks))
    for _ in range(50):
        if order:
            break
        await asyncio.sleep(0.01)
    try:
        with pytest.raises(WorkerForceExit):
            await _close_worker(
                dispatcher,
                None,
                {"runtime": runtime},
                _Server(),
                dispatch_timeout=0.2,
            )
        assert order == ["dispatch", "swallowed-cancel"]
        assert task.done() is False
    finally:
        release.set()
        await asyncio.wait({task}, timeout=1)


@pytest.mark.asyncio
async def test_worker_startup_uses_dispatch_limit_and_skips_cancelled_requests() -> None:
    from unittest.mock import AsyncMock

    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    conn = _RecordingConn()
    holder.open_session(conn)

    for index in range(256):
        request = _request(ReqMethod.CHAT_SEND)
        request.request_id = f"q{index}"
        await dispatcher._run_request(request, holder.generation)
    assert len(dispatcher._queued) == 256
    assert not conn.sent
    overflow = _request(ReqMethod.CHAT_SEND)
    await dispatcher.handle({
        "kind": KIND_REQUEST, "generation": holder.generation, "payload": dump_agent_request(overflow),
    }, conn)
    assert conn.sent[-1]["kind"] == KIND_REQUEST_DONE
    assert conn.sent[-1]["ok"] is False
    assert conn.sent[-1]["error"] == "worker dispatch limit reached"
    assert conn.sent[-1]["code"] == "RUNTIME_QUEUE_FULL"

    cancel = _request(ReqMethod.CHAT_CANCEL)
    cancel.request_id = "cancel-q0"
    cancel.session_id = None
    cancel.params = {"request_id": "q0"}
    assert await dispatcher._drop_queued_cancel(cancel) is True
    assert conn.sent[-1]["request_id"] == "q0"
    assert conn.sent[-1]["code"] == "REQUEST_CANCELLED"
    runtime = _FakeRuntime()
    dispatch = AsyncMock()
    runtime.dispatch_parsed_request = dispatch
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    await asyncio.gather(*dispatcher._tasks)
    assert not dispatcher._queued
    assert dispatch.await_count == 255
    assert {call.args[1].request_id for call in dispatch.await_args_list} == {f"q{i}" for i in range(1, 256)}


@pytest.mark.asyncio
async def test_worker_refuses_invalid_and_duplicate_requests_without_closing_ipc() -> None:
    holder, conn = ConnHolder(), _RecordingConn()
    holder.open_session(conn)
    dispatcher = WorkerDispatcher(WorkerGatewayBridge(holder))
    request = _request(ReqMethod.CHAT_SEND)
    frame = {"kind": KIND_REQUEST, "generation": holder.generation, "request_id": request.request_id,
             "dispatch_id": "original", "payload": dump_agent_request(request)}
    assert await dispatcher.handle(frame, conn)
    await asyncio.gather(*dispatcher._tasks)
    for dispatch_id, payload, code in [
        ("duplicate", frame["payload"], "DUPLICATE_REQUEST"),
        ("missing", None, "BAD_REQUEST"), ("invalid", {"req_method": "bogus"}, "BAD_REQUEST"),
    ]:
        assert await dispatcher.handle({**frame, "dispatch_id": dispatch_id, "payload": payload}, conn)
        completion = conn.sent[-1]
        assert completion["dispatch_id"] == dispatch_id and completion["code"] == code
        assert not completion["ok"] and not completion["delivered"]
    await dispatcher.mark_failed("load failed", code="CUSTOM_LOAD_ERROR")
    assert conn.sent[-1]["dispatch_id"] == "original" and conn.sent[-1]["code"] == "CUSTOM_LOAD_ERROR"
    await dispatcher.drain()


@pytest.mark.asyncio
async def test_worker_startup_failure_reaches_waiting_and_later_requests() -> None:
    holder = ConnHolder()
    dispatcher = WorkerDispatcher(WorkerGatewayBridge(holder))
    conn = _RecordingConn()
    holder.open_session(conn)
    await dispatcher._run_request(_request(ReqMethod.CHAT_SEND), holder.generation)
    await dispatcher.mark_failed("runtime initialization failed")
    await dispatcher._run_request(_request(ReqMethod.CHAT_SEND), holder.generation)
    assert not dispatcher._queued
    assert [frame["error"] for frame in conn.sent] == ["runtime initialization failed"] * 2
    assert [frame["code"] for frame in conn.sent] == ["RUNTIME_FAILED"] * 2


class _ScriptedConn:
    def __init__(self, message: object | None = None, *, hang: bool = False) -> None:
        self._message = message
        self._hang = hang
        self.closed = False

    async def recv(self) -> object:
        if self._hang:
            await asyncio.Event().wait()
        return self._message

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "match"),
    [
        ({"kind": "heartbeat", "protocol": 1}, "expected hello"),
        ({"kind": "hello", "protocol": 99}, "protocol mismatch"),
    ],
)
async def test_bring_up_closes_conn_when_hello_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    message: dict,
    match: str,
) -> None:
    conn = _ScriptedConn(message)
    monkeypatch.setattr("jiuwenswarm.server.supervisor.runtime_supervisor.endpoint_is_listening", lambda _path: True)

    async def _try_connect(path: str, timeout: float = 0.5) -> _ScriptedConn:
        _ = path, timeout
        return conn

    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.runtime_supervisor.try_connect",
        _try_connect,
    )
    supervisor = RuntimeSupervisor(Readiness(), socket_path=_socket_path(), max_restarts=0)
    with pytest.raises(RuntimeError, match=match):
        await supervisor._bring_up()
    assert conn.closed is True
    assert supervisor._conn is None
    assert supervisor.owns_process is False


@pytest.mark.asyncio
async def test_bring_up_closes_conn_when_hello_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _ScriptedConn(hang=True)
    monkeypatch.setattr("jiuwenswarm.server.supervisor.runtime_supervisor.endpoint_is_listening", lambda _path: True)

    async def _try_connect(path: str, timeout: float = 0.5) -> _ScriptedConn:
        _ = path, timeout
        return conn

    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.runtime_supervisor.try_connect",
        _try_connect,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.runtime_supervisor._HELLO_TIMEOUT",
        0.05,
    )
    supervisor = RuntimeSupervisor(Readiness(), socket_path=_socket_path(), max_restarts=0)
    with pytest.raises(asyncio.TimeoutError):
        await supervisor._bring_up()
    assert conn.closed is True
    assert supervisor._conn is None


async def _serve_one_session(server: IpcServer, holder: ConnHolder, dispatcher: WorkerDispatcher) -> None:
    conn = await server.accept()
    holder.open_session(conn)
    try:
        await _read_session(conn, dispatcher)
    except (OSError, asyncio.IncompleteReadError):
        await _retire_session(holder, dispatcher)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_ipc_drop_does_not_cancel_runtime_work() -> None:
    path = _socket_path()
    server = IpcServer(path)
    await server.start()
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    runtime = _FakeRuntime()
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    serve = asyncio.create_task(_serve_one_session(server, holder, dispatcher))
    try:
        client = await connect(path)
        await client.send({"kind": KIND_GATEWAY_ATTACH})
        for _ in range(50):
            if runtime.attached:
                break
            await asyncio.sleep(0.01)
        assert runtime.attached is True
        await client.close()
        await asyncio.wait_for(serve, 2)
        assert runtime.disconnects == []
    finally:
        if not serve.done():
            serve.cancel()
            await asyncio.gather(serve, return_exceptions=True)
        await server.close()


@pytest.mark.asyncio
async def test_explicit_gateway_detach_is_not_repeated_on_ipc_drop() -> None:
    path = _socket_path()
    server = IpcServer(path)
    await server.start()
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    runtime = _FakeRuntime()
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    serve = asyncio.create_task(_serve_one_session(server, holder, dispatcher))
    try:
        client = await connect(path)
        await client.send({"kind": KIND_GATEWAY_ATTACH})
        for _ in range(50):
            if runtime.attached:
                break
            await asyncio.sleep(0.01)
        await client.send({"kind": KIND_GATEWAY_DETACH, "remote": "front-stop"})
        for _ in range(50):
            if runtime.disconnects:
                break
            await asyncio.sleep(0.01)
        await client.close()
        await asyncio.wait_for(serve, 2)
        assert runtime.disconnects == []
    finally:
        if not serve.done():
            serve.cancel()
            await asyncio.gather(serve, return_exceptions=True)
        await server.close()


async def _spawn_stub_worker(
    path: str, *, bind_timeout: float = 10.0
) -> asyncio.subprocess.Process:
    """Spawn a stub Worker subprocess and wait until it binds its IPC endpoint.

    Startup runs a fresh interpreter plus JiuwenSwarm module imports, so a
    loaded CI runner can exceed a fixed 50x0.05s poll. The bound endpoint is
    owned by the Worker; the caller must tear it down afterwards. When the
    Worker never binds, it is reaped here so the failure path cannot leak a
    live subprocess or a held IPC endpoint.
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "jiuwenswarm.server.worker.main",
        "--socket",
        path,
        "--stub",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    deadline = time.monotonic() + bind_timeout
    while time.monotonic() < deadline:
        if endpoint_is_listening(path):
            return proc
        if proc.returncode is not None:
            break
        await asyncio.sleep(0.05)
    exit_code = proc.returncode
    state = "exited early" if exit_code is not None else "still starting"
    if exit_code is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 2)
        except asyncio.TimeoutError:
            proc.kill()
            await asyncio.wait_for(proc.wait(), 2)
    else:
        await proc.wait()
    stderr_tail = ""
    try:
        raw = await asyncio.wait_for(proc.stderr.read(), 1)
        stderr_tail = raw.decode("utf-8", errors="replace").strip()[-1000:]
    except (OSError, asyncio.TimeoutError):
        pass
    raise AssertionError(
        f"stub worker did not bind a socket ({state}, returncode={exit_code})"
        + (f"\nstderr:\n{stderr_tail}" if stderr_tail else "")
    )


async def _shutdown_resident_worker(path: str) -> None:
    """Ask a listening Worker to exit, then drop the IPC connection."""
    conn = await connect(path)
    try:
        await asyncio.wait_for(conn.recv(), 2)
        await conn.send({"kind": KIND_SHUTDOWN})
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_front_stop_leaves_spawned_worker_running() -> None:
    path = _socket_path()
    first_ready = Readiness()
    first_ready.mark_runtime_warming()
    first = RuntimeSupervisor(
        first_ready,
        socket_path=path,
        stub=True,
        max_restarts=0,
    )
    second: RuntimeSupervisor | None = None
    owned = None
    try:
        # Let the supervisor's startup timeout surface Worker diagnostics on a failed launch.
        await asyncio.wait_for(first.run_until_ipc_ready(), 40)
        assert await first_ready.wait_agent_ready(2) is True
        assert first.owns_process is True
        assert first.runtime_loaded is False
        instance = first.worker_instance
        assert instance
        owned = first._process
        await first.stop()
        assert owned is not None and owned.returncode is None
        second_ready = Readiness()
        second_ready.mark_runtime_warming()
        second = RuntimeSupervisor(
            second_ready,
            socket_path=path,
            stub=True,
            max_restarts=0,
        )
        await asyncio.wait_for(second.run_until_ipc_ready(), 5)
        assert second.owns_process is False
        assert second.worker_instance == instance
        assert second.runtime_loaded is True
        assert await second_ready.wait_agent_ready(2) is True
        await second.stop(terminate_worker=True)
        await asyncio.sleep(0.05)
        assert not endpoint_is_listening(path)
        assert await owned.wait(timeout=2) == 0
    finally:
        if not first._stopping:
            await first.stop(terminate_worker=True)
        if second is not None and not second._stopping:
            await second.stop()
        if endpoint_is_listening(path):
            try:
                await _shutdown_resident_worker(path)
            except (OSError, asyncio.TimeoutError):
                pass
        if owned is not None and owned.returncode is None:
            await owned.wait(timeout=2)
            if owned.returncode is None:
                await owned.stop()


@pytest.mark.asyncio
async def test_unix_socket_is_owner_only() -> None:
    if os.name == "nt":
        pytest.skip("unix socket mode applies to POSIX")
    path = _socket_path()
    server = IpcServer(path)
    await server.start()
    try:
        mode = os.stat(path).st_mode & 0o777
        assert mode == 0o600
        client = await connect(path)
        hello_task = asyncio.create_task(server.accept())
        conn = await asyncio.wait_for(hello_task, 2)
        await conn.close()
        await client.close()
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_supervisor_reattaches_without_spawning() -> None:
    path = _socket_path()
    proc = await _spawn_stub_worker(path)
    readiness = Readiness()
    readiness.mark_runtime_warming()
    supervisor = RuntimeSupervisor(
        readiness,
        socket_path=path,
        stub=True,
        max_restarts=0,
    )
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 5)
        assert supervisor.owns_process is False
        assert supervisor.worker_instance
        assert await readiness.wait_agent_ready(2) is True
        assert proc.returncode is None
    finally:
        await supervisor.stop()
        if proc.returncode is None and endpoint_is_listening(path):
            try:
                await _shutdown_resident_worker(path)
                await asyncio.wait_for(proc.wait(), 2)
            except (OSError, asyncio.TimeoutError):
                proc.terminate()
                await proc.wait()
        elif proc.returncode is None:
            proc.terminate()
            await proc.wait()


@pytest.mark.asyncio
async def test_shutdown_does_not_wait_out_a_stuck_runtime_load() -> None:
    release = threading.Event()
    entered = threading.Event()

    async def _load() -> object:
        await asyncio.to_thread(_block_until_released, entered, release)
        return {"runtime": "late"}

    task = asyncio.create_task(_load())
    assert await asyncio.to_thread(entered.wait, 1.0)
    started = time.monotonic()
    try:
        with pytest.raises(WorkerForceExit, match="runtime load did not drain"):
            await _runtime_for_shutdown(task, {"runtime": None}, timeout=0.2)
        assert time.monotonic() - started < 1.0
        assert task.cancelling()
    finally:
        release.set()
        await asyncio.wait({task}, timeout=1.0)


@pytest.mark.asyncio
async def test_shutdown_uses_runtime_that_finishes_loading() -> None:
    async def _load() -> str:
        return "ready"

    task = asyncio.create_task(_load())
    assert await _runtime_for_shutdown(task, {"runtime": None}, timeout=1.0) == "ready"


def _block_until_released(entered: threading.Event, release: threading.Event) -> None:
    entered.set()
    release.wait(timeout=2.0)


def test_front_and_supervisor_import_do_not_load_runtime() -> None:
    script = r"""
import os
import sys
os.environ["JIUWENSWARM_RUNTIME_WORKSPACE_READY"] = "1"
forbidden = (
    "openjiuwen",
    "jiuwenswarm.server.agent_ws_server",
    "jiuwenswarm.server.worker.lifecycle",
    "jiuwenswarm.server.worker.runtime_backend",
    "jiuwenswarm.server.worker.runtime_bootstrap",
    "jiuwenswarm.agents.harness",
)
import jiuwenswarm.server.ipc.protocol  # noqa: F401
import jiuwenswarm.server.supervisor.runtime_supervisor  # noqa: F401
import jiuwenswarm.server.worker.main  # noqa: F401
import jiuwenswarm.server.worker.service  # noqa: F401
import jiuwenswarm.server.app_agentserver  # noqa: F401
hits = [
    name for name in sys.modules
    if name in forbidden or any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden)
]
if hits:
    raise SystemExit("unexpected modules: " + ",".join(sorted(hits)[:20]))
"""
    result = __import__("subprocess").run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_worker_runtime_owner_imports_do_not_prepare_the_backend() -> None:
    """Ownership modules are safe to load before required preparation begins."""
    script = r"""
import sys
from jiuwenswarm.server.worker import lifecycle, runtime_backend, runtime_bootstrap
forbidden = (
    "openjiuwen",
    "jiuwenswarm.server.agent_ws_server",
    "agent_gateway.extensions.manager",
    "jiuwenswarm.agents.harness",
)
hits = [name for name in sys.modules
        if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden)]
if hits:
    raise SystemExit("unexpected modules: " + ",".join(sorted(hits)[:20]))
"""
    result = __import__("subprocess").run(
        [sys.executable, "-c", script], check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_worker_lifecycle_owns_runtime_construct() -> None:
    root = Path(__file__).resolve().parents[3]
    text = (root / "jiuwenswarm/server/worker/lifecycle.py").read_text(encoding="utf-8")
    assert "bind_transport=False" in text
    bootstrap = (root / "jiuwenswarm/server/worker/runtime_bootstrap.py").read_text(encoding="utf-8")
    assert "WorkerExecutionHost" in bootstrap


@pytest.mark.asyncio
async def test_recover_from_failed_restarts_resident_worker() -> None:
    path = _socket_path()
    proc = await _spawn_stub_worker(path)
    readiness = Readiness()
    readiness.mark_runtime_warming()
    capture = _Capture()
    supervisor = RuntimeSupervisor(
        readiness,
        forwarder=capture,
        socket_path=path,
        stub=True,
        max_restarts=3,
    )
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 5)
        assert await readiness.wait_agent_ready(2) is True
        assert supervisor.owns_process is False
        first_instance = supervisor.worker_instance
        assert first_instance
        # Simulate a broken resident Worker: the Runtime failed to load and
        # the supervisor marked the failure sticky, while the Worker process
        # stays alive on its socket (load failures never self-retry).
        await supervisor._handle({"kind": "readiness", "state": "FAILED", "reason": "no module named 'a4p'"})
        # The Front startup barrier may resume after the first FAILED frame.
        # Keep the control plane available on the validated Worker connection.
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 1)
        assert readiness.state is ReadinessState.FAILED and supervisor._fatal
        await supervisor.dispatch_parsed_request(object(), _request(ReqMethod.CHAT_SEND), asyncio.Lock())
        assert capture.frames[-1]["body"]["details"]["code"] == "RUNTIME_FAILED"
        assert await supervisor.recover_from_failed(timeout=15) is True
        assert readiness.state is ReadinessState.AGENT_READY
        for _ in range(150):
            if supervisor.worker_instance != first_instance:
                break
            await asyncio.sleep(0.1)
        assert supervisor.worker_instance != first_instance
        assert supervisor.owns_process is True
    finally:
        await supervisor.stop(terminate_worker=True)
        if proc.returncode is None and endpoint_is_listening(path):
            try:
                await _shutdown_resident_worker(path)
                await asyncio.wait_for(proc.wait(), 2)
            except (OSError, asyncio.TimeoutError):
                proc.terminate()
                await proc.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("validated", [False, True], ids=["unvalidated", "unregistered"])
async def test_failed_startup_refuses_unpublished_worker(monkeypatch, validated) -> None:
    supervisor = RuntimeSupervisor(Readiness())

    async def report_failed():
        supervisor._conn = _RecordingConn()
        supervisor._validated_conn = supervisor._conn if validated else None
        supervisor._apply_readiness({"state": "FAILED", "reason": "startup interrupted"})
        supervisor._ipc_ready.set()

    monkeypatch.setattr(supervisor, "_supervise", report_failed)
    with pytest.raises(RuntimeError, match="startup interrupted"):
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("PID identity changed"), PermissionError("access denied")])
async def test_health_retirement_failure_marks_failed_and_wakes_waiters(monkeypatch, error) -> None:
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness)

    async def bring_up() -> None:
        supervisor._conn = _RecordingConn()

    async def pump() -> None:
        supervisor._unhealthy_reason = "worker business loop stalled"
        raise ConnectionError("ipc closed")

    async def retire() -> None:
        raise error

    monkeypatch.setattr(supervisor, "_bring_up", bring_up)
    monkeypatch.setattr(supervisor, "_pump", pump)
    monkeypatch.setattr(supervisor, "_retire_unhealthy_worker", retire)
    supervisor._loop_task = asyncio.create_task(supervisor._supervise())
    await asyncio.wait_for(supervisor._loop_task, 1)
    assert readiness.state is ReadinessState.FAILED
    assert supervisor._conn is None and supervisor._ipc_ready.is_set()
    assert not supervisor._retryable_failure
    assert supervisor._automatic_recovery_task is None
    with pytest.raises(RuntimeError, match="unhealthy Worker could not be retired"):
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("PID identity changed"), PermissionError("access denied")])
async def test_final_shutdown_failure_still_cleans_ipc_and_tasks(monkeypatch, error) -> None:
    closed = asyncio.Event()

    class Connection(_RecordingConn):
        async def close(self) -> None:
            closed.set()

    async def shutdown(*, deadline) -> None:
        raise error

    supervisor = RuntimeSupervisor(Readiness())
    supervisor._conn = Connection()
    side_task = asyncio.create_task(asyncio.Event().wait())
    supervisor._side_tasks = [side_task]
    monkeypatch.setattr(supervisor, "_shutdown_owned_worker", shutdown)
    with pytest.raises(type(error), match=str(error)):
        await asyncio.wait_for(supervisor.stop(terminate_worker=True), 1)
    assert closed.is_set() and side_task.cancelled()
    assert supervisor._stopping and supervisor._conn is None
    assert supervisor._ipc_ready.is_set()


@pytest.mark.asyncio
async def test_shutdown_eof_resolves_ack_waiter_during_failed_recovery(monkeypatch) -> None:
    supervisor = RuntimeSupervisor(Readiness())
    supervisor._shutdown_done = asyncio.get_running_loop().create_future()
    supervisor._fatal = True

    async def bring_up() -> None:
        supervisor._conn = _RecordingConn()

    async def pump() -> None:
        raise ConnectionError("worker exited before shutdown.done")

    monkeypatch.setattr(supervisor, "_bring_up", bring_up)
    monkeypatch.setattr(supervisor, "_pump", pump)
    await supervisor._supervise()
    assert not supervisor._terminating and not supervisor._stopping
    outcome = supervisor._shutdown_done.result()
    assert outcome["ok"] is False
    assert "closed before shutdown acknowledgement" in outcome["error"]


@pytest.mark.asyncio
async def test_ipc_drop_runs_gateway_disconnect_once() -> None:
    path = _socket_path()
    server = IpcServer(path)
    await server.start()
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    runtime = _FakeRuntime()
    await dispatcher.bind_runtime(runtime)
    serve = asyncio.create_task(_serve_one_session(server, holder, dispatcher))
    try:
        client = await connect(path)
        await client.send({"kind": KIND_GATEWAY_ATTACH})
        for _ in range(50):
            if runtime.attached:
                break
            await asyncio.sleep(0.01)
        assert runtime.attached is True
        await client.close()
        await asyncio.wait_for(serve, 2)
        assert runtime.disconnects == []
    finally:
        if not serve.done():
            serve.cancel()
            await asyncio.gather(serve, return_exceptions=True)
        await server.close()

@pytest.mark.asyncio
async def test_recovery_dispatch_waits_for_the_replacement_hello(monkeypatch) -> None:
    capture = _Capture()
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, socket_path=_socket_path(), stub=True, forwarder=capture,
                                   connect_timeout=20, max_restarts=0)
    resume = asyncio.Event()
    negotiating = asyncio.Event()
    tasks = []
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 25)
        await asyncio.wait_for(readiness.wait_agent_ready(), 5)
        old_pid = supervisor._worker_pid
        supervisor._unhealthy_reason = "retire generation for test"
        await supervisor._conn.close()
        await asyncio.wait_for(asyncio.shield(supervisor._loop_task), 15)
        assert readiness.state is ReadinessState.FAILED and supervisor._ipc_ready.is_set()

        connect_resident = supervisor._connect_resident

        async def delayed_handshake():
            handshake = await connect_resident()
            negotiating.set()
            await resume.wait()
            return handshake

        monkeypatch.setattr(supervisor, "_connect_resident", delayed_handshake)
        recovery = asyncio.create_task(supervisor.recover_from_failed(timeout=20))
        tasks.append(recovery)
        await asyncio.wait_for(negotiating.wait(), 25)
        assert not supervisor._ipc_ready.is_set()
        assert supervisor._validated_conn is None
        chat = _request(ReqMethod.CHAT_SEND, is_stream=True)
        dispatch = asyncio.create_task(supervisor.dispatch_parsed_request(object(), chat, asyncio.Lock()))
        tasks.append(dispatch)
        # Even a waiter awakened by an earlier signal must recheck the handshake.
        supervisor._ipc_ready.set()
        await asyncio.sleep(0.05)
        assert not dispatch.done() and not supervisor._pending
        assert not capture.frames
        resume.set()
        assert await recovery
        await asyncio.wait_for(dispatch, 5)
        assert supervisor._worker_pid != old_pid
        assert supervisor._generation == 2
        assert any(f.get("request_id") == chat.request_id and f.get("echo") == ReqMethod.CHAT_SEND.value
                   for f in capture.frames)
    finally:
        resume.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await supervisor.stop(terminate_worker=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("state, expected", [
    ("warming", "RUNTIME_WARMING"), ("fatal", "RUNTIME_FAILED"),
    ("initialization", "MODEL_PREPARATION_FAILED"),
    ("backoff", "WORKER_UNSTABLE"), ("stop", "RUNTIME_DRAINING"),
])
async def test_dispatch_reports_current_ipc_state_when_woken(state, expected) -> None:
    capture = _Capture()
    supervisor = RuntimeSupervisor(Readiness(), forwarder=capture, connect_timeout=0.05)
    supervisor._loop_task = asyncio.create_task(asyncio.Event().wait())  # control handshake completion
    request = _request(ReqMethod.CHAT_SEND, is_stream=True)
    dispatch = asyncio.create_task(supervisor.dispatch_parsed_request(object(), request, asyncio.Lock()))
    try:
        await asyncio.sleep(0)
        if state == "initialization":
            supervisor._apply_readiness({
                "state": "FAILED", "reason": "required model unavailable", "code": "MODEL_PREPARATION_FAILED",
            })
        if state in ("fatal", "backoff"):
            supervisor._fatal = True
            supervisor._crash_retry_at = time.monotonic() + 20 if state == "backoff" else 0
        if state == "stop":
            supervisor._stopping = True
        supervisor._ipc_ready.set()
        await asyncio.wait_for(dispatch, 2)
        assert len(capture.frames) == 1
        assert capture.frames[0]["body"]["details"]["code"] == expected
    finally:
        dispatch.cancel()
        supervisor._loop_task.cancel()
        await asyncio.gather(dispatch, supervisor._loop_task, return_exceptions=True)
