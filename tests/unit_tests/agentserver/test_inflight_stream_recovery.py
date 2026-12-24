# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Accepted streams survive a resident IPC detach without resubmission."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import replace
from pathlib import Path

import psutil
import pytest

from e2a.constants import E2A_RESPONSE_KIND_CRON, E2A_WIRE_SERVER_PUSH_KEY
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.ipc.protocol import (
    KIND_CANCEL, KIND_REQUEST, KIND_REQUEST_DONE, KIND_REQUEST_DONE_ACK, KIND_SNAPSHOT, KIND_SUBSCRIBE, KIND_WIRE,
    dump_agent_request,
)
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.supervisor import runtime_supervisor as supervisor_module
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor
from jiuwenswarm.server.supervisor.worker_registry import WorkerSlot
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.gateway_bridge import (
    ConnHolder, WorkerGatewayBridge, begin_request_dispatch, begin_request_generation, end_request_dispatch,
    end_request_generation,
)


async def _until(predicate, timeout=10):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


class Gateway:
    def __init__(self):
        self.frames = []

    async def send(self, raw):
        self.frames.append(json.loads(raw))


class Connection:
    def __init__(self):
        self.frames = []
        self.closed = False

    async def send(self, message):
        self.frames.append(message)

    async def close(self):
        self.closed = True


def _request(*, stream=True):
    return AgentRequest(request_id="original", channel_id="web", user_id="owner",
        session_id="inflight-session", req_method=ReqMethod.CHAT_SEND,
        params={"query": "run once"}, is_stream=stream)


def _front(conn):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._conn = supervisor._validated_conn = conn
    supervisor._worker_pid = os.getpid()
    supervisor._worker_create_time = psutil.Process().create_time()
    supervisor._worker_instance = "resident-instance"
    supervisor._peer_generation = supervisor._generation = 1
    supervisor._registry.upsert(WorkerSlot(worker_id="primary", pid=os.getpid(), socket_path="test", ready=True))
    return supervisor


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["tcp", "resident"])
@pytest.mark.parametrize("sessions", [20, 50])
async def test_forwarding_pressure_uses_ipc_window_and_preserves_order(transport, sessions, tmp_path):
    from tests.unit_tests.agentserver.test_ipc_control_isolation import _negotiate, _reply
    from tests.unit_tests.agentserver.test_stream_heartbeat import _pair

    release = asyncio.Event()

    class SlowGateway(Gateway):
        async def send(self, raw):
            await release.wait()
            await super().send(raw)

    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)
        supervisor = _front(front)
        gateway = SlowGateway()
        route = (gateway, asyncio.Lock())
        loop = asyncio.get_running_loop()
        for index in range(sessions):
            supervisor._routes[str(index)] = route
            supervisor._pending[str(index)] = loop.create_future()

        async def produce():
            for sequence in range(20):
                for key in supervisor._pending:
                    await worker.send({"kind": KIND_WIRE, "generation": 1, "dispatch_id": key,
                                       "payload": {"request_id": key, "sequence": sequence, "is_stream": True}})
            for key in supervisor._pending:
                await worker.send({"kind": KIND_REQUEST_DONE, "generation": 1, "dispatch_id": key,
                                   "request_id": key, "ok": True, "delivered": True})

        pump = asyncio.create_task(supervisor._pump())
        sending = asyncio.create_task(produce())
        try:
            # One frame is in the writer. Eight slots remain for control traffic.
            await _until(lambda: sending.done() or (
                supervisor._forward_queue is not None and supervisor._forward_queue.qsize() == 247
            ))
            assert not sending.done()
            await asyncio.wait_for(front.send({"kind": KIND_CANCEL, "generation": 1, "request_id": "cancel"}), 1)
            assert (await asyncio.wait_for(worker.recv(), 1))["kind"] == KIND_CANCEL
            supervisor._worker_instance = "worker"
            supervisor._completion_acks["previous"] = "worker"
            await asyncio.wait_for(worker.send({
                "kind": KIND_REQUEST_DONE_ACK, "generation": 1, "dispatch_id": "previous",
                "worker_instance": "worker", "acknowledged": True,
            }), 1)
            snapshot = supervisor._queries["query"] = loop.create_future()
            await asyncio.wait_for(worker.send({
                "kind": KIND_SNAPSHOT, "generation": 1, "query_id": "query", "payload": {"cursor": 7},
            }), 1)
            assert await asyncio.wait_for(snapshot, 1) == {"cursor": 7}
            assert not supervisor._completion_acks
            assert (await front.probe_heartbeat(1., correlated=True)).state == "received"
            assert not sending.done()
            assert not any(future.done() for future in supervisor._pending.values())
            release.set()
            await asyncio.wait_for(sending, 10)
            results = await asyncio.wait_for(asyncio.gather(*supervisor._pending.values()), 10)
            assert all(result["ok"] for result in results)
            assert [(frame["request_id"], frame["sequence"]) for frame in gateway.frames] == [
                (str(index), seq) for seq in range(20) for index in range(sessions)
            ]
            await _until(lambda: worker._credits._tx_messages == 256 and worker._credits._tx_bytes == 64 * 1024 * 1024)
        finally:
            release.set()
            supervisor._stopping = True
            sending.cancel()
            pump.cancel()
            await asyncio.gather(sending, pump, return_exceptions=True)
            await supervisor._cancel_side_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["tcp", "resident"])
async def test_forward_credits_return_after_discard_failure_and_writer_stop(transport, tmp_path):
    from tests.unit_tests.agentserver.test_ipc_control_isolation import _negotiate
    from tests.unit_tests.agentserver.test_stream_heartbeat import _pair

    blocked = asyncio.Event()

    class GatewayStub:
        async def send(self, raw):
            if json.loads(raw)["request_id"] == "fail":
                raise ConnectionError("simulated send failure")
            blocked.set()
            await asyncio.Event().wait()

    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        supervisor = _front(front)
        route = (GatewayStub(), asyncio.Lock())
        supervisor._routes.update(fail=route, slow=route)
        failure = supervisor._pending["fail"] = asyncio.get_running_loop().create_future()
        pump = asyncio.create_task(supervisor._pump())

        async def send(key, generation=1):
            await worker.send({"kind": KIND_WIRE, "dispatch_id": key, "generation": generation,
                               "payload": {"request_id": key}})

        try:
            await send("stale", generation=0)
            await send("unrouted")
            await send("fail")
            assert (await asyncio.wait_for(failure, 2))["code"] == "GATEWAY_FORWARD_FAILED"
            await send("slow")
            await asyncio.wait_for(blocked.wait(), 2)
            # Exceed the old 16 MiB cutoff with individually valid frames.
            for _ in range(4):
                await worker.send({
                    "kind": KIND_WIRE, "dispatch_id": "slow", "generation": 1,
                    "payload": {"request_id": "slow", "text": "x" * (4 * 1024 * 1024)},
                })
            await _until(lambda: supervisor._forward_queue.qsize() == 4 and front._receiving_since)
            assert "slow" in supervisor._routes
            # Cancelling a pending PipeConnection.recv closes the transport.
            # Wake the pump normally to observe credits returned on a live pipe.
            supervisor._stopping = True
            await send("wake", generation=0)
            await asyncio.wait_for(pump, 2)
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        assert supervisor._forward_queue is None
        await _until(lambda: worker._credits._tx_messages == 256 and worker._credits._tx_bytes == 64 * 1024 * 1024)
        assert worker._reader_error is None


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["tcp", "resident"])
async def test_abandoned_completions_release_retention_without_ipc_reconnect(transport, tmp_path, monkeypatch):
    """Reclaim abandoned completions even when the Gateway writer is blocked."""
    from tests.unit_tests.agentserver.test_ipc_control_isolation import _negotiate, _reply
    from tests.unit_tests.agentserver.test_stream_heartbeat import _pair
    from jiuwenswarm.server.worker.service import _read_session

    monkeypatch.setattr(supervisor_module, "_FORWARD_TIMEOUT", 120.)
    executed = []
    blocked, release = asyncio.Event(), asyncio.Event()

    class BlockedGateway(Gateway):
        async def send(self, raw):
            blocked.set()
            await release.wait()
            await super().send(raw)

    class Runtime:
        async def dispatch_parsed_request(self, ws, request, lock):
            executed.append(request.request_id)

    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)
        holder = ConnHolder()
        holder.open_session(worker)
        bridge = WorkerGatewayBridge(holder)
        dispatcher = WorkerDispatcher(bridge)
        await dispatcher.bind_runtime(Runtime())
        await dispatcher.mark_ready()
        supervisor = _front(front)
        supervisor._worker_instance = bridge.events.instance
        gateway = BlockedGateway()
        supervisor._routes["blocker"] = (gateway, asyncio.Lock())
        supervisor._last_rx = time.monotonic()
        receiver = asyncio.create_task(_read_session(worker, dispatcher))
        pump = asyncio.create_task(supervisor._pump())

        async def request(index: int, *, abandoned: bool = False):
            dispatch_id = f"retained-{index}"
            request = replace(_request(), request_id=dispatch_id)
            future = asyncio.get_running_loop().create_future()
            supervisor._pending[dispatch_id] = future
            if abandoned:
                future.cancel()
            supervisor._routes[dispatch_id] = (Gateway(), asyncio.Lock())
            try:
                await front.send({"kind": KIND_REQUEST, "generation": 1, "dispatch_id": dispatch_id,
                                  "request_id": dispatch_id, "payload": dump_agent_request(request)})
                if abandoned:
                    return
                return await asyncio.wait_for(future, 5)
            finally:
                supervisor._pending.pop(dispatch_id, None)
                supervisor._routes.pop(dispatch_id, None)

        try:
            await _until(lambda: supervisor._forward_queue is not None)
            await worker.send({"kind": KIND_WIRE, "generation": 1, "request_id": "blocker",
                               "payload": {"request_id": "blocker", "index": 0}})
            await asyncio.wait_for(blocked.wait(), 2)
            for index in range(2048):
                await request(index, abandoned=True)
                if (index + 1) % 64 == 0:
                    await _until(lambda: len(executed) == index + 1 and not supervisor._completion_acks
                                 and not any(r.awaiting_completion_ack for r in bridge.events.records.values()))
            heartbeat = await front.probe_heartbeat(1., correlated=True)
            retained = len(bridge.events.records)
            waiting = sum(record.awaiting_completion_ack for record in bridge.events.records.values())
            assert heartbeat.state == "received"
            assert not release.is_set() and not supervisor._pending and not supervisor._streams
            assert supervisor._generation == holder.generation == 1
            release.set()
            await _until(lambda: supervisor._forward_queue.empty())
            accepted = await request(2048)
            await _until(lambda: not supervisor._completion_acks)
            evidence = {"transport": transport, "retained_after_pressure": retained,
                        "awaiting_completion_ack": waiting, "heartbeat": heartbeat.state,
                        "generation": supervisor._generation, "abandoned_requests": 2048,
                        "next_request": accepted, "runtime_invocations": len(executed),
                        "pending_requests": len(supervisor._pending),
                        "inflight_streams": len(supervisor._streams),
                        "sender_tasks": sum(task.get_name() == "runtime-completion-acks"
                                            for task in supervisor._side_tasks)}
            output = os.environ.get("JW_COMPLETION_RECLAIM_EVIDENCE")
            if output:
                destination = Path(output)
                destination.mkdir(parents=True, exist_ok=True)
                (destination / f"retention-{transport}.json").write_text(
                    json.dumps(evidence, indent=2), encoding="utf8",
                )
            assert accepted["ok"] is True, evidence
            assert executed == [f"retained-{index}" for index in range(2049)]
            assert waiting == 0 and retained <= 512, evidence
            assert evidence["sender_tasks"] == 1
            assert front._reader_error is None and worker._reader_error is None
            assert not receiver.done() and not pump.done()
        finally:
            release.set()
            supervisor._stopping = True
            pump.cancel()
            receiver.cancel()
            await asyncio.gather(pump, receiver, return_exceptions=True)
            await supervisor._cancel_side_tasks()
            await dispatcher.drain()
        assert not supervisor._side_tasks


@pytest.mark.asyncio
async def test_delivered_cursor_filters_replayed_duplicates():
    conn = Connection()
    supervisor = _front(conn)
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    await _until(lambda: bool(conn.frames))
    dispatch_id = conn.frames[0]["dispatch_id"]
    for sequence in [1, 1, 2]:
        await supervisor._handle({"kind": KIND_WIRE, "generation": 1, "dispatch_id": dispatch_id,
                                  "request_id": "original", "sequence": sequence, "wire_id": str(sequence),
                                  "payload": {"request_id": "original", "index": sequence}})
    await supervisor._handle({"kind": KIND_REQUEST_DONE, "generation": 1, "dispatch_id": dispatch_id,
                              "request_id": "original", "ok": True, "delivered": True})
    await pending
    assert [frame["index"] for frame in gateway.frames] == [1, 2]
    assert len(conn.frames) == 4  # One request, plus ACKs including the duplicate.
    assert not supervisor._streams


@pytest.mark.asyncio
async def test_changed_worker_fails_original_without_resubmitting():
    conn = Connection()
    supervisor = _front(conn)
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    await _until(lambda: bool(conn.frames))
    supervisor._worker_instance = "replacement-instance"
    await supervisor._resume_streams(conn)
    await pending
    assert len(conn.frames) == 1
    assert "changed during stream recovery" in gateway.frames[0]["body"]["details"]["error"]
    assert gateway.frames[0]["body"]["details"]["code"] == "STREAM_RECOVERY_FAILED"
    assert not supervisor._pending and not supervisor._streams


@pytest.mark.asyncio
@pytest.mark.parametrize("close_fails", [False, True])
@pytest.mark.parametrize("retained", [False, True])
async def test_uncertain_request_send_queries_acceptance_without_resending(close_fails, retained):
    class UncertainConnection(Connection):
        async def send(self, message):
            await super().send(message)
            raise ConnectionError("write outcome unknown")

        async def close(self):
            await super().close()
            if close_fails:
                raise RuntimeError("injected close failure")

    original = UncertainConnection()
    supervisor = _front(original)
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    await _until(lambda: original.closed)
    assert not pending.done()
    restored = Connection()
    await supervisor._resume_streams(restored)
    assert [frame["kind"] for frame in restored.frames] == [KIND_SUBSCRIBE]
    query = restored.frames[0]
    await supervisor._handle({"kind": KIND_SNAPSHOT, "generation": 1, "query_id": query["query_id"],
        "payload": {"worker_instance": "resident-instance", "dispatch_id": query["dispatch_id"],
                    "recovery_error": "" if retained else "runtime worker no longer retains the original stream"}})
    if retained:
        await supervisor._handle({"kind": KIND_REQUEST_DONE, "generation": 1,
            "dispatch_id": query["dispatch_id"], "request_id": "original", "ok": True, "delivered": True})
    await pending
    assert len(original.frames) == 1
    if retained:
        assert not gateway.frames
    else:
        assert len(gateway.frames) == 1 and gateway.frames[0]["response_kind"] == "e2a.error"
        assert gateway.frames[0]["body"]["details"]["code"] == "STREAM_RECOVERY_FAILED"
    assert not supervisor._streams and not supervisor._stream_queries


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value", "expected"), [
    ("code", "HISTORY_RESTORE_LIMIT", "HISTORY_RESTORE_LIMIT"),
    ("error_code", "custom_request_failure", "custom_request_failure"),
    ("code", 181001, "181001"),
    ("code", "", "REQUEST_FAILED"),
])
async def test_worker_error_code_survives_dispatch_and_replay(field, value, expected):
    """Consume actual Worker completions through the Front, including a replay after detach."""
    holder, first, second = ConnHolder(), Connection(), Connection()
    holder.open_session(first)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)

    class Runtime:
        calls = 0

        async def dispatch_parsed_request(self, ws, request, lock):
            self.calls += 1
            exc = RuntimeError("failure detail" if value else "")
            setattr(exc, field, value)
            raise exc

    runtime = Runtime()
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    conn, gateway = Connection(), Gateway()
    supervisor = _front(conn)
    supervisor._worker_instance = bridge.events.instance
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    try:
        await _until(lambda: bool(conn.frames))
        frame = conn.frames[0]
        await dispatcher.handle(frame, first)
        await _until(lambda: any(item["kind"] == KIND_REQUEST_DONE for item in first.frames))
        live = first.frames[-1]
        assert live["code"] == expected and not live["ok"] and not live["delivered"]
        assert live["error"] == ("failure detail" if value else "")
        holder.close_session()
        await dispatcher.retire_generation(1)
        holder.open_session(second)
        await dispatcher.handle({
            "kind": KIND_SUBSCRIBE, "generation": 2, "query_id": "recover",
            "dispatch_id": frame["dispatch_id"], "payload": frame["payload"],
            "worker_instance": bridge.events.instance,
        }, second)
        await _until(lambda: any(item["kind"] == KIND_REQUEST_DONE for item in second.frames))
        replay = second.frames[-1]
        assert replay == {**live, "generation": 2}
        supervisor._peer_generation = 2
        await supervisor._handle(replay)
        await asyncio.wait_for(pending, 2)
        details = gateway.frames[0]["body"]["details"]
        assert details["code"] == expected
        assert details["error"] == (live["error"] or "runtime request failed")
        if not value:
            assert details["detail_key"] == "chat.runtimeRequestFailed"
        assert len(gateway.frames) == runtime.calls == 1
        assert not supervisor._pending and not supervisor._streams
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await dispatcher.drain()
        await supervisor.stop()


@pytest.mark.asyncio
async def test_failed_completion_after_delivery_does_not_duplicate_an_error():
    conn, gateway = Connection(), Gateway()
    supervisor = _front(conn)
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    try:
        await _until(lambda: bool(conn.frames))
        await supervisor._handle({
            "kind": KIND_REQUEST_DONE, "generation": 1, "dispatch_id": conn.frames[0]["dispatch_id"],
            "ok": False, "delivered": True, "code": "HISTORY_RESTORE_LIMIT", "error": "already sent",
        })
        await asyncio.wait_for(pending, 1)
        assert not gateway.frames and not supervisor._pending and not supervisor._streams
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_unary_ipc_send_failure_cannot_claim_worker_exit():
    class FailedConnection(Connection):
        async def send(self, message):
            raise ConnectionError("broken pipe")

    supervisor, gateway = _front(FailedConnection()), Gateway()
    await supervisor.dispatch_parsed_request(gateway, _request(stream=False), asyncio.Lock())
    details = gateway.frames[0]["body"]["details"]
    assert details["code"] == "IPC_SEND_FAILED" and details["error"] == "broken pipe"
    assert not supervisor._streams and not supervisor._pending


@pytest.mark.asyncio
async def test_stop_resolves_stream_even_when_transport_close_fails():
    class BrokenClose(Connection):
        async def close(self):
            raise RuntimeError("injected close failure")

    conn = BrokenClose()
    supervisor = _front(conn)
    released = asyncio.Event()

    async def side_task():
        try:
            await released.wait()
        finally:
            released.set()

    watcher = asyncio.create_task(side_task())
    loop = asyncio.create_task(released.wait())
    supervisor._side_tasks.append(watcher)
    supervisor._loop_task = loop
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    try:
        await _until(lambda: bool(conn.frames))
        with pytest.raises(RuntimeError, match="injected close failure"):
            await supervisor.stop()
        await pending
        assert "worker stopped" in gateway.frames[0]["body"]["details"]["error"]
        assert not supervisor._pending and not supervisor._streams
        assert watcher.done() and loop.done() and not supervisor._side_tasks
    finally:
        for task in [watcher, loop, pending]:
            task.cancel()
        await asyncio.gather(watcher, loop, pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancelled_supervisor_resolves_its_pending_stream(monkeypatch):
    conn = Connection()
    supervisor = _front(conn)
    entered = asyncio.Event()

    async def bring_up():
        return None

    async def pump():
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(supervisor, "_bring_up", bring_up)
    monkeypatch.setattr(supervisor, "_pump", pump)
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    loop = asyncio.create_task(supervisor._supervise())
    supervisor._loop_task = loop
    try:
        await _until(lambda: bool(conn.frames))
        await entered.wait()
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await asyncio.sleep(0)
        assert pending.done()
        await pending
        assert gateway.frames[0]["body"]["details"]["code"] == "RUNTIME_FAILED"
        assert not supervisor._pending and not supervisor._streams
    finally:
        pending.cancel()
        loop.cancel()
        await asyncio.gather(pending, loop, return_exceptions=True)
        await supervisor.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("close_fails", [False, True])
@pytest.mark.parametrize("fail_at", [0, 1])
async def test_multiple_streams_retry_failed_subscription_without_resubmission(close_fails, fail_at):
    class BrokenSubscription(Connection):
        async def send(self, message):
            await super().send(message)
            if len(self.frames) == fail_at + 1:
                raise ConnectionError("subscription write outcome unknown")

        async def close(self):
            await super().close()
            if close_fails:
                raise RuntimeError("subscription transport close failed")

    original = Connection()
    supervisor = _front(original)
    pending = [asyncio.create_task(supervisor.dispatch_parsed_request(
        Gateway(), replace(_request(), request_id=f"request-{index}", session_id=f"session-{index}"),
        asyncio.Lock())) for index in range(2)]
    try:
        await _until(lambda: len(original.frames) == 2)
        for dispatch_id, stream in supervisor._streams.items():
            supervisor._begin_stream_recovery(dispatch_id, stream)
        broken = BrokenSubscription()
        supervisor._conn = supervisor._validated_conn = broken
        await supervisor._resume_streams_connected(broken)
        assert broken.closed and all(not task.done() for task in pending)
        restored = Connection()
        supervisor._conn = supervisor._validated_conn = restored
        await supervisor._resume_streams_connected(restored)
        assert len(restored.frames) == 2
        assert all(frame["kind"] == KIND_SUBSCRIBE for frame in restored.frames)
        for frame in restored.frames:
            await supervisor._handle({"kind": KIND_SNAPSHOT, "generation": 1, "query_id": frame["query_id"],
                "payload": {"worker_instance": "resident-instance", "dispatch_id": frame["dispatch_id"],
                            "recovery_error": ""}})
            await supervisor._handle({"kind": KIND_REQUEST_DONE, "generation": 1,
                "dispatch_id": frame["dispatch_id"], "ok": True, "delivered": True})
        await asyncio.gather(*pending)
        assert len(original.frames) == 2
        assert not supervisor._pending and not supervisor._streams and not supervisor._stream_queries
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        supervisor._conn = None
        await supervisor.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ack", "nack", "detached"])
async def test_critical_reply_in_stream_dispatch_keeps_delivery_semantics(outcome):
    holder = ConnHolder()
    holder.open_session(Connection())
    bridge = WorkerGatewayBridge(holder)
    record = bridge.events.register(_request(), "stream-dispatch")
    record.delivery_generation = holder.generation
    restored = Connection()
    holder.open_session(restored)
    if outcome == "detached":
        holder.close_session()
    token = begin_request_dispatch(record.dispatch_id)
    pending = asyncio.create_task(bridge.send(json.dumps({"request_id": "original", "control": "reply"})))
    try:
        if outcome == "detached":
            with pytest.raises(ConnectionError, match="no Gateway delivery path"):
                await pending
        else:
            await _until(lambda: bool(restored.frames) or pending.done())
            assert restored.frames and not pending.done()
            frame = restored.frames[0]
            assert frame["requires_ack"] is True
            bridge.acknowledge({"wire_id": frame["wire_id"], "generation": holder.generation,
                                "delivered": outcome == "ack"})
            if outcome == "ack":
                await pending
            else:
                with pytest.raises(ConnectionError, match="could not deliver"):
                    await pending
        assert not bridge.events.replay(_request(), after=0) and not bridge._acks
    finally:
        end_request_dispatch(token)
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("server_push", [False, True])
async def test_replayable_frames_wait_for_subscription(server_push):
    holder = ConnHolder()
    holder.open_session(Connection())
    bridge = WorkerGatewayBridge(holder)
    record = bridge.events.register(_request(), "stream-dispatch")
    record.delivery_generation = holder.generation
    restored = Connection()
    holder.open_session(restored)
    payload = {"request_id": "original", "index": 0}
    if server_push:
        payload["metadata"] = {E2A_WIRE_SERVER_PUSH_KEY: True}
    else:
        payload["is_stream"] = True
    token = begin_request_dispatch(record.dispatch_id)
    try:
        await bridge.send(json.dumps(payload))
    finally:
        end_request_dispatch(token)
    assert not restored.frames
    assert len(bridge.events.replay(_request(), after=0)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_cron_commands_are_delivered_live_and_only_chat_output_can_be_replayed(legacy):
    holder = ConnHolder()
    live = Connection()
    holder.open_session(live)
    bridge = WorkerGatewayBridge(holder)
    request = _request()
    record = bridge.events.register(request, "original-dispatch")
    token = begin_request_dispatch(record.dispatch_id)
    actions = ("list", "get", "create", "update", "toggle", "preview", "run_now", "delete")
    try:
        for delivery_count, action in enumerate(actions, start=1):
            command = {"action": action, "command_id": f"command-{action}", "data": {"id": "inventory"}}
            fields = ({"payload": {"event_type": "cron.response", **command}} if legacy else
                      {"response_kind": E2A_RESPONSE_KIND_CRON, "body": command})
            wire = build_server_push_wire({"request_id": request.request_id, "session_id": request.session_id,
                                          "channel_id": request.channel_id, **fields})
            sent = asyncio.create_task(bridge.send(json.dumps(wire)))
            await _until(lambda: len(live.frames) == delivery_count)
            frame = live.frames[-1]
            bridge.acknowledge({"wire_id": frame["wire_id"], "generation": holder.generation, "delivered": True})
            await sent
        await bridge.send(json.dumps({"request_id": request.request_id, "is_stream": True,
                                      "body": {"event_type": "chat.tool_result", "tool_name": "cron"}}))
    finally:
        end_request_dispatch(token)
    assert len(live.frames) == len(actions) + 1
    restored = Connection()
    holder.open_session(restored)
    for _ in range(2):  # A refresh and a later visit both subscribe from the start.
        await bridge.replay(bridge.events.replay(request, after=0), holder.generation)
    assert [frame["payload"]["body"].get("event_type") for frame in restored.frames] == ["chat.tool_result"] * 2


@pytest.mark.asyncio
async def test_undeliverable_cron_command_without_dispatch_is_not_deferred_until_reconnect():
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    request = _request()
    wire = build_server_push_wire({"request_id": request.request_id, "session_id": request.session_id,
                                  "channel_id": request.channel_id, "response_kind": E2A_RESPONSE_KIND_CRON,
                                  "body": {"action": "create", "command_id": "offline"}})
    with pytest.raises(ConnectionError, match="no Gateway delivery path"):
        await bridge.send(json.dumps(wire))
    assert not bridge.events.replay(request, after=0)


@pytest.mark.asyncio
async def test_a_cron_command_goes_on_the_connection_that_replaced_its_requests():
    holder = ConnHolder()
    stale = holder.open_session(Connection())
    holder.close_session()  # Gateway reconnects while the round runs.
    live = Connection()
    holder.open_session(live)
    bridge = WorkerGatewayBridge(holder)
    request = _request()
    record = bridge.events.register(request, "original-dispatch")
    dispatch = begin_request_dispatch(record.dispatch_id)
    generation = begin_request_generation(stale)
    try:
        wire = build_server_push_wire({"request_id": request.request_id, "session_id": request.session_id,
                                      "channel_id": request.channel_id, "response_kind": E2A_RESPONSE_KIND_CRON,
                                      "body": {"action": "delete", "command_id": "after-reconnect"}})
        sent = asyncio.create_task(bridge.send(json.dumps(wire)))
        await _until(lambda: len(live.frames) == 1)
        bridge.acknowledge({"wire_id": live.frames[0]["wire_id"], "generation": holder.generation, "delivered": True})
        await sent
        # A reply still belongs to the connection its request came on.
        with pytest.raises(ConnectionError, match="connection was replaced"):
            await bridge.send(json.dumps({"request_id": request.request_id, "body": {"ok": True}}))
    finally:
        end_request_generation(generation)
        end_request_dispatch(dispatch)
    assert len(live.frames) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "completed", "other_scope_eviction", "record_churn", "expired", "user", "session", "instance", "missing",
])
async def test_worker_replay_validates_owner_identity_and_cursor(case):
    holder = ConnHolder()
    old = Connection()
    holder.open_session(old)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    started, release = asyncio.Event(), asyncio.Event()

    class Runtime:
        calls = 0

        async def dispatch_parsed_request(self, ws, request, lock):
            self.calls += 1
            await ws.send(json.dumps({"request_id": request.request_id, "is_stream": True,
                                      "is_complete": False, "index": 0}))
            started.set()
            await release.wait()
            for index in range(1, 7):
                await ws.send(json.dumps({"request_id": request.request_id, "is_stream": True,
                                          "is_complete": index == 6, "index": index}))

    runtime = Runtime()
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    request = _request()
    await dispatcher.handle({"kind": KIND_REQUEST, "generation": 1, "dispatch_id": "dispatch",
                             "payload": dump_agent_request(request)}, old)
    await asyncio.wait_for(started.wait(), 1)
    holder.close_session()
    await dispatcher.retire_generation(1)
    if case == "expired":
        bridge.events._max_events = 2
    elif case == "other_scope_eviction":
        bridge.events._max_events = 8
        other = replace(request, request_id="other", user_id="other-owner")
        bridge.events.register(other, "other-dispatch")
        for index in range(20):
            bridge.events.append({"request_id": "other", "is_stream": True, "index": index}, "other-dispatch")
        bridge.events.finish("other-dispatch")
    release.set()
    await _until(lambda: bridge.events.records["dispatch"].completion is not None)
    if case == "record_churn":
        for index in range(600):
            poll = replace(request, request_id=f"poll-{index}", is_stream=False,
                           req_method=ReqMethod.SESSION_GET_METADATA)
            bridge.events.register(poll, f"poll-{index}")
            bridge.events.finish(f"poll-{index}")
    new = Connection()
    holder.open_session(new)
    if case == "user":
        request = replace(request, user_id="wrong-owner")
    elif case == "session":
        request = replace(request, session_id="wrong-session")
    message = {"kind": KIND_SUBSCRIBE, "generation": 2, "query_id": "recover",
               "dispatch_id": "missing" if case == "missing" else "dispatch",
               "payload": dump_agent_request(request), "after": 1,
               "worker_instance": "wrong-instance" if case == "instance" else bridge.events.instance}
    await dispatcher.handle(message, new)
    await _until(lambda: any(frame["kind"] == KIND_SNAPSHOT for frame in new.frames))
    snapshot = next(frame["payload"] for frame in new.frames if frame["kind"] == KIND_SNAPSHOT)
    if case in {"completed", "other_scope_eviction", "record_churn"}:
        assert not snapshot["recovery_error"]
        await _until(lambda: any(frame["kind"] == KIND_REQUEST_DONE for frame in new.frames))
        assert [frame["payload"]["index"] for frame in new.frames if frame["kind"] == KIND_WIRE] == list(range(1, 7))
        assert new.frames[-1]["ok"] is True and new.frames[-1]["generation"] == 2
    else:
        assert snapshot["recovery_error"]
        assert not any(frame["kind"] in {KIND_WIRE, KIND_REQUEST_DONE} for frame in new.frames)
    assert runtime.calls == 1
    await dispatcher.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("ack", [
    "current", "stale", "other_worker", "premature", "missing_generation", "boolean_generation",
])
async def test_stream_record_reclamation_requires_completion_receipt(ack):
    holder = ConnHolder()
    conn = Connection()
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
    request = _request()
    message = {"kind": "request.done.ack", "dispatch_id": "dispatch",
               "generation": 0 if ack == "stale" else 1,
               "worker_instance": "other" if ack == "other_worker" else bridge.events.instance}
    if ack == "missing_generation":
        message.pop("generation")
    elif ack == "boolean_generation":
        message["generation"] = True
    try:
        await dispatcher.handle({"kind": KIND_REQUEST, "generation": 1, "dispatch_id": "dispatch",
                                 "payload": dump_agent_request(request)}, conn)
        await asyncio.wait_for(started.wait(), 1)
        if ack == "premature":
            await dispatcher.handle(message, conn)
        release.set()
        await _until(lambda: any(frame["kind"] == KIND_REQUEST_DONE for frame in conn.frames))
        done = next(frame for frame in conn.frames if frame["kind"] == KIND_REQUEST_DONE)
        assert done.get("completion_ack_required") is True
        assert done["worker_instance"] == bridge.events.instance
        if ack != "premature":
            await dispatcher.handle(message, conn)
        for index in range(600):
            poll = replace(request, request_id=f"poll-{index}", is_stream=False,
                           req_method=ReqMethod.SESSION_GET_METADATA)
            bridge.events.register(poll, f"poll-{index}")
            bridge.events.finish(f"poll-{index}")
        assert ("dispatch" in bridge.events.records) is (ack != "current")
        assert len(bridge.events.records) == 512
        if ack == "current":
            await dispatcher.handle(message, conn)
            await _until(lambda: any(frame["kind"] == "request.done.ack" for frame in conn.frames))
            assert conn.frames[-1]["acknowledged"] is True
        else:
            assert not any(frame["kind"] == "request.done.ack" for frame in conn.frames)
    finally:
        release.set()
        await dispatcher.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize(("case", "generation", "retained"), [
    ("claimed", 2, True), ("abandoned", 2, False), ("new_admission", 1, True), ("other_worker", 2, True),
])
async def test_reconnect_reconciles_completion_ownership_without_stopping_work(active, case, generation, retained):
    holder = ConnHolder()
    conn = Connection()
    holder.open_session(conn)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    started, release = asyncio.Event(), asyncio.Event()

    class Runtime:
        calls = 0

        async def dispatch_parsed_request(self, ws, request, lock):
            self.calls += 1
            started.set()
            await release.wait()

    runtime = Runtime()
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    request = _request()
    try:
        await dispatcher.handle({"kind": KIND_REQUEST, "generation": 1, "dispatch_id": "dispatch",
                                 "payload": dump_agent_request(request)}, conn)
        await asyncio.wait_for(started.wait(), 1)
        if not active:
            release.set()
            await _until(lambda: not dispatcher._tasks)
        if generation == 2:
            await dispatcher.retire_generation(holder.close_session())
            conn = Connection()
            holder.open_session(conn)
        await dispatcher.handle({"kind": "execution.retention", "generation": generation,
            "worker_instance": "other" if case == "other_worker" else bridge.events.instance,
            "dispatch_ids": ["dispatch"] if case == "claimed" else []}, conn)
        assert bridge.events.records["dispatch"].awaiting_completion_ack is retained
        assert bridge.events.records["dispatch"].active is active
        release.set()
        await _until(lambda: not dispatcher._tasks)
        for index in range(600):
            poll = replace(request, request_id=f"poll-{index}", is_stream=False,
                           req_method=ReqMethod.SESSION_GET_METADATA)
            bridge.events.register(poll, f"poll-{index}")
            bridge.events.finish(f"poll-{index}")
        assert ("dispatch" in bridge.events.records) is retained
        assert runtime.calls == 1
    finally:
        release.set()
        await dispatcher.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed_worker", [False, True])
@pytest.mark.parametrize("send_raises", [False, True])
async def test_lost_completion_receipt_retries_only_for_the_same_worker(changed_worker, send_raises):
    class LostReceipt(Connection):
        async def send(self, message):
            await super().send(message)
            if message["kind"] == "request.done.ack" and send_raises:
                raise ConnectionError("completion receipt lost")

    conn = LostReceipt()
    supervisor = _front(conn)
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(), asyncio.Lock()))
    await _until(lambda: bool(conn.frames))
    dispatch_id = conn.frames[0]["dispatch_id"]
    await supervisor._handle({"kind": KIND_REQUEST_DONE, "generation": 1, "dispatch_id": dispatch_id,
                              "ok": True, "delivered": True, "completion_ack_required": True,
                              "worker_instance": "resident-instance"})
    await pending
    assert conn.frames[-1]["kind"] == "request.done.ack"
    assert not gateway.frames
    restored = Connection()
    supervisor._conn = supervisor._validated_conn = restored
    supervisor._peer_generation = 2
    if changed_worker:
        supervisor._worker_instance = "replacement-instance"
    await supervisor._resume_streams(restored)
    assert restored.frames == ([] if changed_worker else [{
        "kind": "request.done.ack", "dispatch_id": dispatch_id, "generation": 2,
        "worker_instance": "resident-instance",
    }])
    if not changed_worker:
        await supervisor._handle({"kind": "request.done.ack", "dispatch_id": dispatch_id,
                                  "generation": 1, "worker_instance": "resident-instance", "acknowledged": True})
        assert dispatch_id in supervisor._completion_acks
        await supervisor._handle({"kind": "request.done.ack", "dispatch_id": dispatch_id,
                                  "generation": 2, "worker_instance": "resident-instance", "acknowledged": True})
    assert not supervisor._completion_acks
    assert not supervisor._streams and not supervisor._pending


@pytest.mark.asyncio
async def test_session_subscription_reenables_original_live_stream():
    holder = ConnHolder()
    first = Connection()
    holder.open_session(first)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    started, release = asyncio.Event(), asyncio.Event()

    class Runtime:
        calls = 0

        async def dispatch_parsed_request(self, ws, request, lock):
            self.calls += 1
            await ws.send(json.dumps({"request_id": request.request_id, "is_stream": True, "index": 0}))
            started.set()
            await release.wait()
            await ws.send(json.dumps({"request_id": request.request_id, "is_stream": True, "index": 1}))

    runtime = Runtime()
    await dispatcher.bind_runtime(runtime)
    await dispatcher.mark_ready()
    request = _request()
    await dispatcher.handle({"kind": KIND_REQUEST, "generation": 1, "dispatch_id": "dispatch",
                             "payload": dump_agent_request(request)}, first)
    await asyncio.wait_for(started.wait(), 1)
    await dispatcher.retire_generation(holder.close_session())
    second = Connection()
    holder.open_session(second)
    # A new Front's ordinary session restoration still works without owning
    # the original dispatch waiter or using the new per-dispatch resume path.
    await dispatcher.handle({"kind": KIND_SUBSCRIBE, "generation": 2, "query_id": "session",
                             "payload": dump_agent_request(request), "after": 1, "subscribe": True,
                             "worker_instance": bridge.events.instance}, second)
    await _until(lambda: any(frame["kind"] == KIND_SNAPSHOT for frame in second.frames))
    release.set()
    await _until(lambda: any(frame["kind"] == KIND_REQUEST_DONE for frame in second.frames))
    assert [frame["payload"]["index"] for frame in second.frames if frame["kind"] == KIND_WIRE] == [1]
    assert runtime.calls == 1
    await dispatcher.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "expected"), [
    ("exit", "WORKER_CLOSED"), ("unhealthy", "WORKER_UNRESPONSIVE"),
    ("attached", "IPC_DISCONNECTED"), ("unary", "IPC_DISCONNECTED"),
    ("timeout", "STREAM_RECOVERY_FAILED"), ("exhausted", "RUNTIME_FAILED"),
    ("stop", "RUNTIME_DRAINING"), ("cancel", None),
])
async def test_front_recovery_has_terminal_failure_and_cleanup(monkeypatch, failure, expected):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    conn = Connection()
    supervisor._conn = supervisor._validated_conn = conn
    supervisor._worker_pid = os.getpid()
    supervisor._worker_create_time = psutil.Process().create_time()
    supervisor._worker_instance = "resident-instance"
    supervisor._worker_reached_ready = True
    supervisor._registry.upsert(WorkerSlot(worker_id="primary", pid=os.getpid(), socket_path="test", ready=True))
    supervisor._peer_generation = supervisor._generation = 1
    retired = []

    async def retire():
        retired.append(True)

    async def shutdown(*, deadline):
        pass

    async def bring_up():
        pass

    async def pump():
        raise ConnectionError("injected IPC detach")

    recovering, release = asyncio.Event(), asyncio.Event()

    async def schedule(reason, *, reason_code="ipc_eof"):
        recovering.set()
        if failure == "exhausted":
            supervisor._fatal = True
            supervisor._fatal_reason = "runtime worker restart budget exhausted"
        else:
            await release.wait()
        return False

    monkeypatch.setattr(supervisor, "_bring_up", bring_up)
    monkeypatch.setattr(supervisor, "_pump", pump)
    monkeypatch.setattr(supervisor, "_schedule_restart", schedule)
    monkeypatch.setattr(supervisor, "_retire_unhealthy_worker", retire)
    monkeypatch.setattr(supervisor, "_shutdown_owned_worker", shutdown)
    monkeypatch.setattr(supervisor, "_log_diagnostics", lambda reason: None)
    monkeypatch.setattr(supervisor, "_confirmed_worker_exit", lambda: failure == "exit")
    monkeypatch.setattr(supervisor_module, "_INFLIGHT_RECOVERY_TIMEOUT", 0.05 if failure == "timeout" else 10)
    if failure == "attached":
        supervisor._ipc_mode = supervisor_module.FRONT_LOOPBACK
    elif failure == "unhealthy":
        supervisor._unhealthy_reason = "worker business loop stalled"
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, _request(stream=failure != "unary"), asyncio.Lock()))
    await _until(lambda: bool(conn.frames))
    loop = asyncio.create_task(supervisor._supervise())
    supervisor._loop_task = loop
    try:
        await asyncio.wait_for(recovering.wait(), 2)
        if failure in {"stop", "cancel", "timeout"}:
            assert not pending.done()
        if failure == "stop":
            await supervisor.stop()
        elif failure == "cancel":
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        if failure != "cancel":
            await asyncio.wait_for(asyncio.shield(pending), 2)
        if failure == "cancel":
            assert not gateway.frames
        else:
            assert len(gateway.frames) == 1
            error = gateway.frames[0]["body"]["details"]
            assert error["code"] == expected
            if failure == "timeout":
                assert "recovery timed out" in error["error"]
        assert not supervisor._pending and not supervisor._routes and not supervisor._streams
        assert len([frame for frame in conn.frames if frame["kind"] == KIND_REQUEST]) == 1
        assert bool(retired) is (failure in {"unhealthy", "attached"})
    finally:
        release.set()
        await asyncio.gather(loop, return_exceptions=True)
        await supervisor.stop()


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.parametrize(("finish_offline", "delayed_resume", "uncertain_send", "record_churn", "lost_receipt", "credit_stall"), [
    (False, False, False, False, False, False), (True, False, False, False, False, False),
    (True, True, False, False, False, False), (True, False, True, False, False, False),
    (True, False, False, True, False, False), (True, False, False, False, True, False),
    (True, False, False, False, False, True),
])
async def test_real_worker_resumes_original_stream_once(
    monkeypatch, tmp_path, ipc_dir, finish_offline, delayed_resume, uncertain_send, record_churn, lost_receipt,
    credit_stall, send_busy=False,
):
    source = Path(supervisor_module.__file__).resolve().parents[3]
    bootstrap = tmp_path / "bootstrap"
    bootstrap.mkdir()
    bootstrap_code = (
        "import sys\n"
        "if 'jiuwenswarm.server.worker.main' in getattr(sys, 'orig_argv', []):\n"
        "    from inflight_stream_runtime import configure\n"
        "    configure()\n"
    )
    if credit_stall:
        bootstrap_code += ("    from jiuwenswarm.server.ipc import flow_control\n"
                           "    flow_control._CREDIT_STALL_TIMEOUT = 0.5\n")
        monkeypatch.setattr(supervisor_module, "_HEARTBEAT_INTERVAL", 0.05)
    (bootstrap / "sitecustomize.py").write_text(bootstrap_code, encoding="utf-8")
    paths = [str(bootstrap), str(Path(__file__).parent / "fixtures"), str(source)]
    if os.environ.get("PYTHONPATH"):
        paths.append(os.environ["PYTHONPATH"])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    monkeypatch.setenv("INFLIGHT_TEST_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, forwarder=EventForwarder(),
        socket_path=str(ipc_dir / "runtime.pipe"))
    reconnect = asyncio.Event()
    detached = asyncio.Event()
    consumer_release = asyncio.Event()
    consumer_paused = asyncio.Event()
    schedule = supervisor._schedule_restart

    async def delay_reconnect(reason, *, reason_code="ipc_eof"):
        detached.set()
        await reconnect.wait()
        return await schedule(reason, reason_code=reason_code)

    monkeypatch.setattr(supervisor, "_schedule_restart", delay_reconnect)
    if credit_stall:
        handle = supervisor._handle

        async def pause_business_consumer(message, *, received_at=None, credit=0):
            if message.get("kind") == KIND_WIRE and (message.get("payload") or {}).get("index") == 5:
                consumer_paused.set()
                await consumer_release.wait()
            return await handle(message, received_at=received_at, credit=credit)

        monkeypatch.setattr(supervisor, "_handle", pause_business_consumer)
    if record_churn:
        resume = supervisor._resume_streams

        async def inspect_before_resume(conn):
            for index in range(600):
                poll = AgentRequest(request_id=f"poll-{index}", channel_id="web", user_id="owner",
                    session_id="inflight-session", req_method=ReqMethod.SESSION_GET_METADATA, is_stream=False)
                await conn.send({"kind": KIND_REQUEST, "generation": supervisor._peer_generation,
                                 "dispatch_id": f"poll-{index}", "payload": dump_agent_request(poll)})
                await _until(lambda: (tmp_path / "inspections.jsonl").exists()
                    and len((tmp_path / "inspections.jsonl").read_text("utf-8").splitlines()) > index)
            await resume(conn)

        monkeypatch.setattr(supervisor, "_resume_streams", inspect_before_resume)
    receipt_lost = False
    if lost_receipt:
        acknowledge = supervisor._ack_completion

        async def lose_first_receipt(conn, dispatch_id, instance):
            nonlocal receipt_lost
            if not receipt_lost:
                receipt_lost = True
                await conn.close()
            await acknowledge(conn, dispatch_id, instance)

        monkeypatch.setattr(supervisor, "_ack_completion", lose_first_receipt)
    if delayed_resume:
        resume = supervisor._resume_streams

        async def slow_resume(conn):
            send = conn.send

            async def slow_send(message):
                await send(message)
                if message.get("kind") == KIND_SUBSCRIBE:
                    await asyncio.sleep(0.7)

            conn.send = slow_send
            try:
                await resume(conn)
            finally:
                conn.send = send

        monkeypatch.setattr(supervisor, "_resume_streams", slow_resume)
    gateway = Gateway()
    pending = None
    pid = None
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 25)
        assert await readiness.wait_agent_ready(15)
        pid = supervisor.worker_pid
        created = psutil.Process(pid).create_time()
        instance = supervisor.worker_instance
        if uncertain_send:
            original_conn = supervisor._conn
            send = original_conn.send
            close = original_conn.close

            async def uncertain_write(message):
                await send(message)
                if message.get("kind") == KIND_REQUEST:
                    await _until(lambda: sum("index" in frame for frame in gateway.frames) == 5)
                    raise ConnectionError("injected uncertain request send")

            async def broken_close():
                await close()
                raise RuntimeError("injected failed transport close")

            monkeypatch.setattr(original_conn, "send", uncertain_write)
            monkeypatch.setattr(original_conn, "close", broken_close)
        frame_count = 600 if delayed_resume or credit_stall else 40
        request = AgentRequest(request_id="original", channel_id="web", user_id="owner",
            session_id="inflight-session", req_method=ReqMethod.CHAT_SEND,
            params={"query": "run exactly once", "frames": frame_count, "send_busy": send_busy}, is_stream=True)
        pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, request, asyncio.Lock()))
        await _until(lambda: sum("index" in frame for frame in gateway.frames) == 5)
        old_generation = supervisor._generation
        if credit_stall:
            connection = supervisor._conn
            (tmp_path / "release-4").touch()
            await asyncio.wait_for(consumer_paused.wait(), 5)
            await _until(lambda: (tmp_path / "at-19").exists())
            (tmp_path / "release-19").touch()
            await _until(lambda: (tmp_path / "finished").exists())
            await _until(lambda: connection._reader_error is not None)
            _received_at, beat = connection.liveness_snapshot()
            assert beat is not None and beat[0].get("loop_beat_age", 99) < 1.5
            assert supervisor.worker_pid == pid and not pending.done()
            consumer_release.set()
        elif send_busy:
            (tmp_path / "release-4").touch()
        elif not uncertain_send:
            await supervisor._conn.close()
        await asyncio.wait_for(detached.wait(), 5)
        # This is the bug's externally visible invariant, before any replay.
        assert not pending.done(), gateway.frames
        (tmp_path / "release-4").touch()
        await _until(lambda: (tmp_path / "at-19").exists())
        if finish_offline:
            (tmp_path / "release-19").touch()
            await _until(lambda: (tmp_path / "finished").exists())
        reconnect.set()
        await _until(lambda: supervisor._generation > old_generation)
        if not finish_offline:
            await _until(lambda: sum("index" in frame for frame in gateway.frames) == 20)
            assert not pending.done()
            (tmp_path / "release-19").touch()
        await asyncio.wait_for(pending, 10)
        assert not any(frame.get("response_kind") == "e2a.error" for frame in gateway.frames), gateway.frames
        await _until(lambda: not supervisor._completion_acks)
        assert [frame["index"] for frame in gateway.frames if "index" in frame] == list(range(frame_count))
        assert sum(frame.get("phase") == "final" for frame in gateway.frames) == 1
        assert not any(frame.get("response_kind") == "e2a.error" for frame in gateway.frames)
        executions = (tmp_path / "executions.jsonl").read_text("utf-8").splitlines()
        assert len(executions) == 1
        assert supervisor.worker_pid == pid and supervisor.worker_instance == instance
        assert supervisor._generation == old_generation + (2 if lost_receipt else 1)
        assert receipt_lost is lost_receipt
        assert psutil.Process(pid).create_time() == created
        assert not supervisor._pending and not supervisor._routes and not supervisor._streams
    finally:
        reconnect.set()
        consumer_release.set()
        for index in [4, 19]:
            (tmp_path / f"release-{index}").touch()
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await supervisor.stop(terminate_worker=True)
    assert pid is None or not psutil.pid_exists(pid)
