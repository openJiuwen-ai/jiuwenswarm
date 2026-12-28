# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Linux bootstrap primitives shared with the isolated PID 1."""

import array
import ctypes
import errno
import fcntl
import json
import os
import select
import signal
import socket

LIBC = ctypes.CDLL(None, use_errno=True)
PR_SET_PDEATHSIG = 1
PR_SET_DUMPABLE = 4
PR_SET_SECCOMP = 22
PR_SET_CHILD_SUBREAPER = 36
PR_SET_NO_NEW_PRIVS = 38
SECCOMP_MODE_FILTER = 2
SECCOMP_SET_MODE_FILTER = 1
WAIT_WALL = getattr(os, "__WALL", 0x40000000)
PROXY_PORT = 18080
BOOTSTRAP_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
_BOOTSTRAP_LIMIT = 4 * 1024 * 1024
_SECCOMP_SYSCALL_NR = {"x86_64": 317, "aarch64": 277}


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def prctl(option: int, value: int) -> None:
    if LIBC.prctl(
        ctypes.c_int(option), ctypes.c_ulong(value),
        ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0),
    ) != 0:
        raise OSError(ctypes.get_errno(), "prctl")


def install_bpf(program: bytes) -> None:
    """Install a classic BPF seccomp filter via prctl or seccomp(2) syscall."""
    if not program or len(program) % 8 != 0 or len(program) // 8 > 4096:
        raise ValueError("invalid_bpf_program")
    buf = ctypes.create_string_buffer(program, len(program))
    fprog = _SockFprog(len=len(program) // 8, filter=ctypes.cast(buf, ctypes.c_void_p).value)
    prctl(PR_SET_NO_NEW_PRIVS, 1)
    if LIBC.prctl(
        ctypes.c_int(PR_SET_SECCOMP),
        ctypes.c_ulong(SECCOMP_MODE_FILTER),
        ctypes.c_ulong(ctypes.addressof(fprog)),
        ctypes.c_ulong(0),
        ctypes.c_ulong(0),
    ) == 0:
        return
    prctl_err = ctypes.get_errno()
    nr = _SECCOMP_SYSCALL_NR.get(os.uname().machine)
    if nr is not None and LIBC.syscall(
        ctypes.c_long(nr),
        ctypes.c_ulong(SECCOMP_SET_MODE_FILTER),
        ctypes.c_ulong(0),
        ctypes.c_ulong(ctypes.addressof(fprog)),
    ) == 0:
        return
    raise OSError(prctl_err or ctypes.get_errno(), "seccomp_install_failed")


def parent_death(parent: int) -> None:
    # 防孤儿进程：只要父进程退出，就给子进程发 SIGKILL
    prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
    if os.getppid() != parent:
        getattr(os, "_exit")(125)


def close_extra(*keep: int) -> None:
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd > 2 and fd not in keep:
            try:
                os.close(fd)
            except OSError:
                pass


def close_fds_strict(keep: set[int]) -> None:
    """Strictly close every FD > 2 outside *keep*, failing closed on errors or leaks."""
    keep_all = {0, 1, 2, *keep}
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd not in keep_all:
            try:
                os.close(fd)
            except OSError as exc:
                if exc.errno != errno.EBADF:
                    raise
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd not in keep_all:
            try:
                fcntl.fcntl(fd, fcntl.F_GETFD)
            except OSError as exc:
                if exc.errno == errno.EBADF:
                    continue
                raise
            raise OSError(errno.EBUSY, f"leaked_fd:{fd}")


def is_sealed_memfd(fd: int) -> bool:
    """Return True if *fd* carries all immutable memfd seals."""
    required = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
    try:
        seals = fcntl.fcntl(fd, fcntl.F_GET_SEALS)
    except OSError:
        return False
    return (seals & required) == required


def set_nonblocking(fd: int) -> None:
    """Mark *fd* non-blocking via fcntl (CPython's os.set_blocking uses ioctl FIONBIO)."""
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    if not (flags & os.O_NONBLOCK):
        fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)


def set_blocking(fd: int) -> None:
    """Mark *fd* blocking via fcntl without issuing ioctl(FIONBIO)."""
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    if flags & os.O_NONBLOCK:
        fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)


def set_cloexec(fd: int) -> None:
    """Ensure FD_CLOEXEC via fcntl without issuing ioctl(FIOCLEX)."""
    flags = fcntl.fcntl(fd, fcntl.F_GETFD)
    if not (flags & fcntl.FD_CLOEXEC):
        fcntl.fcntl(fd, fcntl.F_SETFD, flags | fcntl.FD_CLOEXEC)


def create_nonblocking_loopback_listener(port: int = PROXY_PORT) -> socket.socket:
    """Create a non-blocking SO_REUSEADDR loopback TCP listener inside the netns."""
    flags = socket.SOCK_STREAM | getattr(socket, "SOCK_NONBLOCK", 0) | getattr(socket, "SOCK_CLOEXEC", 0)
    listener = socket.socket(socket.AF_INET, flags)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(32)
        set_nonblocking(listener.fileno())
    except BaseException:
        listener.close()
        raise
    return listener


def accept_nonblocking(listener: socket.socket) -> socket.socket | None:
    """Accept one connection and mark it non-blocking without ioctl(FIONBIO)."""
    try:
        client, _ = listener.accept()
    except (BlockingIOError, InterruptedError):
        return None
    try:
        set_nonblocking(client.fileno())
    except BaseException:
        client.close()
        raise
    return client


def send_fds(channel: socket.socket, message: bytes, fds: tuple[int, ...] = ()) -> None:
    """Send a SOCK_SEQPACKET frame with zero or more SCM_RIGHTS FDs."""
    ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
    if channel.sendmsg([message], ancillary) != len(message):
        raise OSError("short control packet")


def receive_fds(
    channel: socket.socket, max_bytes: int, max_fds: int = 8,
) -> tuple[bytes, list[int]]:
    """Receive one SOCK_SEQPACKET frame and strictly validate truncation and FD count."""
    item_size = array.array("i").itemsize
    cmsg_space = socket.CMSG_SPACE(max(1, max_fds + 1) * item_size)
    payload, ancillary, flags, _ = channel.recvmsg(max_bytes, cmsg_space, socket.MSG_CMSG_CLOEXEC)
    fds: list[int] = []
    try:
        for level, kind, raw in ancillary:
            if (level, kind) != (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                raise ValueError("unexpected_control_data")
            values = array.array("i")
            values.frombytes(raw[:len(raw) - len(raw) % item_size])
            fds.extend(values)
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(fds) > max_fds:
            raise ValueError("invalid_control_frame")
        if not payload and fds:
            raise ValueError("unexpected_eof_fds")
        result_fds = list(fds)
        fds.clear()
        return payload, result_fds
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def anonymous_file(value: bytes) -> int:
    fd = os.memfd_create("enclio", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        with os.fdopen(os.dup(fd), "wb") as file:
            file.write(value)
        os.lseek(fd, 0, os.SEEK_SET)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, (
            fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
        ))
    except BaseException:
        os.close(fd)
        raise
    return fd


def pack(data: dict) -> int:
    return anonymous_file(json.dumps(data).encode())


def unpack(fd: int) -> dict:
    with os.fdopen(fd, "rb") as file:
        data = file.read(_BOOTSTRAP_LIMIT + 1)
    if len(data) > _BOOTSTRAP_LIMIT:
        raise ValueError("bootstrap_budget")
    return json.loads(data)


def socket_pair() -> tuple[socket.socket, socket.socket]:
    return socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)


def send_fd(channel: socket.socket, message: bytes, fd: int) -> None:
    # 把句柄fd共享给对端
    if channel.sendmsg([message], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))]) != len(message):
        raise OSError("short control packet")


def receive_fd(channel: socket.socket, message: bytes) -> int:
    item_size = array.array("i").itemsize
    payload, ancillary, flags, _ = channel.recvmsg(
        len(message), socket.CMSG_SPACE(2 * item_size), socket.MSG_CMSG_CLOEXEC,
    )
    fds = []
    try:
        for level, kind, raw in ancillary:
            if (level, kind) != (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                raise ValueError("unexpected_control_data")
            values = array.array("i")
            values.frombytes(raw[:len(raw) - len(raw) % item_size])
            fds.extend(values)
        if payload != message or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(fds) != 1:
            raise ValueError("invalid_descriptor_packet")
        return fds.pop()
    finally:
        for fd in fds:
            os.close(fd)


def pidfd_alive(fd: int) -> bool:
    return not select.select([fd], [], [], 0)[0]


def kill_pidfd(fd: int) -> None:
    try:
        signal.pidfd_send_signal(fd, signal.SIGKILL)
    except ProcessLookupError:
        pass


def close_stdio() -> None:
    fd = os.open("/dev/null", os.O_RDWR, mode=0o600)
    for target in range(3):
        os.dup2(fd, target)
    if fd > 2:
        os.close(fd)


