# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One-run HTTP, CONNECT and SOCKS5 proxy using an isolated listener FD."""

from __future__ import annotations

import errno
import fcntl
import ipaddress
import json
import os
import re
import select
import signal
import socket
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from ._address import endpoint, public_ip
from ._filters import PROXY_LIFETIME_FD_SLOT, install_proxy_filter
from ._linux import (
    PROXY_PORT, PR_SET_DUMPABLE, accept_nonblocking, close_extra, close_fds_strict,
    install_bpf, parent_death, prctl, receive_fd, receive_fds, set_cloexec, set_nonblocking,
)
from ._protocol import EgressRules

_MAX_CONNECTIONS = 32
_MAX_HEAD = 8192
_MAX_FIELDS = 128
_MAX_BODY = 64 * 1024 * 1024
_TOKEN = re.compile(rb"[!#$%&'*+.^_\x60|~0-9A-Za-z-]+")
_AUTHORITY = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?", re.ASCII)
_HOP = {
    b"connection", b"proxy-connection", b"proxy-authorization", b"proxy-authenticate",
    b"keep-alive", b"te", b"trailer", b"upgrade",
}


@dataclass(frozen=True)
class _Request:
    destination: tuple[str, str, int]
    headers: bytes
    content_length: int
    chunked: bool


def _authority(value: str, default_port: int | None) -> tuple[str, str, int]:
    match = _AUTHORITY.fullmatch(value)
    if not match:
        raise ValueError("invalid_authority")
    name, port = match.groups()
    number = int(port) if port is not None else default_port
    if name.startswith("["):
        return endpoint("ip", name[1:-1], number)
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return endpoint("dns", name, number)
    return endpoint("ip", name, number)


def _parse_http(head: bytes) -> _Request:
    rows = head.split(b"\r\n")
    method, uri, version = rows[0].split(b" ")
    if not _TOKEN.fullmatch(method) or version not in (b"HTTP/1.0", b"HTTP/1.1"):
        raise ValueError("invalid_request_line")
    if len(rows) - 1 > _MAX_FIELDS or any(ch <= 32 or ch >= 127 for ch in uri):
        raise ValueError("invalid_request_line")
    headers = {}
    for row in rows[1:]:
        key, sep, value = row.partition(b":")
        key = key.lower()
        value = value.strip(b" \t")
        if not sep or not _TOKEN.fullmatch(key) or key in headers:
            raise ValueError("invalid_header")
        if any((ch < 32 and ch != 9) or ch == 127 for ch in value):
            raise ValueError("invalid_header")
        headers[key] = value

    if method == b"CONNECT":
        destination = _authority(uri.decode("ascii"), None)
        path = b""
        default_port = None
    else:
        parsed = urlsplit(uri.decode("ascii"))
        if not uri.lower().startswith(b"http://") or parsed.scheme != "http" or "#" in parsed.geturl():
            raise ValueError("absolute_http_required")
        if b"#" in uri or "\\" in parsed.netloc:
            raise ValueError("invalid_url")
        destination = _authority(parsed.netloc, 80)
        path = (parsed.path or "/").encode("ascii")
        if parsed.query:
            path += b"?" + parsed.query.encode("ascii")
        default_port = 80

    host = headers.get(b"host")
    if host is None or _authority(host.decode("ascii"), default_port) != destination:
        raise ValueError("host_mismatch")
    length = headers.get(b"content-length")
    encoding = headers.get(b"transfer-encoding")
    if length is not None:
        if not re.fullmatch(rb"[0-9]{1,9}", length) or int(length) > _MAX_BODY:
            raise ValueError("invalid_body")
    if encoding is not None and (encoding.lower() != b"chunked" or length is not None):
        raise ValueError("invalid_body")
    if method == b"CONNECT" and (length is not None or encoding is not None):
        raise ValueError("invalid_body")
    nominated = {name.strip().lower() for name in headers.get(b"connection", b"").split(b",")} - {b""}
    if (nominated & {b"host", b"content-length", b"transfer-encoding", b"expect"}
            or any(not _TOKEN.fullmatch(name) for name in nominated)):
        raise ValueError("invalid_connection_header")
    if method == b"CONNECT":
        return _Request(destination, b"", 0, False)

    forwarded = [
        key + b": " + value for key, value in headers.items()
        if key not in _HOP and key not in nominated
    ]
    head = b"\r\n".join([b" ".join((method, path, b"HTTP/1.1")), *forwarded, b"Connection: close", b"", b""])
    return _Request(destination, head, int(length or b"0"), encoding is not None)


class ProxyFlow:
    def __init__(self, deadline: float):
        self.deadline = deadline
        self.last = time.monotonic()

    def wait(self, readers: list, writers: list, phase: float) -> tuple[list, list]:
        while True:
            timeout = min(self.deadline, self.last + 30, phase) - time.monotonic()
            if timeout <= 0:
                raise TimeoutError
            ready_read, ready_write, _ = select.select(readers, writers, [], timeout)
            if ready_read or ready_write:
                return ready_read, ready_write
            # The upload thread can refresh last while the response thread is
            # in select. Recheck activity without extending absolute deadlines.

    def read(self, source: socket.socket, size: int, phase: float) -> bytes:
        while True:
            self.wait([source], [], phase)
            try:
                data = source.recv(size, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                continue
            self.last = time.monotonic()
            return data

    def send(self, destination: socket.socket, data: bytes) -> None:
        view = memoryview(data)
        while view:
            self.wait([], [destination], self.deadline)
            try:
                sent = destination.send(view, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                continue
            if sent == 0:
                raise EOFError
            view = view[sent:]
            self.last = time.monotonic()


class _Input:
    def __init__(self, source: socket.socket, flow: ProxyFlow):
        self.source = source
        self.flow = flow
        self.buffer = bytearray()

    def exact(self, size: int, deadline: float) -> bytes:
        while len(self.buffer) < size:
            data = self.flow.read(self.source, size - len(self.buffer), deadline)
            if not data:
                raise EOFError
            self.buffer.extend(data)
        value = bytes(self.buffer[:size])
        del self.buffer[:size]
        return value

    def until(self, boundary: bytes, limit: int, deadline: float) -> bytes:
        while True:
            end = self.buffer.find(boundary)
            if end >= 0 and end + len(boundary) <= limit:
                return self.exact(end + len(boundary), deadline)[:-len(boundary)]
            if len(self.buffer) >= limit:
                raise ValueError("request_too_large")
            data = self.flow.read(self.source, limit - len(self.buffer), deadline)
            if not data:
                raise EOFError
            self.buffer.extend(data)


@dataclass(frozen=True)
class _ProxyRules:
    """Union of the legacy endpoint whitelist and the Process-compatible egress snapshot.

    Exactly one of ``endpoints`` or ``egress`` is populated:
    - ``endpoints``: frozenset of ``(kind, address, port)`` tuples for direct
      engine callers (E22). Exact-match whitelist checked before DNS.
    - ``egress``: ``EgressRules`` snapshot for Lite Runtime YAML policy
      (E01-E27). The §3 contract is applied to each candidate numeric IP
      after the existing public-IP safety check.
    """

    endpoints: frozenset = frozenset()
    egress: EgressRules | None = None


def _ip_matches(target: str, entries: tuple[str, ...]) -> bool:
    """Whether a numeric IP is covered by any CIDR/IP entry."""
    try:
        addr = ipaddress.ip_address(target)
    except ValueError:
        return False
    for entry in entries:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue
        if addr.version == network.version and addr in network:
            return True
    return False


def _egress_allows(ip: str, port: int, rules: EgressRules) -> bool:
    """Apply the §3 contract (steps 1-6) to one numeric IP + port.

    The caller must have already verified the IP passes the existing
    public-IP safety check. Step 1 (blocked ports) is also checked before
    DNS in :func:`connect_endpoint` for the E26 early-out; it is rechecked
    here for the IP-target path.
    """
    # Step 1: blocked ports.
    if port in rules.blocked_ports:
        return False
    # Step 2: TCP 53 exception under default_deny when domain resolution is allowed.
    if rules.default_deny and rules.allow_dns and port == 53:
        return True
    # Step 3: blocked IPs / blocked_domains resolved IPs.
    if _ip_matches(ip, rules.blocked_ips):
        return False
    # Step 4: default allow — permit everything not explicitly blocked.
    if not rules.default_deny:
        return True
    # Step 5: allowed IP/CIDR match with port gate.
    if _ip_matches(ip, rules.allowed_ips):
        if not rules.allowed_ports or port in rules.allowed_ports:
            return True
    # Step 6: deny.
    return False


def connect_endpoint(
    target: tuple[str, str, int], rules: _ProxyRules, deadline: float,
) -> socket.socket:
    """Apply egress policy and connect to an allowed upstream.

    For the endpoint whitelist path (E22) the target must be an exact member
    of the set. For the egress rules path (E01-E27) the §3 contract is
    applied to each candidate numeric IP after the existing public-IP safety
    check. Blocked ports short-circuit before DNS (E26).
    """
    kind, name, port = target

    if rules.egress is not None:
        # E26: reject blocked ports before any DNS lookup or dial.
        if port in rules.egress.blocked_ports:
            raise PermissionError("port_blocked")
    else:
        if target not in rules.endpoints:
            raise PermissionError("endpoint_denied")

    if kind == "ip":
        name = public_ip(name)
        family = socket.AF_INET6 if ":" in name else socket.AF_INET
        addresses = [(family, (name, port, 0, 0) if family == socket.AF_INET6 else (name, port))]
    else:
        previous, _ = signal.getitimer(signal.ITIMER_REAL)
        started = time.monotonic()
        signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - started))
        try:
            results = socket.getaddrinfo(
                name + ".", port, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP,
            )
        finally:
            remaining = max(0.001, previous - (time.monotonic() - started)) if previous else 0
            signal.setitimer(signal.ITIMER_REAL, remaining)
        if not 0 < len(results) <= 128:
            raise ValueError("dns_budget")
        addresses = []
        for family, _, _, _, address in results:
            if family not in (socket.AF_INET, socket.AF_INET6) or (family == socket.AF_INET6 and address[3]):
                raise ValueError("invalid_dns_address")
            numeric = public_ip(address[0])
            addresses.append((family, (numeric, port, 0, 0) if family == socket.AF_INET6 else (numeric, port)))

    if rules.egress is not None:
        egress = rules.egress
        allowed = [
            (family, sockaddr) for family, sockaddr in addresses
            if _egress_allows(sockaddr[0], port, egress)
        ]
        if not allowed:
            raise PermissionError("endpoint_denied")
        addresses = allowed

    for family, address in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # CPython's settimeout can issue FIONBIO. The proxy filter blocks
        # ioctl, so request a nonblocking socket at creation.
        remote = socket.socket(family, socket.SOCK_STREAM | socket.SOCK_NONBLOCK, socket.IPPROTO_TCP)
        try:
            error = remote.connect_ex(address)
            if error == errno.EINPROGRESS and select.select([], [remote], [], min(remaining, 10))[1]:
                error = remote.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if not error:
                return remote
        except OSError:
            pass
        remote.close()
    raise OSError("connect_failed")


def _tunnel(flow: ProxyFlow, left: socket.socket, right: socket.socket, pending: bytes) -> None:
    peers = {left: right, right: left}
    buffers = {left: bytearray(), right: bytearray(pending)}

    def buffer_for(peer: socket.socket) -> bytearray:
        data = buffers.get(peer)
        if data is None:
            raise ValueError("unknown_tunnel_buffer")
        return data

    def peer_for(source: socket.socket) -> socket.socket:
        peer = peers.get(source)
        if peer is None:
            raise ValueError("unknown_tunnel_peer")
        return peer

    readers = set(peers)
    shutdown_pending = set()
    while readers or any(buffers.values()) or shutdown_pending:
        for peer in tuple(shutdown_pending):
            if not buffer_for(peer):
                peer.shutdown(socket.SHUT_WR)
                shutdown_pending.remove(peer)
        readable = [source for source in readers if not buffer_for(peer_for(source))]
        writable = [peer for peer, data in buffers.items() if data]
        if not readable and not writable:
            break
        ready_read, ready_write = flow.wait(readable, writable, flow.deadline)
        for source in ready_read:
            destination = peer_for(source)
            buffer = buffer_for(destination)
            payload = source.recv(65536, socket.MSG_DONTWAIT)
            if payload:
                buffer.extend(payload)
            else:
                readers.remove(source)
                shutdown_pending.add(destination)
            flow.last = time.monotonic()
        for peer in ready_write:
            buffer = buffer_for(peer)
            sent = peer.send(buffer, socket.MSG_DONTWAIT)
            del buffer[:sent]
            flow.last = time.monotonic()


def _upload(source: _Input, remote: socket.socket, request: _Request) -> None:
    def forward(size: int) -> None:
        while size:
            block = source.exact(min(size, 65536), source.flow.deadline)
            source.flow.send(remote, block)
            size -= len(block)

    try:
        if not request.chunked:
            forward(request.content_length)
            return
        total = 0
        chunks = 0
        while True:
            line = source.until(b"\r\n", 128, source.flow.deadline)
            if not re.fullmatch(rb"[0-9A-Fa-f]{1,8}", line):
                raise ValueError("invalid_chunk_size")
            size = int(line, 16)
            total += size
            chunks += 1
            if total > _MAX_BODY or chunks > 65536:
                raise ValueError("body_budget")
            if not size:
                if source.exact(2, source.flow.deadline) != b"\r\n":
                    raise ValueError("trailers_unsupported")
                source.flow.send(remote, b"0\r\n\r\n")
                return
            source.flow.send(remote, f"{size:x}\r\n".encode("ascii"))
            forward(size)
            if source.exact(2, source.flow.deadline) != b"\r\n":
                raise ValueError("invalid_chunk_end")
            source.flow.send(remote, b"\r\n")
    except (ValueError, OSError, EOFError):
        # An incomplete body cannot become a valid next upstream request.
        try:
            remote.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _socks(source: _Input, first: bytes, head_deadline: float) -> tuple[str, str, int]:
    if first != b"\x05":
        raise ValueError("socks_version")
    count = source.exact(1, head_deadline)[0]
    methods = source.exact(count, head_deadline)
    if 0 not in methods:
        source.flow.send(source.source, b"\x05\xff")
        raise EOFError
    source.flow.send(source.source, b"\x05\x00")
    version, command, reserved, typ = source.exact(4, head_deadline)
    if (version, command, reserved) != (5, 1, 0):
        raise ValueError("socks_connect_required")
    if typ == 3:
        size = source.exact(1, head_deadline)[0]
        name = source.exact(size, head_deadline).decode("ascii")
    elif typ in (1, 4):
        name = str(ipaddress.ip_address(source.exact(4 if typ == 1 else 16, head_deadline)))
    else:
        raise ValueError("socks_address_type")
    port = int.from_bytes(source.exact(2, head_deadline), "big")
    return endpoint("dns" if typ == 3 else "ip", name, port)


def serve_client(client: socket.socket, rules: _ProxyRules, run_deadline: float) -> None:
    # 负责建链和转发
    start = time.monotonic()
    flow = ProxyFlow(min(run_deadline, start + 300))
    source = _Input(client, flow)
    head_deadline = min(flow.deadline, start + 10)
    first = source.exact(1, head_deadline)
    socks = first == b"\x05"
    committed = False
    try:
        if socks:
            destination = _socks(source, first, head_deadline)
            request = None
        else:
            source.buffer[:0] = first
            request = _parse_http(source.until(b"\r\n\r\n", _MAX_HEAD, head_deadline))
            destination = request.destination
        with connect_endpoint(destination, rules, min(flow.deadline, time.monotonic() + 20)) as remote:
            committed = True
            if socks:
                flow.send(client, b"\x05\x00\x00\x01" + bytes(6))
            elif not request.headers:
                flow.send(client, b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if socks or not request.headers:
                _tunnel(flow, client, remote, bytes(source.buffer))
                return
            flow.send(remote, request.headers)
            # Receiving the upstream response concurrently allows 100 Continue
            # and final responses sent before the upload is complete.
            if request.content_length or request.chunked:
                worker = threading.Thread(target=_upload, args=(source, remote, request), daemon=True)
                worker.start()
            while True:
                data = flow.read(remote, 65536, flow.deadline)
                if not data:
                    break
                flow.send(client, data)
    except (ValueError, OSError, EOFError):
        if committed:
            return
        if socks:
            flow.send(client, b"\x05\x02\x00\x01" + bytes(6))
        else:
            flow.send(client, b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


def serve(channel_fd: int, lifetime: int, payload: dict) -> None:
    # E17: validate the rules payload before any process-level setup so an
    # invalid payload cannot close file descriptors or alter process state.
    # compile_plan ensures exactly one of endpoints/rules_json is populated;
    # reject a missing snapshot (neither set) or a mixed payload (both set)
    # so the proxy never starts with ambiguous authorization.
    endpoints = frozenset(tuple(row) for row in payload.get("endpoints") or ())
    rules_json = payload.get("rules_json") or ""
    egress = EgressRules.from_json(rules_json) if rules_json else None
    if egress is not None and endpoints:
        raise ValueError("mixed_rules")
    if egress is None and not endpoints:
        raise ValueError("missing_rules")
    rules = _ProxyRules(endpoints=endpoints, egress=egress)
    close_extra(channel_fd, lifetime)
    prctl(PR_SET_DUMPABLE, 0)
    limit = payload["startup"]
    deadline = payload["deadline"] or float("inf")
    listen_message = b"EL1/" + payload["id"].encode("ascii")
    with socket.socket(fileno=channel_fd) as channel:
        channel.settimeout(limit)
        fd = receive_fd(channel, listen_message)
        with socket.socket(fileno=fd) as listener:
            if listener.family != socket.AF_INET or listener.type != socket.SOCK_STREAM:
                raise ValueError("invalid_listener")
            if (listener.getsockname() != ("127.0.0.1", PROXY_PORT)
                    or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
                raise ValueError("invalid_listener")
            listener.setblocking(False)
            install_proxy_filter()
            channel.send(b"A")
            channel.close()
            _accept(listener, rules, deadline)


def _accept(listener: socket.socket, rules: _ProxyRules, deadline: float) -> None:
    workers: set[int] = set()
    parent = os.getpid()
    while time.monotonic() < deadline:
        for pid in tuple(workers):
            if os.waitpid(pid, os.WNOHANG)[0]:
                workers.remove(pid)
        if not select.select([listener] if len(workers) < _MAX_CONNECTIONS else [], [], [], 0.05)[0]:
            continue
        client, _ = listener.accept()
        with client:
            try:
                pid = os.fork()
            except BlockingIOError:
                continue
            expiry = min(deadline, time.monotonic() + 300)
            if pid:
                workers.add(pid)
                continue
            parent_death(parent)
            listener.close()
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            # Shorten this to the DNS stage inside connect_endpoint when doing NSS.
            signal.setitimer(signal.ITIMER_REAL, max(0.001, expiry - time.monotonic()))
            try:
                serve_client(client, rules, deadline)
            except (ValueError, OSError, EOFError, RuntimeError):
                pass
            getattr(os, "_exit")(0)


def _send_control(control: socket.socket, msg: dict) -> None:
    control.send(json.dumps(msg, separators=(",", ":")).encode("utf-8"))


def _drain_wakeup(fd: int) -> None:
    while True:
        try:
            if not os.read(fd, 4096):
                break
        except BlockingIOError:
            break
        except InterruptedError:
            continue


def _close_quiet(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def _run_persistent_worker(
    client_fd: int,
    barrier_r: int,
    lifetime_fd: int,
    parent_pid: int,
    rules: _ProxyRules,
    proxy_worker_bpf: bytes,
) -> None:
    try:
        parent_death(parent_pid)
        signal.set_wakeup_fd(-1)
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        signal.signal(signal.SIGALRM, signal.SIG_DFL)

        # Avoid FD collisions before pinning instance lifetime writer to its protected slot.
        # Note: _PROXY_DENY blocks ioctl, so avoid os.set_inheritable() (ioctl FIOCLEX)
        # and os.dup() fallbacks; use fcntl F_DUPFD_CLOEXEC / F_SETFD directly.
        if client_fd == PROXY_LIFETIME_FD_SLOT:
            client_fd = fcntl.fcntl(client_fd, fcntl.F_DUPFD_CLOEXEC, 0)
        if barrier_r == PROXY_LIFETIME_FD_SLOT:
            barrier_r = fcntl.fcntl(barrier_r, fcntl.F_DUPFD_CLOEXEC, 0)
        if lifetime_fd != PROXY_LIFETIME_FD_SLOT:
            os.dup2(lifetime_fd, PROXY_LIFETIME_FD_SLOT)
            os.close(lifetime_fd)
        set_cloexec(PROXY_LIFETIME_FD_SLOT)

        # Strictly close every FD outside {0, 1, 2, client_fd, barrier_r, PROXY_LIFETIME_FD_SLOT}.
        close_fds_strict({client_fd, barrier_r, PROXY_LIFETIME_FD_SLOT})

        # Load second-layer BPF (blocks fork/vfork/non-thread clone, prlimit64,
        # PR_SET_PDEATHSIG changes, and closing/replacing PROXY_LIFETIME_FD_SLOT).
        install_bpf(proxy_worker_bpf)

        # Wait on startup barrier before touching any untrusted client bytes.
        chunks = bytearray()
        while len(chunks) < 256:
            try:
                part = os.read(barrier_r, 256 - len(chunks))
            except InterruptedError:
                continue
            if not part:
                break
            chunks.extend(part)
            if b"\n" in part:
                break
        os.close(barrier_r)
        if not chunks:
            getattr(os, "_exit")(0)
        grant = json.loads(chunks.split(b"\n", 1)[0])
        raw_deadline = grant.get("deadline")
        deadline = float("inf") if raw_deadline is None else float(raw_deadline)
        expiry = min(deadline, time.monotonic() + 300.0)
        remaining = expiry - time.monotonic()
        if remaining <= 0:
            getattr(os, "_exit")(0)
        signal.setitimer(signal.ITIMER_REAL, max(0.001, remaining))
        with socket.socket(fileno=client_fd) as client:
            set_nonblocking(client.fileno())
            serve_client(client, rules, deadline)
    except (ValueError, OSError, EOFError, RuntimeError):
        pass
    getattr(os, "_exit")(0)


def serve_persistent(channel_fd: int, control_fd: int, lifetime_fd: int, payload: dict) -> None:
    """Persistent instance-scoped proxy keeping full _PROXY_DENY intact.

    - Receives the loopback listener once at START_INSTANCE, installs full
      _PROXY_DENY, and multiplexes listener + control + SIGCHLD via poll().
    - On each real connection, forks a Worker paused on a startup barrier and
      sends REGISTER_PROXY_WORKER to Supervisor (which replies ACK with the
      active run_id/deadline or NACK).
    - Never calls waitpid(-1): only targeted waitpid(pid, WNOHANG) on resolved
      PIDs so pending PIDs stay pinned as zombies until Supervisor's pidfd_open
      completes.
    """
    endpoints = frozenset(tuple(row) for row in payload.get("endpoints") or ())
    rules_json = payload.get("rules_json") or ""
    egress = EgressRules.from_json(rules_json) if rules_json else None
    if egress is not None and endpoints:
        raise ValueError("mixed_rules")
    if egress is None and not endpoints:
        raise ValueError("missing_rules")
    rules = _ProxyRules(endpoints=endpoints, egress=egress)
    instance_id = payload["instance_id"]
    startup = float(payload["startup"])
    proxy_worker_bpf = bytes.fromhex(payload["proxy_worker_bpf"])

    close_extra(channel_fd, control_fd, lifetime_fd)
    prctl(PR_SET_DUMPABLE, 0)
    listen_message = b"EL1/" + instance_id.encode("ascii")
    with socket.socket(fileno=channel_fd) as channel:
        channel.settimeout(startup)
        listener_fd = receive_fd(channel, listen_message)
        with socket.socket(fileno=listener_fd) as listener, socket.socket(fileno=control_fd) as control:
            if listener.family != socket.AF_INET or listener.type != socket.SOCK_STREAM:
                raise ValueError("invalid_listener")
            if (listener.getsockname() != ("127.0.0.1", PROXY_PORT)
                    or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
                raise ValueError("invalid_listener")
            set_nonblocking(listener.fileno())
            set_nonblocking(control.fileno())
            channel.send(b"A")
            channel.close()

            wakeup_r, wakeup_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
            signal.signal(signal.SIGCHLD, lambda *_: None)
            signal.set_wakeup_fd(wakeup_w, warn_on_full_buffer=False)
            close_extra(listener.fileno(), control.fileno(), lifetime_fd, wakeup_r, wakeup_w)

            install_proxy_filter()
            _send_control(control, {"type": "PROXY_READY", "instance_id": instance_id})
            _serve_persistent_loop(
                listener, control, lifetime_fd, wakeup_r,
                instance_id, rules, proxy_worker_bpf,
            )


def _serve_persistent_loop(
    listener: socket.socket,
    control: socket.socket,
    lifetime_fd: int,
    wakeup_r: int,
    instance_id: str,
    rules: _ProxyRules,
    proxy_worker_bpf: bytes,
) -> None:
    poller = select.poll()
    control_fd = control.fileno()
    listener_fd = listener.fileno()
    poller.register(control_fd, select.POLLIN | select.POLLHUP | select.POLLERR)
    poller.register(wakeup_r, select.POLLIN)
    listener_registered = False

    # reg_id -> (worker_pid, barrier_w_fd); NEVER reaped until Supervisor replies ACK/NACK.
    pending: dict[int, tuple[int, int]] = {}
    # PIDs whose registration is resolved (ACKed or NACKed) and safe for targeted waitpid.
    reapable: set[int] = set()
    next_reg_id = 1
    draining_run_id: str | None = None
    frozen_sent = False
    parent_pid = os.getpid()

    def _sync_listener_watch() -> None:
        nonlocal listener_registered
        want = draining_run_id is None and (len(pending) + len(reapable)) < _MAX_CONNECTIONS
        if want and not listener_registered:
            poller.register(listener_fd, select.POLLIN)
            listener_registered = True
        elif not want and listener_registered:
            poller.unregister(listener_fd)
            listener_registered = False

    def _reap_resolved() -> None:
        for pid in list(reapable):
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                reapable.discard(pid)
            else:
                if done == pid:
                    reapable.discard(pid)

    def _maybe_advance_drain() -> None:
        nonlocal draining_run_id, frozen_sent
        if draining_run_id is None:
            return
        if not frozen_sent:
            if pending:
                # Wait for Supervisor to resolve any already-sent REGISTER_PROXY_WORKER
                # before releasing pending PIDs into reapable.
                return
            _send_control(control, {"type": "FROZEN", "run_id": draining_run_id})
            frozen_sent = True
        _reap_resolved()
        if not reapable and not pending:
            # Drain any completed connections left in the loopback accept queue.
            while True:
                stale = accept_nonblocking(listener)
                if stale is None:
                    break
                stale.close()
            done_run = draining_run_id
            draining_run_id = None
            frozen_sent = False
            _send_control(control, {"type": "PROXY_CLEAN", "run_id": done_run})

    _sync_listener_watch()

    while True:
        _sync_listener_watch()
        events = poller.poll()
        for fd, revents in events:
            if fd == wakeup_r:
                _drain_wakeup(wakeup_r)
                _reap_resolved()
                _maybe_advance_drain()
                continue

            if fd == control_fd:
                if revents & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                    return
                try:
                    raw, extra_fds = receive_fds(control, 16384, max_fds=0)
                except BlockingIOError:
                    continue
                if extra_fds or not raw:
                    return
                msg = json.loads(raw)
                mtype = msg.get("type")
                if mtype == "SHUTDOWN":
                    return
                if mtype in ("ACK", "NACK"):
                    reg_id = int(msg["reg_id"])
                    entry = pending.pop(reg_id, None)
                    if entry is not None:
                        pid, barrier_w = entry
                        if mtype == "ACK" and draining_run_id is None:
                            try:
                                grant = json.dumps({"deadline": msg.get("deadline")}).encode("ascii") + b"\n"
                                os.write(barrier_w, grant)
                            except OSError:
                                pass
                        _close_quiet(barrier_w)
                        reapable.add(pid)
                        _reap_resolved()
                    _maybe_advance_drain()
                elif mtype == "DRAIN_RUN":
                    draining_run_id = str(msg["run_id"])
                    frozen_sent = False
                    # Abort any still-pending workers immediately (they still stay in
                    # pending until Supervisor responds to their in-flight REGISTER).
                    for reg_id, (pid, barrier_w) in list(pending.items()):
                        if barrier_w >= 0:
                            _close_quiet(barrier_w)
                            pending[reg_id] = (pid, -1)
                    _reap_resolved()
                    _maybe_advance_drain()
                else:
                    return
                continue

            if fd == listener_fd and draining_run_id is None:
                while draining_run_id is None and (len(pending) + len(reapable)) < _MAX_CONNECTIONS:
                    client = accept_nonblocking(listener)
                    if client is None:
                        break
                    barrier_r, barrier_w = os.pipe2(os.O_CLOEXEC)
                    reg_id = next_reg_id
                    next_reg_id += 1
                    try:
                        pid = os.fork()
                    except OSError:
                        client.close()
                        _close_quiet(barrier_r)
                        _close_quiet(barrier_w)
                        break
                    if pid == 0:
                        _close_quiet(barrier_w)
                        _run_persistent_worker(
                            client.fileno(), barrier_r, lifetime_fd,
                            parent_pid, rules, proxy_worker_bpf,
                        )
                    client.close()
                    _close_quiet(barrier_r)
                    pending[reg_id] = (pid, barrier_w)
                    _send_control(control, {
                        "type": "REGISTER_PROXY_WORKER",
                        "instance_id": instance_id,
                        "reg_id": reg_id,
                        "worker_pid": pid,
                    })
