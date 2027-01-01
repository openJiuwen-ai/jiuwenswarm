# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise IPC under real OS backpressure and executor saturation."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.unit_tests.agentserver.fixtures.front_process import receive_business_frame

from jiuwenswarm.server.ipc.client import connect
from jiuwenswarm.server.ipc.protocol import KIND_HEARTBEAT
from jiuwenswarm.server.ipc.server import IpcServer
from jiuwenswarm.server.ipc.stream import PipeConnection
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState
from jiuwenswarm.server.supervisor import runtime_supervisor as supervisor_module
from jiuwenswarm.server.supervisor import worker_process as process_module
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor


@asynccontextmanager
async def _pair():
    server = IpcServer(f"/tmp/jw-pressure-{os.getpid()}-{uuid.uuid4().hex[:8]}.sock")
    await server.start()
    client = peer = None
    try:
        client = await connect(server.path)
        peer = await asyncio.wait_for(server.accept(), 2)
        yield client, peer, server
    finally:
        if client is not None:
            await client.close()
        if peer is not None:
            await peer.close()
        await server.close()


@asynccontextmanager
async def _saturated_default_pool():
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-saturated")
    loop.set_default_executor(pool)
    release = threading.Event()
    started = [threading.Event(), threading.Event()]

    def block(event):
        event.set()
        release.wait(120)

    blockers = [loop.run_in_executor(None, block, event) for event in started]
    try:
        async with asyncio.timeout(2):
            while not all(event.is_set() for event in started):
                await asyncio.sleep(0.005)
        yield blockers
    finally:
        release.set()
        await asyncio.gather(*blockers)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_first_close", [False, True])
async def test_pipe_close_waits_for_native_poll_completion(cancel_first_close: bool) -> None:
    """Keep an in-flight native read alive until its owner has collected it."""
    entered = threading.Event()
    release = threading.Event()
    in_flight = threading.Event()
    closed = threading.Event()
    closed_while_reading = []

    class NativePipe:
        def poll(self, _timeout):
            in_flight.set()
            entered.set()
            try:
                assert release.wait(2)
                return False
            finally:
                in_flight.clear()

        def close(self):
            closed_while_reading.append(in_flight.is_set())
            closed.set()

    connection = PipeConnection(NativePipe())
    read = asyncio.create_task(connection.recv())
    first_close = None
    try:
        async with asyncio.timeout(1):
            while not entered.is_set():
                await asyncio.sleep(0.005)
        first_close = asyncio.create_task(connection.close())
        await asyncio.sleep(0.02)
        assert not first_close.done()
        assert not closed.is_set()
        if cancel_first_close:
            first_close.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first_close
        release.set()
        await asyncio.wait_for(connection.close(), 1)
        assert closed.is_set()
        assert closed_while_reading == [False]
        with pytest.raises(ConnectionError):
            await read
    finally:
        release.set()
        await connection.close()
        await asyncio.gather(read, *([first_close] if first_close is not None else []), return_exceptions=True)


@pytest.mark.asyncio
async def test_listener_close_preserves_accepted_connection_for_shutdown_ack() -> None:
    async with _pair() as (client, peer, server):
        await asyncio.wait_for(server.stop_accepting(), 1)
        await peer.send({"kind": "shutdown.done", "ok": True})
        assert await asyncio.wait_for(client.recv(), 1) == {
            "kind": "shutdown.done", "ok": True,
        }
        await peer.close()
        await client.close()
        await asyncio.wait_for(server.close(), 1)


@pytest.mark.asyncio
async def test_closed_listener_does_not_unlink_a_replacement_endpoint() -> None:
    async with _pair() as (client, peer, server):
        await peer.close()
        await client.close()
        await server.close()
        replacement = Path(server.path)
        replacement.write_text("replacement owner", encoding="utf-8")
        try:
            await server.close()
            assert replacement.read_text(encoding="utf-8") == "replacement owner"
        finally:
            replacement.unlink(missing_ok=True)


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Unix endpoint ownership across concurrent close")
async def test_concurrent_listener_close_does_not_unlink_a_new_owner(monkeypatch) -> None:
    async with _pair() as (client, peer, server):
        await peer.close()
        await client.close()
        waiting = threading.Event()
        releases = [threading.Event(), threading.Event()]
        entered = 0
        wait_closed = server._unix.wait_closed

        async def controlled_wait_closed():
            nonlocal entered
            index = entered
            entered += 1
            if entered == 2:
                waiting.set()
            await wait_closed()
            while not releases[index].is_set():
                await asyncio.sleep(0.005)

        monkeypatch.setattr(server._unix, "wait_closed", controlled_wait_closed)
        first = asyncio.create_task(server.close())
        second = asyncio.create_task(server.close())
        replacement = IpcServer(server.path)
        try:
            assert await asyncio.to_thread(waiting.wait, 1)
            releases[0].set()
            await asyncio.wait_for(first, 1)
            await replacement.start()
            releases[1].set()
            await asyncio.wait_for(second, 1)
            assert Path(replacement.path).exists()
        finally:
            for release in releases:
                release.set()
            await asyncio.gather(first, second, return_exceptions=True)
            await replacement.close()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Unix listener cancellation and queued stream cleanup")
async def test_cancelled_listener_stop_can_resume_draining_connections() -> None:
    async with _pair() as (client, peer, server):
        await peer.close()
        await client.close()
        closing = threading.Event()
        drained = threading.Event()

        async def blocked_close():
            closing.set()
            await asyncio.Event().wait()

        async def remaining_close():
            drained.set()

        from jiuwenswarm.server.ipc.io_loop import ipc_io

        await ipc_io(server._queue.put)(SimpleNamespace(close=blocked_close))
        await ipc_io(server._queue.put)(SimpleNamespace(close=remaining_close))
        stopping = asyncio.create_task(server.stop_accepting())
        try:
            assert await asyncio.to_thread(closing.wait, 1)
            stopping.cancel()
            with pytest.raises(asyncio.CancelledError):
                await stopping
            assert not server._unix.is_serving()
            await asyncio.wait_for(server.close(), 1)
            assert drained.is_set()
        finally:
            stopping.cancel()
            await asyncio.gather(stopping, return_exceptions=True)
            if server._unix is not None:
                await server.stop_accepting()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows named-pipe executor isolation")
async def test_named_pipe_heartbeat_survives_default_pool_saturation() -> None:
    async with _pair() as (client, peer, _server):
        async with _saturated_default_pool():

            async def exchange():
                await client.send({"kind": KIND_HEARTBEAT})
                assert (await peer.recv())["kind"] == KIND_HEARTBEAT
                await peer.send({"kind": KIND_HEARTBEAT})
                return await client.recv()

            assert (await asyncio.wait_for(exchange(), 0.5))["kind"] == KIND_HEARTBEAT


@pytest.mark.asyncio
async def test_blocked_business_write_does_not_block_receiving_heartbeat() -> None:
    async with _pair() as (client, peer, _server):
        blocked = asyncio.create_task(client.send({"payload": "x" * (4 * 1024 * 1024)}))
        try:
            await asyncio.sleep(0.05)
            assert not blocked.done(), (
                "OS write should be blocked until its peer drains"
            )
            await peer.send({"kind": KIND_HEARTBEAT})
            assert (await asyncio.wait_for(client.recv(), 1))["kind"] == KIND_HEARTBEAT
            assert not blocked.done()
            frame = await asyncio.wait_for(peer.recv(), 3)
            assert len(frame["payload"]) == 4 * 1024 * 1024
            await asyncio.wait_for(blocked, 3)
        finally:
            blocked.cancel()
            await asyncio.gather(blocked, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows named-pipe executor isolation")
async def test_connect_and_close_work_while_default_pool_is_saturated() -> None:
    async with _saturated_default_pool():

        async def connect_and_close():
            async with _pair() as (client, peer, _server):
                waiting = asyncio.create_task(client.recv())
                await asyncio.sleep(0.03)
                await client.close()
                with pytest.raises(ConnectionError):
                    await waiting
                await peer.close()

        await asyncio.wait_for(connect_and_close(), 1)


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows native write cancellation")
async def test_cancelled_native_write_closes_pipe_before_reuse() -> None:
    async with _pair() as (client, peer, _server):
        write = asyncio.create_task(client.send({"payload": "x" * (4 * 1024 * 1024)}))
        await asyncio.sleep(0.05)
        assert not write.done()
        write.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(write, 1)
        with pytest.raises(ConnectionError):
            await client.send({"kind": KIND_HEARTBEAT})
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(peer.recv(), 1)


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="Windows pipe-owned executor cleanup")
async def test_peer_disconnect_releases_pipe_io_threads_without_gc() -> None:
    async with _pair() as (client, peer, _server):
        read = asyncio.create_task(client.recv())
        await asyncio.sleep(0.03)
        await peer.close()
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(read, 1)
        assert client._closed
        # Keep client referenced: cleanup must not depend on garbage collection.
        threads = list(client._reader_pool._threads) + list(
            client._writer_pool._threads
        )
        async with asyncio.timeout(1):
            while any(thread.is_alive() for thread in threads):
                await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_competing_business_writes_preserve_frames_and_heartbeats() -> None:
    async with _pair() as (client, peer, _server):

        async def receive():
            frames = []
            for _ in range(20):
                frame = await peer.recv()
                frames.append(frame["sequence"])
                assert len(frame["payload"]) == 256 * 1024
                await peer.send({"kind": KIND_HEARTBEAT})
            return frames

        async def receive_heartbeats():
            for _ in range(20):
                assert (await client.recv())["kind"] == KIND_HEARTBEAT

        async with asyncio.timeout(5):
            receiver = asyncio.create_task(receive())
            heartbeats = asyncio.create_task(receive_heartbeats())
            await asyncio.gather(
                *[
                    client.send({"sequence": sequence, "payload": "x" * (256 * 1024)})
                    for sequence in range(20)
                ]
            )
            assert await receiver == list(range(20))
            await heartbeats
        assert client.diagnostics()["last_tx_age"] is not None
        assert client.diagnostics()["last_rx_age"] is not None


@pytest.fixture(autouse=True)
def _capture_logs(caplog):
    # Attaching the handler alone is not enough: with the default WARNING
    # level the INFO transitions this file asserts on never reach the
    # handler, and the assertions silently depend on ambient config
    # (atomgit 200225669). Pin the level for the loggers under test.
    loggers = [supervisor_module.logger, process_module.logger]
    for logger in loggers:
        caplog.set_level(logging.INFO, logger=logger.name)
        logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeHandler(caplog.handler)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["resident", "front_loopback"])
@pytest.mark.parametrize("exit_code", [0, 1])
async def test_worker_process_inherits_stdout_and_persists_stderr(
    tmp_path, monkeypatch, capfd, caplog, transport, exit_code,
):
    """Keep the pre-diagnostics output routing without relabeling INFO records."""
    script = (
        "import logging, sys\n"
        "sys.stdin.buffer.read()\n"
        "logging.basicConfig(level=logging.INFO)\n"
        "print('stdout diagnostic', flush=True)\n"
        "logging.getLogger('common').info('Registered parser TxtMdParser for .markdown')\n"
    )
    if exit_code:
        script += "raise RuntimeError('worker stderr regression probe')\n"
    monkeypatch.setattr(
        process_module,
        "build_worker_command",
        lambda *args, **kwargs: [sys.executable, "-c", script],
    )
    listener = (
        process_module.FrontLoopbackListener()
        if transport == "front_loopback" else None
    )
    process = process_module.WorkerProcess(
        str(tmp_path / "worker.pipe"),
        host="127.0.0.1",
        port=18092,
        ipc_listener=listener,
    )
    try:
        await process.spawn()
        if listener is not None:
            payload = listener.launch_payload()
            assert payload["transport"] == "front_loopback" and payload["port"] > 0
        assert await process.wait(timeout=5) == exit_code
        captured = capfd.readouterr()
        assert "stdout diagnostic" in captured.out
        stderr = process.stderr_path.read_text(encoding="utf-8")
        assert "INFO:common:Registered parser TxtMdParser for .markdown" in stderr
        if exit_code:
            assert "Traceback (most recent call last):" in stderr
            assert "RuntimeError: worker stderr regression probe" in stderr
        assert not list(process.stderr_path.parent.glob("*.stdout.log"))
        assert not any(
            record.getMessage().startswith(("[Worker stdout pid=", "[Worker stderr pid="))
            for record in caplog.records
        )
    finally:
        await process.stop()
        if listener is not None:
            await listener.close()


def _assert_no_worker_fault_dump(worker_pid: int) -> Path:
    from jiuwenswarm.common.paths import get_worker_logs_dir

    matches = list(get_worker_logs_dir().glob(f"worker-{worker_pid}-*.fault.log"))
    assert len(matches) == 1, "The fault-injection Worker must own exactly one native stack file"
    assert matches[0].stat().st_size == 0, "A stall must leave the fatal-error log empty"
    return matches[0]


@asynccontextmanager
async def _worker(mode, tmp_path, monkeypatch, *, max_restarts=0):
    fixture = Path(__file__).parent / "fixtures" / "diagnostic_worker.py"
    root = Path(__file__).resolve().parents[3]
    bootstrap = tmp_path / "diagnostic-bootstrap"
    bootstrap.mkdir()
    (bootstrap / "sitecustomize.py").write_text(
        "import os, sys\n"
        "if 'jiuwenswarm.server.worker.main' in getattr(sys, 'orig_argv', []):\n"
        "    from diagnostic_worker import configure\n"
        "    configure(os.environ['JIUWENSWARM_DIAGNOSTIC_WORKER_MODE'])\n",
        encoding="utf-8",
    )
    python_paths = [str(bootstrap), str(fixture.parent), str(root)]
    if os.environ.get("PYTHONPATH"):
        python_paths.append(os.environ["PYTHONPATH"])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(python_paths))
    monkeypatch.setenv("JIUWENSWARM_DIAGNOSTIC_WORKER_MODE", mode)
    endpoint = (
        str(tmp_path / "worker.pipe")
        if os.name == "nt"
        else f"/tmp/jw-diag-{uuid.uuid4().hex[:8]}.sock"
    )
    supervisor = RuntimeSupervisor(
        Readiness(),
        forwarder=EventForwarder(),
        socket_path=endpoint,
        max_restarts=max_restarts,
    )
    process = None
    try:
        # A real Worker spawns a fresh interpreter; loaded CI runners regularly
        # exceed 10s before the IPC pipe answers, so keep a comfortable window.
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 30)
        process = supervisor._process
        assert process is not None and supervisor.worker_pid != os.getpid()
        assert await supervisor._readiness.wait_agent_ready(
            30 if mode == "slow-shell" else 15
        )
        yield supervisor, process
    finally:
        try:
            await asyncio.wait_for(supervisor.stop(terminate_worker=True), 35)
        finally:
            if process is not None:
                # The Windows launch wrapper can outlive the reattached Worker
                # briefly while propagating the real exit code.
                if await process.wait(timeout=1.0) is None:
                    await process.stop()
                assert process.returncode is not None, (
                    "Owned fault-injection child must be reaped"
                )


@asynccontextmanager
async def _gateway(supervisor, *, send_buffer=None):
    from websockets.asyncio.server import serve

    attached = asyncio.Event()
    gateway = {}

    async def handler(ws):
        if send_buffer is not None:
            ws.transport.get_extra_info("socket").setsockopt(
                socket.SOL_SOCKET, socket.SO_SNDBUF, send_buffer
            )
        lock = asyncio.Lock()
        gateway.update(ws=ws, lock=lock)
        supervisor.attach_gateway_connection(ws, lock)
        attached.set()
        try:
            await ws.wait_closed()
        finally:
            await supervisor.on_gateway_disconnect(ws, "fault-injection")

    options = (
        {"compression": None, "write_limit": send_buffer}
        if send_buffer is not None
        else {}
    )
    async with serve(handler, "127.0.0.1", 0, **options) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}", gateway, attached


def _request(frames=64, size=8192):
    return AgentRequest(
        request_id=uuid.uuid4().hex,
        channel_id="web",
        session_id="ipc-pressure",
        req_method=ReqMethod.CHAT_SEND,
        params={"frames": frames, "bytes": size},
    )


async def _traffic(supervisor, gateway, client, frames):
    async def receive():
        sequence = []
        while True:
            wire = json.loads(await receive_business_frame(client))
            if wire.get("phase") == "final":
                return sequence
            assert wire.get("response_kind") != "e2a.error", wire
            sequence.append(wire["sequence"])

    request = _request(frames)
    request.params["freeze"] = False
    received, _ = await asyncio.wait_for(
        asyncio.gather(
            receive(),
            supervisor.dispatch_parsed_request(gateway["ws"], request, gateway["lock"]),
        ),
        10,
    )
    assert received == list(range(frames))


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.parametrize("method", [
    "project.list", "project.get_cron_sessions", "session.list", "session.get_metadata",
])
async def test_slow_front_query_keeps_real_worker_stream_consuming(tmp_path, monkeypatch, method):
    import psutil
    from websockets.asyncio.client import connect

    from jiuwenswarm.server.control.repositories import project_repository, session_repository
    from jiuwenswarm.server.front.admission import ExecutionAdmission
    from jiuwenswarm.server.front.router import MethodRouter

    started = threading.Event()
    release = threading.Event()

    def slow_project(*_args):
        started.set()
        release.wait(20)
        return {"projects": [], "sessions": [], "total": 0}, None, None

    def slow_sessions(limit=20, offset=0, channel_id=None):
        started.set()
        release.wait(20)
        return [], 0

    def slow_metadata(*_args, **_kwargs):
        started.set()
        release.wait(20)
        return {"session_id": "ipc-pressure"}

    monkeypatch.setattr(project_repository, "load_project_list", slow_project)
    monkeypatch.setattr(project_repository, "load_project_cron_sessions", slow_project)
    monkeypatch.setattr(session_repository, "get_all_sessions_metadata", slow_sessions)
    monkeypatch.setattr(session_repository, "get_session_metadata", slow_metadata)
    async with _worker("normal", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        created = psutil.Process(pid).create_time()
        router = MethodRouter(supervisor._readiness, ExecutionAdmission(supervisor._readiness))

        class QuerySocket:
            async def send(self, _value):
                pass

        request = AgentRequest(request_id="slow-list", channel_id="web",
            req_method=ReqMethod(method), session_id="ipc-pressure",
            params={"project_id": "default", "session_id": "ipc-pressure"})
        query = None
        async with _gateway(supervisor) as (url, gateway, attached):
            async with connect(url, max_size=None) as client:
                await asyncio.wait_for(attached.wait(), 2)
                traffic = asyncio.create_task(_traffic(supervisor, gateway, client, 320))
                try:
                    await asyncio.sleep(0.05)
                    query = asyncio.create_task(router.dispatch(QuerySocket(), request, asyncio.Lock()))
                    async with asyncio.timeout(2):
                        while not started.is_set():
                            await asyncio.sleep(0.005)
                    assert not query.done(), "The Front query blocked its own event loop"
                    await traffic
                    assert not query.done(), "Streaming must finish while the query is still pending"
                    assert supervisor.worker_pid == pid
                    assert psutil.Process(pid).create_time() == created
                    assert supervisor._restart_count == 0
                    assert not supervisor._fatal
                finally:
                    release.set()
                    traffic.cancel()
                    await asyncio.gather(traffic, return_exceptions=True)
                    if query is not None:
                        await query
    assert process.returncode == 0
    (tmp_path / "acceptance.json").write_text(json.dumps({
        "method": method, "worker_pid": pid, "worker_created": created,
        "same_worker": True, "ordered_frames_while_query_pending": 320,
        "worker_restarts": 0, "worker_exit_code": process.returncode,
    }, indent=2), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="inject a raw Windows pipe frame")
async def test_real_worker_reconnects_after_invalid_frame(tmp_path, monkeypatch):
    from websockets.asyncio.client import connect as ws_connect
    from jiuwenswarm.server.ipc.protocol import HEADER

    async with _worker("pool-pressure", tmp_path, monkeypatch, max_restarts=1) as (supervisor, process):
        pid = supervisor.worker_pid
        original_conn = supervisor._conn
        # Bypass the sender's encoder to reproduce a malformed peer on the OS
        # transport. The Worker must retire this connection and keep Runtime.
        await asyncio.to_thread(original_conn._conn.send_bytes, HEADER.pack(1) + b"[")
        async with asyncio.timeout(10):
            while supervisor._conn is original_conn or supervisor._conn is None:
                await asyncio.sleep(0.01)
            assert await supervisor._readiness.wait_agent_ready(5)
        assert supervisor.worker_pid == pid and process.returncode is None
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                await _traffic(supervisor, gateway, client, 20)
        (tmp_path / "acceptance.json").write_text(json.dumps({
            "case": "malformed_frame_reconnect", "pid": pid, "same_pid": True,
            "ordered_frames_after_reconnect": 20, "stderr": str(process.stderr_path),
        }, indent=2), encoding="utf-8")
    assert process.returncode == 0


@pytest.mark.asyncio
@pytest.mark.slow
async def test_real_worker_survives_large_log_regex(tmp_path, monkeypatch, caplog):
    from websockets.asyncio.client import connect as ws_connect

    async with _worker("regex-logging", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                dispatch = asyncio.create_task(supervisor.dispatch_parsed_request(
                    gateway["ws"], _request(1), gateway["lock"],
                ))
                first = json.loads(await asyncio.wait_for(receive_business_frame(client), 5))
                assert first["phase"] == "regex_starting"
                final = json.loads(await asyncio.wait_for(receive_business_frame(client), 5))
                await asyncio.wait_for(dispatch, 2)
                assert final["phase"] == "final" and final["log_seconds"] < 2
                assert supervisor.worker_pid == pid and supervisor._restart_count == 0
                assert process.returncode is None
        assert "heartbeat timed out" not in caplog.text
        (tmp_path / "acceptance.json").write_text(json.dumps({
            "case": "large_log_regex", "pid": pid, "log_seconds": final["log_seconds"],
            "restarts": supervisor._restart_count, "stderr": str(process.stderr_path),
        }, indent=2), encoding="utf-8")
    assert process.returncode == 0


@pytest.mark.asyncio
@pytest.mark.slow
async def test_real_worker_survives_blocked_logging_and_exits_before_sink_recovers(
    tmp_path, monkeypatch, caplog,
):
    from websockets.asyncio.client import connect as ws_connect

    async with _worker("slow-logging", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                began = time.monotonic()
                dispatch = asyncio.create_task(supervisor.dispatch_parsed_request(
                    gateway["ws"], _request(1), gateway["lock"],
                ))
                first = json.loads(await asyncio.wait_for(receive_business_frame(client), 5))
                assert first["phase"] == "logging_pending"
                assert first["first_seconds"] < 2
                assert first["log_thread"] == "worker-log-writer"
                await asyncio.sleep(31)
                pong = await supervisor._conn.probe_heartbeat(3, correlated=True)
                assert pong.state == "received" and pong.received_at > began + 25
                assert supervisor._restart_count == 0
                assert supervisor.worker_pid == pid and process.returncode is None
                final = json.loads(await asyncio.wait_for(receive_business_frame(client), 10))
                await asyncio.wait_for(dispatch, 2)
                assert final["phase"] == "final" and final["sink_pending"]
                assert final["blocked_seconds"] >= 36
        assert "heartbeat timed out" not in caplog.text
        assert "worker loop unresponsive" not in caplog.text
        exit_started = time.monotonic()
        await supervisor.stop(terminate_worker=True)
        exit_seconds = time.monotonic() - exit_started
        assert process.returncode == 0
        assert exit_seconds < 5
        (tmp_path / "acceptance.json").write_text(json.dumps({
            "case": "blocked_log_sink", "pid": pid, "restarts": supervisor._restart_count,
            "transport_timeout_seconds": 30, "blocked_seconds": final["blocked_seconds"],
            "first_response_seconds": first["first_seconds"], "shutdown_seconds": exit_seconds,
            "exit_code": process.returncode, "stderr": str(process.stderr_path),
        }, indent=2), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.slow
async def test_real_worker_survives_busy_pools_timeout_and_reconnect(
    tmp_path, monkeypatch, caplog
):
    from websockets.asyncio.client import connect as ws_connect

    async with _worker("pool-pressure", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        async with _gateway(supervisor) as (url, gateway, attached):
            async with _saturated_default_pool() as blockers:
                started = time.monotonic()
                async with ws_connect(url) as client:
                    await asyncio.wait_for(attached.wait(), 2)
                    lock = gateway["lock"]
                    await lock.acquire()
                    dispatch = asyncio.create_task(
                        supervisor.dispatch_parsed_request(
                            gateway["ws"],
                            _request(1),
                            lock,
                        )
                    )
                    try:
                        await asyncio.sleep(11)
                        assert "Gateway forwarding timed out" in caplog.text
                        assert (
                            supervisor._restart_count == 0
                            and process.returncode is None
                        )
                    finally:
                        lock.release()
                    await asyncio.wait_for(dispatch, 3)
                    wire = json.loads(await asyncio.wait_for(receive_business_frame(client), 3))
                    assert wire["response_kind"] == "e2a.error"
                    assert "GATEWAY_FORWARD_FAILED" in json.dumps(wire)
                    snapshot = json.loads(
                        supervisor._last_dump_path.read_text(
                            encoding="utf-8"
                        ).splitlines()[0]
                    )
                    assert snapshot["gateway"]["lock_wait_seconds"] >= 9.5
                    assert snapshot["ipc"]["last_tx_age"] is not None
                    assert snapshot["ipc"]["last_rx_age"] is not None
                    await _traffic(supervisor, gateway, client, 200)
                attached.clear()
                async with ws_connect(url) as client:
                    await asyncio.wait_for(attached.wait(), 2)
                    await _traffic(supervisor, gateway, client, 200)
                    await asyncio.sleep(max(0, 36 - (time.monotonic() - started)))
                    assert all(not blocker.done() for blocker in blockers)
                    pong = await supervisor._conn.probe_heartbeat(3, correlated=True)
                    assert pong.state == "received" and pong.received_at > started + 25
                    assert (
                        supervisor._restart_count == 0 and supervisor.worker_pid == pid
                    )
                    assert process.returncode is None
                    await _traffic(supervisor, gateway, client, 20)
        (tmp_path / "acceptance.json").write_text(
            json.dumps(
                {
                    "case": "busy_pools_and_gateway_timeout",
                    "pid": pid,
                    "busy_seconds": 36,
                    "heartbeat_timeout": 30,
                    "ordered_frames": 420,
                    "reconnect": "passed",
                    "restarts": 0,
                    "stderr": str(process.stderr_path),
                    "diagnostic_dump": str(supervisor._last_dump_path),
                },
                indent=2,
            ),
            encoding="utf-8",
        )


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell discovery and pipes")
async def test_real_worker_keeps_heartbeat_during_slow_shell_probe(
    tmp_path, monkeypatch, caplog
):
    """A real model hook must not stall IPC or process exit on a slow OS probe."""
    from websockets.asyncio.client import connect as ws_connect

    async with _worker("slow-shell", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                dispatch = asyncio.create_task(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"], _request(1), gateway["lock"]
                    )
                )
                first = json.loads(await asyncio.wait_for(receive_business_frame(client), 5))
                assert first["phase"] == "shell_pending"
                assert first["unknown"] and first["probe_pending"]
                assert first["first_round_seconds"] < 2
                assert first["probe_calls"] == first["probe_threads"] == 1
                assert first["probe_daemon"]

                # No business frames follow shell_pending during this interval.
                # Heartbeats follow IPC attach, so their phase is independent of
                # dispatch. Verify progress in two windows longer than one tick.
                last_rx = supervisor._last_rx
                for window in (15, 16):
                    await asyncio.sleep(window)
                    assert supervisor._last_rx > last_rx
                    last_rx = supervisor._last_rx
                assert supervisor.worker_pid == pid and process.returncode is None
                assert supervisor._restart_count == 0
                assert supervisor._readiness.state is ReadinessState.AGENT_READY

                final = json.loads(await asyncio.wait_for(receive_business_frame(client), 10))
                await asyncio.wait_for(dispatch, 3)
                assert final["phase"] == "final"
                assert final["unknown"] and final["probe_pending"]
                assert final["probe_seconds"] >= 35
                assert final["probe_calls"] == final["probe_threads"] == 1
                assert final["probe_daemon"]
                assert final["rails"] == 12 and final["rounds"] >= 30
                assert supervisor.worker_pid == pid and supervisor._restart_count == 0
                assert "heartbeat timed out" not in caplog.text

        shutdown_started = time.monotonic()
        await asyncio.wait_for(supervisor.stop(terminate_worker=True), 7)
        shutdown_seconds = time.monotonic() - shutdown_started
        assert process.returncode == 0, "Worker must exit normally without termination"
        assert shutdown_seconds < 5
        evidence = {
            "case": "slow_shell_probe",
            "pid": pid,
            "hook": "RuntimePromptRail.before_model_call",
            "first_round_seconds": first["first_round_seconds"],
            "heartbeat_timeout": 30,
            "restarts": 0,
            "terminal_received": True,
            "worker_exit_code": process.returncode,
            "shutdown_seconds": shutdown_seconds,
            "stderr": str(process.stderr_path),
            **final,
        }
    (tmp_path / "acceptance.json").write_text(
        json.dumps(evidence, indent=2), encoding="utf-8"
    )


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
@pytest.mark.parametrize("transport", ["resident", "front_loopback"])
async def test_real_missing_heartbeats_triggers_transport_watchdog(
    tmp_path, monkeypatch, caplog, transport,
):
    """A genuinely silent transport still expires at the 30s deadline."""
    from websockets.asyncio.client import connect as ws_connect

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", transport)
    # P3 busy-grace: with in-flight dispatch the verdict defers to the
    # stall window; pin it small so the frozen-worker kill stays at ~30s.
    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.runtime_supervisor._WORKER_STALL_RESTART", 2.0
    )

    async with _worker("heartbeat-loss", tmp_path, monkeypatch) as (supervisor, process):
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                worker_pid = supervisor.worker_pid
                assert worker_pid is not None
                started = time.monotonic()
                dispatch = asyncio.create_task(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"],
                        _request(1),
                        gateway["lock"],
                    )
                )
                assert (
                    json.loads(await asyncio.wait_for(receive_business_frame(client), 3))["phase"]
                    == "heartbeats_muted"
                )
                assert process.returncode is None, (
                    "Fault injection must reach a live child with missing pongs"
                )
                await asyncio.wait_for(dispatch, 39)
                assert time.monotonic() - started >= 29.5
                assert "runtime worker heartbeat timed out" in caplog.text
                assert supervisor._readiness.state is ReadinessState.FAILED
                assert await process.wait(timeout=10) is not None, (
                    "A confirmed unhealthy Worker must be retired even without a restart budget"
                )
                failure = json.loads(await asyncio.wait_for(receive_business_frame(client), 3))
                assert "WORKER_CLOSED" in json.dumps(failure)
                fault_path = _assert_no_worker_fault_dump(worker_pid)
                dump = supervisor._last_dump_path.read_text(encoding="utf-8")
                assert "ASYNCIO TASKS" in dump and "THREAD STACKS" in dump
                snapshot = json.loads(dump.splitlines()[0])
                assert snapshot["last_rx_age"] >= 30
                assert snapshot["ipc"]["last_tx_age"] is not None
                assert snapshot["worker_stderr"] == str(process.stderr_path)
                assert "event_loop_lag_seconds" in snapshot
                (tmp_path / "acceptance.json").write_text(
                    json.dumps(
                        {
                            "case": "missing_transport_heartbeats",
                            "transport": transport,
                            "pid": worker_pid,
                            "worker_exit_code": process.returncode,
                            "watchdog_seconds": time.monotonic() - started,
                            "native_stack_dump": False,
                            "native_fault_file": str(fault_path),
                            "async_stack_dump": "passed",
                            "stderr": str(process.stderr_path),
                            "diagnostic_dump": str(supervisor._last_dump_path),
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )




@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(60)
async def test_real_busy_grace_defers_verdict_until_stall_window(
    tmp_path, monkeypatch, caplog,
):
    """Transport silence with an in-flight dispatch defers the verdict to
    the stall window (busy-grace): the worker survives past the heartbeat
    deadline, then is retired once the grace upper bound passes."""
    from websockets.asyncio.client import connect as ws_connect

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    # The watchdog schedules its next wakeup with the module constant, so the
    # faster tick must be installed before the task starts (bring-up does not
    # share this constant); the deadline constants stay real until the worker
    # is up because bring-up shares them.
    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.runtime_supervisor._WATCHDOG_INTERVAL", 0.25
    )

    async with _worker("heartbeat-loss", tmp_path, monkeypatch) as (supervisor, process):
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                # Deadline constants patched only after bring-up, which shares
                # them and needs the real timeouts.
                monkeypatch.setattr(
                    "jiuwenswarm.server.supervisor.runtime_supervisor._HEARTBEAT_TIMEOUT", 0.5
                )
                monkeypatch.setattr(
                    "jiuwenswarm.server.supervisor.runtime_supervisor._WORKER_STALL_RESTART", 4.0
                )
                # _WATCHDOG_INTERVAL is already pinned to 0.25 above (before
                # bring-up); re-pinning it here would be a no-op. Raise the
                # capture level explicitly so the busy-grace INFO assertion
                # cannot depend on ambient pytest log configuration.
                caplog.set_level(
                    logging.INFO,
                    logger="jiuwenswarm.server.supervisor.runtime_supervisor",
                )
                dispatch = asyncio.create_task(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"],
                        _request(1),
                        gateway["lock"],
                    )
                )
                assert (
                    json.loads(await asyncio.wait_for(receive_business_frame(client), 3))["phase"]
                    == "heartbeats_muted"
                )
                # Past the heartbeat deadline (0.5s) but inside the grace
                # window (4.0s pin): worker alive and grace granted.
                await asyncio.sleep(2.5)
                assert process.returncode is None, (
                    "busy-grace must keep a busy worker alive past the deadline"
                )
                assert "heartbeat busy-grace" in caplog.text
                # Past the grace upper bound: verdict fires, worker retired.
                await asyncio.wait_for(dispatch, 20)
                assert "runtime worker heartbeat timed out" in caplog.text
                assert supervisor._readiness.state is ReadinessState.FAILED
                assert await process.wait(timeout=10) is not None, (
                    "A confirmed unhealthy Worker must be retired after grace"
                )


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(150)
async def test_real_busy_grace_second_grace_logs_info_again(tmp_path, monkeypatch, caplog):
    """第二次宽限转态必须再次 INFO（openjiuwen-AIReview 9706 id=200410191）：
    `_busy_grace_noted` 若只在超时后重查窄分支复位，健康心跳 tick 过后标志滞留
    True，同一 Worker 第二次宽限起 INFO 永久降为 DEBUG——运维再也看不到第二次
    进入宽限的转态记录。"""
    from websockets.asyncio.client import connect as ws_connect

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.runtime_supervisor._WATCHDOG_INTERVAL", 0.25
    )
    async with _worker("heartbeat-loss", tmp_path, monkeypatch) as (supervisor, process):
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                monkeypatch.setattr(
                    "jiuwenswarm.server.supervisor.runtime_supervisor._HEARTBEAT_TIMEOUT", 0.5
                )
                monkeypatch.setattr(
                    "jiuwenswarm.server.supervisor.runtime_supervisor._WORKER_STALL_RESTART", 8.0
                )
                caplog.set_level(
                    logging.INFO,
                    logger="jiuwenswarm.server.supervisor.runtime_supervisor",
                )
                dispatch = asyncio.create_task(
                    supervisor.dispatch_parsed_request(gateway["ws"], _request(1), gateway["lock"])
                )
                assert json.loads(await asyncio.wait_for(receive_business_frame(client), 3))["phase"] == "heartbeats_muted"
                base = caplog.text.count("heartbeat busy-grace")
                await asyncio.sleep(1.2)
                first = caplog.text.count("heartbeat busy-grace")
                assert first - base >= 1, f"首次宽限应 INFO，实际增量 {first - base}"
                # 心跳恢复：健康 tick 必须复位宽限转态标志（AIReview 指出的缺失复位点）。
                supervisor._last_rx = time.monotonic()
                await asyncio.sleep(1.0)
                # 再次超时：第二次进入宽限须再 INFO 一条（修复前滞留 True → 仅 DEBUG，红）。
                supervisor._last_rx = time.monotonic() - 1.0
                await asyncio.sleep(1.0)
                second = caplog.text.count("heartbeat busy-grace")
                assert second - first >= 1, (
                    f"第二次宽限必须再次 INFO（id=200410191），实际增量 {second - first}"
                )
                dispatch.cancel()


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(240)
@pytest.mark.parametrize("transport", ["resident", "front_loopback"])
async def test_real_worker_keeps_heartbeat_with_requests_queued_during_stall(
    tmp_path, monkeypatch, caplog, transport,
):
    """A business frame must not strand heartbeats behind a stalled loop."""
    from websockets.asyncio.client import connect as ws_connect

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", transport)
    async with _worker("freeze", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url, proxy=None) as client:
                await asyncio.wait_for(attached.wait(), 2)
                first = _request(1)
                first.session_id = "stalled-session"
                tasks = [asyncio.create_task(supervisor.dispatch_parsed_request(
                    gateway["ws"], first, gateway["lock"],
                ))]
                assert json.loads(await asyncio.wait_for(receive_business_frame(client), 3))["phase"] == "freezing"
                began = time.monotonic()
                await asyncio.sleep(0.5)
                for index in range(3):
                    request = _request(8)
                    request.session_id = f"queued-session-{index}"
                    request.params["freeze"] = False
                    tasks.append(asyncio.create_task(supervisor.dispatch_parsed_request(
                        gateway["ws"], request, gateway["lock"],
                    )))
                frames = []

                async def receive():
                    async for raw in client:
                        frames.append(json.loads(raw))

                receiver = asyncio.create_task(receive())
                try:
                    await asyncio.wait_for(asyncio.gather(*tasks), 80)
                    async with asyncio.timeout(3):
                        while sum(frame.get("phase") == "final" for frame in frames) < 3:
                            await asyncio.sleep(0.01)
                    assert time.monotonic() - began >= 55
                    assert supervisor.worker_pid == pid and process.returncode is None
                    assert supervisor._restart_count == 0
                    assert "heartbeat timed out" not in caplog.text
                    assert not any("runtime worker closed" in json.dumps(frame) for frame in frames)
                    fault_path = _assert_no_worker_fault_dump(pid)
                    snapshot = json.loads(supervisor._last_dump_path.read_text(encoding="utf-8").splitlines()[0])
                    business = snapshot["worker_stall_context"]
                    assert business["session_id"] == first.session_id
                    assert any(frame["function"] == "dispatch_parsed_request" for frame in business["stack"])
                    (tmp_path / "acceptance.json").write_text(json.dumps({
                        "case": "queued_sessions_during_stall", "pid": pid,
                        "transport": transport,
                        "stall_seconds": 60, "heartbeat_timeout": 30, "sessions": 4,
                        "later_requests_completed": 3, "restarts": 0,
                        "stderr": str(process.stderr_path), "native_stack_dump": False,
                        "diagnostic_dump": str(supervisor._last_dump_path),
                        "native_fault_file": str(fault_path),
                    }, indent=2), encoding="utf-8")
                finally:
                    receiver.cancel()
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(receiver, *tasks, return_exceptions=True)
    assert process.returncode == 0


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(240)
async def test_real_freeze_worker_survives_loop_stall(tmp_path, monkeypatch, caplog):
    """A blocked business loop keeps transport liveness and must not be killed.

    The freeze fixture blocks the Worker loop for 60 seconds. Off-loop pongs
    carry the growing stall age, so the Supervisor warns instead of executing
    the Worker, and the request completes once the loop resumes.
    """
    from websockets.asyncio.client import connect as ws_connect

    async with _worker("freeze", tmp_path, monkeypatch) as (supervisor, process):
        pid = supervisor.worker_pid
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                dispatch = asyncio.create_task(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"],
                        _request(1),
                        gateway["lock"],
                    )
                )
                assert (
                    json.loads(await asyncio.wait_for(receive_business_frame(client), 3))["phase"]
                    == "freezing"
                )
                started = time.monotonic()
                await asyncio.wait_for(dispatch, 90)
                assert time.monotonic() - started >= 55, "loop really froze"
                assert supervisor.worker_pid == pid
                assert supervisor._restart_count == 0
                assert process.returncode is None
                assert "worker loop unresponsive" in caplog.text
                assert "heartbeat timed out" not in caplog.text
                assert "business loop stalled" not in caplog.text
                (tmp_path / "acceptance.json").write_text(
                    json.dumps(
                        {
                            "case": "transient_loop_stall_survives",
                            "pid": pid,
                            "restarts": supervisor._restart_count,
                            "dispatch": "completed",
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.skipif(
    os.name != "nt", reason="Windows named-pipe heartbeat fast path"
)
@pytest.mark.parametrize("max_restarts", [0, 1])
async def test_real_sustained_stall_replaces_worker(
    tmp_path, monkeypatch, caplog, max_restarts
):
    """Sustained stalls stay detectable: pongs report the stall, we replace."""
    from websockets.asyncio.client import connect as ws_connect

    monkeypatch.setattr(supervisor_module, "_WORKER_STALL_RESTART", 40.0)
    async with _worker("freeze", tmp_path, monkeypatch, max_restarts=max_restarts) as (supervisor, process):
        pid = supervisor.worker_pid
        instance = supervisor.worker_instance
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                dispatch = asyncio.create_task(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"],
                        _request(1),
                        gateway["lock"],
                    )
                )
                assert (
                    json.loads(await asyncio.wait_for(receive_business_frame(client), 3))["phase"]
                    == "freezing"
                )
                started = time.monotonic()
                await asyncio.wait_for(dispatch, 60)
                assert time.monotonic() - started >= 35
                assert "business loop stalled" in caplog.text
                assert "heartbeat timed out" not in caplog.text
                failure = json.loads(await asyncio.wait_for(receive_business_frame(client), 3))
                assert "WORKER_CLOSED" in json.dumps(failure)
                if max_restarts:
                    assert await supervisor._readiness.wait_agent_ready(15)
                    assert supervisor.worker_pid != pid
                    assert supervisor.worker_instance != instance
                    assert process.returncode is not None
                    await _traffic(supervisor, gateway, client, 3)
                else:
                    async with asyncio.timeout(10):
                        while supervisor._readiness.state is not ReadinessState.FAILED:
                            await asyncio.sleep(0.01)
                    assert supervisor._restart_count == 0
                    assert await process.wait(timeout=10) is not None
                (tmp_path / "acceptance.json").write_text(
                    json.dumps({"case": "confirmed_stall_retires_unhealthy_worker",
                                "restart_budget": max_restarts, "old_pid": pid,
                                "old_instance": instance, "old_exit_code": process.returncode,
                                "current_pid": supervisor.worker_pid,
                                "current_instance": supervisor.worker_instance,
                                "ready": supervisor._readiness.state.value,
                                "fresh_request": "passed" if max_restarts else "not admitted"}, indent=2),
                    encoding="utf-8",
                )


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(300)
async def test_real_loopback_180_second_stall_logs_business_before_replacing_worker(
    tmp_path, monkeypatch, caplog,
):
    """Keep real 30/180-second deadlines and attribute the frozen business request."""
    from websockets.asyncio.client import connect as ws_connect

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "front_loopback")
    async with _worker("freeze-long", tmp_path, monkeypatch, max_restarts=1) as (supervisor, process):
        pid = supervisor.worker_pid
        creation_time = supervisor._worker_create_time
        request = _request(1)
        # Random UUIDs can contain phone-like digits that log masking redacts.
        request.request_id = "diagnostic-stall-request"
        request.session_id = "diagnostic-blocked-session"
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url, proxy=None) as client:
                await asyncio.wait_for(attached.wait(), 2)
                dispatch = asyncio.create_task(supervisor.dispatch_parsed_request(
                    gateway["ws"], request, gateway["lock"],
                ))
                assert json.loads(await asyncio.wait_for(receive_business_frame(client), 3))["phase"] == "freezing"
                began = time.monotonic()
                await asyncio.wait_for(dispatch, 205)
                elapsed = time.monotonic() - began
                assert 175 <= elapsed < 205
                assert "heartbeat timed out" not in caplog.text
                warning = [record.getMessage() for record in caplog.records
                           if "worker loop unresponsive" in record.getMessage()]
                restart = [record.getMessage() for record in caplog.records
                           if "business loop stalled" in record.getMessage()
                           and "business=" in record.getMessage()]
                assert warning and restart
                for message in (warning[0], restart[0]):
                    business = json.loads(message.split("business=", 1)[1])
                    assert business["request_id"] == request.request_id
                    assert business["session_id"] == request.session_id
                    assert business["method"] == ReqMethod.CHAT_SEND.value
                    assert any(frame["function"] == "dispatch_parsed_request" for frame in business["stack"])
                failure = json.loads(await asyncio.wait_for(receive_business_frame(client), 3))
                assert "WORKER_CLOSED" in json.dumps(failure)
                assert await supervisor._readiness.wait_agent_ready(20)
                assert supervisor.worker_pid != pid
                assert process.returncode is not None
                await _traffic(supervisor, gateway, client, 3)
                (tmp_path / "acceptance.json").write_text(json.dumps({
                    "case": "loopback_real_180_second_stall", "old_pid": pid,
                    "old_creation_time": creation_time, "old_exit_code": process.returncode,
                    "new_pid": supervisor.worker_pid, "elapsed_seconds": elapsed,
                    "request_id": request.request_id, "session_id": request.session_id,
                    "warning": warning[0], "restart": restart[0],
                    "fresh_request": "passed", "stderr": str(process.stderr_path),
                }, indent=2), encoding="utf-8")


@pytest.mark.asyncio
async def test_real_abnormal_exit_keeps_exception_traceback(
    tmp_path, monkeypatch, caplog
):
    from websockets.asyncio.client import connect as ws_connect

    async with _worker("crash", tmp_path, monkeypatch) as (supervisor, process):
        async with _gateway(supervisor) as (url, gateway, attached):
            async with ws_connect(url) as client:
                await asyncio.wait_for(attached.wait(), 2)
                pid = supervisor.worker_pid
                assert pid is not None
                await asyncio.wait_for(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"],
                        _request(1),
                        gateway["lock"],
                    ),
                    5,
                )
                assert "WORKER_CLOSED" in await asyncio.wait_for(receive_business_frame(client), 3)
        assert await process.wait(timeout=3) == 1
        stderr = process.stderr_path.read_text(encoding="utf-8")
        assert "Traceback" in stderr and "WorkerForceExit" in stderr
        assert "injected diagnostic exit" in stderr
        assert "fatal exit" in stderr
        diagnostic = process.diagnostic_path.read_text(encoding="utf-8")
        assert "WorkerForceExit" in diagnostic and "injected diagnostic exit" in diagnostic
        assert "Traceback" in diagnostic and f"pid={pid}" in diagnostic
        assert f"[Worker stderr pid={pid}]" not in caplog.text
        (tmp_path / "acceptance.json").write_text(
            json.dumps(
                {
                    "case": "abnormal_worker_exit",
                    "exit_code": 1,
                    "traceback": "passed",
                    "stderr": str(process.stderr_path),
                },
                indent=2,
            ),
            encoding="utf-8",
        )


@pytest.mark.asyncio
async def test_worker_exit_reports_only_the_persisted_stderr_path(tmp_path, caplog):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._generation = 1
    supervisor._owns_process = True
    stderr_path = tmp_path / "worker.stderr.log"
    supervisor._process = SimpleNamespace(
        wait=AsyncMock(return_value=7), stderr_path=stderr_path,
    )
    connection = SimpleNamespace(close=AsyncMock())
    supervisor._conn = connection

    await supervisor._watch_process(1)

    message = next(
        record.getMessage() for record in caplog.records
        if record.getMessage().startswith("[Supervisor] runtime worker exited:")
    )
    assert "code=7" in message and f"stderr={stderr_path}" in message
    assert "stdout=" not in message
    connection.close.assert_awaited_once()


@pytest.mark.skip(reason="The watchdog can exceed its one-second wait after an event loop stall under heavy CI load")
@pytest.mark.asyncio
async def test_event_loop_lag_dump_is_bounded_and_omits_queue_payload(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(supervisor_module, "_WATCHDOG_INTERVAL", 0.01)
    monkeypatch.setattr(supervisor_module, "_HEARTBEAT_TIMEOUT", 0.05)
    monkeypatch.setattr(supervisor_module, "_HEARTBEAT_INTERVAL", 0.05)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._generation = 1
    supervisor._process = SimpleNamespace(stderr_path=tmp_path / "worker.stderr.log")
    supervisor._forward_queue = asyncio.Queue()
    await supervisor._forward_queue.put(
        {"payload": "DO_NOT_COPY_BUSINESS_PAYLOAD" * 10000}
    )
    async with _pair() as (conn, _silent_peer, _server):
        supervisor._conn = supervisor._validated_conn = conn
        supervisor._peer_echoes_probe = True
        supervisor._last_rx = time.monotonic()
        task = asyncio.create_task(supervisor._watchdog(1))
        await asyncio.sleep(0.005)
        time.sleep(0.1)  # A real short scheduler stall; no artificial last_rx offset.
        await asyncio.wait_for(task, 1)
    text = supervisor._last_dump_path.read_text(encoding="utf-8")
    snapshot = json.loads(text.splitlines()[0])
    assert snapshot["event_loop_lag_seconds"] >= 0.08
    assert snapshot["worker_stderr"] == str(supervisor._process.stderr_path)
    assert "worker_stdout" not in snapshot
    assert supervisor._last_dump_path.parent == supervisor._process.stderr_path.parent
    assert "ASYNCIO TASKS" in text and "THREAD STACKS" in text
    assert (
        text.index("THREAD STACKS")
        < text.index("PYTHON STACK TRACE")
        < text.index("ASYNCIO TASKS")
    )
    assert "DO_NOT_COPY_BUSINESS_PAYLOAD" not in text
    assert len(text) < 256 * 1024


@pytest.mark.asyncio
@pytest.mark.slow
async def test_real_websocket_send_backpressure_reports_send_timeout(
    tmp_path, monkeypatch, caplog
):
    from websockets.asyncio.client import connect as ws_connect

    async with _worker("pool-pressure", tmp_path, monkeypatch) as (supervisor, process):
        async with _gateway(supervisor, send_buffer=4096) as (url, gateway, attached):
            # Stop consuming after the real client's one-frame receive queue
            # fills. Disable compression so the large frames fill TCP buffers.
            async with ws_connect(url, max_queue=1, compression=None) as client:
                await asyncio.wait_for(attached.wait(), 2)
                dispatch = asyncio.create_task(
                    supervisor.dispatch_parsed_request(
                        gateway["ws"],
                        _request(32, 256 * 1024),
                        gateway["lock"],
                    )
                )
                async with asyncio.timeout(15):
                    while "Gateway forwarding timed out" not in caplog.text:
                        await asyncio.sleep(0.05)
                snapshot = json.loads(
                    supervisor._last_dump_path.read_text(encoding="utf-8").splitlines()[
                        0
                    ]
                )
                assert snapshot["gateway"]["ws_send_seconds"] >= 9.5
                assert snapshot["gateway"]["lock_wait_seconds"] < 0.5
                assert supervisor._restart_count == 0 and process.returncode is None
                assert supervisor._readiness.state is ReadinessState.AGENT_READY
                async with asyncio.timeout(10):
                    while True:
                        wire = json.loads(await receive_business_frame(client))
                        if wire.get("response_kind") == "e2a.error":
                            assert "GATEWAY_FORWARD_FAILED" in json.dumps(wire)
                            break
                await asyncio.wait_for(dispatch, 3)
                (tmp_path / "acceptance.json").write_text(
                    json.dumps(
                        {
                            "case": "real_websocket_backpressure",
                            "pid": supervisor.worker_pid,
                            "ws_send_seconds": snapshot["gateway"]["ws_send_seconds"],
                            "lock_wait_seconds": snapshot["gateway"][
                                "lock_wait_seconds"
                            ],
                            "worker_alive": True,
                            "restarts": 0,
                            "diagnostic_dump": str(supervisor._last_dump_path),
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
