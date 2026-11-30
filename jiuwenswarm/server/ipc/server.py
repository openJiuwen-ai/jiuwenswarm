# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""IPC listener owned by the Runtime Worker.

The socket is single-user. On POSIX it is mode 0600, and on Linux a peer
whose uid does not match this process is rejected. Windows named pipes use
the listener authkey. This is the desktop/single-user host boundary, not a
multi-user access-control system.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path

from jiuwenswarm.server.ipc.io_loop import ipc_io
from jiuwenswarm.server.ipc.stream import (
    _PIPE_AUTHKEY,
    IpcConnection,
    PipeConnection,
    StreamConnection,
    endpoint_address,
)

logger = logging.getLogger(__name__)


def _restrict_runtime_dir(parent: Path) -> None:
    """Tighten ``~/.jiuwenswarm/run`` when the socket lives there."""
    from jiuwenswarm.common.utils import get_user_workspace_dir

    run_dir = get_user_workspace_dir() / "run"
    if parent != run_dir:
        return
    try:
        os.chmod(parent, 0o700)
    except OSError:
        logger.warning("[IPC] failed to restrict runtime directory: %s", parent)


def _peer_uid_allowed(sock: object) -> bool:
    """Allow the connection when peer credentials are unavailable or match."""
    uid = _peer_uid(sock)
    if uid is None:
        return True
    return uid == os.getuid()


def _peer_uid(sock: object) -> int | None:
    import socket
    import struct

    getsockopt = getattr(sock, "getsockopt", None)
    if not callable(getsockopt):
        return None
    so_peercred = getattr(socket, "SO_PEERCRED", None)
    if so_peercred is None:
        return None
    try:
        raw = getsockopt(socket.SOL_SOCKET, so_peercred, struct.calcsize("3i"))
    except (OSError, AttributeError):
        return None
    _pid, uid, _gid = struct.unpack("3i", raw)
    return int(uid)


def resident_idle_lease_path(socket_path: str, pid: int) -> str:
    return f"{socket_path}.idle-{pid}.lock"


class IpcServer:
    """Accept supervisor connections on a Unix socket or a Windows named pipe."""

    reconnectable = True
    generation: int | None = None

    def __init__(self, path: str) -> None:
        self.path = path
        self._queue: asyncio.Queue[IpcConnection] = asyncio.Queue()
        self._unix: asyncio.AbstractServer | None = None
        self._listener: object | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._released = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._owner_lease: object | None = None
        self._idle_lease: object | None = None
        self._idle_lease_lock = threading.Lock()

    @ipc_io
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        from filelock import FileLock

        lease_path = Path(self.path + ".owner.lock")
        lease_path.parent.mkdir(parents=True, exist_ok=True)
        lease = FileLock(str(lease_path), timeout=0, thread_local=False)
        lease.acquire()
        self._owner_lease = lease
        try:
            if os.name == "nt":
                await self._start_pipe()
            else:
                await self._start_unix()
        except BaseException:
            lease.release()
            self._owner_lease = None
            raise

    async def _start_unix(self) -> None:
        target = Path(self.path)
        if len(str(target)) >= 100:
            raise OSError(f"unix socket path is too long: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        _restrict_runtime_dir(target.parent)
        if target.exists():
            target.unlink()
        previous_umask = os.umask(0o077)
        try:
            self._unix = await asyncio.start_unix_server(self._on_unix, path=str(target))
        finally:
            os.umask(previous_umask)
        try:
            os.chmod(target, 0o600)
        except OSError:
            logger.warning("[IPC] failed to restrict socket permissions: %s", target)
        logger.info("[IPC] listening on unix socket %s", target)

    async def _start_pipe(self) -> None:
        from multiprocessing.connection import Listener

        address = endpoint_address(self.path)
        self._listener = Listener(address, family="AF_PIPE", authkey=_PIPE_AUTHKEY)
        self._thread = threading.Thread(
            target=self._accept_pipe, name="runtime-ipc-pipe", daemon=True
        )
        self._thread.start()
        logger.info("[IPC] listening on named pipe %s", address)

    def _accept_pipe(self) -> None:
        listener = self._listener
        loop = self._loop
        if listener is None or loop is None:
            return
        accept = getattr(listener, "accept", None)
        while not self._closed and callable(accept):
            try:
                raw = accept()
            except (OSError, EOFError):
                return
            if self._closed:
                close = getattr(raw, "close", None)
                if callable(close):
                    close()
                return
            conn = PipeConnection(raw)
            asyncio.run_coroutine_threadsafe(self._queue.put(conn), loop)

    async def _on_unix(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("socket")
        if not _peer_uid_allowed(peer):
            logger.warning("[IPC] rejected connection from a different user")
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            return
        await self._queue.put(StreamConnection(reader, writer))

    @ipc_io
    async def _take_connection(self) -> IpcConnection:
        return await self._queue.get()

    async def accept(self) -> IpcConnection:
        if os.name != "nt":
            return await self._take_connection()
        # Keep the idle proof until the business loop resumes to send HELLO.
        # The transport loop can dequeue a connection even if this loop stalls.
        lease = self._acquire_idle_lease()
        return await self._take_connection()

    def confirm_connection(self) -> None:
        """End the idle proof only after the business loop completes HELLO."""
        self._release_idle_lease()

    def _acquire_idle_lease(self):
        from filelock import FileLock, Timeout

        with self._idle_lease_lock:
            if self._closed or self._owner_lease is None or self._idle_lease is not None:
                return None
            lease = FileLock(resident_idle_lease_path(self.path, os.getpid()), timeout=0, thread_local=False)
            try:
                lease.acquire()
            except (OSError, Timeout):
                logger.warning("Could not publish resident Worker idle lease", exc_info=True)
                return None
            self._idle_lease = lease
            return lease

    def _release_idle_lease(self, *, expected=None) -> None:
        # The business loop releases on acceptance; IPC close can also release.
        with self._idle_lease_lock:
            if self._idle_lease is not None and (expected is None or self._idle_lease is expected):
                self._idle_lease.release()
                self._idle_lease = None

    @ipc_io
    async def stop_accepting(self) -> None:
        """Stop admission while accepted sessions finish their final replies."""
        if not self._closed:
            self._closed = True
            if self._unix is not None:
                self._unix.close()
            listener = self._listener
            if listener is not None:
                close = getattr(listener, "close", None)
                if callable(close):
                    close()
                self._listener = None
        # Retrying after cancellation must also drain connections left queued.
        while not self._queue.empty():
            await self._queue.get_nowait().close()

    @ipc_io
    async def close(self) -> None:
        """Release the listener after callers close their accepted sessions."""
        if self._released:
            return
        await self.stop_accepting()
        if self._unix is not None:
            await self._unix.wait_closed()
            self._unix = None
        # Another close may release ownership while wait_closed is pending.
        if self._released:
            return
        if os.name != "nt":
            try:
                Path(self.path).unlink()
            except OSError:
                pass
        self._release_idle_lease()
        if self._owner_lease is not None:
            self._owner_lease.release()
            self._owner_lease = None
        self._released = True
