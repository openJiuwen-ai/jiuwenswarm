# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway backpressure must not prevent Worker health checks."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import asynccontextmanager

import pytest

from tests.unit_tests.agentserver.fixtures.front_process import receive_business_frame

from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.ipc.protocol import (
    KIND_HEARTBEAT,
    KIND_READINESS,
    KIND_REQUEST_DONE,
    KIND_REQUEST_DONE_ACK,
    KIND_WIRE,
)
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState
from jiuwenswarm.server.execution_state import SessionExecutionStateStore
from jiuwenswarm.server.supervisor import runtime_supervisor as module
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor


@pytest.fixture(autouse=True)
def _capture_supervisor_logs(caplog):
    module.logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        module.logger.removeHandler(caplog.handler)


class _Connection:
    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict] = asyncio.Queue()
        self.reads = 0
        self.closed = False
        self.frames: list[dict] = []
        self.send_release = asyncio.Event()
        self.send_release.set()

    async def send(self, message: dict) -> None:
        await self.send_release.wait()
        self.frames.append(message)

    async def recv(self) -> dict:
        message = await self.messages.get()
        self.reads += 1
        return message

    async def close(self) -> None:
        self.closed = True


class _WebSocket:
    def __init__(self, *, blocked: bool = False) -> None:
        self.frames: list[dict] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        if not blocked:
            self.release.set()

    async def send(self, raw: str) -> None:
        self.started.set()
        await self.release.wait()
        self.frames.append(json.loads(raw))


@pytest.mark.asyncio
async def test_confirmed_worker_exit_commits_and_pushes_interruption(monkeypatch, tmp_path) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle

    class _ExitedProcess:
        pid = 12345
        launch = "test-launch"
        stderr_path = ""
        returncode = 9

        async def wait(self, timeout: float) -> int:
            _ = timeout
            return self.returncode

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    store = SessionExecutionStateStore()
    before = store.apply(
        session_id="s", execution_id="e", request_id="r", owner_instance="dead-worker",
        state="running", channel_id="web",
    )
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._process = _ExitedProcess()
    supervisor._owns_process = True
    supervisor._generation = 1
    supervisor._worker_instance = "dead-worker"
    supervisor._conn = _Connection()
    ws = _WebSocket()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, asyncio.Lock()

    await supervisor._watch_process(1)

    projection = store.get("s")
    assert projection is not None and projection.revision == before.revision + 1
    assert projection.state == "interrupted" and projection.is_processing is False
    assert supervisor._conn.closed is True
    assert len(ws.frames) == 1
    assert ws.frames[0]["metadata"]["runtime_state_revision"] == projection.revision
    assert ws.frames[0]["body"]["delta"]["is_processing"] is False
    assert store.reconcile_exited_owner("dead-worker") == []


@pytest.mark.asyncio
async def test_worker_exit_without_worker_owned_facts_fails_pending_and_leaves_admission_to_front(
    monkeypatch, tmp_path,
) -> None:
    """无事实强杀窗口：worker-owned 事实不存在时，退出清算只终结 dispatch
    future（Front 据此结算受理）；Supervisor 不代写 front-owned 事实、不推状态帧。"""
    from jiuwenswarm.server.runtime.session import lifecycle

    class _ExitedProcess:
        pid = 12346
        launch = "test-launch"
        stderr_path = ""
        returncode = 9

        async def wait(self, timeout: float) -> int:
            _ = timeout
            return self.returncode

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    store = SessionExecutionStateStore()
    admission_projection = store.accept_once("s", "r", "web", owner_boot=1.0)[0]
    assert admission_projection.is_processing is True

    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._process = _ExitedProcess()
    supervisor._owns_process = True
    supervisor._generation = 1
    supervisor._worker_instance = "dead-worker"
    supervisor._conn = _Connection()
    ws = _WebSocket()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, asyncio.Lock()
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    supervisor._pending["d1"] = future

    await supervisor._watch_process(1)
    # _supervise_sessions 的 EOF 块在 pump 返回后按此顺序执行：
    # 先 reconcile（这里 recovered=0），再 fail_pending。
    await supervisor._fail_pending("runtime worker closed")

    assert future.done()
    assert future.result() == {
        "ok": False, "delivered": False, "error": "runtime worker closed", "code": "WORKER_CLOSED",
    }
    assert ws.frames == [], "front-owned 受理不归 Supervisor 结算，不产生状态帧"
    projection = store.get("s")
    assert projection.is_processing is True, "受理保持 busy：由 Front dispatch finally 结算"
    assert store.reconcile_exited_owner("dead-worker") == []


@pytest.mark.asyncio
async def test_recovery_of_one_execution_does_not_settle_another(monkeypatch, tmp_path) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    store = SessionExecutionStateStore()
    store.apply(session_id="s", execution_id="dead", request_id="old",
                owner_instance="dead-worker", state="running", channel_id="web")
    store.apply(session_id="s", execution_id="live", request_id="new",
                owner_instance="live-worker", state="running", channel_id="web")
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws = _WebSocket()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, asyncio.Lock()

    await supervisor._reconcile_exited_worker("dead-worker")

    assert store.get("s").is_processing is True
    assert len(ws.frames) == 1
    assert ws.frames[0]["body"]["delta"]["event_type"] == "runtime.snapshot"
    assert ws.frames[0]["body"]["delta"]["is_processing"] is True


@pytest.mark.asyncio
async def test_owner_survival_scan_interrupts_dead_owner_and_pushes(monkeypatch, tmp_path) -> None:
    import os

    from jiuwenswarm.common.process_identity import read_process_identity
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    store = SessionExecutionStateStore()
    store.apply(session_id="s", execution_id="orphan", request_id="old",
                owner_instance="orphan-worker", state="running", channel_id="web",
                owner_pid=4194304, owner_identity=99999.0)
    store.apply(session_id="s", execution_id="resident", request_id="new",
                owner_instance="resident-worker", state="running",
                owner_pid=os.getpid(), owner_identity=read_process_identity(os.getpid()))
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._worker_instance = "resident-worker"
    ws = _WebSocket()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, asyncio.Lock()

    await supervisor._reconcile_owner_survival()

    assert store.get("s").is_processing is True
    facts = lifecycle.state("session", "s")["execution_state"]["executions"]
    assert facts["orphan"]["state"] == "interrupted"
    assert facts["resident"]["state"] == "running"
    assert len(ws.frames) == 1
    assert ws.frames[0]["body"]["delta"]["event_type"] == "runtime.snapshot"
    assert ws.frames[0]["metadata"]["runtime_state_revision"] == store.get("s").revision


@pytest.mark.asyncio
async def test_enterprise_recovery_does_not_broadcast_by_bare_session_id(monkeypatch, tmp_path) -> None:
    import jiuwenswarm.enterprise as enterprise
    from jiuwenswarm.common import paths
    from jiuwenswarm.enterprise.tenant import tenant_paths
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setattr(enterprise, "is_enterprise", lambda: True)
    monkeypatch.setattr(tenant_paths, "is_enterprise", lambda: True)
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path / "profile")
    store = SessionExecutionStateStore()
    with TenantContext.scoped("tenant-a"):
        store.apply(session_id="same-id", execution_id="e", request_id="r",
                    owner_instance="dead-worker", state="running", channel_id="web")
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws = _WebSocket()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, asyncio.Lock()

    await supervisor._reconcile_exited_worker("dead-worker")

    assert ws.frames == []
    with TenantContext.scoped("tenant-a"):
        assert store.get("same-id").state == "interrupted"


async def _until(predicate, *, timeout: float = 1.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


def _wire(request_id: str, sequence: int, *, generation: int = 1) -> dict:
    return {
        "kind": KIND_WIRE,
        "generation": generation,
        "request_id": request_id,
        "payload": {"request_id": request_id, "sequence": sequence},
    }


def _done(request_id: str) -> dict:
    return {
        "kind": KIND_REQUEST_DONE,
        "generation": 1,
        "request_id": request_id,
        "ok": True,
        "delivered": True,
    }


@asynccontextmanager
async def _running(supervisor: RuntimeSupervisor):
    conn = _Connection()
    supervisor._conn = conn
    supervisor._generation = supervisor._peer_generation = 1
    supervisor._last_rx = time.monotonic()
    pump = asyncio.create_task(supervisor._pump())
    try:
        yield conn, pump
    finally:
        supervisor._stopping = True
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await supervisor._cancel_side_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_at", ["lock", "send"])
async def test_blocked_gateway_keeps_reading_heartbeat_and_readiness(
    blocked_at,
) -> None:
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, forwarder=EventForwarder())
    ws = _WebSocket(blocked=blocked_at == "send")
    lock = asyncio.Lock()
    if blocked_at == "lock":
        await lock.acquire()
    supervisor._routes["r1"] = (ws, lock)
    async with _running(supervisor) as (conn, pump):
        await conn.messages.put(_wire("r1", 0))
        await conn.messages.put({"kind": KIND_HEARTBEAT})
        await conn.messages.put({"kind": KIND_READINESS, "state": "AGENT_READY"})
        await _until(lambda: conn.reads == 3)
        assert readiness.state is ReadinessState.AGENT_READY
        assert not conn.closed and not pump.done()
        assert ws.frames == []
        if blocked_at == "lock":
            lock.release()
        else:
            ws.release.set()
        await _until(lambda: len(ws.frames) == 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("server_push", [False, True])
async def test_buffered_replay_drains_without_failing_other_requests(server_push) -> None:
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws, lock = _WebSocket(), asyncio.Lock()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, lock
    if not server_push:
        supervisor._routes["replay"] = (ws, lock)
    supervisor._routes["other"] = (ws, lock)
    future = asyncio.get_running_loop().create_future()
    supervisor._pending["other"] = future
    async with _running(supervisor) as (conn, _pump):
        for sequence in range(600):
            message = _wire("replay", sequence)
            message["replayed"] = True
            if server_push:
                message["payload"]["metadata"] = {E2A_WIRE_SERVER_PUSH_KEY: True}
            conn.messages.put_nowait(message)
        conn.messages.put_nowait(_wire("other", 600))
        conn.messages.put_nowait(_done("other"))
        result = await asyncio.wait_for(future, 2)
        assert result["ok"] is True
        assert [frame["sequence"] for frame in ws.frames] == list(range(601))
        assert supervisor._restart_count == 0


@pytest.mark.asyncio
async def test_completion_waits_for_ordered_wire_delivery() -> None:
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws, lock = _WebSocket(blocked=True), asyncio.Lock()
    supervisor._routes["r1"] = (ws, lock)
    future = asyncio.get_running_loop().create_future()
    supervisor._pending["r1"] = future
    async with _running(supervisor) as (conn, _pump):
        for sequence in range(4):
            await conn.messages.put(_wire("r1", sequence))
        await conn.messages.put(_done("r1"))
        await conn.messages.put({"kind": KIND_HEARTBEAT})
        await _until(lambda: conn.reads == 6)
        assert not future.done()
        ws.release.set()
        result = await asyncio.wait_for(future, 1)
        assert result["ok"] is True
        assert [frame["sequence"] for frame in ws.frames] == list(range(4))


@pytest.mark.asyncio
async def test_send_timeout_fails_request_without_worker_restart(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr(module, "_FORWARD_TIMEOUT", 0.05, raising=False)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws = _WebSocket(blocked=True)
    supervisor._routes["r1"] = (ws, asyncio.Lock())
    future = asyncio.get_running_loop().create_future()
    supervisor._pending["r1"] = future
    async with _running(supervisor) as (conn, pump):
        await conn.messages.put(_wire("r1", 0))
        await conn.messages.put(_done("r1"))
        result = await asyncio.wait_for(future, 1)
        assert result["ok"] is False and result["delivered"] is False
        assert result["code"] == "GATEWAY_FORWARD_FAILED"
        assert "Gateway" in result["error"]
        assert "timed out" in caplog.text
        assert not conn.closed and not pump.done()
        assert supervisor._restart_count == 0


@pytest.mark.asyncio
async def test_queue_overflow_fails_request_and_keeps_reading(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr(module, "_FORWARD_QUEUE_SIZE", 2, raising=False)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws = _WebSocket(blocked=True)
    supervisor._routes["r1"] = (ws, asyncio.Lock())
    future = asyncio.get_running_loop().create_future()
    supervisor._pending["r1"] = future
    async with _running(supervisor) as (conn, pump):
        await conn.messages.put(_wire("r1", 0))
        await asyncio.wait_for(ws.started.wait(), 1)
        for sequence in range(1, 5):
            await conn.messages.put(_wire("r1", sequence))
        await conn.messages.put(_done("r1"))
        await conn.messages.put({"kind": KIND_HEARTBEAT})
        await _until(lambda: conn.reads == 7)
        result = await asyncio.wait_for(future, 1)
        assert result["ok"] is False
        assert "queue is full" in result["error"]
        assert "queue is full" in caplog.text
        assert supervisor._forward_queue.qsize() <= 2
        assert not conn.closed and not pump.done()
        ws.release.set()


@pytest.mark.asyncio
async def test_gateway_reconnect_does_not_reroute_queued_server_push() -> None:
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    old_ws, new_ws = _WebSocket(blocked=True), _WebSocket()
    old_lock = asyncio.Lock()
    supervisor._gateway_ws, supervisor._gateway_lock = old_ws, old_lock
    async with _running(supervisor) as (conn, _pump):
        for sequence in range(2):
            message = _wire("push", sequence)
            message["payload"]["metadata"] = {E2A_WIRE_SERVER_PUSH_KEY: True}
            await conn.messages.put(message)
        await asyncio.wait_for(old_ws.started.wait(), 1)
        await _until(lambda: conn.reads == 2)
        supervisor._gateway_ws, supervisor._gateway_lock = new_ws, asyncio.Lock()
        old_ws.release.set()
        await asyncio.sleep(0.05)
        assert new_ws.frames == []


@pytest.mark.asyncio
async def test_generation_change_cancels_queued_output() -> None:
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws = _WebSocket(blocked=True)
    supervisor._routes["r1"] = (ws, asyncio.Lock())
    async with _running(supervisor) as (conn, _pump):
        await conn.messages.put(_wire("r1", 0, generation=0))
        await conn.messages.put(_wire("r1", 1))
        await conn.messages.put(_wire("r1", 2))
        await asyncio.wait_for(ws.started.wait(), 1)
        await _until(lambda: conn.reads == 3)
        supervisor._generation = 2
        ws.release.set()
        await asyncio.sleep(0.05)
        assert all(frame["sequence"] == 1 for frame in ws.frames)


@pytest.mark.asyncio
async def test_watchdog_still_closes_a_silent_worker(monkeypatch, caplog) -> None:
    monkeypatch.setattr(module, "_WATCHDOG_INTERVAL", 0.01, raising=False)
    monkeypatch.setattr(module, "_HEARTBEAT_TIMEOUT", 0.03)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    async with _running(supervisor) as (conn, _pump):
        from unittest.mock import AsyncMock
        from jiuwenswarm.server.ipc.stream import HeartbeatProbeResult

        monkeypatch.setattr(conn, "probe_heartbeat", AsyncMock(
            return_value=HeartbeatProbeResult("read_timeout"),
        ), raising=False)
        await asyncio.wait_for(supervisor._watchdog(1), 0.5)
        assert conn.closed
        assert "heartbeat timed out" in caplog.text


@pytest.mark.asyncio
async def test_cancelled_pump_does_not_leave_a_gateway_writer() -> None:
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws = _WebSocket(blocked=True)
    supervisor._routes["r1"] = (ws, asyncio.Lock())
    async with _running(supervisor) as (conn, _pump):
        await conn.messages.put(_wire("r1", 0))
        await asyncio.wait_for(ws.started.wait(), 1)
    assert supervisor._forward_queue is None
    assert not any(
        task.get_name() == "runtime-gateway-forward" and not task.done()
        for task in asyncio.all_tasks()
    )


@pytest.mark.asyncio
async def test_done_queue_overflow_cannot_report_success(monkeypatch) -> None:
    monkeypatch.setattr(module, "_FORWARD_QUEUE_SIZE", 1)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    ws = _WebSocket(blocked=True)
    supervisor._routes["r1"] = (ws, asyncio.Lock())
    future = asyncio.get_running_loop().create_future()
    supervisor._pending["r1"] = future
    async with _running(supervisor) as (conn, _pump):
        await conn.messages.put(_wire("r1", 0))
        await asyncio.wait_for(ws.started.wait(), 1)
        await conn.messages.put(_wire("r1", 1))
        await conn.messages.put(_done("r1"))
        result = await asyncio.wait_for(future, 1)
        assert result["ok"] is False
        assert result["code"] == "GATEWAY_FORWARD_FAILED"


def _retained_done(dispatch_id="r1", *, generation=1, instance="resident-instance"):
    return {**_done(dispatch_id), "dispatch_id": dispatch_id, "generation": generation,
            "completion_ack_required": True, "worker_instance": instance}


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_at", ["done", "wire", "timeout", "exception", "no_waiter"])
async def test_failed_completion_reclaimed_while_gateway_remains_blocked(monkeypatch, failed_at):
    monkeypatch.setattr(module, "_FORWARD_QUEUE_SIZE", 1)
    monkeypatch.setattr(module, "_COMPLETION_ACK_RETRY_INTERVAL", .02, raising=False)
    if failed_at == "timeout":
        monkeypatch.setattr(module, "_FORWARD_TIMEOUT", .03)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._worker_instance = "resident-instance"
    blocked = _WebSocket(blocked=True)
    supervisor._routes["blocker"] = (blocked, asyncio.Lock())
    future = asyncio.get_running_loop().create_future()
    if failed_at != "no_waiter":
        supervisor._pending["r1"] = future
    supervisor._routes["r1"] = (blocked, asyncio.Lock())
    async with _running(supervisor) as (conn, pump):
        if failed_at in {"timeout", "exception"}:
            failing = _WebSocket(blocked=True)
            if failed_at == "exception":
                async def fail_send(_raw):
                    raise ConnectionError("injected Gateway send failure")
                failing.send = fail_send
            supervisor._routes["r1"] = (failing, asyncio.Lock())
            await conn.messages.put(_wire("r1", 0))
            await asyncio.wait_for(future, 1)
            # A different route now blocks the writer indefinitely.
        await conn.messages.put(_wire("blocker", 0))
        await asyncio.wait_for(blocked.started.wait(), 1)
        if failed_at in {"done", "wire"}:
            await conn.messages.put(_wire("blocker", 1))
            await _until(lambda: supervisor._forward_queue.full())
        if failed_at == "wire":
            await conn.messages.put(_wire("r1", 1))
            await asyncio.wait_for(future, 1)
        await conn.messages.put(_retained_done())
        await _until(lambda: any(frame.get("kind") == KIND_REQUEST_DONE_ACK for frame in conn.frames))
        if failed_at != "no_waiter":
            assert future.result()["ok"] is False
            assert future.result()["code"] == "GATEWAY_FORWARD_FAILED"
        assert not blocked.release.is_set()
        assert not conn.closed and not pump.done()
        # Lose the first reply: retry on this same healthy IPC session.
        await _until(lambda: len(conn.frames) >= 2)
        assert all(frame == {"kind": KIND_REQUEST_DONE_ACK, "dispatch_id": "r1",
                            "generation": 1, "worker_instance": "resident-instance"}
                   for frame in conn.frames)
        sender = supervisor._completion_ack_task
        if failed_at == "done":
            for _ in range(600):
                await supervisor._handle(_retained_done())
            assert supervisor._completion_acks == {"r1": "resident-instance"}
        assert sum(task is sender for task in supervisor._side_tasks) == 1
        await conn.messages.put({**conn.frames[-1], "acknowledged": True})
        await _until(lambda: not supervisor._completion_acks)
        assert supervisor._completion_ack_task is sender
        assert not conn.closed and not pump.done()
    assert sender.done()
    assert not supervisor._side_tasks


@pytest.mark.asyncio
async def test_failed_completion_capacity_wait_does_not_block_receive_pump(monkeypatch):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._worker_instance = "resident-instance"
    supervisor._forward_queue = asyncio.Queue(maxsize=1)
    async with _running(supervisor) as (conn, pump):
        conn.send_release.clear()
        await conn.messages.put(_retained_done())
        await conn.messages.put({"kind": KIND_READINESS, "state": "AGENT_READY"})
        await _until(lambda: conn.reads == 2)
        assert supervisor._readiness.state is ReadinessState.AGENT_READY
        assert not conn.frames and not pump.done()
        conn.send_release.set()
        await _until(lambda: len(conn.frames) == 1)
        assert conn.frames[0]["kind"] == KIND_REQUEST_DONE_ACK


@pytest.mark.asyncio
@pytest.mark.parametrize("generation,instance", [(0, "resident-instance"), (True, "resident-instance"),
                                               (1, "replacement-instance"), (1, "")])
async def test_abandoned_completion_requires_current_generation_and_instance(generation, instance):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._worker_instance = "resident-instance"
    async with _running(supervisor) as (conn, _pump):
        await conn.messages.put(_retained_done(generation=generation, instance=instance))
        await _until(lambda: conn.reads == 1)
        await asyncio.sleep(.02)
        assert not supervisor._completion_acks and not conn.frames


@pytest.mark.asyncio
async def test_retained_completion_receipt_waits_for_successful_ordered_delivery():
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._worker_instance = "resident-instance"
    gateway = _WebSocket(blocked=True)
    supervisor._routes["r1"] = (gateway, asyncio.Lock())
    future = asyncio.get_running_loop().create_future()
    supervisor._pending["r1"] = future
    async with _running(supervisor) as (conn, _pump):
        await conn.messages.put(_wire("r1", 0))
        await conn.messages.put(_retained_done())
        await _until(lambda: conn.reads == 2)
        assert not future.done() and not conn.frames and not supervisor._completion_acks
        gateway.release.set()
        assert (await asyncio.wait_for(future, 1))["ok"] is True
        await _until(lambda: len(conn.frames) == 1)
        assert gateway.frames[0]["sequence"] == 0
        assert conn.frames[0]["kind"] == KIND_REQUEST_DONE_ACK


@pytest.mark.asyncio
@pytest.mark.parametrize("same_worker", [False, True])
async def test_failed_completion_sender_retires_with_connection(same_worker):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._worker_instance = "resident-instance"
    async with _running(supervisor) as (original, _pump):
        await original.messages.put(_retained_done())
        await _until(lambda: bool(original.frames))
        sender = supervisor._completion_ack_task
        await supervisor._cancel_side_tasks()
        assert sender.done()
        restored = _Connection()
        supervisor._conn = restored
        supervisor._generation = supervisor._peer_generation = 2
        if not same_worker:
            supervisor._worker_instance = "replacement-instance"
        supervisor._start_completion_ack_sender()
        await asyncio.sleep(.02)
        if same_worker:
            assert restored.frames == [{"kind": KIND_REQUEST_DONE_ACK, "dispatch_id": "r1",
                                        "generation": 2, "worker_instance": "resident-instance"}]
            await supervisor._handle({**restored.frames[0], "generation": 1, "acknowledged": True})
            assert supervisor._completion_acks
            await supervisor._handle({**restored.frames[0], "acknowledged": True})
        assert not supervisor._completion_acks
        assert same_worker or not restored.frames
        assert len(original.frames) == 1


@pytest.mark.asyncio
@pytest.mark.slow
async def test_real_worker_and_websocket_survive_gateway_stall(monkeypatch) -> None:
    """Use a subprocess and OS IPC, with production heartbeat/watchdog timing.

    Only the forwarding budget is lengthened so an undelivered request stays
    pending beyond the 30-second Worker timeout. The Worker is the protocol
    stub; this validates transport and lifecycle without a model dependency.
    """
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    monkeypatch.setattr(module, "_FORWARD_TIMEOUT", 45.0)
    readiness = Readiness()
    supervisor = RuntimeSupervisor(
        readiness,
        forwarder=EventForwarder(),
        socket_path=f"/tmp/jw-hb-{os.getpid()}-{uuid.uuid4().hex[:8]}.sock",
        stub=True,
        max_restarts=0,
    )
    attached = asyncio.Event()
    gateway: dict = {}

    async def handler(ws):
        lock = asyncio.Lock()
        gateway.update(ws=ws, lock=lock)
        supervisor.attach_gateway_connection(ws, lock)
        attached.set()
        try:
            await ws.wait_closed()
        finally:
            await supervisor.on_gateway_disconnect(ws, "acceptance")

    def request() -> AgentRequest:
        return AgentRequest(
            request_id=uuid.uuid4().hex,
            channel_id="web",
            session_id="heartbeat-acceptance",
            req_method=ReqMethod.CHAT_SEND,
            params={"query": "transport acceptance"},
        )

    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 10)
        assert await readiness.wait_agent_ready(5)
        pid = supervisor.worker_pid
        process = supervisor._process
        assert pid != os.getpid() and process is not None
        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}") as client:
                await asyncio.wait_for(attached.wait(), 2)
                lock = gateway["lock"]
                await lock.acquire()
                pending = asyncio.create_task(
                    supervisor.dispatch_parsed_request(gateway["ws"], request(), lock)
                )
                started = time.monotonic()
                try:
                    await asyncio.sleep(36)
                    assert not pending.done()
                    assert supervisor._last_rx > started + 25
                    assert supervisor.worker_pid == pid and process.returncode is None
                    assert supervisor._restart_count == 0
                    assert readiness.state is ReadinessState.AGENT_READY
                finally:
                    lock.release()
                await asyncio.wait_for(pending, 5)
                wire = json.loads(await asyncio.wait_for(receive_business_frame(client), 5))
                assert wire["echo"] == "chat.send"
                assert wire["session_id"] == "heartbeat-acceptance"
            attached.clear()
            async with connect(f"ws://127.0.0.1:{port}") as client:
                await asyncio.wait_for(attached.wait(), 2)
                await asyncio.wait_for(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"], request(), gateway["lock"]
                    ),
                    5,
                )
                assert (
                    json.loads(await asyncio.wait_for(receive_business_frame(client), 5))["echo"]
                    == "chat.send"
                )
                assert supervisor.worker_pid == pid and supervisor._restart_count == 0
        print(
            f"REAL_TRANSPORT_ACCEPTANCE pid={pid} stall_seconds=36 "
            "heartbeat_timeout=30 ordered_delivery=ok reconnect=ok restarts=0"
        )
    finally:
        await supervisor.stop(terminate_worker=True)

@pytest.mark.asyncio
async def test_ready_reconnect_invalidates_models_once_per_gateway_and_generation() -> None:
    from unittest.mock import AsyncMock

    from e2a.wire_codec import parse_agent_server_wire_chunk

    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, forwarder=EventForwarder())
    ws = _WebSocket()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, asyncio.Lock()
    supervisor._conn = supervisor._validated_conn = _Connection()
    supervisor._conn.send = AsyncMock()
    supervisor._generation = 1
    readiness.mark_runtime_warming()
    await supervisor._handle({"kind": KIND_READINESS, "state": "RUNTIME_WARMING"})
    await asyncio.sleep(0)
    assert not ws.frames

    await supervisor._handle({"kind": KIND_READINESS, "state": "AGENT_READY"})
    await _until(lambda: len(ws.frames) == 1)
    await supervisor._handle({"kind": KIND_READINESS, "state": "DEGRADED", "agent_ready": True})
    await asyncio.sleep(0)
    assert len(ws.frames) == 1

    readiness.mark_runtime_warming()
    supervisor._generation = 2
    await supervisor._handle({"kind": KIND_READINESS, "state": "DEGRADED", "agent_ready": True})
    await _until(lambda: len(ws.frames) == 2)
    for wire in ws.frames:
        assert wire["metadata"][E2A_WIRE_SERVER_PUSH_KEY] is True
        assert parse_agent_server_wire_chunk(wire).payload["event_type"] == "models.updated"

    replacement = _WebSocket()
    supervisor.attach_gateway_connection(replacement, asyncio.Lock())
    await _until(lambda: len(replacement.frames) == 1)


@pytest.mark.asyncio
async def test_ready_model_push_retries_after_gateway_send_timeout(monkeypatch) -> None:
    monkeypatch.setattr(module, "_FORWARD_TIMEOUT", 0.02)
    monkeypatch.setattr(module, "_MODELS_READY_RETRY_INITIAL", 0.01)
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, forwarder=EventForwarder())
    ws, lock = _WebSocket(), asyncio.Lock()
    supervisor._gateway_ws, supervisor._gateway_lock = ws, lock
    supervisor._conn = supervisor._validated_conn = _Connection()
    supervisor._generation = 1
    await lock.acquire()
    try:
        await supervisor._handle({"kind": KIND_READINESS, "state": "AGENT_READY"})
        await _until(lambda: supervisor._models_ready_notification is not None)
        await asyncio.sleep(0.05)
        assert not ws.frames
        lock.release()
        # No new readiness/attach message arrives after the Gateway becomes writable.
        await _until(lambda: len(ws.frames) == 1)
        await asyncio.sleep(0.05)
        assert len(ws.frames) == 1
    finally:
        if lock.locked():
            lock.release()
        await supervisor._cancel_side_tasks()
