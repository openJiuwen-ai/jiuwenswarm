# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Focused protocol and boundary checks for the isolated proxy."""

import errno
import os
import signal
import socket
import sys
import time

import pytest

from ip_fixtures import (
    EXPANDED_PUBLIC_IPV6_SAMPLE,
    HEX_IPV4_SPELLING,
    IETF_SPECIAL_PURPOSE_IPV4_SAMPLE,
    IPV4_MAPPED_IPV6_SAMPLE,
    LOOPBACK_IPV4_SAMPLE,
    METADATA_SERVICE_IPV4,
    MULTICAST_IPV4_SAMPLE,
    NAT64_EMBEDDED_IPV4_SAMPLE,
    OCTAL_IPV4_SPELLING,
    PUBLIC_IPV4_SAMPLE,
    PUBLIC_IPV6_SAMPLE,
    SCOPED_LINK_LOCAL_IPV6_SAMPLE,
    SHARED_ADDRESS_IPV4_SAMPLE,
    SIX_TO_FOUR_IPV6_SAMPLE,
)

from jiuwenbox.enclio._address import endpoint, public_ip
from jiuwenbox.enclio._linux import receive_fd, send_fd, socket_pair
from jiuwenbox.enclio._proxy import (
    _ProxyRules,
    _egress_allows,
    _ip_matches,
    connect_endpoint,
    _parse_http,
    _tunnel,
)
from jiuwenbox.enclio._policy import EgressRules


# Fixed IPs below are classifier and protocol fixtures, not live remote endpoints.
@pytest.mark.parametrize("address", [
    LOOPBACK_IPV4_SAMPLE, METADATA_SERVICE_IPV4, IETF_SPECIAL_PURPOSE_IPV4_SAMPLE,
    SHARED_ADDRESS_IPV4_SAMPLE, MULTICAST_IPV4_SAMPLE, IPV4_MAPPED_IPV6_SAMPLE,
    NAT64_EMBEDDED_IPV4_SAMPLE, SIX_TO_FOUR_IPV6_SAMPLE, SCOPED_LINK_LOCAL_IPV6_SAMPLE,
])
def test_nonpublic_addresses(address):
    with pytest.raises(ValueError):
        public_ip(address)


def test_exact_dns_ip_and_port():
    assert endpoint("dns", "Example.Com.", 443) == ("dns", "example.com", 443)
    assert endpoint("ip", EXPANDED_PUBLIC_IPV6_SAMPLE, 443) == ("ip", PUBLIC_IPV6_SAMPLE, 443)
    for bad in (PUBLIC_IPV4_SAMPLE, OCTAL_IPV4_SPELLING, HEX_IPV4_SPELLING, "*.example.com", "x", "a..b"):
        with pytest.raises(ValueError):
            endpoint("dns", bad, 443)


def test_http_rewrites_hop_by_hop_fields():
    request = _parse_http(b"GET http://EXAMPLE.com/a?q=t HTTP/1.1\r\nHost: example.com\r\n"
                          b"Proxy-Authorization: secret\r\nConnection: X-Internal\r\nX-Internal: secret")
    assert request.destination == ("dns", "example.com", 80)
    assert request.headers == b"GET /a?q=t HTTP/1.1\r\nhost: example.com\r\nConnection: close\r\n\r\n"


def test_rejects_unauthorized_ip_before_opening_socket(monkeypatch):
    import jiuwenbox.enclio._proxy as proxy

    def no_socket(*_):
        pytest.fail("a mixed answer set must never cause a connection")

    monkeypatch.setattr(socket, "socket", no_socket)
    allowed = ("dns", "example.com", 443)
    with pytest.raises(PermissionError):
        connect_endpoint(
            ("ip", PUBLIC_IPV4_SAMPLE, 443),
            _ProxyRules(endpoints=frozenset({allowed})),
            proxy.time.monotonic() + 2,
        )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux SCM_RIGHTS flags")
def test_handoff_rejects_truncation_and_multiple_fds():
    import array

    tx, rx = socket_pair()
    with tx, rx, open("/dev/null") as file:
        fd = file.fileno()
        before = len(os.listdir("/proc/self/fd"))
        send_fd(tx, b"EXTRA", fd)
        with pytest.raises(ValueError):
            receive_fd(rx, b"E")
        tx.sendmsg([b"E"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd, fd, fd]))])
        with pytest.raises(ValueError):
            receive_fd(rx, b"E")
        assert len(os.listdir("/proc/self/fd")) == before
        send_fd(tx, b"E", fd)
        received = receive_fd(rx, b"E")
        try:
            assert not os.get_inheritable(received)
        finally:
            os.close(received)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux libseccomp")
def test_proxy_role_allows_dns_and_tcp_but_blocks_writes_exec_and_ioctl():
    import subprocess
    from pathlib import Path

    import jiuwenbox.enclio

    package = Path(jiuwenbox.enclio.__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "-I", "-c", """
import ctypes, errno, os, socket, sys, time
sys.path.insert(0, sys.argv[1])
from jiuwenbox.enclio._filters import install_proxy_filter
from jiuwenbox.enclio._proxy import connect_endpoint
import jiuwenbox.enclio._proxy as proxy

# The address classifier is tested independently. Use a localhost TCP
# fixture to prove the restricted transport can connect without ioctl.
listener = socket.create_server(('127.0.0.1', 0))
address = listener.getsockname()
proxy.public_ip = lambda ip: ip
install_proxy_filter()
assert socket.getaddrinfo('localhost', address[1], socket.AF_INET, socket.SOCK_STREAM)
key = ('dns', 'localhost', address[1])
from jiuwenbox.enclio._proxy import _ProxyRules
with connect_endpoint(key, _ProxyRules(endpoints=frozenset({key})), time.monotonic() + 2):
    listener.accept()[0].close()
assert open('/etc/hosts').read()
for blocked in (lambda: os.open('/dev/null', os.O_WRONLY),
                lambda: os.execve('/bin/true', ['true'], {}),
                lambda: os.chmod('/dev/null', 0o666)):
    try:
        blocked()
    except PermissionError:
        continue
    raise AssertionError('role operation was permitted')
libc = ctypes.CDLL(None, use_errno=True)
assert libc.ioctl(listener.fileno(), 0x541b, 0) == -1
assert ctypes.get_errno() == errno.EPERM
""", str(package)], capture_output=True, timeout=8)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


@pytest.mark.parametrize("tunnel", [False, True])
def test_upload_early_response_and_tunnel_half_close(monkeypatch, tunnel):
    import threading
    import time

    import jiuwenbox.enclio._proxy as proxy

    client, ingress = socket.socketpair()
    fixture, upstream = socket.socketpair()
    monkeypatch.setattr(proxy, "connect_endpoint", lambda *_: upstream)
    with client, ingress, fixture, upstream:
        client.settimeout(3)
        fixture.settimeout(3)
        worker = threading.Thread(target=proxy.serve_client, args=(ingress, _ProxyRules(endpoints=frozenset()), time.monotonic() + 3))
        worker.start()
        try:
            if tunnel:
                client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\npayload")
                client.shutdown(socket.SHUT_WR)
                body = bytearray()
                while True:
                    part = fixture.recv(1024)
                    if not part:
                        break
                    body.extend(part)
                assert body == b"payload"
                fixture.sendall(b"response")
                fixture.shutdown(socket.SHUT_WR)
                response = bytearray()
                while not response.endswith(b"response"):
                    packet = client.recv(1024)
                    assert packet
                    response.extend(packet)
                assert response.startswith(b"HTTP/1.1 200")
            else:
                client.sendall(b"POST http://example.com/upload HTTP/1.1\r\nHost: example.com\r\n"
                               b"Content-Length: 1000000\r\nExpect: 100-continue\r\n\r\n")
                head = bytearray()
                while not head.endswith(b"\r\n\r\n"):
                    chunk = fixture.recv(1024)
                    assert chunk
                    head.extend(chunk)
                assert head.startswith(b"POST /upload HTTP/1.1\r\n")
                fixture.sendall(b"HTTP/1.1 413 Payload Too Large\r\nContent-Length: 0\r\n\r\n")
                fixture.shutdown(socket.SHUT_WR)
                assert client.recv(1024).startswith(b"HTTP/1.1 413")
        finally:
            client.close()
            fixture.close()
            worker.join(4)
            assert not worker.is_alive()


@pytest.mark.parametrize("invalid_state", ["reader", "writer", "buffer"])
def test_tunnel_rejects_missing_peer_or_buffer(monkeypatch, invalid_state):
    from types import SimpleNamespace

    import jiuwenbox.enclio._proxy as proxy

    unexpected = object()
    ready = ([unexpected], []) if invalid_state == "reader" else ([], [unexpected])
    flow = SimpleNamespace(deadline=1, last=0, wait=lambda *_: ready)
    if invalid_state == "buffer":
        monkeypatch.setattr(proxy, "bytearray", lambda *_: None, raising=False)
    left, right = socket.socketpair()
    with left, right, pytest.raises(ValueError, match="unknown_tunnel_(peer|buffer)"):
        _tunnel(flow, left, right, b"")


@pytest.mark.parametrize("extra", [
    b"Host: example.com\r\n",
    b"Host : example.com\r\n",
    b"Transfer-Encoding: chunked\r\nContent-Length: 0\r\n",
    b"Connection: content-length\r\nContent-Length: 0\r\n",
    b"Transfer-Encoding: gzip, chunked\r\n",
    b"Expect: invalid\x01\r\n",
])
def test_http_rejects_ambiguous_framing(extra):
    with pytest.raises(ValueError):
        _parse_http(b"POST http://example.com/x HTTP/1.1\r\nHost: example.com\r\n" + extra.rstrip(b"\r\n"))


def test_rejects_mixed_dns_before_opening_socket(monkeypatch):
    import jiuwenbox.enclio._proxy as proxy

    def addresses(*_):
        return [(socket.AF_INET, 1, 6, "", (ip, 443)) for ip in ("1.1.1.1", "169.254.169.254")]

    def no_socket(*_):
        pytest.fail("a mixed answer set must never cause a connection")

    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    monkeypatch.setattr(socket, "socket", no_socket)
    allowed = ("dns", "example.com", 443)
    with pytest.raises(ValueError):
        connect_endpoint(
            allowed,
            _ProxyRules(endpoints=frozenset({allowed})),
            proxy.time.monotonic() + 2,
        )
    with pytest.raises(PermissionError):
        connect_endpoint(
            ("ip", PUBLIC_IPV4_SAMPLE, 443),
            _ProxyRules(endpoints=frozenset({allowed})),
            proxy.time.monotonic() + 2,
        )


# ---------------------------------------------------------------------- #
# E01-E27 egress rule unit tests (fixed DNS + fake dialer, no real network)
# ---------------------------------------------------------------------- #
# Fixed public IPs used as policy fixtures (not live service targets).
_IP_A = PUBLIC_IPV4_SAMPLE          # 1.1.1.1
_IP_B = "1.0.0.1"                   # public, same /24 as A for CIDR tests
_IP_C = "8.8.8.8"                   # public, outside A's /24


class _FakeSocket:
    """Records connect_ex calls; succeeds for accepted (ip, port) pairs."""

    def __init__(self, dialer, family):
        self._dialer = dialer
        self._family = family

    def connect_ex(self, address):
        ip, port = address[0], address[1]
        self._dialer.attempts.append((ip, port))
        if (ip, port) in self._dialer._accept:
            return 0
        return errno.ECONNREFUSED

    def getsockopt(self, level, opt):
        return 0

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class _FakeDialer:
    """Replacement for socket.socket that records every connect attempt."""

    def __init__(self, accept=()):
        self.attempts: list[tuple[str, int]] = []
        self._accept = set(accept)

    def __call__(self, family, type_, protocol):
        return _FakeSocket(self, family)


def _egress_rules(**kw) -> _ProxyRules:
    return _ProxyRules(egress=EgressRules(**kw))


def _dns(monkeypatch, mapping):
    """Patch getaddrinfo to return fixed IPs per hostname. Ignores signal timers."""
    def fake_getaddrinfo(host, port, *args, **kwargs):
        host = host.rstrip(".")
        ips = mapping.get(host, [])
        return [(socket.AF_INET, 1, 6, "", (ip, port)) for ip in ips]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(signal, "setitimer", lambda *a: (0.0, 0.0))
    monkeypatch.setattr(signal, "getitimer", lambda *a: (0.0, 0.0))


def test_e01_default_allow_blocked_port(monkeypatch):
    """E01: default allow + blocked_ports [22]; 8443 dialed, 22 zero dial."""
    dialer = _FakeDialer(accept={(_IP_C, 8443)})
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=False, blocked_ports=(22,))
    deadline = time.monotonic() + 10
    connect_endpoint(("ip", _IP_C, 8443), rules, deadline)
    assert dialer.attempts == [(_IP_C, 8443)]
    dialer.attempts.clear()
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", _IP_C, 22), rules, deadline)
    assert dialer.attempts == []


def test_e02_no_implicit_ports(monkeypatch):
    """E02: default deny + allowed A, no allowed_ports; A:80/443/8443 all allowed,
    C rejected. Omitting allowed_ports and explicit [] produce the same
    EgressRules (empty tuple), so one assertion covers both."""
    dialer = _FakeDialer(accept={(_IP_A, 80), (_IP_A, 443), (_IP_A, 8443)})
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=True, allowed_ips=(_IP_A + "/32",))
    deadline = time.monotonic() + 10
    for port in (80, 443, 8443):
        connect_endpoint(("ip", _IP_A, port), rules, deadline)
    assert {tuple(a) for a in dialer.attempts} == {(_IP_A, 80), (_IP_A, 443), (_IP_A, 8443)}
    # C is not in allowed_ips → rejected.
    dialer.attempts.clear()
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", _IP_C, 8443), rules, deadline)
    assert dialer.attempts == []


def test_e03_explicit_allowed_ports(monkeypatch):
    """E03: default deny + allowed A + allowed_ports [8443]; only 8443 dialed."""
    dialer = _FakeDialer(accept={(_IP_A, 8443)})
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(
        default_deny=True, allowed_ips=(_IP_A + "/32",), allowed_ports=(8443,),
    )
    deadline = time.monotonic() + 10
    connect_endpoint(("ip", _IP_A, 8443), rules, deadline)
    assert dialer.attempts == [(_IP_A, 8443)]
    for port in (80, 443):
        dialer.attempts.clear()
        with pytest.raises(PermissionError):
            connect_endpoint(("ip", _IP_A, port), rules, deadline)
        assert dialer.attempts == []


def test_e04_all_ports_subtracted(monkeypatch):
    """E04: allowed_ports [443] + blocked_ports [443] -> 443 and 8443 both rejected."""
    dialer = _FakeDialer()
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(
        default_deny=True, allowed_ips=(_IP_A + "/32",),
        allowed_ports=(443,), blocked_ports=(443,),
    )
    deadline = time.monotonic() + 10
    for port in (443, 8443):
        with pytest.raises(PermissionError):
            connect_endpoint(("ip", _IP_A, port), rules, deadline)
    assert dialer.attempts == []


def test_e06_cidr_conflict(monkeypatch):
    """E06: allow /8 covering A,B; block narrower A; only B:8443 dialed."""
    dialer = _FakeDialer(accept={(_IP_B, 8443)})
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(
        default_deny=True,
        allowed_ips=("1.0.0.0/8",),
        blocked_ips=(_IP_A + "/32",),
        allowed_ports=(8443,),
    )
    deadline = time.monotonic() + 10
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", _IP_A, 8443), rules, deadline)
    connect_endpoint(("ip", _IP_B, 8443), rules, deadline)
    assert dialer.attempts == [(_IP_B, 8443)]


def test_e07_blocked_domain_via_dns(monkeypatch):
    """E07: blocked_domains resolve to A; literal A, domain, and alias all rejected."""
    _dns(monkeypatch, {
        "bad.example.test": [_IP_A],
        "alias.example.test": [_IP_A],
        "ok.example.test": [_IP_B],
    })
    dialer = _FakeDialer(accept={(_IP_B, 8443)})
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=False, blocked_ips=(_IP_A + "/32",))
    deadline = time.monotonic() + 10
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", _IP_A, 8443), rules, deadline)
    with pytest.raises(PermissionError):
        connect_endpoint(("dns", "bad.example.test", 8443), rules, deadline)
    with pytest.raises(PermissionError):
        connect_endpoint(("dns", "alias.example.test", 8443), rules, deadline)
    connect_endpoint(("dns", "ok.example.test", 8443), rules, deadline)
    assert dialer.attempts == [(_IP_B, 8443)]


def test_e09_multi_address_partial_block(monkeypatch):
    """E09: domain returns A,B; A blocked; B dial fails -> only B tried, A never tried."""
    _dns(monkeypatch, {"multi.example.test": [_IP_A, _IP_B]})
    dialer = _FakeDialer(accept=set())
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=False, blocked_ips=(_IP_A + "/32",))
    deadline = time.monotonic() + 10
    with pytest.raises(OSError):
        connect_endpoint(("dns", "multi.example.test", 8443), rules, deadline)
    assert dialer.attempts == [(_IP_B, 8443)]


def test_e11_tcp53_exception_order(monkeypatch):
    """E11: default_deny + blocked A -> A:53 allowed by TCP 53 exception.
    Adding blocked_ports [53] -> A:53 rejected at step 1."""
    dialer = _FakeDialer(accept={(_IP_A, 53)})
    monkeypatch.setattr(socket, "socket", dialer)
    rules1 = _egress_rules(default_deny=True, blocked_ips=(_IP_A + "/32",))
    deadline = time.monotonic() + 10
    connect_endpoint(("ip", _IP_A, 53), rules1, deadline)
    assert dialer.attempts == [(_IP_A, 53)]
    dialer.attempts.clear()
    rules2 = _egress_rules(
        default_deny=True, blocked_ips=(_IP_A + "/32",), blocked_ports=(53,),
    )
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", _IP_A, 53), rules2, deadline)
    assert dialer.attempts == []


def test_e11_default_allow_ip_blocked_53(monkeypatch):
    """E11: default allow + blocked A -> A:53 rejected at step 3 (no 53 exception)."""
    dialer = _FakeDialer()
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=False, blocked_ips=(_IP_A + "/32",))
    deadline = time.monotonic() + 10
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", _IP_A, 53), rules, deadline)
    assert dialer.attempts == []


def test_e26_blocked_port_skips_dns(monkeypatch):
    """E26: blocked port rejects before DNS lookup -- getaddrinfo never called."""
    dns_called = []

    def fake_getaddrinfo(*args, **kwargs):
        dns_called.append(args)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(signal, "setitimer", lambda *a: (0.0, 0.0))
    monkeypatch.setattr(signal, "getitimer", lambda *a: (0.0, 0.0))
    rules = _egress_rules(default_deny=False, blocked_ports=(22,))
    deadline = time.monotonic() + 10
    with pytest.raises(PermissionError):
        connect_endpoint(("dns", "example.com", 22), rules, deadline)
    assert dns_called == []


def test_e17_missing_rules_denies_all():
    """E17: a _ProxyRules with neither endpoints nor egress denies all."""
    import jiuwenbox.enclio._proxy as proxy
    with pytest.raises(PermissionError):
        connect_endpoint(
            ("ip", _IP_A, 443),
            _ProxyRules(),
            proxy.time.monotonic() + 2,
        )


def test_e17_mixed_rules_rejected_at_serve():
    """E17: serve() rejects a payload with both endpoints and rules_json."""
    import jiuwenbox.enclio._proxy as proxy
    payload = {
        "id": "test", "startup": 5, "deadline": 10,
        "endpoints": [("dns", "example.com", 443)],
        "rules_json": EgressRules(default_deny=True).to_json(),
    }
    with pytest.raises(ValueError, match="mixed_rules"):
        proxy.serve(-1, -1, payload)


def test_e17_missing_snapshot_rejected_at_serve():
    """E17: serve() rejects a payload with neither endpoints nor rules_json."""
    import jiuwenbox.enclio._proxy as proxy
    payload = {"id": "test", "startup": 5, "deadline": 10,
               "endpoints": [], "rules_json": ""}
    with pytest.raises(ValueError, match="missing_rules"):
        proxy.serve(-1, -1, payload)


def test_e18_invalid_port_rejected():
    """E18: port 0 and 65536 are rejected by EgressRules validation."""
    from jiuwenbox.enclio._policy import _validate_egress_rules
    for bad in (0, 65536):
        with pytest.raises(ValueError, match="invalid_network_rules"):
            _validate_egress_rules(EgressRules(allowed_ports=(bad,)))


def test_from_json_rejects_invalid_cidr():
    """P2 #5: invalid CIDR entries in from_json are rejected at proxy startup,
    not silently skipped by _ip_matches at connection time."""
    import json
    # "not-a-cidr" passes the string check but fails ip_network validation.
    bad = json.dumps({
        "default_deny": True,
        "allowed_ips": ["not-a-cidr"],
        "blocked_ips": [],
        "allowed_ports": [],
        "blocked_ports": [],
    })
    with pytest.raises(ValueError, match="invalid_rules_json"):
        EgressRules.from_json(bad)
    # Valid CIDR still accepted.
    good = json.dumps({
        "default_deny": True,
        "allowed_ips": ["10.0.0.0/8"],
        "blocked_ips": [],
        "allowed_ports": [],
        "blocked_ports": [],
    })
    rules = EgressRules.from_json(good)
    assert rules.allowed_ips == ("10.0.0.0/8",)


def test_from_json_rejects_budget_overflow():
    """P2 #5: a snapshot exceeding the rule budget is rejected at from_json."""
    import json
    from jiuwenbox.enclio._policy import _MAX_RULE_ENTRIES
    many = [f"10.{i // 256 % 256}.{i % 256}.0/24" for i in range(_MAX_RULE_ENTRIES + 1)]
    bad = json.dumps({
        "default_deny": True,
        "allowed_ips": many,
        "blocked_ips": [],
        "allowed_ports": [],
        "blocked_ports": [],
    })
    with pytest.raises(ValueError, match="invalid_rules_json"):
        EgressRules.from_json(bad)


def test_ip_matches_cidr_and_plain():
    """_ip_matches handles CIDR notation and plain IPs, respects address family."""
    assert _ip_matches("1.1.1.1", ("1.0.0.0/8",))
    assert _ip_matches("1.1.1.1", ("1.1.1.1",))
    assert not _ip_matches("8.8.8.8", ("1.0.0.0/8",))
    assert _ip_matches("2606:4700::1111", ("2606:4700::/32",))
    assert not _ip_matches("1.1.1.1", ("2606:4700::/32",))
    assert not _ip_matches("not-an-ip", ("1.0.0.0/8",))


def test_egress_rules_roundtrip():
    """EgressRules.to_json / from_json roundtrip preserves all fields."""
    r = EgressRules(
        default_deny=True,
        allowed_ips=("1.0.0.0/24", "8.8.8.8"),
        blocked_ips=("10.0.0.0/8",),
        allowed_ports=(443, 8443),
        blocked_ports=(22,),
    )
    assert EgressRules.from_json(r.to_json()) == r


def test_e10_fixed_dial_target_no_re_resolution(monkeypatch):
    """E10: the proxy dials the already-checked numeric IP, not the name.

    DNS may return different results on repeated calls, but the proxy
    resolves once and dials the numeric address. Verify that getaddrinfo
    is called exactly once and the dial uses the first resolved IP.
    """
    call_count = [0]

    def fake_getaddrinfo(host, port, *args, **kwargs):
        call_count[0] += 1
        # Return B on the first call; if re-resolved, would return A (blocked).
        return [(socket.AF_INET, 1, 6, "", (_IP_B, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(signal, "setitimer", lambda *a: (0.0, 0.0))
    monkeypatch.setattr(signal, "getitimer", lambda *a: (0.0, 0.0))
    dialer = _FakeDialer(accept={(_IP_B, 8443)})
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=False, blocked_ips=(_IP_A + "/32",))
    deadline = time.monotonic() + 10
    connect_endpoint(("dns", "target.example.test", 8443), rules, deadline)
    assert call_count[0] == 1, "getaddrinfo must be called exactly once"
    assert dialer.attempts == [(_IP_B, 8443)]


def test_e15_nxdomain_no_dial(monkeypatch):
    """E15: NXDOMAIN produces no upstream dialing."""
    def fake_getaddrinfo(host, port, *args, **kwargs):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(signal, "setitimer", lambda *a: (0.0, 0.0))
    monkeypatch.setattr(signal, "getitimer", lambda *a: (0.0, 0.0))
    dialer = _FakeDialer()
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=False)
    deadline = time.monotonic() + 10
    with pytest.raises(OSError):
        connect_endpoint(("dns", "nonexistent.example.test", 8443), rules, deadline)
    assert dialer.attempts == []


def test_e15_too_many_dns_results(monkeypatch):
    """E15: exceeding the 128-result DNS budget produces no upstream dialing."""
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, 1, 6, "", (_IP_A, port)) for _ in range(129)]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(signal, "setitimer", lambda *a: (0.0, 0.0))
    monkeypatch.setattr(signal, "getitimer", lambda *a: (0.0, 0.0))
    dialer = _FakeDialer()
    monkeypatch.setattr(socket, "socket", dialer)
    rules = _egress_rules(default_deny=False)
    deadline = time.monotonic() + 10
    with pytest.raises(ValueError, match="dns_budget"):
        connect_endpoint(("dns", "many.example.test", 8443), rules, deadline)
    assert dialer.attempts == []


def test_e13_ipv6_cidr_allow_and_block(monkeypatch):
    """E13: IPv6 CIDR matching respects address family; IPv4 CIDR does
    not match IPv6 targets and vice versa."""
    ip6_a = "2606:4700::1111"
    ip6_b = "2606:4700::2222"
    dialer = _FakeDialer(accept={(ip6_a, 8443)})
    monkeypatch.setattr(socket, "socket", dialer)
    # Allow /32 covering A; block narrower /128 for B.
    rules = _egress_rules(
        default_deny=True,
        allowed_ips=("2606:4700::/32",),
        blocked_ips=(ip6_b + "/128",),
        allowed_ports=(8443,),
    )
    deadline = time.monotonic() + 10
    connect_endpoint(("ip", ip6_a, 8443), rules, deadline)
    assert dialer.attempts == [(ip6_a, 8443)]
    dialer.attempts.clear()
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", ip6_b, 8443), rules, deadline)
    assert dialer.attempts == []
