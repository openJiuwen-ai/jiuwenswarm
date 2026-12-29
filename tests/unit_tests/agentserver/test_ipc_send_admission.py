# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bound outgoing IPC pressure and keep cancellation admissible."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import inspect

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.ipc import stream
from jiuwenswarm.server.ipc.io_loop import on_loop
from jiuwenswarm.server.ipc.protocol import KIND_CANCEL, KIND_REQUEST, KIND_SHUTDOWN
from jiuwenswarm.server.supervisor import runtime_supervisor as supervisor_module
from jiuwenswarm.server.worker.event_store import WorkerEventStore
from tests.unit_tests.agentserver.test_inflight_stream_recovery import Connection, Gateway, _front, _request
from tests.unit_tests.agentserver.test_ipc_control_isolation import _message, _negotiate, _reply, _until
from tests.unit_tests.agentserver.test_stream_heartbeat import _pair

pytestmark = pytest.mark.asyncio


async def _retained_encoded_bytes(conn):
    async def snapshot():
        frames = {}
        for task in asyncio.all_tasks():
            coroutine = task.get_coro()
            while inspect.iscoroutine(coroutine):
                frame = coroutine.cr_frame
                if frame is not None and frame.f_code.co_name == "_send":
                    if frame.f_locals.get("self") is conn:
                        data = frame.f_locals.get("frame")
                        if isinstance(data, bytes):
                            frames[id(data)] = len(data)
                coroutine = coroutine.cr_await
        return sum(frames.values())
    return await on_loop(conn.io_loop, snapshot())


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_encoded_waiting_sends_have_a_total_byte_bound(transport, tmp_path, monkeypatch, request):
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 1)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 1)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)
        await front.send(_message(0))
        await _until(lambda: worker.diagnostics()["receive_pending"] == 1)
        content = "x" * (1024 * 1024)
        sends = [asyncio.create_task(front.send({"kind": "wire", "index": i, "content": content}))
                 for i in range(72)]
        try:
            await asyncio.sleep(.6)
            retained = await _retained_encoded_bytes(front)
            request.node.user_properties.append(("encoded_waiting_bytes", retained))
            request.node.user_properties.append(("send_pending_bytes", front.diagnostics()["send_pending_bytes"]))
            assert retained <= 64 * 1024 * 1024, {"encoded_waiting_bytes": retained}
            assert any(task.done() and task.exception() is not None for task in sends)
            assert (await front.probe_heartbeat(.5, correlated=True)).state == "received"
            assert worker.diagnostics()["receive_pending"] == 1
        finally:
            for task in sends:
                task.cancel()
            await asyncio.gather(*sends, return_exceptions=True)
        await _until(lambda: front.diagnostics()["send_pending"] == 0)
        assert front.diagnostics()["send_pending_bytes"] == 0
        assert await worker.recv() == _message(0)
        await asyncio.wait_for(front.send(_message(99)), 1)
        assert await worker.recv() == _message(99)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_pending_send_count_is_checked_before_encoding(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 1)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 1)
    monkeypatch.setattr(stream, "_SEND_PENDING_MESSAGES", 4, raising=False)
    encoded = []
    original = stream.encode_frame

    def observe(message):
        if message.get("budget_probe"):
            encoded.append(message["sequence"])
        return original(message)

    monkeypatch.setattr(stream, "encode_frame", observe)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        await front.send(_message(0))
        await _until(lambda: worker.diagnostics()["receive_pending"] == 1)
        sends = [asyncio.create_task(front.send({**_message(i), "budget_probe": True})) for i in range(12)]
        try:
            await asyncio.sleep(.15)
            assert len(encoded) == 4, encoded
            rejected = [task for task in sends if task.done() and task.exception() is not None]
            assert len(rejected) == 8
            assert all(type(task.exception()).__name__ == "IpcSendBusy" for task in rejected)
            assert not front._closed
        finally:
            for task in sends:
                task.cancel()
            await asyncio.gather(*sends, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("kind", [KIND_CANCEL, KIND_REQUEST, KIND_SHUTDOWN])
async def test_cancel_and_shutdown_have_reserved_business_capacity(transport, kind, tmp_path, request):
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)

        async def fill():
            for i in range(300):
                await front.send(_message(i))

        filling = asyncio.create_task(fill())
        try:
            await _until(lambda: worker.diagnostics()["receive_pending"] >= 248)
            await asyncio.sleep(.1)
            assert not filling.done()
            queued = worker.diagnostics()["receive_pending"]
            request.node.user_properties.append(("ordinary_pending_before_priority", queued))
            frame = {"kind": kind, "generation": 1, "request_id": "stop", "dispatch_id": "stop"}
            if kind == KIND_REQUEST:
                frame["payload"] = {"req_method": ReqMethod.CHAT_CANCEL.value, "params": {}}
            await asyncio.wait_for(front.send(frame), .5)
            await _until(lambda: worker.diagnostics()["receive_pending"] == queued + 1)
            assert (await front.probe_heartbeat(.5, correlated=True)).state == "received"
            filling.cancel()
            await asyncio.gather(filling, return_exceptions=True)
            # Preserve arrival order: cancellation cannot overtake a request
            # whose dispatch identity has not yet been registered by the Worker.
            assert [(await worker.recv())["sequence"] for _ in range(queued)] == [f"{i:06d}" for i in range(queued)]
            assert await worker.recv() == frame
        finally:
            filling.cancel()
            await asyncio.gather(filling, return_exceptions=True)


@pytest.mark.parametrize("limit", ["count", "bytes"])
async def test_front_admission_bounds_requests_and_preserves_cancel_capacity(limit, monkeypatch):
    monkeypatch.setattr(supervisor_module, "_DISPATCH_PENDING_MESSAGES", 2, raising=False)
    monkeypatch.setattr(supervisor_module, "_DISPATCH_PENDING_BYTES", 1200 if limit == "bytes" else 64 * 1024 * 1024,
                        raising=False)
    conn, gateway = Connection(), Gateway()
    supervisor = _front(conn)

    async def history(_request):
        return None

    monkeypatch.setattr(supervisor, "_capture_failure_history_revision", history)
    normal = [replace(_request(), request_id=f"normal-{i}", params={"query": "x" * 600}) for i in range(5)]
    sends = [asyncio.create_task(supervisor.dispatch_parsed_request(gateway, req, asyncio.Lock())) for req in normal]
    try:
        await asyncio.sleep(.1)
        expected = 1 if limit == "bytes" else 2
        assert len(conn.frames) == expected, len(conn.frames)
        assert len([frame for frame in gateway.frames if frame["body"]["details"].get("code") == "RUNTIME_QUEUE_FULL"]) == 5 - expected
        cancel = replace(_request(stream=False), request_id="cancel", req_method=ReqMethod.CHAT_CANCEL)
        stopping = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, cancel, asyncio.Lock()))
        sends.append(stopping)
        await _until(lambda: any(frame.get("request_id") == "cancel" for frame in conn.frames))
        assert not stopping.done()
        assert not conn.closed and not any(stream.recovery for stream in supervisor._streams.values())
    finally:
        for task in sends:
            task.cancel()
        await asyncio.gather(*sends, return_exceptions=True)
        await supervisor._cancel_side_tasks()
    assert not supervisor._pending and not supervisor._streams


async def test_worker_keeps_cancel_slots_when_dispatch_and_retention_are_full():
    store = WorkerEventStore()
    for i in range(2048):
        request = replace(_request(), request_id=f"normal-{i}")
        record = store.register(request, str(i))
        record.awaiting_completion_ack = True
        if i < 1024:
            store.finish(str(i))
    assert sum(record.active for record in store.records.values()) == 1024
    assert supervisor_module._DISPATCH_PENDING_MESSAGES == 1024
    with pytest.raises(ValueError, match="worker dispatch limit reached"):
        store.register(replace(_request(), request_id="overflow"), "overflow")
    for i in range(8):
        cancel = replace(_request(stream=False), request_id=f"cancel-{i}", req_method=ReqMethod.CHAT_CANCEL)
        assert store.register(cancel, f"cancel-{i}").active
    with pytest.raises(ValueError):
        store.register(replace(cancel, request_id="cancel-overflow"), "cancel-overflow")
    assert len(store.records) == 2056


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_cancel_has_reserved_byte_capacity_without_consuming_normal_frames(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(stream, "_STREAM_PENDING_BYTES", 4096)
    monkeypatch.setattr(stream, "_PIPE_PENDING_BYTES", 4096)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)

        async def fill():
            for i in range(300):
                await front.send({"kind": "wire", "sequence": i, "body": "x" * 600})

        filling = asyncio.create_task(fill())
        try:
            await _until(lambda: worker.diagnostics()["receive_pending_bytes"] >= 1900)
            await asyncio.sleep(.1)
            queued = worker.diagnostics()["receive_pending"]
            assert not filling.done() and queued < 248
            cancel = {"kind": KIND_CANCEL, "request_id": "stop", "generation": 1}
            await asyncio.wait_for(front.send(cancel), .5)
            await _until(lambda: worker.diagnostics()["receive_pending"] == queued + 1)
            assert (await front.probe_heartbeat(.5, correlated=True)).state == "received"
            filling.cancel()
            await asyncio.gather(filling, return_exceptions=True)
            assert [(await worker.recv())["sequence"] for _ in range(queued)] == list(range(queued))
            assert await worker.recv() == cancel
        finally:
            filling.cancel()
            await asyncio.gather(filling, return_exceptions=True)


async def test_local_transport_rejection_is_not_an_uncertain_send(monkeypatch):
    from jiuwenswarm.server.ipc.protocol import IpcSendBusy

    class BusyConnection(Connection):
        async def send(self, _frame):
            raise IpcSendBusy("IPC pending send byte limit reached")

    conn, gateway = BusyConnection(), Gateway()
    supervisor = _front(conn)

    async def history(_request):
        return None

    monkeypatch.setattr(supervisor, "_capture_failure_history_revision", history)
    await asyncio.wait_for(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()), 1)
    assert gateway.frames[-1]["body"]["details"]["code"] == "RUNTIME_QUEUE_FULL"
    assert not conn.closed and not supervisor._pending and not supervisor._streams
    assert supervisor._dispatch_budget.messages == supervisor._dispatch_budget.bytes == 0


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_worker_executes_cancel_after_saturated_transport_and_registration(transport, tmp_path):
    from jiuwenswarm.server.ipc.protocol import dump_agent_request
    from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
    from jiuwenswarm.server.worker.gateway_bridge import ConnHolder, WorkerGatewayBridge
    from jiuwenswarm.server.worker.service import _read_session

    executed = []
    class Runtime:
        async def dispatch_parsed_request(self, _bridge, request, _lock):
            executed.append(request.request_id)

    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)
        holder = ConnHolder()
        holder.open_session(worker)
        bridge = WorkerGatewayBridge(holder)
        for i in range(2048):
            record = bridge.events.register(replace(_request(), request_id=f"existing-{i}"), f"existing-{i}")
            record.awaiting_completion_ack = True
            if i < 1024:
                bridge.events.finish(record.dispatch_id)
        dispatcher = WorkerDispatcher(bridge)
        await dispatcher.bind_runtime(Runtime())
        await dispatcher.mark_ready()
        # Ordinary requests ahead of stop are fully decoded but not registered
        # until consumption resumes. Invalid payloads exercise the real consumer
        # without starting 248 extra executions or changing its ownership.
        for i in range(248):
            await front.send({"kind": KIND_REQUEST, "generation": 1, "request_id": f"refused-{i}"})
        await _until(lambda: worker.diagnostics()["receive_pending"] == 248)
        cancel = replace(_request(stream=False), request_id="actual-stop", req_method=ReqMethod.CHAT_CANCEL)
        await asyncio.wait_for(front.send({"kind": KIND_REQUEST, "generation": 1,
            "request_id": cancel.request_id, "dispatch_id": "actual-stop", "payload": dump_agent_request(cancel)}), .5)
        receiver = asyncio.create_task(_read_session(worker, dispatcher))

        async def drain_front():
            while True:
                await front.recv()

        consuming = asyncio.create_task(drain_front())
        try:
            await _until(lambda: executed == ["actual-stop"])
            assert sum(record.active for record in bridge.events.records.values()
                       if record.request.req_method != ReqMethod.CHAT_CANCEL) == 1024
            assert not worker._closed and not front._closed
        finally:
            receiver.cancel()
            consuming.cancel()
            await asyncio.gather(receiver, consuming, return_exceptions=True)
            await dispatcher.drain()


@pytest.mark.slow
async def test_send_budget_overload_recovers_original_stream_once(monkeypatch, tmp_path, ipc_dir):
    from tests.unit_tests.agentserver.test_inflight_stream_recovery import test_real_worker_resumes_original_stream_once

    await test_real_worker_resumes_original_stream_once(
        monkeypatch, tmp_path, ipc_dir, True, False, False, False, False, False, send_busy=True,
    )
