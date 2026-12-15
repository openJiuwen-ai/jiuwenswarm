# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Focused protocol and boundary checks for the isolated proxy."""

import os
import socket
import sys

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
from jiuwenbox.enclio._proxy import connect_endpoint, _parse_http, _tunnel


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
        connect_endpoint(("ip", PUBLIC_IPV4_SAMPLE, 443), frozenset({allowed}), proxy.time.monotonic() + 2)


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
with connect_endpoint(key, frozenset({key}), time.monotonic() + 2):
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
        worker = threading.Thread(target=proxy.serve_client, args=(ingress, frozenset(), time.monotonic() + 3))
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
        connect_endpoint(allowed, frozenset({allowed}), proxy.time.monotonic() + 2)
    with pytest.raises(PermissionError):
        connect_endpoint(("ip", PUBLIC_IPV4_SAMPLE, 443), frozenset({allowed}), proxy.time.monotonic() + 2)
