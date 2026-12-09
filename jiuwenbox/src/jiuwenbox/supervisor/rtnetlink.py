# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""In-process rtnetlink for sandbox veth setup.

Creating a veth with ``ip`` forks a process and takes tens of milliseconds.
The kernel operation itself is a few netlink messages. This module speaks
those messages directly and keeps the network namespace as a file descriptor
instead of bind-mounting it under ``/run/netns``.
"""

from __future__ import annotations

import ctypes
import errno
import os
import queue
import socket
import struct
import threading
from collections.abc import Callable

from jiuwenbox.perf_trace import span as perf_span

# rtnetlink message types.
RTM_NEWLINK = 16
RTM_DELLINK = 17
RTM_NEWADDR = 20
RTM_NEWROUTE = 24
NLMSG_ERROR = 2

NLM_F_REQUEST = 0x01
NLM_F_ACK = 0x04
NLM_F_EXCL = 0x200
NLM_F_CREATE = 0x400

IFLA_IFNAME = 3
IFLA_LINKINFO = 18
IFLA_NET_NS_FD = 28
IFLA_INFO_KIND = 1
IFLA_INFO_DATA = 2
VETH_INFO_PEER = 1

IFA_ADDRESS = 1
IFA_LOCAL = 2

RTA_OIF = 4
RTA_GATEWAY = 5
RT_TABLE_MAIN = 254
RTPROT_BOOT = 3
RTN_UNICAST = 1

IFF_UP = 0x1
CLONE_NEWNET = 0x40000000

_NLMSG_HDR = struct.Struct("IHHII")
_IFINFO = struct.Struct("BBHIII")
_IFADDR = struct.Struct("BBBBI")
_RTMSG = struct.Struct("BBBBBBBBI")

_LIBC = ctypes.CDLL("libc.so.6", use_errno=True)
_LIBC.unshare.argtypes = [ctypes.c_int]
_LIBC.unshare.restype = ctypes.c_int
_LIBC.setns.argtypes = [ctypes.c_int, ctypes.c_int]
_LIBC.setns.restype = ctypes.c_int
_LIBC.if_nametoindex.argtypes = [ctypes.c_char_p]
_LIBC.if_nametoindex.restype = ctypes.c_uint


class NetlinkError(OSError):
    """A netlink acknowledgement carried a non-zero errno."""


def _align(length: int) -> int:
    return (length + 3) & ~3


def nla(attr_type: int, payload: bytes) -> bytes:
    """Encode one netlink attribute, padded to 4 bytes."""
    header = struct.pack("HH", 4 + len(payload), attr_type)
    pad = _align(4 + len(payload)) - (4 + len(payload))
    return header + payload + (b"\x00" * pad)


def ifinfomsg(index: int = 0, flags: int = 0, change: int = 0) -> bytes:
    return _IFINFO.pack(socket.AF_UNSPEC, 0, 0, index, flags, change)


def encode_veth_create(host_if: str, peer_if: str, netns_fd: int) -> bytes:
    """RTM_NEWLINK payload that creates ``host_if`` with its peer in ``netns_fd``."""
    peer = ifinfomsg() + nla(IFLA_IFNAME, peer_if.encode() + b"\x00")
    peer += nla(IFLA_NET_NS_FD, struct.pack("I", netns_fd))
    info = nla(IFLA_INFO_KIND, b"veth\x00") + nla(IFLA_INFO_DATA, nla(VETH_INFO_PEER, peer))
    return ifinfomsg() + nla(IFLA_IFNAME, host_if.encode() + b"\x00") + nla(IFLA_LINKINFO, info)


def _nlmsg(msg_type: int, flags: int, seq: int, payload: bytes) -> bytes:
    length = _NLMSG_HDR.size + len(payload)
    header = _NLMSG_HDR.pack(length, msg_type, flags, seq, 0)
    pad = _align(length) - length
    return header + payload + (b"\x00" * pad)


class RouteSocket:
    """One rtnetlink socket bound in the calling thread's network namespace."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
        self._sock.bind((0, 0))
        self._sock.settimeout(5.0)
        self._seq = 0

    def close(self) -> None:
        self._sock.close()

    def _transact(self, msg_type: int, extra_flags: int, payload: bytes) -> list[tuple[int, bytes]]:
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        flags = NLM_F_REQUEST | NLM_F_ACK | extra_flags
        self._sock.sendall(_nlmsg(msg_type, flags, self._seq, payload))
        messages: list[tuple[int, bytes]] = []
        while True:
            try:
                data = self._sock.recv(65536)
            except TimeoutError as exc:
                raise NetlinkError(errno.ETIMEDOUT, "rtnetlink timed out") from exc
            offset = 0
            done = False
            while offset + _NLMSG_HDR.size <= len(data):
                length, mtype, _flags, seq, _pid = _NLMSG_HDR.unpack_from(data, offset)
                if length < _NLMSG_HDR.size or offset + length > len(data):
                    break
                body = data[offset + _NLMSG_HDR.size:offset + length]
                if seq == self._seq:
                    if mtype == NLMSG_ERROR:
                        err = struct.unpack_from("i", body)[0] if len(body) >= 4 else -1
                        if err != 0:
                            raise NetlinkError(-err, os.strerror(-err))
                        done = True
                    else:
                        messages.append((mtype, body))
                offset += _align(length)
            if done:
                return messages

    def create_veth(self, host_if: str, peer_if: str, netns_fd: int) -> None:
        self._transact(
            RTM_NEWLINK,
            NLM_F_CREATE | NLM_F_EXCL,
            encode_veth_create(host_if, peer_if, netns_fd),
        )

    def link_up(self, index: int) -> None:
        self._transact(RTM_NEWLINK, 0, ifinfomsg(index=index, flags=IFF_UP, change=IFF_UP))

    def add_address(self, index: int, address: str, prefixlen: int) -> None:
        raw = socket.inet_aton(address)
        payload = _IFADDR.pack(socket.AF_INET, prefixlen, 0, 0, index)
        payload += nla(IFA_LOCAL, raw) + nla(IFA_ADDRESS, raw)
        self._transact(RTM_NEWADDR, NLM_F_CREATE | NLM_F_EXCL, payload)

    def add_default_route(self, index: int, gateway: str) -> None:
        payload = _RTMSG.pack(
            socket.AF_INET, 0, 0, 0, RT_TABLE_MAIN, RTPROT_BOOT, 0, RTN_UNICAST, 0,
        )
        payload += nla(RTA_GATEWAY, socket.inet_aton(gateway))
        payload += nla(RTA_OIF, struct.pack("I", index))
        self._transact(RTM_NEWROUTE, NLM_F_CREATE | NLM_F_EXCL, payload)

    def delete_link(self, name: str) -> None:
        try:
            self._transact(RTM_DELLINK, 0, ifinfomsg() + nla(IFLA_IFNAME, name.encode() + b"\x00"))
        except NetlinkError as exc:
            if exc.errno != errno.ENODEV:
                raise


def interface_index(name: str) -> int:
    """Return the ifindex of ``name`` in the calling thread's network namespace.

    ``if_nametoindex`` is one libc lookup. ``RTM_GETLINK`` walks the link list
    under the same kernel lock that creates the veth.
    """
    ctypes.set_errno(0)
    index = _LIBC.if_nametoindex(name.encode())
    if index:
        return int(index)
    err = ctypes.get_errno() or errno.ENODEV
    raise NetlinkError(err, os.strerror(err), name)


class _NetlinkJob:
    def __init__(self, fn: Callable[["_NetlinkWorker"], object]) -> None:
        self.fn = fn
        self.done = threading.Event()
        self.result: object = None
        self.error: BaseException | None = None


class _NetlinkWorker:
    """One thread that owns every fast-path rtnetlink call.

    ``unshare`` and ``setns`` apply only to the calling thread, so this thread
    creates the namespace, returns to the host namespace, configures the host
    veth, then enters the new namespace for the peer. Callers wait on the
    queue and do not open their own netlink sockets. The host socket is
    created once and reused; the peer socket is created once per namespace
    and used for every message on that side.
    """

    def __init__(self) -> None:
        self._jobs: queue.Queue[_NetlinkJob | None] = queue.Queue()
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._host_fd = -1
        self._host_route: RouteSocket | None = None
        self._thread = threading.Thread(
            target=self._loop,
            name="jiuwenbox-netlink",
            daemon=True,
        )
        self._thread.start()

    def _loop(self) -> None:
        try:
            # mode is ignored without O_CREAT; G.FIO.01 still requires it.
            self._host_fd = os.open("/proc/self/ns/net", os.O_RDONLY | os.O_CLOEXEC, 0o644)
            self._host_route = RouteSocket()
        except OSError as exc:
            self._start_error = exc
            self._ready.set()
            return
        self._ready.set()
        while True:
            job = self._jobs.get()
            if job is None:
                break
            try:
                job.result = job.fn(self)
            except Exception as exc:
                job.error = exc
            finally:
                job.done.set()
        if self._host_route is not None:
            self._host_route.close()
        if self._host_fd >= 0:
            os.close(self._host_fd)

    def call(self, fn: Callable[["_NetlinkWorker"], object]) -> object:
        self._ready.wait()
        if self._start_error is not None:
            raise self._start_error
        job = _NetlinkJob(fn)
        self._jobs.put(job)
        job.done.wait()
        if job.error is not None:
            raise job.error
        return job.result

    def close(self) -> None:
        self._jobs.put(None)
        self._thread.join(timeout=2)

    @staticmethod
    def _enter(netns_fd: int) -> None:
        if _LIBC.setns(netns_fd, CLONE_NEWNET) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), "setns")

    def _enter_host(self) -> None:
        self._enter(self._host_fd)

    def _open_fresh_netns(self) -> int:
        if _LIBC.unshare(CLONE_NEWNET) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), "unshare(CLONE_NEWNET)")
        try:
            return os.open("/proc/thread-self/ns/net", os.O_RDONLY | os.O_CLOEXEC, 0o644)
        finally:
            self._enter_host()

    def provision(
        self,
        host_if: str,
        peer_if: str,
        host_address: str,
        peer_address: str,
        prefixlen: int,
        gateway: str,
        sandbox_id: str,
    ) -> int:
        route = self._host_route
        if route is None:
            raise OSError(errno.EIO, "host rtnetlink socket is not open")
        netns_fd = self._open_fresh_netns()
        created = False
        try:
            with perf_span("uplink.veth_host", sandbox_id):
                route.create_veth(host_if, peer_if, netns_fd)
                created = True
                index = interface_index(host_if)
                route.add_address(index, host_address, prefixlen)
                route.link_up(index)
            with perf_span("uplink.veth_netns", sandbox_id):
                self._configure_peer(netns_fd, peer_if, peer_address, prefixlen, gateway)
            return netns_fd
        except Exception:
            self._enter_host()
            if created:
                try:
                    route.delete_link(host_if)
                except OSError:
                    pass
            os.close(netns_fd)
            raise

    def _configure_peer(
        self,
        netns_fd: int,
        peer_if: str,
        address: str,
        prefixlen: int,
        gateway: str,
    ) -> None:
        self._enter(netns_fd)
        peer = RouteSocket()
        try:
            peer.link_up(interface_index("lo"))
            index = interface_index(peer_if)
            peer.add_address(index, address, prefixlen)
            peer.link_up(index)
            peer.add_default_route(index, gateway)
        finally:
            peer.close()
            self._enter_host()

    def delete(self, name: str) -> None:
        route = self._host_route
        if route is None:
            raise OSError(errno.EIO, "host rtnetlink socket is not open")
        self._enter_host()
        route.delete_link(name)


_worker: _NetlinkWorker | None = None
_worker_lock = threading.Lock()


def _netlink_worker() -> _NetlinkWorker:
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = _NetlinkWorker()
        return _worker


def run_on_netlink_thread(fn: Callable[["_NetlinkWorker"], object]) -> object:
    """Run ``fn(worker)`` on the single netlink thread and return its result."""
    return _netlink_worker().call(fn)


def provision_fast_veth(
    host_if: str,
    peer_if: str,
    host_address: str,
    peer_address: str,
    prefixlen: int,
    gateway: str,
    sandbox_id: str,
) -> int:
    """Create a netns fd and its veth on the shared netlink thread.

    The caller blocks until this pair is finished. Later sandbox startup does
    not hold the thread.
    """

    def _run(worker: _NetlinkWorker) -> int:
        return worker.provision(
            host_if,
            peer_if,
            host_address,
            peer_address,
            prefixlen,
            gateway,
            sandbox_id,
        )

    fd = run_on_netlink_thread(_run)
    if not isinstance(fd, int):
        raise OSError(errno.EIO, "network namespace fd was not opened")
    return fd


def delete_host_link(name: str) -> None:
    """Delete a host-namespace interface. Missing interfaces are ignored."""

    def _run(worker: _NetlinkWorker) -> None:
        worker.delete(name)

    run_on_netlink_thread(_run)
