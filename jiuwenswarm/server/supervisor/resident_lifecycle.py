# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Validated retirement of a resident Worker before replacement or upgrade."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import psutil
from filelock import FileLock, Timeout

from jiuwenswarm.common.process_identity import (
    LegacyProcessCreationTimeMismatch,
    ProcessIdentity,
    WindowsProcessIdentity,
    process_identity_matches,
    read_process_identity,
    validate_process_identity,
    windows_process_birth_time,
)
from jiuwenswarm.server.ipc.stream import StreamConnection
from jiuwenswarm.server.supervisor.identity import data_scope, deployment_scope


logger = logging.getLogger(__name__)


class WorkerShutdownIncomplete(RuntimeError):
    """Exit was observed, but graceful persistence was not confirmed."""


class LegacyWorkerUnowned(RuntimeError):
    """An operator must explicitly select a legacy Python Worker before shutdown."""


@asynccontextmanager
async def startup_lock(socket_path: str, deadline: float):
    path = Path(socket_path + ".startup.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(path), timeout=0, thread_local=False)
    while True:
        try:
            lock.acquire()
            break
        except Timeout:
            if time.monotonic() >= deadline:
                raise TimeoutError("worker election timed out") from None
            await asyncio.sleep(.025)
    try:
        yield
    finally:
        lock.release()


def _peer_matches(process: psutil.Process, socket_path: str) -> None:
    """OS-level proof that ``process`` is our Worker bound to ``socket_path``.

    Deliberately independent of HELLO's ``process_created``: create_time can
    drift between psutil / build versions, while executable, argv and socket
    stay stable. Reused both to validate a live peer and to safely reclaim a
    leftover Worker whose reported identity no longer lines up.
    """
    if process.username() != psutil.Process().username():
        raise RuntimeError("Worker lifecycle refused a different user")
    executable = os.path.normcase(str(Path(process.exe()).resolve()))
    expected = {os.path.normcase(str(Path(sys.executable).resolve()))}
    if not getattr(sys, "frozen", False):
        expected.add(os.path.normcase(str(Path(getattr(sys, "_base_executable", sys.executable)).resolve())))
        if sys.platform == "darwin" and executable not in expected:
            # Framework Python execs Python.app behind its launcher path.
            # Compare with our own OS executable, retaining all peer checks.
            expected.add(os.path.normcase(str(Path(psutil.Process().exe()).resolve())))
    argv = process.cmdline()
    if executable not in expected or argv[1:3] != ["-m", "jiuwenswarm.server.worker.main"]:
        raise RuntimeError("Worker lifecycle refused an unrelated process")
    if ("--socket" not in argv
            or argv[argv.index("--socket") + 1:argv.index("--socket") + 2] != [socket_path]):
        raise RuntimeError("Worker lifecycle refused an unrelated process")


def worker_process(
    hello: dict,
    socket_path: str,
    *,
    allow_legacy: bool = False,
    expected_pid: int | None = None,
    connected_peer_pid: int | None = None,
) -> tuple[psutil.Process, ProcessIdentity]:
    """Establish ownership from the OS as well as the peer's HELLO fields."""
    if not isinstance(hello, dict) or hello.get("kind") != "hello":
        raise RuntimeError("Worker lifecycle refused an unknown IPC protocol")
    if type(hello.get("protocol")) is not int or hello.get("protocol") not in (1, 2):
        raise RuntimeError("Worker lifecycle refused an invalid IPC protocol version")
    legacy = hello.get("deployment_scope") is None
    if legacy and not allow_legacy:
        raise RuntimeError("Worker lifecycle requires a deployment identity")
    if not legacy and (hello.get("deployment_scope") != deployment_scope()
                       or hello.get("data_scope") != data_scope()):
        raise RuntimeError("Worker lifecycle refused a different deployment")
    if legacy and hello.get("data_scope") not in (None, data_scope()):
        raise RuntimeError("Worker lifecycle refused a different data scope")
    pid = hello.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool):
        raise RuntimeError("Worker lifecycle refused an invalid PID")
    if expected_pid is not None and pid != expected_pid:
        raise RuntimeError("Worker PID does not match the explicitly selected legacy process")
    if pid <= 0 or pid == os.getpid():
        raise RuntimeError("Worker lifecycle refused an invalid PID")
    try:
        process = psutil.Process(pid)
        try:
            created = validate_process_identity(pid, hello, process=process)
        except LegacyProcessCreationTimeMismatch:
            if pid != connected_peer_pid:
                raise
            # Continue with the local OS birth identity, including for exit checks.
            created = read_process_identity(pid, process=process)
        _peer_matches(process, socket_path)
        if legacy and not getattr(sys, "frozen", False) and expected_pid is None:
            # One interpreter can import either a source checkout or a wheel.
            # Neither cwd nor the caller's package location proves the peer's
            # loaded deployment. Frozen peers are bound to their OS executable.
            raise LegacyWorkerUnowned(
                f"Legacy Python Worker PID={pid} at {socket_path} has no deployment identity. "
                "Its process was left running. After checking its installation, stop that "
                f"specific Worker with: jiuwenswarm-stop --legacy-worker-pid {pid}"
            )
        return process, created
    except (psutil.Error, OSError) as exc:
        raise RuntimeError(f"Worker HELLO pid={pid} process ownership could not be established: {exc}") from exc


def _alive(process: psutil.Process, created: ProcessIdentity) -> bool:
    try:
        if not process_identity_matches(process.pid, created):
            raise RuntimeError("Worker PID identity changed")
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


async def _wait_exit(process: psutil.Process, created: ProcessIdentity, deadline: float) -> None:
    while _alive(process, created):
        if time.monotonic() >= deadline:
            raise TimeoutError("Worker process did not exit before the shutdown deadline")
        await asyncio.sleep(min(.025, max(.001, deadline - time.monotonic())))


async def _wait_lifetime_lease_release(socket_path: str, deadline: float) -> None:
    lease = FileLock(socket_path + ".owner.lock", timeout=0, thread_local=False)
    while True:
        try:
            lease.acquire()
        except Timeout as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Worker IPC lifetime lease is still held") from exc
            await asyncio.sleep(min(.025, remaining))
        else:
            lease.release()
            return


# Windows process access rights.
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_INVALID_PARAMETER = 87


def remember_resident_worker(
    socket_path: str, hello: dict, created: ProcessIdentity, peer: WindowsProcessIdentity | None,
) -> None:
    """Save the validated Worker identity bound to the native pipe peer."""

    from jiuwenswarm.common.config_persistence import atomic_write

    if peer is None or peer[0] != hello["pid"]:
        return
    record = {key: hello[key] for key in ("kind", "protocol", "pid", "deployment_scope", "data_scope")}
    record.update(process_created=created, socket_path=socket_path, windows_birth=peer[1])
    try:
        atomic_write(Path(socket_path + ".worker.json"), json.dumps(record).encode("utf-8"))
    except OSError:
        logger.warning("Could not record resident Worker identity for %s", socket_path, exc_info=True)


async def _wait_windows_exit(handle: int, deadline: float) -> None:
    import _winapi

    while _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Worker process did not exit before the shutdown deadline")
        await asyncio.sleep(min(.025, remaining))


def _clear_retirement_record(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not clear Worker retirement record at %s", path, exc_info=True)


def _read_retirement_record(path: Path) -> tuple[int, int] | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(record, dict):
        raise RuntimeError("Invalid resident Worker retirement record")
    pid, birth = record.get("pid"), record.get("birth")
    if type(pid) is not int or type(birth) is not int:
        raise RuntimeError("Invalid resident Worker retirement record")
    if pid <= 0 or birth <= 0:
        raise RuntimeError("Invalid resident Worker retirement record")
    return pid, birth


async def wait_for_resident_retirement(socket_path: str, *, deadline: float) -> None:
    """Keep an interrupted retirement in force before starting a replacement."""
    import _winapi

    path = Path(socket_path + ".retiring.json")
    record = _read_retirement_record(path)
    if record is None:
        return
    pid, birth = record
    try:
        handle = _winapi.OpenProcess(
            _winapi.SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid,
        )
    except OSError as exc:
        if exc.winerror != _ERROR_INVALID_PARAMETER:
            raise
    else:
        try:
            if (_winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0
                    and windows_process_birth_time(handle) == birth):
                await _wait_windows_exit(handle, deadline)
        finally:
            _winapi.CloseHandle(handle)
    _clear_retirement_record(path)


def _worker_is_idle(socket_path: str, pid: int) -> bool:
    import _winapi
    import ctypes
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPVOID

    from jiuwenswarm.server.ipc.server import resident_idle_lease_path

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                    ("offset", DWORD), ("offset_high", DWORD), ("event", HANDLE)]

    path = resident_idle_lease_path(socket_path, pid)
    share_read_write = 0x0003
    open_reparse_point = 0x00200000
    try:
        handle = _winapi.CreateFile(
            path, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, share_read_write,
            0, _winapi.OPEN_EXISTING, open_reparse_point, 0,
        )
    except OSError:
        # Missing files, sharing violations and access failures prove nothing.
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_info = kernel32.GetFileInformationByHandleEx
        get_info.argtypes = [HANDLE, ctypes.c_int, LPVOID, DWORD]
        get_info.restype = BOOL
        file_attribute_tag_info = 9
        reparse_point_attribute = 0x0400
        attributes_and_tag = (DWORD * 2)()
        if (not get_info(handle, file_attribute_tag_info, attributes_and_tag, ctypes.sizeof(attributes_and_tag))
                or attributes_and_tag[0] & reparse_point_attribute):
            return False
        lock_byte_range = kernel32.LockFileEx
        lock_byte_range.argtypes = [HANDLE, DWORD, DWORD, DWORD, DWORD, ctypes.POINTER(Overlapped)]
        lock_byte_range.restype = BOOL
        exclusive_nonblocking = 0x0003
        lock_violation = 33
        # Match FileLock's lock on byte 0. Closing the handle releases our probe.
        if lock_byte_range(handle, exclusive_nonblocking, 0, 1, 0, ctypes.byref(Overlapped())):
            return False
        return ctypes.get_last_error() == lock_violation
    finally:
        _winapi.CloseHandle(handle)


async def retire_unresponsive_worker(
    socket_path: str, peer: WindowsProcessIdentity | None, *, deadline: float,
) -> bool:
    """Retire only the verified resident that owns the endpoint and is waiting for a Front."""
    import _winapi

    from jiuwenswarm.common.config_persistence import atomic_write

    if peer is None:
        return False
    try:
        path = Path(socket_path + ".worker.json")
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("socket_path") != socket_path:
            raise RuntimeError("Worker identity record does not match the endpoint")
        if (record.get("pid"), record.get("windows_birth")) != peer:
            return False
        process, created = worker_process(record, socket_path)
        handle = _winapi.OpenProcess(
            _winapi.SYNCHRONIZE | _PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION,
            False, process.pid,
        )
        try:
            birth = windows_process_birth_time(handle)
            if birth != peer[1] or created != record.get("process_created"):
                return False
            if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_TIMEOUT or not _alive(process, created):
                return False
            if not _worker_is_idle(socket_path, process.pid):
                return False
            retirement_path = Path(socket_path + ".retiring.json")
            previous = _read_retirement_record(retirement_path)
            new_request = previous != (process.pid, birth)
            if new_request:
                if previous is not None:
                    await wait_for_resident_retirement(socket_path, deadline=deadline)
                    if not _alive(process, created) or not _worker_is_idle(socket_path, process.pid):
                        return False
                # Commit the exit requirement before issuing the asynchronous signal.
                pending = {"pid": process.pid, "birth": birth}
                atomic_write(retirement_path, json.dumps(pending).encode("utf-8"))
            signalled = False
            try:
                if not _worker_is_idle(socket_path, process.pid):
                    return False
                logger.warning("Forcing exit of unresponsive resident Worker PID=%s after IPC timeout", process.pid)
                _winapi.TerminateProcess(handle, 1)
                signalled = True
            finally:
                # Leave earlier or accepted requests in force if this attempt fails.
                if new_request and not signalled:
                    _clear_retirement_record(retirement_path)
            await _wait_windows_exit(handle, deadline)
            with FileLock(socket_path + ".owner.lock", timeout=0, thread_local=False):
                pass
            _clear_retirement_record(retirement_path)
        finally:
            _winapi.CloseHandle(handle)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RuntimeError, psutil.Error, Timeout) as exc:
        logger.warning("Could not retire unresponsive resident Worker at %s: %s", socket_path, exc)
        return False
    return True


async def retire_worker(connection, hello: dict, socket_path: str, *, deadline: float,
                        allow_legacy: bool = False, expected_pid: int | None = None) -> dict:
    """Observe exit and lease release before reporting incomplete persistence."""
    try:
        process, created = worker_process(hello, socket_path, allow_legacy=allow_legacy, expected_pid=expected_pid)
    except LegacyProcessCreationTimeMismatch:
        if sys.platform != "darwin" or not isinstance(connection, StreamConnection):
            raise
        connected_peer_pid = await asyncio.wait_for(
            connection.macos_unix_peer_pid(), max(.001, deadline - time.monotonic()),
        )
        if connected_peer_pid != hello["pid"]:
            raise
        process, created = worker_process(
            hello, socket_path, allow_legacy=allow_legacy, expected_pid=expected_pid,
            connected_peer_pid=connected_peer_pid,
        )
    grace = deadline - min(1.0, max(0.0, deadline - time.monotonic()) / 5)
    outcome = None
    error = None
    try:
        await asyncio.wait_for(connection.send({"kind": "shutdown"}), max(.001, grace - time.monotonic()))
        while time.monotonic() < grace:
            frame = await asyncio.wait_for(connection.recv(), max(.001, grace - time.monotonic()))
            if frame.get("kind") == "shutdown.done":
                outcome = frame
                break
    except (OSError, RuntimeError, asyncio.IncompleteReadError) as exc:
        error = exc
    incomplete = None
    try:
        await _wait_exit(process, created, grace)
    except TimeoutError:
        if _alive(process, created):
            try:
                children = process.children(recursive=True)
            except (psutil.Error, OSError):
                # Failure to inspect descendants must not skip the owned root.
                children = []
            for child in reversed(children):
                try:
                    born = read_process_identity(child.pid, process=child)
                    if _alive(child, born):
                        child.kill()
                except (psutil.Error, OSError, RuntimeError):
                    continue
            if _alive(process, created):
                process.kill()
        await _wait_exit(process, created, deadline)
        incomplete = "Worker forced to exit; graceful shutdown/persistence incomplete"
    if incomplete is None:
        if outcome is not None and outcome.get("ok") is not True:
            incomplete = f"Worker reported incomplete shutdown: {outcome.get('error', '')}"
        elif outcome is None and (hello.get("protocol") != 1 or hello.get("shutdown_ack") is True):
            incomplete = "Worker exited without a shutdown acknowledgement"
    # The Worker releases this lifetime lease before exit. Hold the startup
    # lock in the caller until the replacement has also passed HELLO validation.
    # Exit observation can precede the final lease release. Keep the original
    # retirement deadline and refuse replacement if the lease remains held.
    await _wait_lifetime_lease_release(socket_path, deadline)
    if incomplete is not None:
        raise WorkerShutdownIncomplete(incomplete) from error
    return outcome or {"kind": "shutdown.done", "ok": True, "legacy": True}


def _unlink_stale_socket(socket_path: str) -> None:
    """Best-effort removal of a socket name left behind by a reaped Worker."""
    try:
        Path(socket_path).unlink()
    except OSError:
        pass


async def force_retire_worker(socket_path: str, hello: dict, *, deadline: float) -> bool:
    """Reclaim a leftover Worker whose ``process_created`` no longer matches.

    ``Worker PID identity changed`` means create_time alone can no longer prove
    ownership, which normally leaves a replaced build wedged. Force-retire only
    when the OS-level peer checks still identify the process as our Worker, so
    an upgrade cannot be blocked by its own stale resident Worker. When the PID
    now belongs to an unrelated (reused) process, leave it untouched and return
    ``False`` rather than risk killing an innocent process.
    """
    pid = hello.get("pid") if isinstance(hello, dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid():
        return False
    try:
        process = psutil.Process(pid)
    except psutil.NoSuchProcess:
        # The reported Worker is already gone; only its socket name remains.
        _unlink_stale_socket(socket_path)
        return True
    try:
        _peer_matches(process, socket_path)
    except (psutil.Error, OSError, RuntimeError):
        return False
    try:
        children = process.children(recursive=True)
    except (psutil.Error, OSError):
        children = []
    for child in reversed(children):
        try:
            child.kill()
        except (psutil.Error, OSError):
            continue
    try:
        process.terminate()
    except psutil.NoSuchProcess:
        _unlink_stale_socket(socket_path)
        return True
    grace = deadline - min(1.0, max(0.0, deadline - time.monotonic()) / 2)
    try:
        await asyncio.to_thread(process.wait, max(0.0, grace - time.monotonic()))
    except psutil.TimeoutExpired:
        process.kill()
        try:
            await asyncio.to_thread(process.wait, max(0.0, deadline - time.monotonic()))
        except psutil.TimeoutExpired:
            return False
    except psutil.NoSuchProcess:
        pass
    _unlink_stale_socket(socket_path)
    return True
