# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A retired stale build must not prevent its replacement from starting."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from filelock import FileLock
import psutil
import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.ipc.client import endpoint_is_listening
from jiuwenswarm.server.ipc.protocol import PROTOCOL_VERSION
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.supervisor.identity import code_identity, data_scope, deployment_scope
from jiuwenswarm.server.supervisor import resident_lifecycle as lifecycle
from jiuwenswarm.server.supervisor import runtime_supervisor as module


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "denied"])
@pytest.mark.parametrize("lease_held", [False, True])
async def test_unconfirmed_local_exit_does_not_block_worker_retirement(
    tmp_path, monkeypatch, caplog, failure, lease_held,
):
    path = str(tmp_path / "worker")
    retirement = Path(path + ".retiring.json")
    worker, stuck, exited = Mock(pid=100), Mock(pid=101), Mock(pid=102)
    pending, finished = Mock(), Mock()
    record = {"socket_path": path, "pid": worker.pid, "windows_birth": 42, "process_created": 1.0}
    Path(path + ".worker.json").write_text(json.dumps(record), encoding="utf-8")
    # Simulate a live Worker handle followed by confirmed exit after TerminateProcess.
    api = Mock(SYNCHRONIZE=1, WAIT_TIMEOUT=258, WAIT_OBJECT_0=0)
    api.WaitForSingleObject.side_effect = [api.WAIT_TIMEOUT, api.WAIT_OBJECT_0]
    monkeypatch.setitem(sys.modules, "_winapi", api)
    monkeypatch.setattr(lifecycle, "worker_process", lambda *_: (worker, 1.0))
    monkeypatch.setattr(lifecycle, "windows_process_birth_time", lambda handle: 42)
    monkeypatch.setattr(lifecycle, "_worker_is_idle", lambda *_: True)
    monkeypatch.setattr(lifecycle, "_alive", lambda process, born: process is not exited)
    children = {(stuck.pid, 2.0): (stuck, pending), (exited.pid, 3.0): (exited, finished)}
    monkeypatch.setattr(lifecycle, "_memory_children", lambda process: children)
    stop = Mock(side_effect=psutil.AccessDenied(stuck.pid) if failure == "denied" else None)
    monkeypatch.setattr(lifecycle, "force_stop_orphan", stop)
    lease = FileLock(path + ".owner.lock", timeout=0, thread_local=False)
    if lease_held:
        lease.acquire()
    try:
        # An exhausted budget makes both waits for the stuck child expire immediately.
        deadline = time.monotonic()
        retired = await lifecycle.retire_unresponsive_worker(path, (worker.pid, 42), deadline=deadline)
        assert retired is not lease_held
        assert retirement.exists() == lease_held
        stop.assert_called_once_with(stuck, pending, deadline=deadline)
        pending.reconcile.assert_not_called()
        finished.reconcile.assert_called_once_with(deadline=deadline)
        assert "Local memory exit unconfirmed pid=101" in caplog.text
    finally:
        lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["forced", "incomplete", "missing_ack"])
@pytest.mark.parametrize("lease_held", [False, True])
async def test_incomplete_shutdown_requires_released_lifetime_lease(monkeypatch, tmp_path, failure, lease_held):
    path = str(tmp_path / "worker")
    process = SimpleNamespace(pid=123, kill=Mock(), children=Mock(return_value=[]))
    monkeypatch.setattr(lifecycle, "worker_process", lambda *_args, **_kwargs: (process, 1.0))
    monkeypatch.setattr(lifecycle, "_alive", lambda *_args: True)
    wait_exit = AsyncMock(side_effect=[TimeoutError(), None] if failure == "forced" else [None])
    monkeypatch.setattr(lifecycle, "_wait_exit", wait_exit)
    peer = SimpleNamespace(send=AsyncMock(), recv=AsyncMock())
    if failure == "missing_ack":
        peer.recv.side_effect = asyncio.IncompleteReadError(b"", 1)
    else:
        peer.recv.return_value = {"kind": "shutdown.done", "ok": failure != "incomplete", "error": "save failed"}
    lease = FileLock(path + ".owner.lock", timeout=0, thread_local=False)
    if lease_held:
        lease.acquire()
    try:
        error = RuntimeError if lease_held else lifecycle.WorkerShutdownIncomplete
        message = "lifetime lease" if lease_held else {
            "forced": "forced to exit", "incomplete": "save failed", "missing_ack": "without a shutdown acknowledgement",
        }[failure]
        with pytest.raises(error, match=message) as caught:
            await lifecycle.retire_worker(peer, {"kind": "hello", "protocol": PROTOCOL_VERSION}, path,
                                          deadline=time.monotonic() + 1)
        if lease_held:
            assert not isinstance(caught.value, lifecycle.WorkerShutdownIncomplete)
            # The held lease must not hide why the Worker shutdown was incomplete.
            assert {
                "forced": "forced to exit", "incomplete": "save failed", "missing_ack": "without a shutdown acknowledgement",
            }[failure] in str(caught.value)
        assert wait_exit.await_count == (2 if failure == "forced" else 1)
        assert process.kill.call_count == (1 if failure == "forced" else 0)
    finally:
        lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("completion", ["ok", "incomplete", "missing_ack"])
async def test_retirement_waits_for_lifetime_lease_after_observed_exit(monkeypatch, tmp_path, completion):
    path = str(tmp_path / "worker")
    process = SimpleNamespace(pid=123, kill=Mock(), children=Mock(return_value=[]))
    monkeypatch.setattr(lifecycle, "worker_process", lambda *_args, **_kwargs: (process, 1.0))
    monkeypatch.setattr(lifecycle, "_alive", lambda *_args: False)
    exited = asyncio.Event()

    async def observe_exit(*_args):
        exited.set()

    monkeypatch.setattr(lifecycle, "_wait_exit", AsyncMock(side_effect=observe_exit))
    peer = SimpleNamespace(send=AsyncMock(), recv=AsyncMock())
    if completion == "missing_ack":
        peer.recv.side_effect = asyncio.IncompleteReadError(b"", 1)
    else:
        peer.recv.return_value = {"kind": "shutdown.done", "ok": completion == "ok", "error": "save failed"}
    lease = FileLock(path + ".owner.lock", timeout=0, thread_local=False)
    lease.acquire()

    async def release_after_exit():
        await exited.wait()
        await asyncio.sleep(.05)
        lease.release()

    release = asyncio.create_task(release_after_exit())
    try:
        if completion == "ok":
            result = await lifecycle.retire_worker(peer, {"kind": "hello", "protocol": PROTOCOL_VERSION},
                                                    path, deadline=time.monotonic() + 5)
            assert result["ok"] is True
        else:
            message = "save failed" if completion == "incomplete" else "without a shutdown acknowledgement"
            with pytest.raises(lifecycle.WorkerShutdownIncomplete, match=message):
                await lifecycle.retire_worker(peer, {"kind": "hello", "protocol": PROTOCOL_VERSION},
                                              path, deadline=time.monotonic() + 5)
        assert release.done() and not lease.is_locked
        process.kill.assert_not_called()
        with FileLock(path + ".owner.lock", timeout=0):
            pass
    finally:
        release.cancel()
        await asyncio.gather(release, return_exceptions=True)
        lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["forced", "incomplete", "missing_ack"])
async def test_lifetime_lease_released_shortly_after_exit_is_awaited(monkeypatch, tmp_path, failure):
    # A killed multi-threaded Worker can look exited before its last thread closes the lease fd.
    path = str(tmp_path / "worker")
    process = SimpleNamespace(pid=123, kill=Mock(), children=Mock(return_value=[]))
    monkeypatch.setattr(lifecycle, "worker_process", lambda *_args, **_kwargs: (process, 1.0))
    monkeypatch.setattr(lifecycle, "_alive", lambda *_args: True)
    monkeypatch.setattr(lifecycle, "_wait_exit",
                        AsyncMock(side_effect=[TimeoutError(), None] if failure == "forced" else [None]))
    peer = SimpleNamespace(send=AsyncMock(), recv=AsyncMock())
    if failure == "missing_ack":
        peer.recv.side_effect = asyncio.IncompleteReadError(b"", 1)
    else:
        peer.recv.return_value = {"kind": "shutdown.done", "ok": failure != "incomplete", "error": "save failed"}
    lease = FileLock(path + ".owner.lock", timeout=0, thread_local=False)
    lease.acquire()
    asyncio.get_running_loop().call_later(.1, lease.release)
    try:
        message = {
            "forced": "forced to exit", "incomplete": "save failed", "missing_ack": "without a shutdown acknowledgement",
        }[failure]
        with pytest.raises(lifecycle.WorkerShutdownIncomplete, match=message):
            await lifecycle.retire_worker(peer, {"kind": "hello", "protocol": PROTOCOL_VERSION}, path,
                                          deadline=time.monotonic() + 5)
        # The lock file itself is free, not just this test's handle.
        with FileLock(path + ".owner.lock", timeout=0, thread_local=False):
            pass
    finally:
        lease.release()


@pytest.mark.asyncio
async def test_clean_retirement_waits_for_lease_released_after_exit(tmp_path, monkeypatch):
    path = str(tmp_path / "worker")
    process = SimpleNamespace(pid=123, kill=Mock(), children=Mock(return_value=[]))
    monkeypatch.setattr(lifecycle, "worker_process", lambda *_args, **_kwargs: (process, 1.0))
    monkeypatch.setattr(lifecycle, "_wait_exit", AsyncMock(return_value=None))
    peer = SimpleNamespace(send=AsyncMock(), recv=AsyncMock(return_value={"kind": "shutdown.done", "ok": True}))
    lease = FileLock(path + ".owner.lock", timeout=0, thread_local=False)
    lease.acquire()
    asyncio.get_running_loop().call_later(.1, lease.release)
    try:
        outcome = await lifecycle.retire_worker(peer, {"kind": "hello", "protocol": PROTOCOL_VERSION}, path,
                                                deadline=time.monotonic() + 5)
        assert outcome == {"kind": "shutdown.done", "ok": True}
        process.kill.assert_not_called()
    finally:
        lease.release()


@pytest.mark.asyncio
async def test_clean_retirement_reports_lease_still_held_at_deadline(tmp_path, monkeypatch):
    path = str(tmp_path / "worker")
    process = SimpleNamespace(pid=123, kill=Mock(), children=Mock(return_value=[]))
    monkeypatch.setattr(lifecycle, "worker_process", lambda *_args, **_kwargs: (process, 1.0))
    monkeypatch.setattr(lifecycle, "_wait_exit", AsyncMock(return_value=None))
    peer = SimpleNamespace(send=AsyncMock(), recv=AsyncMock(return_value={"kind": "shutdown.done", "ok": True}))
    lease = FileLock(path + ".owner.lock", timeout=0, thread_local=False)
    lease.acquire()
    try:
        with pytest.raises(RuntimeError) as caught:
            await lifecycle.retire_worker(peer, {"kind": "hello", "protocol": PROTOCOL_VERSION}, path,
                                          deadline=time.monotonic() + .2)
        assert str(caught.value) == "Worker IPC lifetime lease is still held"
    finally:
        lease.release()


@pytest.mark.asyncio
async def test_unobserved_forced_exit_is_not_reported_as_completed_retirement(monkeypatch, tmp_path):
    process = SimpleNamespace(pid=123, kill=Mock(), children=Mock(return_value=[]))
    monkeypatch.setattr(lifecycle, "worker_process", lambda *_args, **_kwargs: (process, 1.0))
    monkeypatch.setattr(lifecycle, "_alive", lambda *_args: True)
    monkeypatch.setattr(lifecycle, "_wait_exit", AsyncMock(side_effect=TimeoutError("exit still pending")))
    peer = SimpleNamespace(send=AsyncMock(), recv=AsyncMock(return_value={"kind": "shutdown.done", "ok": True}))
    with pytest.raises(TimeoutError, match="exit still pending"):
        await lifecycle.retire_worker(peer, {"kind": "hello", "protocol": PROTOCOL_VERSION},
                                      str(tmp_path / "worker"), deadline=time.monotonic() + 1)
    process.kill.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [
    "Worker process did not exit before the shutdown deadline",
    "Worker lifecycle refused an unrelated process",
    "Worker IPC lifetime lease is still held",
])
async def test_replacement_refuses_unconfirmed_retirement(monkeypatch, tmp_path, reason):
    hello = {"kind": "hello", "protocol": PROTOCOL_VERSION, "pid": 123, "stub": True,
             "code_identity": "old-build", "data_scope": data_scope(), "deployment_scope": deployment_scope()}
    peer = SimpleNamespace(recv=AsyncMock(return_value=hello), close=AsyncMock())
    monkeypatch.setattr(module, "endpoint_is_listening", lambda _path: True)
    monkeypatch.setattr(module, "try_connect", AsyncMock(return_value=peer))
    monkeypatch.setattr(lifecycle, "retire_worker", AsyncMock(side_effect=RuntimeError(reason)))
    spawn = Mock()
    monkeypatch.setattr(module, "WorkerProcess", spawn)
    front = module.RuntimeSupervisor(Readiness(), socket_path=str(tmp_path / "worker"), stub=True)
    with pytest.raises(RuntimeError, match=reason):
        await front._connect_resident()
    assert front._fatal
    assert front._conn is None and front._validated_conn is None
    peer.close.assert_awaited_once()
    spawn.assert_not_called()


_FAULT_SHIM = """\
import os
import sys
if 'jiuwenswarm.server.worker.main' in getattr(sys, 'orig_argv', []):
    fault = os.environ.get('JW_TEST_RETIREMENT_FAULT', '')
    if fault:
        from jiuwenswarm.server.worker import stub
        original = stub._serve_one
        async def serve(connection, **kwargs):
            send = connection.send
            async def send_frame(frame):
                if frame.get('kind') == 'shutdown.done':
                    if fault == 'blocked':
                        import asyncio
                        await asyncio.sleep(60)
                    if fault == 'missing_ack':
                        return
                    if fault == 'incomplete':
                        frame = dict(frame, ok=False, error='injected persistence failure')
                await send(frame)
            connection.send = send_frame
            try:
                result = await original(connection, **kwargs)
            finally:
                connection.send = send
            if result is True and fault == 'lingering':
                import threading
                import time
                threading.Thread(target=lambda: time.sleep(60), daemon=False).start()
            return result
        stub._serve_one = serve
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["clean", "blocked", "lingering", "incomplete", "missing_ack"])
async def test_real_ipc_reconnect_replaces_changed_build_after_retirement(
    monkeypatch, tmp_path, ipc_dir, request, failure,
):
    source = Path(__file__).resolve().parents[3]
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(_FAULT_SHIM, encoding="utf-8")
    distribution = shim / "worker_replacement_probe-1.0.dist-info"
    distribution.mkdir()
    metadata = distribution / "METADATA"
    metadata.write_text("Name: worker-replacement-probe\nVersion: 1.0\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(shim))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(shim), str(source)]))
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    monkeypatch.setenv("JW_TEST_RETIREMENT_FAULT", "" if failure == "clean" else failure)
    monkeypatch.setattr(module, "_FINAL_SHUTDOWN_TIMEOUT", 2)
    path = str(ipc_dir / "runtime.pipe")
    readiness = Readiness()
    supervisor = module.RuntimeSupervisor(readiness, forwarder=EventForwarder(), stub=True,
                                          max_restarts=2, socket_path=path)
    old_process = None
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 25)
        assert await readiness.wait_agent_ready(5)
        old_pid, old_instance = supervisor.worker_pid, supervisor.worker_instance
        old_process = supervisor._process
        old_identity = code_identity()
        request.node.user_properties.extend([("old_pid", old_pid), ("failure", failure)])
        metadata.write_text("Name: worker-replacement-probe\nVersion: 2.0\n", encoding="utf-8")
        new_identity = code_identity()
        assert old_identity != new_identity
        request.node.user_properties.extend([("old_identity", old_identity), ("new_identity", new_identity)])
        monkeypatch.delenv("JW_TEST_RETIREMENT_FAULT")
        # Use the same Supervisor's real reconnect loop and OS process checks.
        await supervisor._conn.close()
        async with asyncio.timeout(30):
            while supervisor.worker_pid in (None, old_pid) or not readiness.snapshot()["agent_ready"]:
                assert not supervisor._loop_task.done(), supervisor._fatal_reason
                await asyncio.sleep(.02)
        assert not supervisor._fatal
        assert supervisor.owns_process
        assert supervisor.worker_instance != old_instance
        assert await old_process.wait(timeout=2) is not None
        assert not psutil.pid_exists(old_pid)
        request.node.user_properties.append(("new_pid", supervisor.worker_pid))
        frames = []

        class Client:
            async def send(self, value):
                frames.append(json.loads(value))

        client, lock = Client(), asyncio.Lock()
        supervisor.attach_gateway_connection(client, lock)
        request = AgentRequest(request_id="after-build-replacement", channel_id="web", user_id="owner",
                               session_id="probe", req_method=ReqMethod.SESSION_CREATE, params={})
        await asyncio.wait_for(supervisor.dispatch_parsed_request(client, request, lock), 5)
        async with asyncio.timeout(5):
            while not frames:
                await asyncio.sleep(.01)
        assert any(frame.get("echo") == ReqMethod.SESSION_CREATE.value for frame in frames)
    finally:
        new_pid = supervisor.worker_pid
        await supervisor.stop(terminate_worker=True)
        if old_process is not None:
            await old_process.stop(timeout=2)
        assert new_pid is None or not psutil.pid_exists(new_pid)
        assert not endpoint_is_listening(path)
        with FileLock(path + ".owner.lock", timeout=0):
            pass
