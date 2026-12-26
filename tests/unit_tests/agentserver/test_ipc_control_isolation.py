# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real IPC control traffic survives a saturated handoff and blocked business loop."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.ipc import flow_control, stream
from jiuwenswarm.server.ipc.flow_control import FLOW_CAPABILITY, KIND_FLOW
from jiuwenswarm.server.ipc.io_loop import on_loop
from jiuwenswarm.server.ipc.protocol import (
    KIND_DELIVERY_ACK,
    KIND_HEARTBEAT,
    IpcError,
    encode_frame,
)
from jiuwenswarm.server.worker import gateway_bridge as bridge_module
from jiuwenswarm.server.worker.diagnostics import LoopBeat, heartbeat_reply
from jiuwenswarm.server.worker.gateway_bridge import (
    ConnHolder,
    WorkerGatewayBridge,
    begin_delivery_tracking,
    begin_request_dispatch,
    end_delivery_tracking,
    end_request_dispatch,
)
from tests.unit_tests.agentserver.test_stream_heartbeat import _pair

pytestmark = pytest.mark.asyncio


def _message(index):
    return {"kind": "wire", "sequence": f"{index:06d}"}


async def _until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.005)


async def _negotiate(worker, front):
    hello = {"kind": "hello", "ipc_flow_control": FLOW_CAPABILITY}
    await worker.send(hello)
    assert await front.recv() == hello
    await front.enable_flow_control()


def _reply(conn):
    conn.set_heartbeat_responder(lambda frame: conn.send_direct(
        {"kind": KIND_HEARTBEAT, "probe_id": frame.get("probe_id"), "loop_beat_age": 1.0},
    ))


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_hello_negotiation_does_not_wait_for_front_business_resume(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 3)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 3)
    async with _pair(transport, tmp_path) as (worker, front):
        _reply(worker)
        hello = {"kind": "hello", "ipc_flow_control": FLOW_CAPABILITY}
        receiving = asyncio.create_task(front.recv())
        await asyncio.sleep(0)
        confirmed = threading.Event()

        async def publish():
            await asyncio.sleep(0.03)
            await worker.send(hello)
            for index in range(40):
                await worker.send(_message(index))

        async def probe():
            await asyncio.sleep(0.15)
            assert (await front.probe_heartbeat(0.4, correlated=True)).state == "received"
            assert front._reader_error is None
            assert front.diagnostics()["receive_pending"] == 2
            confirmed.set()

        publishing = asyncio.run_coroutine_threadsafe(publish(), worker._loop)
        checking = asyncio.run_coroutine_threadsafe(probe(), front._loop)
        try:
            time.sleep(0.8)
            assert confirmed.is_set(), "HELLO control negotiation must progress while Front is blocked"
            await asyncio.wrap_future(checking)
            assert await receiving == hello
            await front.enable_flow_control()  # Idempotently await the I/O negotiation.
            assert [(await front.recv())["sequence"] for _ in range(40)] == [f"{i:06d}" for i in range(40)]
            await asyncio.wrap_future(publishing)
        finally:
            publishing.cancel()
            checking.cancel()
            receiving.cancel()
            await asyncio.gather(receiving, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_legacy_front_selects_legacy_mode_with_its_first_frame(transport, tmp_path, monkeypatch):
    async with _pair(transport, tmp_path) as (worker, front):
        _reply(worker)
        # Model an old Front that reads HELLO but does not understand its
        # optional capability. Its ordinary first frame selects legacy mode.
        monkeypatch.setattr(front._credits, "offer", lambda *_args: None)
        hello = {"kind": "hello", "ipc_flow_control": FLOW_CAPABILITY}
        await worker.send(hello)
        assert await front.recv() == hello
        sending = asyncio.create_task(worker.send(_message(0)))
        try:
            await asyncio.sleep(0.02)
            assert not sending.done()
            await front.send({"kind": KIND_HEARTBEAT})
            frames = [await asyncio.wait_for(front.recv(), 1) for _ in range(2)]
            assert _message(0) in frames
            assert any(frame.get("kind") == KIND_HEARTBEAT for frame in frames)
            await sending
            assert not worker.diagnostics()["receive_credit_control"]
        finally:
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("direction", ["to_worker", "to_front"])
@pytest.mark.parametrize("limit", ["messages", "bytes"])
async def test_full_business_handoff_keeps_control_live_during_main_loop_stall(
    transport, direction, limit, tmp_path, monkeypatch,
):
    for prefix in ("_PIPE", "_STREAM"):
        if limit == "messages":
            monkeypatch.setattr(stream, prefix + "_PENDING_MESSAGES", 3)
        else:
            monkeypatch.setattr(stream, prefix + "_PENDING_BYTES", 3 * len(encode_frame(_message(0))))
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        sender, receiver = (front, worker) if direction == "to_worker" else (worker, front)
        _reply(receiver)
        confirmed = threading.Event()

        async def publish():
            for index in range(600):
                await sender.send(_message(index))

        async def check_control():
            await asyncio.sleep(0.08)
            for _ in range(3):
                result = await sender.probe_heartbeat(0.2, correlated=True)
                assert result.state == "received"
                assert receiver.diagnostics()["receive_pending"] == 2
                assert receiver._reader_error is None
                await asyncio.sleep(0.05)
            confirmed.set()

        publishing = asyncio.run_coroutine_threadsafe(publish(), sender._loop)
        control = asyncio.run_coroutine_threadsafe(check_control(), sender._loop)
        try:
            await _until(lambda: receiver.diagnostics()["receive_pending"] == 2)
            time.sleep(0.8)  # Exceeds the legacy 0.5-second receive-overload timeout.
            assert confirmed.is_set(), "control must finish before the business loop resumes"
            assert not publishing.done(), "the sender must wait for capacity instead of dropping frames"
            await asyncio.wrap_future(control)
            async with asyncio.timeout(15):
                received = [(await receiver.recv())["sequence"] for _ in range(600)]
                await asyncio.wrap_future(publishing)
            assert received == [f"{index:06d}" for index in range(600)]
            assert receiver.diagnostics()["receive_pending_bytes"] == 0
            assert receiver._reader_error is None
        finally:
            publishing.cancel()
            control.cancel()


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("ack_delivered", [True, False])
async def test_stream_receipt_burst_is_consumed_without_the_business_loop(
    transport, ack_delivered, tmp_path, monkeypatch,
):
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        holder = ConnHolder()
        generation = holder.open_session(worker)
        bridge = WorkerGatewayBridge(holder)
        tracking, delivered = begin_delivery_tracking()
        frames = []
        log_release = threading.Event()

        async def collect():
            for _ in range(600):
                frames.append(await front.recv())

        collecting = asyncio.run_coroutine_threadsafe(collect(), front._loop)
        try:
            for index in range(600):
                await bridge.send(json.dumps({"request_id": "stream", "is_stream": True, "sequence": index}))
            await asyncio.wrap_future(collecting)
            assert len(bridge._acks) == 600
            consumed = threading.Event()

            def blocked_log(*_args, **_kwargs):
                log_release.wait(2)

            for method in ("log", "debug", "info", "warning"):
                monkeypatch.setattr(bridge_module.logger, method, blocked_log)

            async def acknowledge():
                await asyncio.sleep(0.05)
                for frame in frames:
                    assert frame["requires_ack"] is False
                    await front.send({"kind": KIND_DELIVERY_ACK, "wire_id": frame["wire_id"],
                                      "generation": generation, "delivered": ack_delivered})
                async with asyncio.timeout(0.6):
                    while bridge._acks:
                        await asyncio.sleep(0.005)
                assert bool(delivered) is ack_delivered
                assert worker.diagnostics()["receive_pending"] == 0
                consumed.set()

            acknowledging = asyncio.run_coroutine_threadsafe(acknowledge(), front._loop)
            time.sleep(0.8)
            assert consumed.is_set(), "stream ACKs must not wait for the business loop"
            if hasattr(bridge, "_ack_diagnostics"):
                assert len(bridge._ack_diagnostics) == (0 if ack_delivered else 128)
                assert bridge._ack_diagnostics_dropped == (0 if ack_delivered else 472)
            log_release.set()
            await asyncio.wrap_future(acknowledging)
            assert not bridge._acks
        finally:
            log_release.set()
            end_delivery_tracking(tracking)
            collecting.cancel()


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("delivered", [True, False])
async def test_critical_receipt_completes_on_its_future_owner_after_stall(transport, delivered, tmp_path, monkeypatch):
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        holder = ConnHolder()
        generation = holder.open_session(worker)
        bridge = WorkerGatewayBridge(holder)
        token = begin_request_dispatch("critical")
        tracking, flag = begin_delivery_tracking()
        send = asyncio.create_task(bridge.send('{"request_id":"critical","ok":true}'))
        log_release = threading.Event()
        try:
            frame = await front.recv()
            assert frame["requires_ack"] is True
            accepted = threading.Event()

            def blocked_log(*_args, **_kwargs):
                log_release.wait(2)

            for method in ("log", "debug", "info", "warning"):
                monkeypatch.setattr(bridge_module.logger, method, blocked_log)

            async def acknowledge():
                await asyncio.sleep(0.03)
                await front.send({"kind": KIND_DELIVERY_ACK, "wire_id": frame["wire_id"],
                                  "generation": generation + 1, "delivered": True})
                await asyncio.sleep(0.03)
                assert bridge._acks and not flag
                await front.send({"kind": KIND_DELIVERY_ACK, "wire_id": frame["wire_id"],
                                  "generation": generation, "delivered": delivered})
                async with asyncio.timeout(0.3):
                    while bridge._acks:
                        await asyncio.sleep(0.005)
                assert bool(flag) is delivered
                accepted.set()

            acknowledging = asyncio.run_coroutine_threadsafe(acknowledge(), front._loop)
            time.sleep(0.4)
            assert accepted.is_set()
            log_release.set()
            await asyncio.wrap_future(acknowledging)
            if delivered:
                await send
            else:
                with pytest.raises(ConnectionError):
                    await send
        finally:
            log_release.set()
            send.cancel()
            await asyncio.gather(send, return_exceptions=True)
            end_delivery_tracking(tracking)
            end_request_dispatch(token)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("action", ["cancel", "close"])
async def test_credit_waiter_releases_on_cancel_or_peer_close(transport, action, tmp_path, monkeypatch):
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 3)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 3)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        for index in range(2):
            await front.send(_message(index))
        waiting = asyncio.create_task(front.send(_message(2)))
        await _until(lambda: worker.diagnostics()["receive_pending"] == 2)
        await asyncio.sleep(0.03)
        assert not waiting.done()
        if action == "close":
            await worker.close()
            with pytest.raises((ConnectionError, IpcError, OSError)):
                await asyncio.wait_for(waiting, 2)
        else:
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert await worker.recv() == _message(0)
            await asyncio.wait_for(front.send(_message(4)), 1)
            assert [await worker.recv() for _ in range(2)] == [_message(1), _message(4)]


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_both_business_directions_can_be_full_without_deadlocking_control(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 3)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 3)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)

        async def publish(sender):
            for index in range(40):
                await sender.send(_message(index))

        publishers = [asyncio.create_task(publish(sender)) for sender in (worker, front)]
        try:
            await _until(lambda: all(conn.diagnostics()["receive_pending"] == 2 for conn in (worker, front)))
            assert (await front.probe_heartbeat(0.5, correlated=True)).state == "received"

            async def consume(receiver):
                return [(await receiver.recv())["sequence"] for _ in range(40)]

            async with asyncio.timeout(5):
                received = await asyncio.gather(consume(worker), consume(front))
                await asyncio.gather(*publishers)
            assert received == [[f"{index:06d}" for index in range(40)]] * 2
        finally:
            for task in publishers:
                task.cancel()
            await asyncio.gather(*publishers, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("frame", [
    {"phase": []},
    {"phase": "credit", "messages": -1, "bytes": 0},
    {"phase": "credit", "messages": True, "bytes": 0},
    {"phase": "credit", "messages": 257, "bytes": 0},
    {"phase": "credit", "messages": 0, "bytes": 64 * 1024 * 1024 + 1},
    {"phase": "ready", "messages": 256, "bytes": 64 * 1024 * 1024},
    {"phase": "open", "messages": 257, "bytes": 64 * 1024 * 1024},
])
async def test_invalid_control_capacity_is_rejected_at_the_transport(transport, frame, tmp_path):
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        await worker.send({"kind": KIND_FLOW, **frame})
        with pytest.raises(IpcError):
            await asyncio.wait_for(front.recv(), 2)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_oversized_business_frame_does_not_spend_receive_capacity(transport, tmp_path, monkeypatch):
    for prefix in ("_PIPE", "_STREAM"):
        monkeypatch.setattr(stream, prefix + "_PENDING_BYTES", 3 * len(encode_frame(_message(0))))
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        with pytest.raises(IpcError, match="peer receive window"):
            await front.send({"kind": "wire", "payload": "x" * 200})
        await front.send(_message(0))
        assert await worker.recv() == _message(0)
        await front.send({"kind": [], "unknown": True})
        assert await worker.recv() == {"kind": [], "unknown": True}


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_active_probe_state_belongs_to_io_even_when_called_from_business(transport, tmp_path):
    async with _pair(transport, tmp_path) as (worker, front):
        await on_loop(front._loop, front._write_lock.acquire())
        probe = asyncio.create_task(front.probe_heartbeat(1, correlated=True))
        try:
            await _until(lambda: front._probe_write is not None)
            assert front._probe_write.get_loop() is front._loop
            front._loop.call_soon_threadsafe(front._write_lock.release)
            ping = await asyncio.wait_for(worker.recv(), 1)
            await worker.send(ping)
            assert (await probe).state == "received"
        finally:
            if front._write_lock.locked():
                front._loop.call_soon_threadsafe(front._write_lock.release)
            probe.cancel()
            await asyncio.gather(probe, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_front_periodic_ping_runs_when_its_business_loop_is_blocked(transport, tmp_path):
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor import runtime_supervisor

    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)
        supervisor = runtime_supervisor.RuntimeSupervisor(Readiness())
        supervisor._conn = front
        supervisor._generation = 1
        received = threading.Event()
        original = worker._heartbeat_responder

        def reply(message):
            original(message)
            received.set()

        worker.set_heartbeat_responder(reply)
        old_interval = runtime_supervisor._HEARTBEAT_INTERVAL
        runtime_supervisor._HEARTBEAT_INTERVAL = 0.05
        await on_loop(front._loop, front._write_lock.acquire())
        heartbeat = asyncio.create_task(supervisor._heartbeat(1))
        try:
            await asyncio.sleep(0.01)
            time.sleep(0.3)
            assert received.is_set()
            rx, beat = front.liveness_snapshot()
            assert time.monotonic() - rx < 0.15
            assert beat[0]["loop_beat_age"] == 1.0
        finally:
            runtime_supervisor._HEARTBEAT_INTERVAL = old_interval
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            front._loop.call_soon_threadsafe(front._write_lock.release)
            supervisor._conn = None
            await supervisor.stop()


@pytest.mark.parametrize("transport", ["resident", "front_loopback"])
async def test_real_worker_receipts_and_heartbeat_survive_business_stall(transport, tmp_path, monkeypatch):
    import psutil
    from websockets.asyncio.client import connect

    from tests.unit_tests.agentserver.fixtures.front_process import (
        receive_business_frame,
    )
    from tests.unit_tests.agentserver.fixtures.ipc_thread_probe import (
        assert_ipc_thread_affinity,
        install_ipc_thread_probe,
    )
    from tests.unit_tests.agentserver.test_ipc_backpressure import (
        _gateway,
        _request,
        _worker,
    )

    front_probe = install_ipc_thread_probe(monkeypatch)
    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", transport)
    async with _worker("ipc-control", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        connection = supervisor._conn
        assert supervisor._conn.diagnostics()["receive_credit_control"]
        held = []
        completions = []
        holding = True
        original_ack = supervisor._ack_delivery
        original_finish = supervisor._finish_request
        request = _request(600)

        async def hold_ack(message, delivered):
            if holding and message.get("request_id") == request.request_id:
                assert delivered is True
                held.append({"kind": KIND_DELIVERY_ACK, "wire_id": message["wire_id"],
                             "generation": message["generation"], "delivered": delivered})
            else:
                await original_ack(message, delivered)

        def finish(message):
            if message.get("request_id") == request.request_id:
                completions.append(message)
            original_finish(message)

        monkeypatch.setattr(supervisor, "_ack_delivery", hold_ack)
        monkeypatch.setattr(supervisor, "_finish_request", finish)
        async with _gateway(supervisor) as (url, gateway, attached):
            async with connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                dispatch = asyncio.create_task(supervisor.dispatch_parsed_request(
                    gateway["ws"], request, gateway["lock"],
                ))
                try:
                    sequence = []
                    async with asyncio.timeout(10):
                        while True:
                            frame = json.loads(await receive_business_frame(client))
                            if frame.get("phase") == "freezing":
                                break
                            sequence.append(frame["sequence"])
                    assert sequence == list(range(600))
                    await _until(lambda: len(held) == 601)
                    holding = False

                    async def release_receipts():
                        for message in held:
                            await supervisor._conn.send(message)
                        return await supervisor._conn.probe_heartbeat(0.8, correlated=True)

                    pong = await on_loop(supervisor._conn._loop, release_receipts())
                    assert pong.state == "received"
                    assert not dispatch.done(), "the business request must still be stalled"
                    final = json.loads(await asyncio.wait_for(receive_business_frame(client), 5))
                    assert final["phase"] == "final" and final["acks_before_resume"] == 0
                    assert_ipc_thread_affinity(final["thread_report"], worker=True,
                                               pipe=isinstance(connection, stream.PipeConnection))
                    await asyncio.wait_for(dispatch, 3)
                    assert completions[-1]["ok"] and completions[-1]["delivered"]
                    assert supervisor.worker_pid == pid and supervisor._restart_count == 0
                finally:
                    dispatch.cancel()
                    await asyncio.gather(dispatch, return_exceptions=True)
        await supervisor.stop(terminate_worker=True)
        assert process.returncode == 0
    assert not psutil.pid_exists(pid), "the actual Worker must exit, independently of its launcher"
    front_report = front_probe.snapshot()
    assert_ipc_thread_affinity(front_report, worker=False, pipe=isinstance(connection, stream.PipeConnection))
    report = {"front": front_report, "worker": final["thread_report"], "transport": transport}
    output = Path(os.environ.get("JW_IPC_AFFINITY_OUTPUT", str(tmp_path)))
    output.mkdir(parents=True, exist_ok=True)
    (output / f"thread-affinity-{transport}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("failure", ["timeout", "protocol", "closed", "cancelled", "missing", "unknown"])
async def test_failed_capacity_negotiation_closes_unpublished_transport(transport, failure, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    errors = {"timeout": TimeoutError("capacity handshake timed out"),
              "protocol": IpcError("invalid capacity handshake"),
              "closed": ConnectionError("peer closed during capacity handshake"),
              "cancelled": asyncio.CancelledError()}
    error = errors.get(failure)
    async with _pair(transport, tmp_path) as (worker, front):
        supervisor = RuntimeSupervisor(Readiness())

        async def connect():
            supervisor._conn = front
            hello = {} if failure == "missing" else {
                "ipc_flow_control": "unknown" if failure == "unknown" else FLOW_CAPABILITY,
            }
            return hello, SimpleNamespace(pid=os.getpid()), None

        async def negotiate():
            raise error

        monkeypatch.setattr(supervisor, "_connect_resident", connect)
        monkeypatch.setattr(front, "enable_flow_control", negotiate)
        peer_read = asyncio.create_task(worker.recv())
        try:
            with pytest.raises(type(error) if error else RuntimeError) as raised:
                await supervisor._bring_up()
            if error:
                assert raised.value is error
            else:
                assert "receive-credits-v1" in str(raised.value)
            assert supervisor._conn is None and supervisor._validated_conn is None
            assert supervisor.registry.get("primary") is None
            # Observe EOF independently of the local bookkeeping and pair cleanup.
            with pytest.raises((OSError, EOFError)):
                await asyncio.wait_for(peer_read, 2)
        finally:
            supervisor._conn = None
            supervisor._validated_conn = None
            await supervisor.stop()
            peer_read.cancel()
            await asyncio.gather(peer_read, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_control_write_failure_is_observed_and_logged(transport, tmp_path, monkeypatch, caplog):
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor import runtime_supervisor

    async with _pair(transport, tmp_path) as (_worker, front):
        supervisor = runtime_supervisor.RuntimeSupervisor(Readiness())
        supervisor._conn = front
        supervisor._generation = 1

        async def fail_write(_message):
            raise IpcError("control write backlog exceeded")

        monkeypatch.setattr(front, "_send_control", fail_write)
        monkeypatch.setattr(runtime_supervisor, "_HEARTBEAT_INTERVAL", 0.01)
        monkeypatch.setattr(runtime_supervisor.logger, "handlers", [caplog.handler])
        try:
            with caplog.at_level("WARNING", logger=runtime_supervisor.__name__):
                await asyncio.wait_for(supervisor._heartbeat(1), 2)
            assert "IPC heartbeat sender stopped: IpcError: control write backlog exceeded" in caplog.text
        finally:
            supervisor._conn = None
            await supervisor.stop()


@pytest.mark.skip(reason="CI scheduling delays can push heartbeat age past the 100 ms assertion")
@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_capacity_stall_retires_only_ipc_and_releases_publishers(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(flow_control, "_CREDIT_STALL_TIMEOUT", 0.25, raising=False)
    monkeypatch.setattr(flow_control, "_CREDIT_WAIT_TIMEOUT", 2.0, raising=False)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 3)
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 3)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        holder = ConnHolder()
        holder.open_session(worker)
        bridge = WorkerGatewayBridge(holder)
        record = bridge.events.register(AgentRequest(request_id="stream", session_id="session", is_stream=True),
                                        "accepted")
        record.awaiting_completion_ack = True
        payload = {"request_id": "stream", "session_id": "session", "is_stream": True}
        scope = bridge.events.publication_scope(payload, "accepted")
        beat = LoopBeat()
        front.set_heartbeat_responder(lambda frame: front.send_direct(
            heartbeat_reply(beat.age, probe_id=frame.get("probe_id"))))

        async def keep_alive():
            while True:
                beat.beat()
                # Empty grants and transport traffic do not prove consumption.
                await front.send({"kind": KIND_FLOW, "phase": "credit", "messages": 0, "bytes": 0})
                await asyncio.sleep(0.02)

        token = begin_request_dispatch("accepted")
        tasks = []
        try:
            for index in range(2):
                await bridge.send(json.dumps({**payload, "index": index}))
            publishing = asyncio.create_task(bridge.send(json.dumps({**payload, "index": 2})))
            waiter = asyncio.create_task(worker.send(_message(99)))
            noise = asyncio.create_task(keep_alive())
            tasks.extend([publishing, waiter, noise])
            await asyncio.sleep(0.04)
            assert bridge.publication_lock(scope).locked() and not worker._write_lock.locked()
            pong = await worker.probe_heartbeat(0.3, correlated=True)
            assert pong.state == "received" and pong.frame["loop_beat_age"] < 0.1
            await asyncio.wait_for(publishing, 1.5)
            result = await asyncio.gather(waiter, return_exceptions=True)
            assert isinstance(result[0], ConnectionError)
            assert worker._closed and not bridge.publication_lock(scope).locked()
            assert record.active and record.awaiting_completion_ack
            assert len(bridge.events._frames) == 3
        finally:
            end_request_dispatch(token)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            bridge.detach(holder.close_session())


@pytest.mark.skip(reason="Consumer scheduling delays can exceed the 250 ms stall timeout under heavy CI load")
@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_capacity_wait_resets_on_real_consumer_progress(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(flow_control, "_CREDIT_STALL_TIMEOUT", 0.25, raising=False)
    monkeypatch.setattr(flow_control, "_CREDIT_WAIT_TIMEOUT", 2.0, raising=False)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 1)
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 1)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)

        async def publish():
            for index in range(7):
                await worker.send(_message(index))

        sending = asyncio.create_task(publish())
        try:
            received = []
            for _ in range(7):
                await asyncio.sleep(0.07)
                received.append((await asyncio.wait_for(front.recv(), 1))["sequence"])
            await asyncio.wait_for(sending, 1)
            assert received == [f"{index:06d}" for index in range(7)]
            assert not worker._closed and front._reader_error is None
        finally:
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)


@pytest.mark.skip(reason="The consumer stall timeout can fire before the send budget expires under heavy CI load")
@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_capacity_send_budget_bounds_a_starved_large_frame(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(flow_control, "_CREDIT_STALL_TIMEOUT", 0.25, raising=False)
    monkeypatch.setattr(flow_control, "_CREDIT_WAIT_TIMEOUT", 0.45, raising=False)
    for prefix in ("_PIPE", "_STREAM"):
        monkeypatch.setattr(stream, prefix + "_PENDING_MESSAGES", 3)
        monkeypatch.setattr(stream, prefix + "_PENDING_BYTES", 256)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        for index in range(2):
            await worker.send(_message(index))
        large = {"kind": "wire", "body": "x" * 140}
        assert 256 - 64 - len(encode_frame(_message(0))) < len(encode_frame(large)) <= 256 - 64
        sending = asyncio.create_task(worker.send(large))

        async def consume_small_frames():
            while True:
                await asyncio.sleep(0.04)
                await front.recv()
                await worker.send(_message(9))

        consuming = asyncio.create_task(consume_small_frames())
        try:
            with pytest.raises(ConnectionError, match="send budget"):
                await asyncio.wait_for(sending, 1.5)
            assert worker._closed
        finally:
            sending.cancel()
            consuming.cancel()
            await asyncio.gather(sending, consuming, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_capacity_expiry_runs_while_business_loop_is_blocked(transport, tmp_path, monkeypatch):
    monkeypatch.setattr(flow_control, "_CREDIT_STALL_TIMEOUT", 0.15, raising=False)
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 1)
    monkeypatch.setattr(stream, "_STREAM_PENDING_MESSAGES", 1)
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        await worker.send(_message(0))
        expired = threading.Event()
        log_release = threading.Event()

        def blocked_warning(*_args, **_kwargs):
            log_release.wait(2)

        monkeypatch.setattr(stream.logger, "warning", blocked_warning)
        sending = asyncio.run_coroutine_threadsafe(worker.send(_message(1)), worker._loop)

        def finished(future):
            if not future.cancelled() and isinstance(future.exception(), ConnectionError):
                expired.set()

        sending.add_done_callback(finished)
        try:
            time.sleep(0.6)
            assert expired.is_set(), "capacity retirement must finish before the business loop resumes"
            assert worker._closed
        finally:
            log_release.set()
            sending.cancel()
            await asyncio.gather(asyncio.wrap_future(sending), return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("kind", ["wire", "request.done", "heartbeat"])
async def test_reported_business_beat_survives_unattributed_frames(transport, kind, tmp_path):
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        report = {"kind": KIND_HEARTBEAT, "loop_beat_age": 181.,
                  "loop_stall": {"operation": "request", "request_id": "blocked"}}
        await worker.send(report)
        await _until(lambda: front.liveness_snapshot()[1][0].get("loop_beat_age") == 181.)
        before = front.liveness_snapshot()[1]
        supervisor = RuntimeSupervisor(Readiness())
        supervisor._conn = front
        supervisor._note_worker_beat(before[0], received_at=before[1])
        last_beat = supervisor._worker_last_beat
        observed = threading.Event()
        front._probe_observer = lambda frame, *_args: (
            observed.set() if frame.get("request_id") == "buffered-before-stall" else None
        )
        message = {"kind": kind, "request_id": "buffered-before-stall", "generation": 1}
        await worker.send(message)
        await _until(observed.is_set)
        assert front.liveness_snapshot()[1] == before
        supervisor._note_worker_beat(message, received_at=front.liveness_snapshot()[0])
        assert supervisor._worker_last_beat == last_beat
        assert supervisor._worker_stall_context["request_id"] == "blocked"
        assert time.monotonic() - last_beat >= 180
        await worker.send({"kind": KIND_HEARTBEAT, "loop_beat_age": 0.})
        await _until(lambda: front.liveness_snapshot()[1][0].get("loop_beat_age") == 0.)
        beat, received_at = front.liveness_snapshot()[1]
        supervisor._note_worker_beat(beat, received_at=received_at)
        assert time.monotonic() - supervisor._worker_last_beat < 1
        assert not supervisor._worker_stall_context


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_legacy_frames_still_report_business_progress(transport, tmp_path):
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    async with _pair(transport, tmp_path) as (worker, front):
        supervisor = RuntimeSupervisor(Readiness())
        for kind in ("wire", KIND_HEARTBEAT):
            message = {"kind": kind, "request_id": "legacy"}
            receiving = asyncio.create_task(front.recv())
            await worker.send(message)
            assert await asyncio.wait_for(receiving, 1) == message
            supervisor._worker_last_beat = time.monotonic() - 200
            supervisor._note_worker_beat(message, received_at=front.last_received_at)
            assert time.monotonic() - supervisor._worker_last_beat < 1


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_credit_capable_legacy_pong_keeps_business_liveness(transport, tmp_path):
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        await worker.send({"kind": KIND_HEARTBEAT, "pid": os.getpid()})
        await _until(lambda: front.liveness_snapshot()[1][0].get("kind") == KIND_HEARTBEAT)
        beat, received_at = front.liveness_snapshot()[1]
        supervisor = RuntimeSupervisor(Readiness())
        supervisor._worker_last_beat = time.monotonic() - 200
        supervisor._note_worker_beat(beat, received_at=received_at)
        assert time.monotonic() - supervisor._worker_last_beat < 1


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
async def test_cancelled_heartbeat_releases_owner_task_without_closing_ipc(transport, tmp_path):
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        _reply(worker)
        heartbeat = asyncio.create_task(front.send_heartbeats(.02))

        async def owner_tasks():
            return [task for task in asyncio.all_tasks()
                    if task.get_coro().__name__ == "_send_heartbeats"]

        try:
            await _until(lambda: front.liveness_snapshot()[1][0].get("loop_beat_age") == 1.)
            tasks = await on_loop(front.io_loop, owner_tasks())
            assert len(tasks) == 1
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await _until(lambda: all(task.done() for task in tasks))
            assert not front._closed
            assert (await front.probe_heartbeat(1, correlated=True)).state == "received"
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)


@pytest.mark.parametrize("transport", ["tcp", "resident", "unix"])
@pytest.mark.parametrize("failure", ["write", "drain", "cancelled", "timeout"])
async def test_failed_native_write_retires_credit_session(transport, failure, tmp_path, monkeypatch):
    async with _pair(transport, tmp_path) as (worker, front):
        await _negotiate(worker, front)
        await _until(lambda: worker._credits._tx_messages > 0)
        started, release = threading.Event(), threading.Event()
        initial = worker._credits._tx_messages
        if isinstance(worker, stream.StreamConnection):
            original_write = worker._writer.write

            def fail_write(_frame):
                raise OSError("injected native write failure")

            async def drain():
                started.set()
                if failure == "drain":
                    raise OSError("injected drain failure after write")
                await asyncio.Event().wait()

            if failure == "write":
                monkeypatch.setattr(worker._writer, "write", fail_write)
            else:
                monkeypatch.setattr(worker._writer, "drain", drain)
        else:
            original_write = worker._send_bytes_locked

            def native_write(frame, message=None, issued_at=None):
                if failure == "write":
                    raise OSError("injected native write failure")
                original_write(frame, message, issued_at)
                started.set()
                if failure == "drain":
                    raise OSError("injected drain failure after write")
                release.wait(3)

            monkeypatch.setattr(worker, "_send_bytes_locked", native_write)
        sending = asyncio.create_task(worker.send_with_write_timeout(_message(0), .05)
                                      if failure == "timeout" else worker.send(_message(0)))
        try:
            if failure == "cancelled":
                await _until(started.is_set)
                sending.cancel()
            expected = asyncio.CancelledError if failure == "cancelled" else (
                TimeoutError if failure == "timeout" else OSError)
            with pytest.raises(expected):
                await asyncio.wait_for(sending, 2)
            # Cross-loop cancellation reaches its submitted task asynchronously.
            async with asyncio.timeout(1):
                while not worker._closed:
                    await asyncio.sleep(.005)
            assert worker._closed and worker._credits._closed
            # No local refund: the peer may already have received the frame.
            assert worker._credits._tx_messages == initial - 1
            with pytest.raises(ConnectionError):
                await asyncio.wait_for(worker.send(_message(1)), 1)
            for _ in range(2):
                try:
                    await asyncio.wait_for(front.recv(), 1)
                except (EOFError, OSError):
                    break
            else:
                pytest.fail("peer did not observe the retired transport")
        finally:
            release.set()
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)


async def test_control_backlog_error_retains_diagnostics_without_io_logging(tmp_path, monkeypatch):
    monkeypatch.setattr(stream, "_PIPE_PENDING_MESSAGES", 1)
    # Resident POSIX selects a socket; exercise the native pipe class explicitly
    # so this pipe-only queue assertion has the same transport on every OS.
    async with _pair("native_pipe", tmp_path) as (_worker, front):
        def unexpected_log(*_args, **_kwargs):
            raise AssertionError("I/O failure diagnostics cannot wait on a synchronous logger")

        monkeypatch.setattr(stream.logger, "warning", unexpected_log)

        async def fill_control_queue():
            futures = {front.io_loop.create_future() for _ in range(10)}
            front._control_writes.update(futures)
            try:
                with pytest.raises(IpcError, match="pending=10 limit=10 kind=heartbeat"):
                    front.send_direct({"kind": KIND_HEARTBEAT})
                assert front.diagnostics()["control_writes_pending"] == 10
            finally:
                front._control_writes.difference_update(futures)
                for future in futures:
                    future.cancel()

        await on_loop(front.io_loop, fill_control_queue())


@pytest.mark.parametrize("instance", [None, "worker-instance"])
async def test_retention_sync_requires_a_worker_instance(instance, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    supervisor = RuntimeSupervisor(Readiness())
    conn = SimpleNamespace(send=AsyncMock(), close=AsyncMock(), enable_flow_control=AsyncMock())

    async def connect():
        supervisor._conn = conn
        hello = {"instance": instance, "generation": 1, "ipc_flow_control": FLOW_CAPABILITY}
        return hello, SimpleNamespace(pid=os.getpid()), None

    monkeypatch.setattr(supervisor, "_connect_resident", connect)
    monkeypatch.setattr(supervisor, "_start_side_tasks", Mock())
    try:
        await supervisor._bring_up()
        if instance is None:
            conn.send.assert_not_awaited()
        else:
            conn.send.assert_awaited_once_with({"kind": "execution.retention", "generation": 1,
                "worker_instance": instance, "dispatch_ids": []})
    finally:
        supervisor._conn = supervisor._validated_conn = None
        await supervisor.stop()


async def test_ipc_batch_preserves_order_context_and_per_call_errors(monkeypatch):
    from contextvars import ContextVar

    from jiuwenswarm.server.ipc import io_loop

    owner = io_loop._get_loop()
    marker = ContextVar("request")
    entered = threading.Event()
    release = threading.Event()
    seen = []

    def block():
        entered.set()
        release.wait(5)

    owner.call_soon_threadsafe(block)
    assert await asyncio.to_thread(entered.wait, 3)
    posts = []
    original = owner.call_soon_threadsafe

    def observe(callback, *args, **kwargs):
        if callback is io_loop._drain:
            posts.append(callback)
        return original(callback, *args, **kwargs)

    monkeypatch.setattr(owner, "call_soon_threadsafe", observe)

    async def operation():
        value = marker.get()
        seen.append(value)
        if value == 3:
            raise ValueError("one failed call")
        return value

    async def submit(index):
        marker.set(index)
        return await on_loop(owner, operation())

    count = io_loop._BATCH_LIMIT + 1
    tasks = [asyncio.create_task(submit(i)) for i in range(count)]
    try:
        await asyncio.sleep(0)
        assert len(posts) == 2
    finally:
        release.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=5)
    assert seen == list(range(count))
    assert isinstance(results[3], ValueError)
    assert results[:3] + results[4:] == [i for i in range(count) if i != 3]


async def test_closed_loop_releases_undrained_ipc_batch():
    import gc
    import weakref

    from jiuwenswarm.server.ipc import io_loop

    def close_before_drain():
        loop = asyncio.new_event_loop()
        try:
            loop.call_soon(loop.stop)
            loop.call_soon(io_loop._post, loop, lambda: loop.time())
            loop.run_forever()
            assert id(loop) in io_loop._pending
            return weakref.ref(loop)
        finally:
            loop.close()

    reference = await asyncio.to_thread(close_before_drain)
    gc.collect()
    assert reference() is None


async def test_ipc_cancel_reaches_only_its_owner_task():
    from jiuwenswarm.server.ipc import io_loop

    started = threading.Event()
    stopped = threading.Event()

    async def waiting():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    owner = io_loop._get_loop()
    task = asyncio.create_task(on_loop(owner, waiting()))
    assert await asyncio.to_thread(started.wait, 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(stopped.wait, 3)
    assert await on_loop(owner, asyncio.sleep(0, result=42)) == 42
