# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Worker bootstrap failures recover after cooldown without operator reload."""
import asyncio
import sys
from contextlib import contextmanager

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.admission import ExecutionAdmission
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState
from jiuwenswarm.server.supervisor import runtime_supervisor as module
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor
from jiuwenswarm.server.supervisor.worker_process import WorkerProcess


@pytest.mark.asyncio
async def test_windows_idle_lease_remains_held_until_hello_is_confirmed(ipc_dir):
    import os

    if os.name != "nt":
        pytest.skip("Windows named pipe lease")
    from jiuwenswarm.server.ipc.client import connect
    from jiuwenswarm.server.ipc.server import IpcServer
    from jiuwenswarm.server.supervisor.resident_lifecycle import _worker_is_idle

    socket_path = str(ipc_dir / "runtime-hello.pipe")
    server = IpcServer(socket_path)
    await server.start()
    accepted = asyncio.create_task(server.accept())
    connection = await asyncio.wait_for(connect(socket_path), 5)
    worker_connection = await asyncio.wait_for(accepted, 5)
    try:
        assert _worker_is_idle(socket_path, os.getpid())
        server.confirm_connection()
        assert not _worker_is_idle(socket_path, os.getpid())
    finally:
        await connection.close()
        await worker_connection.close()
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ipc_mode", ["resident", "front_loopback"])
async def test_invalid_build_identity_requires_correction_and_explicit_recovery(monkeypatch, tmp_path, ipc_dir, ipc_mode):
    from jiuwenswarm.server.supervisor import identity

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", ipc_mode)
    original_path = identity._identity_path
    invalid = tmp_path / "invalid-build.json"
    invalid.write_text('{"schema": 2}', encoding="utf-8")
    monkeypatch.setattr(identity, "_identity_path", lambda: invalid)
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, stub=True, max_restarts=1,
        socket_path=str(ipc_dir / "runtime.pipe"))
    try:
        with pytest.raises(identity.WorkerIdentityError, match="Invalid Worker build identity"):
            identity.code_identity()
        with pytest.raises(RuntimeError, match="Invalid Worker build identity"):
            await asyncio.wait_for(supervisor.run_until_ipc_ready(), 5)
        assert readiness.state is ReadinessState.FAILED
        assert supervisor._restart_count == 0
        assert supervisor._automatic_recovery_task is None
        assert supervisor._process is None
        monkeypatch.setattr(identity, "_identity_path", original_path)
        assert await supervisor.recover_from_failed(timeout=20)
        assert readiness.snapshot()["agent_ready"]
    finally:
        await supervisor.stop(terminate_worker=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("ipc_mode", ["resident", "front_loopback"])
async def test_bootstrap_recovers_automatically_after_resource_failure(monkeypatch, tmp_path, ipc_dir, ipc_mode):
    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", ipc_mode)
    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    monkeypatch.setattr(module, "_RECOVERY_BACKOFF_INITIAL", .1)
    blocked = True
    attempts = []
    spawn = WorkerProcess.spawn

    async def failing_spawn(process):
        attempts.append(blocked)
        if blocked:
            raise OSError("temporary resource pressure")
        await spawn(process)

    monkeypatch.setattr(WorkerProcess, "spawn", failing_spawn)
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, stub=True, socket_path=str(ipc_dir / "runtime.pipe"),
        max_restarts=1, connect_timeout=10)
    frames = []

    class Connection:
        async def send(self, value):
            frames.append(value)

    try:
        with pytest.raises(RuntimeError, match="temporary resource pressure"):
            await asyncio.wait_for(supervisor.run_until_ipc_ready(), 5)
        admission = ExecutionAdmission(readiness)
        admission.attach_backend(supervisor)
        request = AgentRequest(request_id="failed-create", channel_id="web", session_id="probe",
            req_method=ReqMethod.SESSION_CREATE, params={}, user_id="owner")
        await admission.dispatch(Connection(), request, asyncio.Lock())
        assert "RUNTIME_FAILED" in frames[-1]
        assert readiness.state is ReadinessState.FAILED
        blocked = False
        async with asyncio.timeout(30):
            while not readiness.snapshot()["agent_ready"]:
                await asyncio.sleep(.01)
        assert attempts[:2] == [True, True]
        assert False in attempts
        assert supervisor.worker_pid is not None
    finally:
        await supervisor.stop(terminate_worker=True)


@pytest.mark.asyncio
async def test_stop_cancels_delayed_recovery_without_starting_worker(monkeypatch):
    monkeypatch.setattr(module, "_RECOVERY_BACKOFF_INITIAL", 60)
    supervisor = RuntimeSupervisor(Readiness())
    supervisor._mark_retryable_failure("temporary resource pressure")
    delayed = supervisor._automatic_recovery_task
    await supervisor.stop()
    assert delayed.done()
    assert supervisor._automatic_recovery_task is None
    assert supervisor._process is None


@pytest.mark.asyncio
async def test_identity_failure_does_not_start_automatic_recovery():
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness)
    supervisor._fatal = True
    supervisor._fatal_reason = "resident Worker belongs to a different deployment"
    readiness.mark_failed(supervisor._fatal_reason)
    assert not await supervisor._schedule_restart(supervisor._fatal_reason)
    assert supervisor._automatic_recovery_task is None
    await supervisor.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("ipc_mode", ["resident", "front_loopback"])
async def test_real_worker_exit_before_ipc_recovers_without_config_reload(monkeypatch, tmp_path, ipc_dir, ipc_mode):
    import os
    from pathlib import Path
    import psutil

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", ipc_mode)
    shim = tmp_path / "bootstrap"
    shim.mkdir()
    blocked = tmp_path / "blocked"
    blocked.touch()
    attempts = tmp_path / "attempts"
    (shim / "sitecustomize.py").write_text(
        "import os, sys\nfrom pathlib import Path\n"
        "if 'jiuwenswarm.server.worker.main' in getattr(sys, 'orig_argv', []):\n"
        "    with Path(os.environ['WORKER_ATTEMPTS']).open('a') as out: out.write(str(os.getpid())+'\\n')\n"
        "    if Path(os.environ['WORKER_BLOCKED']).exists(): os._exit(73)\n", encoding="utf-8")
    source = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(shim), str(source)]))
    monkeypatch.setenv("WORKER_ATTEMPTS", str(attempts))
    monkeypatch.setenv("WORKER_BLOCKED", str(blocked))
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    monkeypatch.setattr(module, "_RECOVERY_BACKOFF_INITIAL", .3)
    readiness = Readiness()
    # The recovering subprocess imports the worker before opening IPC.
    supervisor = RuntimeSupervisor(readiness, stub=True, socket_path=str(ipc_dir / "runtime.pipe"),
        max_restarts=1, connect_timeout=10)
    try:
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(supervisor.run_until_ipc_ready(), 30)
        assert readiness.state is ReadinessState.FAILED
        failed = [int(pid) for pid in attempts.read_text().splitlines()]
        assert len(failed) == 2 and all(not psutil.pid_exists(pid) for pid in failed)
        blocked.unlink()
        async with asyncio.timeout(30):
            while not readiness.snapshot()["agent_ready"]:
                await asyncio.sleep(.01)
        assert supervisor.worker_pid not in failed
        assert len(attempts.read_text().splitlines()) >= 3
    finally:
        await supervisor.stop(terminate_worker=True)


@pytest.mark.asyncio
async def test_confirmed_stalled_resident_is_replaced_instead_of_reattached(monkeypatch, tmp_path, ipc_dir):
    import time
    import psutil

    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, stub=True, socket_path=str(ipc_dir / "runtime.pipe"),
        max_restarts=1)
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 15)
        assert await readiness.wait_agent_ready(5)
        old_pid = supervisor.worker_pid
        supervisor._worker_last_beat = time.monotonic() - module._WORKER_STALL_RESTART - 1
        assert await supervisor._classify_worker_stall(time.monotonic())
        async with asyncio.timeout(20):
            while supervisor.worker_pid == old_pid or not readiness.snapshot()["agent_ready"]:
                await asyncio.sleep(.01)
        assert not psutil.pid_exists(old_pid)
    finally:
        await supervisor.stop(terminate_worker=True)


@contextmanager
def _suspend_worker_business_thread(worker):
    import _winapi
    import ctypes
    from ctypes.wintypes import BOOL, DWORD, FILETIME, HANDLE

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_thread = kernel32.OpenThread
    open_thread.argtypes = [DWORD, BOOL, DWORD]
    open_thread.restype = HANDLE
    get_times = kernel32.GetThreadTimes
    get_times.argtypes = [HANDLE, *([ctypes.POINTER(FILETIME)] * 4)]
    get_times.restype = BOOL
    suspend = kernel32.SuspendThread
    suspend.argtypes = [HANDLE]
    suspend.restype = DWORD
    resume = kernel32.ResumeThread
    resume.argtypes = [HANDLE]
    resume.restype = DWORD
    threads = []
    try:
        for thread in worker.threads():
            # THREAD_QUERY_LIMITED_INFORMATION | THREAD_SUSPEND_RESUME
            handle = open_thread(0x0802, False, thread.id)
            if not handle:
                continue
            created, exited, kernel, user = (FILETIME() for _ in range(4))
            if get_times(handle, *(ctypes.byref(value) for value in (created, exited, kernel, user))):
                threads.append(((created.dwHighDateTime << 32) | created.dwLowDateTime, handle))
            else:
                _winapi.CloseHandle(handle)
        # The Worker entry point runs its business loop on the primary thread.
        _, primary = min(threads)
        assert suspend(primary) == 0
        try:
            yield
        finally:
            if worker.is_running():
                assert resume(primary) == 1
    finally:
        for _, handle in threads:
            _winapi.CloseHandle(handle)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows resident named pipe")
@pytest.mark.parametrize(
    "scenario", ["verified", "business_stall", "stale_pid_identity", "stale_native_birth",
                 "lease_still_held", "stale_endpoint"],
)
async def test_new_front_retires_only_verified_unresponsive_worker(monkeypatch, tmp_path, ipc_dir, scenario):
    import _winapi
    import json
    import os
    from pathlib import Path

    import psutil
    from filelock import Timeout

    from jiuwenswarm.server.ipc import client as ipc_client
    from jiuwenswarm.server.ipc import server as ipc_server
    from jiuwenswarm.server.supervisor import resident_lifecycle
    from jiuwenswarm.server.supervisor.shutdown import shutdown_resident_worker

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    socket_path = str(ipc_dir / "runtime.pipe")
    first = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path)
    ready = Readiness()
    second = RuntimeSupervisor(ready, stub=True, socket_path=socket_path, connect_timeout=5)
    old = None
    try:
        await asyncio.wait_for(first.run_until_ipc_ready(), 25)
        assert first.worker_pid is not None
        old = psutil.Process(first.worker_pid)
        await first.stop()
        async with asyncio.timeout(5):
            while not resident_lifecycle._worker_is_idle(socket_path, old.pid):
                await asyncio.sleep(.02)
        if scenario == "business_stall":
            monkeypatch.setattr(module, "_HELLO_TIMEOUT", 2.0)
            with _suspend_worker_business_thread(old):
                conn = await ipc_client.connect_with_retry(socket_path, timeout=3)
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(conn.recv(), timeout=.2)
                assert resident_lifecycle._worker_is_idle(socket_path, old.pid)
                await asyncio.wait_for(second.run_until_ipc_ready(), 25)
                assert await ready.wait_agent_ready(5)
                assert second.worker_pid not in (None, old.pid)
                assert not old.is_running()
            return

        old.suspend()
        if scenario == "stale_endpoint":
            # The record and idle lease describe the old Worker. Connect to
            # another real pipe that completes authentication but sends no HELLO.
            other = ipc_server.IpcServer(str(ipc_dir / "other.pipe"))
            await other.start()
            resolve_peer = ipc_client._windows_pipe_peer
            peers = []

            def observe_other_peer(handle):
                peer = resolve_peer(handle)
                peers.append(peer)
                return peer

            try:
                with monkeypatch.context() as patches:
                    patches.setattr(ipc_client, "endpoint_address", lambda _: ipc_server.endpoint_address(other.path))
                    patches.setattr(ipc_client, "_windows_pipe_peer", observe_other_peer)
                    patches.setattr(module, "_HELLO_TIMEOUT", .5)
                    with pytest.raises(TimeoutError):
                        await second._connect_resident()
                assert peers and all(peer and peer[0] == os.getpid() for peer in peers)
                assert resident_lifecycle._worker_is_idle(socket_path, old.pid)
                assert old.is_running()
                assert second._process is None
            finally:
                await other.close()
            return

        record_path = Path(socket_path + ".worker.json")
        if scenario in {"stale_pid_identity", "stale_native_birth"}:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            if scenario == "stale_pid_identity":
                record["process_created"] -= 60
            else:
                record["windows_birth"] += 1
            record_path.write_text(json.dumps(record), encoding="utf-8")
        if scenario == "lease_still_held":
            file_lock = resident_lifecycle.FileLock

            def retained_lease(path, *args, **kwargs):
                if path == socket_path + ".owner.lock":
                    raise Timeout(path)
                return file_lock(path, *args, **kwargs)

            monkeypatch.setattr(resident_lifecycle, "FileLock", retained_lease)

        if scenario == "verified":
            await asyncio.wait_for(second.run_until_ipc_ready(), 25)
            assert await ready.wait_agent_ready(5)
            assert second.worker_pid not in (None, old.pid)
            assert not old.is_running()
            assert not Path(socket_path + ".retiring.json").exists()
        else:
            with pytest.raises(TimeoutError, match="runtime worker ipc not ready"):
                await second._connect_resident()
            assert second.worker_pid is None
            assert second._process is None
            assert old.is_running() == (scenario in {"stale_pid_identity", "stale_native_birth"})
    finally:
        if old is not None and old.is_running():
            old.resume()
        await first.stop()
        await second.stop(terminate_worker=True)
        if old is not None and old.is_running():
            await shutdown_resident_worker(socket_path=socket_path)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows resident named pipe")
@pytest.mark.parametrize("interruption", ["timeout", "cancel"])
async def test_retirement_exit_requirement_survives_interruption(monkeypatch, tmp_path, ipc_dir, interruption):
    import _winapi
    import json
    import time
    from pathlib import Path

    import psutil

    from jiuwenswarm.server.supervisor import resident_lifecycle
    from jiuwenswarm.server.supervisor.shutdown import shutdown_resident_worker

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    socket_path = str(ipc_dir / "runtime.pipe")
    first = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path)
    second = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path, connect_timeout=.3)
    old = None
    try:
        await asyncio.wait_for(first.run_until_ipc_ready(), 25)
        assert first.worker_pid is not None
        old = psutil.Process(first.worker_pid)
        await first.stop()
        async with asyncio.timeout(5):
            while not resident_lifecycle._worker_is_idle(socket_path, old.pid):
                await asyncio.sleep(.02)
        old.suspend()
        record = json.loads(Path(socket_path + ".worker.json").read_text(encoding="utf-8"))
        peer = old.pid, record["windows_birth"]

        signal_issued = asyncio.Event()
        with monkeypatch.context() as patches:
            # The termination request returns, but the process remains alive.
            patches.setattr(_winapi, "TerminateProcess", lambda handle, code: signal_issued.set())
            deadline = time.monotonic() + (.15 if interruption == "timeout" else 10)
            task = asyncio.create_task(
                resident_lifecycle.retire_unresponsive_worker(socket_path, peer, deadline=deadline),
            )
            try:
                await asyncio.wait_for(signal_issued.wait(), 5)
                if interruption == "cancel":
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                else:
                    assert not await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        if interruption == "cancel":
            requests = []

            def deny_repeat(handle, code):
                requests.append(code)
                raise PermissionError("repeat termination denied")

            with monkeypatch.context() as patches:
                patches.setattr(_winapi, "TerminateProcess", deny_repeat)
                assert not await resident_lifecycle.retire_unresponsive_worker(
                    socket_path, peer, deadline=time.monotonic() + 1,
                )
            assert requests == [1]

        async def unexpected_spawn(self):
            pytest.fail("Replacement started before the old process exited")

        # Model a free endpoint before the old process finishes exiting.
        monkeypatch.setattr(module, "endpoint_is_listening", lambda path: False)
        monkeypatch.setattr(WorkerProcess, "spawn", unexpected_spawn)
        with pytest.raises(TimeoutError, match="Worker process did not exit"):
            await second._connect_resident()
        assert old.is_running()
    finally:
        if old is not None and old.is_running():
            old.resume()
        await first.stop()
        await second.stop(terminate_worker=True)
        if old is not None and old.is_running():
            await shutdown_resident_worker(socket_path=socket_path)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows resident named pipe")
async def test_idle_endpoint_can_start_when_worker_identity_record_is_unwritable(monkeypatch, tmp_path, ipc_dir):
    from pathlib import Path

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    socket_path = str(ipc_dir / "runtime.pipe")
    Path(socket_path + ".worker.json").mkdir()
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, stub=True, socket_path=socket_path)
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 25)
        assert await readiness.wait_agent_ready(5)
    finally:
        await supervisor.stop(terminate_worker=True)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows resident named pipe")
@pytest.mark.parametrize("failure", ["worker_resumed", "termination_denied"])
async def test_unissued_retirement_does_not_leave_exit_requirement(monkeypatch, tmp_path, ipc_dir, failure):
    import _winapi
    import json
    import time
    from pathlib import Path

    import psutil

    from jiuwenswarm.server.supervisor import resident_lifecycle
    from jiuwenswarm.server.supervisor.shutdown import shutdown_resident_worker

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    socket_path = str(ipc_dir / "runtime.pipe")
    first = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path)
    second = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path)
    old = None
    suspended = False
    try:
        await asyncio.wait_for(first.run_until_ipc_ready(), 25)
        assert first.worker_pid is not None
        old = psutil.Process(first.worker_pid)
        await first.stop()
        async with asyncio.timeout(5):
            while not resident_lifecycle._worker_is_idle(socket_path, old.pid):
                await asyncio.sleep(.02)
        old.suspend()
        suspended = True
        record = json.loads(Path(socket_path + ".worker.json").read_text(encoding="utf-8"))
        peer = old.pid, record["windows_birth"]

        with monkeypatch.context() as patches:
            if failure == "worker_resumed":
                idle = iter((True, False))
                patches.setattr(resident_lifecycle, "_worker_is_idle", lambda *_: next(idle))

            def terminate(handle, code):
                if failure == "worker_resumed":
                    pytest.fail("Terminated a Worker after losing its idle proof")
                raise PermissionError("termination denied")

            patches.setattr(_winapi, "TerminateProcess", terminate)
            assert not await resident_lifecycle.retire_unresponsive_worker(
                socket_path, peer, deadline=time.monotonic() + 1,
            )

        assert old.is_running()
        assert not Path(socket_path + ".retiring.json").exists()
        old.resume()
        suspended = False
        await asyncio.wait_for(second.run_until_ipc_ready(), 15)
        assert second.worker_pid == old.pid
    finally:
        if suspended and old is not None and old.is_running():
            old.resume()
        await first.stop()
        await second.stop(terminate_worker=True)
        if old is not None and old.is_running():
            await shutdown_resident_worker(socket_path=socket_path)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows resident named pipe")
async def test_invalid_retirement_record_allows_reattach_but_blocks_spawn(monkeypatch, tmp_path, ipc_dir):
    from pathlib import Path

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    socket_path = str(ipc_dir / "runtime.pipe")
    first = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path)
    second = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path)
    third = RuntimeSupervisor(Readiness(), stub=True, socket_path=socket_path)
    marker = Path(socket_path + ".retiring.json")
    try:
        await asyncio.wait_for(first.run_until_ipc_ready(), 25)
        await first.stop()
        marker.write_text("{", encoding="utf-8")
        await asyncio.wait_for(second.run_until_ipc_ready(), 15)
        assert second.worker_pid == first.worker_pid
        await second.stop(terminate_worker=True)

        async def unexpected_spawn(self):
            pytest.fail("Replaced a Worker without a readable exit requirement")

        monkeypatch.setattr(WorkerProcess, "spawn", unexpected_spawn)
        with pytest.raises(ValueError):
            await third._connect_resident()
        assert marker.read_text(encoding="utf-8") == "{"
    finally:
        marker.unlink(missing_ok=True)
        await first.stop()
        await second.stop(terminate_worker=True)
        await third.stop()


@pytest.mark.asyncio
async def test_startup_wedge_disarmed_by_ready_and_failed():
    import time

    supervisor = RuntimeSupervisor(Readiness())
    try:
        started = time.monotonic()
        supervisor._startup_ready_started = started
        assert not await supervisor._classify_startup_wedge(started + 1)
        supervisor._startup_ready_started = started - 601
        assert await supervisor._classify_startup_wedge(time.monotonic())
        assert supervisor._unhealthy_reason == "runtime worker startup not ready"
        assert supervisor._unhealthy_code == "WORKER_STARTUP_TIMEOUT"
        supervisor._worker_reached_ready = True
        supervisor._startup_ready_started = started - 601
        assert not await supervisor._classify_startup_wedge(time.monotonic())
        supervisor._fatal = True
        assert not await supervisor._classify_startup_wedge(time.monotonic())
        supervisor._fatal = False
        # An explicit FAILED frame answers the startup budget and disarms it.
        supervisor._startup_ready_started = time.monotonic()
        supervisor._apply_readiness({"state": "FAILED", "reason": "runtime load failed"})
        assert supervisor._startup_ready_started is None
    finally:
        await supervisor.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("ipc_mode", ["resident", "front_loopback"])
async def test_silently_wedged_worker_is_replaced_and_budget_exhausts_to_failed(
    monkeypatch, tmp_path, ipc_dir, ipc_mode,
):
    """A Worker that never reports readiness is replaced by the startup watchdog.

    The stub answers HELLO and heartbeats but delays AGENT_READY beyond the
    shrunken budget, so only the startup wedge check can retire it. The
    replacement is evidenced by stable lifecycle events — a second spawn plus
    the wedge diagnostic — and an exhausted restart budget converges readiness
    to FAILED.
    """
    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", ipc_mode)
    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    monkeypatch.setattr(module, "_WATCHDOG_INTERVAL", .1)
    monkeypatch.setattr(module, "_WORKER_STARTUP_READY_WARN", .3)
    monkeypatch.setattr(module, "_WORKER_STARTUP_READY_RESTART", .8)
    monkeypatch.setattr(module, "_RECOVERY_BACKOFF_INITIAL", 3600)
    spawns = []
    original_spawn = WorkerProcess.spawn

    async def counting_spawn(process):
        spawns.append(process)
        await original_spawn(process)

    monkeypatch.setattr(WorkerProcess, "spawn", counting_spawn)
    diagnostics = []
    original_diagnostics = RuntimeSupervisor._log_diagnostics

    def recording_diagnostics(self, reason):
        diagnostics.append(reason)
        original_diagnostics(self, reason)

    monkeypatch.setattr(RuntimeSupervisor, "_log_diagnostics", recording_diagnostics)
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, stub=True, stub_ready_delay=30,
        socket_path=str(ipc_dir / "runtime.pipe"), max_restarts=1, connect_timeout=10)
    try:
        await asyncio.wait_for(supervisor.run_until_ipc_ready(), 15)
        async with asyncio.timeout(30):
            while readiness.state is not ReadinessState.FAILED:
                await asyncio.sleep(.02)
        assert len(spawns) >= 2
        assert "worker startup not ready" in diagnostics
    finally:
        await supervisor.stop(terminate_worker=True)
