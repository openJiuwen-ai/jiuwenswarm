# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""IPC client owned by the Runtime Supervisor."""

from __future__ import annotations

import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import partial
from typing import AsyncIterator

from jiuwenswarm.common.process_identity import WindowsProcessIdentity, windows_process_birth_time
from jiuwenswarm.server.ipc.io_loop import ipc_io
from jiuwenswarm.server.ipc.stream import (
    _PIPE_AUTHKEY,
    IpcConnection,
    PipeConnection,
    StreamConnection,
    endpoint_address,
)

_PIPE_CONNECT_POOL = ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="runtime-ipc-connect"
)


class _PipePeerObservation:
    """Record the kernel peer even when pipe authentication times out."""

    def __init__(self, socket_path: str) -> None:
        self.socket_path = socket_path
        self.identities: list[WindowsProcessIdentity | None] = []

    def peer(self) -> WindowsProcessIdentity | None:
        # The executor may still publish results from cancelled connect attempts.
        observed = set(tuple(self.identities))
        return observed.pop() if len(observed) == 1 else None


_pipe_peer_observation: ContextVar[_PipePeerObservation | None] = ContextVar("pipe_peer_observation", default=None)


@asynccontextmanager
async def observe_resident_pipe_peer(socket_path: str) -> AsyncIterator[_PipePeerObservation]:
    observation = _PipePeerObservation(socket_path)
    token = _pipe_peer_observation.set(observation)
    try:
        yield observation
    finally:
        _pipe_peer_observation.reset(token)


def _windows_pipe_peer(handle: int) -> WindowsProcessIdentity | None:
    import _winapi
    import ctypes
    from ctypes.wintypes import BOOL, DWORD, HANDLE

    get_server_pid = ctypes.WinDLL("kernel32", use_last_error=True).GetNamedPipeServerProcessId
    get_server_pid.argtypes = [HANDLE, ctypes.POINTER(DWORD)]
    get_server_pid.restype = BOOL
    pid = DWORD()
    if not get_server_pid(handle, ctypes.byref(pid)) or not pid.value:
        return None
    process_query_limited_information = 0x1000
    try:
        process = _winapi.OpenProcess(_winapi.SYNCHRONIZE | process_query_limited_information, False, pid.value)
        try:
            if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
                return pid.value, windows_process_birth_time(process)
        finally:
            _winapi.CloseHandle(process)
    except OSError:
        # Missing peer evidence must never authorize retirement.
        return None
    return None


def _open_pipe(address: str, observation: _PipePeerObservation | None):
    from multiprocessing.connection import Client, PipeClient, answer_challenge, deliver_challenge

    if observation is None:
        return Client(address, "AF_PIPE", _PIPE_AUTHKEY), None
    raw = PipeClient(address)
    try:
        peer = _windows_pipe_peer(raw.fileno())
        observation.identities.append(peer)
        # Keep the stdlib Client's mutual authentication ordering.
        answer_challenge(raw, _PIPE_AUTHKEY)
        deliver_challenge(raw, _PIPE_AUTHKEY)
        return raw, peer
    except BaseException:
        raw.close()
        raise


@ipc_io
async def connect(path: str) -> IpcConnection:
    if os.name == "nt":
        return await _connect_pipe(path)
    reader, writer = await asyncio.open_unix_connection(path)
    return StreamConnection(reader, writer)


async def _connect_pipe(path: str) -> IpcConnection:
    address = endpoint_address(path)
    observation = _pipe_peer_observation.get()
    if observation is not None and path != observation.socket_path:
        observation = None
    connecting = asyncio.get_running_loop().run_in_executor(
        _PIPE_CONNECT_POOL, partial(_open_pipe, address, observation)
    )
    try:
        raw, peer = await asyncio.shield(connecting)
    except asyncio.CancelledError:
        def close_late(task):
            if not task.cancelled() and task.exception() is None:
                task.result()[0].close()
        connecting.add_done_callback(close_late)
        raise
    return PipeConnection(raw, server_identity=peer)


def endpoint_is_listening(path: str) -> bool:
    """Return True when a Worker has already bound this endpoint.

    POSIX checks the lifetime owner lease. Windows named pipes are not files, so this
    waits briefly for a pipe instance without connecting to it.
    """
    if os.path.exists(path + ".owner.lock"):
        # The lifetime lease also detects a busy Windows pipe instance, for
        # which WaitNamedPipeW returns false while its Front is disconnecting.
        from filelock import FileLock, Timeout
        lease = FileLock(path + ".owner.lock", timeout=0)
        try:
            with lease:
                return False
        except Timeout:
            return True
    if os.name != "nt":
        return False
    return _windows_pipe_is_listening(endpoint_address(path))


def _windows_pipe_is_listening(address: str) -> bool:
    import ctypes

    wait = ctypes.windll.kernel32.WaitNamedPipeW
    wait.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    wait.restype = ctypes.c_int
    return bool(wait(address, 1))


async def try_connect(path: str, *, timeout: float = 0.5) -> IpcConnection | None:
    """Return a connection when a Worker is already listening, else ``None``."""
    if os.name != "nt" and not os.path.exists(path):
        return None
    try:
        return await asyncio.wait_for(connect(path), timeout=timeout)
    except (OSError, asyncio.TimeoutError):
        return None


async def connect_with_retry(path: str, *, timeout: float) -> IpcConnection:
    """Wait until the spawned Worker binds and accepts."""
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return await asyncio.wait_for(connect(path), timeout=max(.001, deadline - time.monotonic()))
        except (OSError, asyncio.TimeoutError) as exc:
            last_error = exc
            await asyncio.sleep(0.05)
    raise TimeoutError(f"runtime worker ipc not ready: {path}") from last_error
