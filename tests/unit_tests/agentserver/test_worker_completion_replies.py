# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Completion reply backpressure must not block inbound IPC control frames."""

from __future__ import annotations

import asyncio
import json
import logging
from multiprocessing import Pipe
import socket
import threading
import time
from contextlib import asynccontextmanager

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.ipc.protocol import (
    IpcError, KIND_CANCEL, KIND_DELIVERY_ACK, KIND_REQUEST, KIND_REQUEST_DONE_ACK,
    KIND_SHUTDOWN, KIND_SHUTDOWN_DONE, dump_agent_request,
)
from jiuwenswarm.server.ipc.stream import PipeConnection, StreamConnection
from jiuwenswarm.server.worker import dispatcher as dispatcher_module
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.gateway_bridge import ConnHolder, WorkerGatewayBridge
from jiuwenswarm.server.worker.service import _read_session


test_logger = logging.getLogger(__name__)


async def _until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.002)


def _receipt(bridge, dispatch_id="completed", generation=1):
    return {"kind": KIND_REQUEST_DONE_ACK, "dispatch_id": dispatch_id,
            "generation": generation, "worker_instance": bridge.events.instance}


class _BlockedConnection:
    def __init__(self, *, fail=False):
        self.inbound = asyncio.Queue()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.sent = []
        self.fail = fail

    async def recv(self):
        return await self.inbound.get()

    async def send(self, frame):
        self.started.set()
        await self.release.wait()
        if self.fail:
            raise ConnectionError("injected write failure")
        self.sent.append(frame)


@pytest.mark.asyncio
async def test_duplicate_receipts_share_a_bounded_inflight_reply(monkeypatch):
    monkeypatch.setattr(dispatcher_module, "_COMPLETION_REPLY_LIMIT", 3)
    holder, conn = ConnHolder(), _BlockedConnection()
    holder.open_session(conn)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    try:
        for _ in range(1000):
            await dispatcher.handle(_receipt(bridge), conn)
        await asyncio.wait_for(conn.started.wait(), 1)
        for dispatch_id in ["second", "third"]:
            await dispatcher.handle(_receipt(bridge, dispatch_id), conn)
        with pytest.raises(IpcError, match="completion reply backlog exceeded"):
            await dispatcher.handle(_receipt(bridge, "overflow"), conn)
        conn.release.set()
        await _until(lambda: len(conn.sent) == 3)
        assert [frame["dispatch_id"] for frame in conn.sent] == ["completed", "second", "third"]
        assert all(frame["acknowledged"] for frame in conn.sent)
    finally:
        await dispatcher.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "write", "overflow"])
async def test_reply_failure_retires_session_and_preserves_accepted_work(monkeypatch, failure):
    monkeypatch.setattr(dispatcher_module, "_COMPLETION_REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(dispatcher_module, "_COMPLETION_REPLY_LIMIT", 1)
    holder, conn = ConnHolder(), _BlockedConnection(fail=failure == "write")
    holder.open_session(conn)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    started, release = asyncio.Event(), asyncio.Event()

    class Runtime:
        async def dispatch_parsed_request(self, ws, request, lock):
            started.set()
            await release.wait()

    await dispatcher.bind_runtime(Runtime())
    await dispatcher.mark_ready()
    request = AgentRequest(request_id="active", req_method=ReqMethod.CHAT_SEND,
                           session_id="session", is_stream=True, params={"query": "wait"})
    await dispatcher.handle({"kind": KIND_REQUEST, "generation": 1, "dispatch_id": "active",
                             "payload": dump_agent_request(request)}, conn)
    await asyncio.wait_for(started.wait(), 1)
    receiver = asyncio.create_task(_read_session(conn, dispatcher))
    try:
        await conn.inbound.put(_receipt(bridge))
        await asyncio.wait_for(conn.started.wait(), 1)
        if failure == "write":
            conn.release.set()
        elif failure == "overflow":
            await conn.inbound.put(_receipt(bridge, "second"))
        match = {"timeout": "send timed out", "write": "send failed", "overflow": "backlog exceeded"}[failure]
        with pytest.raises(IpcError, match=match):
            await asyncio.wait_for(receiver, 1)
        await dispatcher.retire_generation(holder.close_session())
        assert dispatcher._completion_reply_sender is None
        assert len(dispatcher._tasks) == 1
        assert not next(iter(dispatcher._tasks)).done()

        new = _BlockedConnection()
        new.release.set()
        holder.open_session(new)
        await dispatcher.handle(_receipt(bridge, generation=1), new)
        await dispatcher.handle(_receipt(bridge, generation=2), new)
        await _until(lambda: bool(new.sent))
        assert len(new.sent) == 1
        assert new.sent[0]["generation"] == 2
        assert not conn.sent
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        release.set()
        await dispatcher.drain()


@pytest.mark.asyncio
async def test_generation_retirement_discards_blocked_replies():
    holder, conn = ConnHolder(), _BlockedConnection()
    holder.open_session(conn)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    try:
        await dispatcher.handle(_receipt(bridge), conn)
        await asyncio.wait_for(conn.started.wait(), 1)
        sender = dispatcher._completion_reply_sender
        await dispatcher.retire_generation(holder.close_session())
        assert sender._task.done()
        assert not sender._pending
        conn.release.set()
        await asyncio.sleep(0)
        assert not conn.sent
    finally:
        await dispatcher.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_shutdown_reply_flush_is_bounded_and_cancellable(cancel):
    holder, conn = ConnHolder(), _BlockedConnection()
    holder.open_session(conn)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    await dispatcher.handle(_receipt(bridge), conn)
    await asyncio.wait_for(conn.started.wait(), 1)
    sender = dispatcher._completion_reply_sender
    drain = asyncio.create_task(dispatcher.drain(timeout=0.02 if not cancel else 5))
    try:
        if cancel:
            await asyncio.sleep(0.005)
            drain.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(drain, 0.3)
        else:
            assert await asyncio.wait_for(drain, 0.3)
        assert sender._task.done()
        assert not sender._pending
        assert dispatcher._completion_reply_sender is None
        assert not conn.sent
    finally:
        drain.cancel()
        await asyncio.gather(drain, return_exceptions=True)
        await dispatcher.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("shutdown", ["session", "drain"])
async def test_normal_shutdown_finishes_native_reply_before_shutdown_done(shutdown):
    worker_native, front_native = Pipe()
    conn, front = PipeConnection(worker_native), PipeConnection(front_native)
    holder = ConnHolder()
    holder.open_session(conn)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    started, release = threading.Event(), threading.Event()
    native_send = conn._send_bytes_locked

    def gated_send(frame, message=None, issued_at=None):
        started.set()
        if not release.wait(2):
            raise TimeoutError("test did not release native write")
        native_send(frame, message, issued_at)

    conn._send_bytes_locked = gated_send
    task = None
    try:
        if shutdown == "session":
            task = asyncio.create_task(_read_session(conn, dispatcher))
            await front.send(_receipt(bridge))
        else:
            await dispatcher.handle(_receipt(bridge), conn)
        await _until(started.is_set)
        if shutdown == "session":
            await front.send({"kind": KIND_SHUTDOWN, "generation": 1})
        else:
            task = asyncio.create_task(dispatcher.drain())
        await asyncio.sleep(0.02)
        assert not task.done()
        release.set()
        result = await asyncio.wait_for(task, 1)
        assert result is (shutdown == "drain")
        await conn.send({"kind": KIND_SHUTDOWN_DONE, "ok": True})
        assert (await asyncio.wait_for(front.recv(), 1))["acknowledged"] is True
        assert (await asyncio.wait_for(front.recv(), 1))["kind"] == KIND_SHUTDOWN_DONE
    finally:
        release.set()
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await dispatcher.drain()
        await asyncio.gather(conn.close(), front.close())


@asynccontextmanager
async def _tcp_pair():
    accepted = asyncio.get_running_loop().create_future()
    server = await asyncio.start_server(lambda reader, writer: accepted.set_result((reader, writer)),
                                        "127.0.0.1", 0)
    front_reader, front_writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
    worker_reader, worker_writer = await accepted
    # A paused reader and bounded send buffer establish real backpressure.
    # Keep the receive window autotuned so resume does not retain tiny-window stalls.
    worker_writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 0)
    worker_writer.transport.set_write_buffer_limits(high=4096, low=2048)
    worker = StreamConnection(worker_reader, worker_writer)
    front = StreamConnection(front_reader, front_writer)
    try:
        yield worker, front, worker_writer, front_writer
    finally:
        try:
            # Older Selector transports cannot abort again after connection_lost.
            # Open peers still need an abort to discard the paused output backlog.
            for writer in (worker_writer, front_writer):
                if not writer.is_closing():
                    writer.transport.abort()
            await asyncio.wait_for(asyncio.gather(worker.close(), front.close()), 3)
        finally:
            server.close()
            await server.wait_closed()


def test_tcp_pair_cleanup_accepts_already_closed_selector_transports():
    async def close_peers():
        async with _tcp_pair() as (worker, front, _worker_writer, _front_writer):
            await asyncio.gather(worker.close(), front.close())

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(close_peers())


@pytest.mark.asyncio
async def test_tcp_reply_backpressure_keeps_delivery_ack_cancel_and_shutdown_consumable() -> None:
    """Keep inbound control responsive while a real TCP send is blocked."""
    async with _tcp_pair() as (conn, front, worker_writer, front_writer):
        holder = ConnHolder()
        holder.open_session(conn)
        bridge = WorkerGatewayBridge(holder)
        consumed = []
        bridge.acknowledge = lambda frame: consumed.append(frame)
        dispatcher = WorkerDispatcher(bridge)
        cancelled = asyncio.Event()

        class Runtime:
            async def dispatch_parsed_request(self, ws, request, lock):
                if request.req_method == ReqMethod.CHAT_CANCEL:
                    cancelled.set()
                else:
                    for index in range(16):
                        await ws.send(json.dumps({"request_id": request.request_id, "is_stream": True,
                                                  "index": index, "payload": "x" * (2 * 1024 * 1024)}))

        await dispatcher.bind_runtime(Runtime())
        await dispatcher.mark_ready()
        receiver = asyncio.create_task(_read_session(conn, dispatcher))
        front_pump = None
        front_writer.transport.pause_reading()
        try:
            request = AgentRequest(request_id="other-stream", session_id="other-session",
                                   req_method=ReqMethod.CHAT_SEND, params={"query": "output"}, is_stream=True)
            await front.send({"kind": KIND_REQUEST, "generation": 1, "dispatch_id": "other-stream",
                              "payload": dump_agent_request(request)})
            await _until(lambda: worker_writer.transport.get_write_buffer_size() > 4096)
            await asyncio.sleep(0.1)
            assert worker_writer.transport.get_write_buffer_size() > 4096
            await front.send(_receipt(bridge))
            for index in range(257):
                await front.send({"kind": KIND_DELIVERY_ACK, "generation": 1,
                                  "wire_id": f"wire-{index}", "delivered": True})
            await _until(lambda: len(consumed) == 257 or receiver.done())
            assert len(consumed) == 257
            await _until(lambda: not conn._pending or receiver.done())
            assert not conn._reader_error
            assert not conn._pending
            await front.send({"kind": KIND_CANCEL, "generation": 1, "request_id": "cancel",
                              "session_id": "other-session"})
            await asyncio.wait_for(cancelled.wait(), 1)
            await front.send({"kind": KIND_SHUTDOWN, "generation": 1})
            await _until(lambda: dispatcher.shutdown_requested)
            assert worker_writer.transport.get_write_buffer_size() > 4096
            # Release the artificial send cap after asserting blocked output
            # and inbound control consumption, then drain with a healthy window.
            worker_writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024 * 1024)
            front_writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            front_writer.transport.resume_reading()

            async def read_reply():
                while (await front.recv())["kind"] != KIND_REQUEST_DONE_ACK:
                    pass

            front_pump = asyncio.create_task(read_reply())
            deadline = dispatcher_module._COMPLETION_REPLY_TIMEOUT + 2
            assert await asyncio.wait_for(receiver, deadline) is False
            await asyncio.wait_for(front_pump, deadline)
            assert dispatcher._completion_reply_sender is None
            test_logger.info("Consumed inbound control under TCP backpressure and drained completion replies")
        finally:
            if front_pump is not None:
                front_pump.cancel()
                await asyncio.gather(front_pump, return_exceptions=True)
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
            await dispatcher.drain(timeout=1)


@pytest.mark.skip(reason="The I/O thread can miss the completion reply deadline under heavy CI load")
@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["tcp", "resident"])
async def test_reply_deadline_does_not_depend_on_business_loop(transport, tmp_path, monkeypatch):
    from tests.unit_tests.agentserver.test_stream_heartbeat import _pair

    monkeypatch.setattr(dispatcher_module, "_COMPLETION_REPLY_TIMEOUT", 0.05)
    async with _pair(transport, tmp_path) as (conn, front):
        holder = ConnHolder()
        holder.open_session(conn)
        bridge = WorkerGatewayBridge(holder)
        dispatcher = WorkerDispatcher(bridge)
        entered, written = threading.Event(), threading.Event()
        original_send = conn._send

        async def delayed_send(*args, **kwargs):
            entered.set()
            await asyncio.sleep(0.01)
            await original_send(*args, **kwargs)
            written.set()

        monkeypatch.setattr(conn, "_send", delayed_send)
        try:
            peer_beat = front.liveness_snapshot()[1]
            await dispatcher.handle(_receipt(bridge), conn)
            sender = dispatcher._completion_reply_sender
            await _until(entered.is_set)
            assert sender._task.get_loop() is conn.io_loop
            assert conn.io_loop is not asyncio.get_running_loop()
            assert sender.failure.get_loop() is asyncio.get_running_loop()
            time.sleep(0.2)
            assert written.is_set(), "the I/O loop must finish while business is blocked"
            await asyncio.sleep(0.02)
            assert not sender.failure.done(), "business delay must not turn a completed write into a timeout"
            assert (await asyncio.wait_for(front.recv(), 1))["acknowledged"] is True
            assert front.liveness_snapshot()[1] == peer_beat, "I/O replies must not claim business recovery"
        finally:
            await dispatcher.drain(timeout=1)


@pytest.mark.asyncio
async def test_completion_reply_does_not_claim_worker_business_recovery():
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(Readiness())
    supervisor._worker_last_beat = 100.0
    supervisor._worker_beat_received_at = 100.0
    supervisor._worker_stall_context = {"phase": "blocked"}
    await supervisor._handle({"kind": KIND_REQUEST_DONE_ACK, "generation": 1,
                              "dispatch_id": "completed", "acknowledged": True}, received_at=200.0)
    assert supervisor._worker_last_beat == supervisor._worker_beat_received_at == 100.0
    assert supervisor._worker_stall_context == {"phase": "blocked"}


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["tcp", "resident"])
async def test_reply_write_deadline_excludes_business_write_lock(transport, tmp_path, monkeypatch):
    from jiuwenswarm.server.ipc.io_loop import on_loop
    from tests.unit_tests.agentserver.test_stream_heartbeat import _pair

    monkeypatch.setattr(dispatcher_module, "_COMPLETION_REPLY_TIMEOUT", 0.05)
    async with _pair(transport, tmp_path) as (conn, front):
        holder = ConnHolder()
        holder.open_session(conn)
        bridge = WorkerGatewayBridge(holder)
        dispatcher = WorkerDispatcher(bridge)
        await on_loop(conn.io_loop, conn._write_lock.acquire())
        try:
            await dispatcher.handle(_receipt(bridge), conn)
            sender = dispatcher._completion_reply_sender
            await asyncio.sleep(0.15)
            assert not sender.failure.done()
            conn.io_loop.call_soon_threadsafe(conn._write_lock.release)
            assert (await asyncio.wait_for(front.recv(), 1))["acknowledged"] is True
        finally:
            if conn._write_lock.locked():
                conn.io_loop.call_soon_threadsafe(conn._write_lock.release)
            await dispatcher.drain(timeout=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["tcp", "resident"])
async def test_reply_waits_for_business_capacity_without_retiring_healthy_ipc(transport, tmp_path, monkeypatch):
    from jiuwenswarm.server.ipc import stream
    from tests.unit_tests.agentserver.test_ipc_control_isolation import _negotiate, _reply
    from tests.unit_tests.agentserver.test_stream_heartbeat import _pair

    monkeypatch.setattr(dispatcher_module, "_COMPLETION_REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 1)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 1)
    async with _pair(transport, tmp_path) as (conn, front):
        await _negotiate(conn, front)
        _reply(conn)
        holder = ConnHolder()
        holder.open_session(conn)
        bridge = WorkerGatewayBridge(holder)
        dispatcher = WorkerDispatcher(bridge)
        await conn.send({"kind": "wire", "payload": "fills peer business capacity"})
        try:
            await dispatcher.handle(_receipt(bridge), conn)
            sender = dispatcher._completion_reply_sender
            await asyncio.sleep(0.15)
            assert not sender.failure.done(), "waiting for peer business consumption is not a transport timeout"
            assert (await front.probe_heartbeat(0.3, correlated=True)).state == "received"
            assert (await front.recv())["kind"] == "wire"
            reply = await asyncio.wait_for(front.recv(), 1)
            assert reply["kind"] == KIND_REQUEST_DONE_ACK and reply["acknowledged"] is True
            await _until(lambda: not sender._pending)
        finally:
            await dispatcher.drain(timeout=1)
