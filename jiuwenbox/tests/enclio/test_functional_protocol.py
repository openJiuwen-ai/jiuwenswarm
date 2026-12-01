# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Deterministic protocol, configuration and cleanup boundaries."""

import errno
import os
import socket
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenbox.enclio import CommandRequest, Deployment, Endpoint, LiteSandboxEngine, Mount, Network, SandboxPolicy
from jiuwenbox.enclio._address import endpoint
from jiuwenbox.enclio._policy import compile_plan, snapshot_command
from jiuwenbox.enclio._proxy import ProxyFlow, _Input, _parse_http, _socks


@pytest.fixture
def deployment():
    return Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),))


@pytest.mark.parametrize("changes", [
    {"max_concurrent": 0}, {"max_concurrent": 257}, {"max_concurrent": True},
    {"max_input_bytes": -1}, {"max_output_bytes": 256 * 1024**2 + 1},
    {"startup_seconds": 0}, {"startup_seconds": 301}, {"cleanup_seconds": 61},
    {"startup_seconds": float("inf")}, {"python": "python3"},
    {"sandbox_python": "/elsewhere/python"},
    {"runtime_mounts": (Mount("/usr", "/usr", mode="rw"),)},
])
def test_deployment_rejects_invalid_values(deployment, changes):
    with pytest.raises((ValueError, TypeError)):
        LiteSandboxEngine(replace(deployment, **changes))


@pytest.mark.parametrize("changes", [
    {"max_concurrent": 1}, {"max_concurrent": 256}, {"max_input_bytes": 0},
    {"max_output_bytes": 0}, {"startup_seconds": 300}, {"cleanup_seconds": 60},
])
def test_deployment_accepts_exact_limits(deployment, changes):
    LiteSandboxEngine(replace(deployment, **changes))


@pytest.mark.parametrize("field,maximum", [("mounts", 128), ("endpoints", 256), ("runtime", 64)])
def test_policy_collection_limits(deployment, tmp_path, field, maximum):
    for count in (maximum, maximum + 1):
        effective = deployment
        policy = SandboxPolicy()
        if field == "mounts":
            policy = replace(policy, mounts=tuple(Mount(str(tmp_path), f"/data/{i}") for i in range(count)))
        elif field == "endpoints":
            policy = replace(policy, network=Network("isolated", tuple(Endpoint("dns", f"a{i}.example.com", 443) for i in range(count))))
        else:
            effective = replace(deployment, runtime_mounts=tuple(Mount("/usr", "/usr", mode="ro") for _ in range(count)))
        if count > maximum:
            with pytest.raises(ValueError):
                engine = LiteSandboxEngine(effective)
                compile_plan(policy, engine._deployment)
        else:
            engine = LiteSandboxEngine(effective)
            compile_plan(policy, engine._deployment)


@pytest.mark.parametrize("field", ["argv_count", "env_count", "argument_bytes"])
def test_request_exact_size_limits(deployment, field):
    engine = LiteSandboxEngine(deployment)
    plan = compile_plan(SandboxPolicy(), engine._deployment)
    for overflow in (False, True):
        if field == "argv_count":
            request = CommandRequest(("/bin/true",) + ("x",) * (4095 + overflow))
        elif field == "env_count":
            request = CommandRequest(("/bin/true",), env={f"V{i}": "x" for i in range(1024 + overflow)})
        else:
            request = CommandRequest(("/bin/true", "x" * (128 * 1024 - 1 + overflow)))
        if overflow:
            with pytest.raises(ValueError):
                snapshot_command(request, plan, engine._deployment["max_input"])
        else:
            snapshot_command(request, plan, engine._deployment["max_input"])


@pytest.mark.parametrize("kind,address,port,valid", [
    ("dns", "EXAMPLE.COM.", 443, True), ("ip", "1.1.1.1", 443, True),
    ("ip", "2606:4700::1111", 443, True), ("dns", "*.example.com", 443, False),
    ("ip", "10.0.0.1", 443, False), ("ip", "172.16.0.1", 443, False),
    ("ip", "192.168.0.1", 443, False), ("ip", "169.254.169.254", 443, False),
    ("ip", "127.0.0.1", 443, False), ("ip", "fe80::1%eth0", 443, False),
    ("dns", "example.com", 0, False), ("dns", "example.com", 65536, False),
    ("dns", "example.com", True, False),
])
def test_endpoint_authorization_inputs(kind, address, port, valid):
    if valid:
        value = endpoint(kind, address, port)
        assert value[0] == kind and value[2] == port
    else:
        with pytest.raises(ValueError):
            endpoint(kind, address, port)


@pytest.mark.parametrize("packet", [
    b"GET http://example.com/ HTTP/1.1", b"GET / HTTP/1.1\r\nHost: example.com",
    b"GET http://example.com/ HTTP/1.1\r\nHost: other.example.com",
    b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:444",
    b"GET http://user@example.com/ HTTP/1.1\r\nHost: example.com",
    b"GET http://example.com/#fragment HTTP/1.1\r\nHost: example.com",
    b"POST http://example.com/ HTTP/1.1\r\nHost: example.com\r\nContent-Length: -1",
    b"POST http://example.com/ HTTP/1.1\r\nHost: example.com\r\nContent-Length: 0\r\nContent-Length: 0",
    b"POST http://example.com/ HTTP/1.1\r\nHost: example.com\r\nContent-Length: 0\r\nTransfer-Encoding: chunked",
    b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nConnection: host",
])
def test_malformed_http_never_reaches_connect(packet):
    with pytest.raises(ValueError):
        _parse_http(packet)


@pytest.mark.parametrize("body_header", [b"Content-Length: 0", b"Content-Length: 67108864", b"Transfer-Encoding: chunked", b"Expect: 100-continue"])
def test_supported_http_body_headers(body_header):
    request = _parse_http(b"POST http://EXAMPLE.com/upload?q=1 HTTP/1.1\r\nHost: example.com\r\n" + body_header)
    assert request.destination == ("dns", "example.com", 80)
    assert request.headers.startswith(b"POST /upload?q=1 HTTP/1.1\r\n")


@pytest.mark.parametrize("length", [b"67108865", b"999999999", b"1x", b"0000000000"])
def test_content_length_over_budget(length):
    with pytest.raises(ValueError):
        _parse_http(b"POST http://example.com/ HTTP/1.1\r\nHost: example.com\r\nContent-Length: " + length)


@pytest.mark.parametrize("typ,payload,expected", [
    (3, bytes([11]) + b"example.com", ("dns", "example.com", 443)),
    (1, socket.inet_pton(socket.AF_INET, "1.1.1.1"), ("ip", "1.1.1.1", 443)),
    (4, socket.inet_pton(socket.AF_INET6, "2606:4700::1111"), ("ip", "2606:4700::1111", 443)),
])
def test_socks_address_forms(typ, payload, expected):
    left, right = socket.socketpair()
    with left, right:
        left.sendall(b"\x01\x00\x05\x01\x00" + bytes([typ]) + payload + b"\x01\xbb")
        value = _socks(_Input(right, ProxyFlow(time.monotonic() + 2)), b"\x05", time.monotonic() + 2)
        assert value == expected
        assert left.recv(2) == b"\x05\x00"


@pytest.mark.parametrize("cmd,typ", [(2, 3), (3, 3), (1, 5)])
def test_socks_unsupported_commands(cmd, typ):
    left, right = socket.socketpair()
    with left, right:
        left.sendall(b"\x01\x00\x05" + bytes([cmd, 0, typ]))
        with pytest.raises(ValueError):
            _socks(_Input(right, ProxyFlow(time.monotonic() + 2)), b"\x05", time.monotonic() + 2)


@pytest.mark.parametrize("addresses", [[], ["1.1.1.1", "10.0.0.1"], ["1.1.1.1"] * 129])
def test_dns_rejects_entire_invalid_set_before_socket(monkeypatch, addresses):
    import jiuwenbox.enclio._proxy as proxy

    rule = ("dns", "example.com", 443)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: [(socket.AF_INET, 1, 6, "", (address, 443)) for address in addresses])

    def unexpected_socket(*args, **kwargs):
        pytest.fail("unsafe DNS answer attempted to dial")

    monkeypatch.setattr(socket, "socket", unexpected_socket)
    with pytest.raises(ValueError):
        proxy.connect_endpoint(rule, frozenset({rule}), time.monotonic() + 2)


def test_proxy_lifetime_prevents_false_cleanup_confirmation():
    from jiuwenbox.enclio._resources import cleanup

    read, write = os.pipe()
    try:
        assert cleanup([], [], 0.03, read) is False
        os.close(write)
        write = -1
        assert cleanup([], [], 0.1, read) is True
    finally:
        os.close(read)
        if write >= 0:
            os.close(write)


def test_real_nonempty_group_directory_is_not_reported_clean(tmp_path):
    from jiuwenbox.enclio._resources import cleanup

    (tmp_path / "cgroup.procs").write_text("")
    (tmp_path / "obstruction").touch()
    assert cleanup([tmp_path], [], 0.03, None) is False
    assert tmp_path.exists()


@pytest.mark.parametrize("limits", [
    {"memory_max": True}, {"memory_max": -1}, {"memory_max": ""},
    {"pids_max": True}, {"pids_max": 0}, {"cpu_max": True}, {"cpu_max": -0.5},
])
def test_invalid_resource_limits(limits):
    from jiuwenbox.models.policy import CgroupPolicy

    with pytest.raises(ValueError):
        CgroupPolicy.model_validate(limits)
