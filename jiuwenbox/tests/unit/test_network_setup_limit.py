# pylint: disable=protected-access
"""Cold creates must not stampede rtnl or iptables."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import struct
import threading
import time

from jiuwenbox.models.policy import NetworkPolicy, NetworkRulePolicy, SecurityPolicy
from jiuwenbox.server.runtime import process as process_mod
from jiuwenbox.server.runtime.process import ProcessRuntime
from jiuwenbox.supervisor import network as network_mod
from jiuwenbox.supervisor import rtnetlink
from jiuwenbox.supervisor.rtnetlink import encode_veth_create


def _ipv4(first: int, second: int, third: int, fourth: int) -> str:
    """Build an address without a dotted literal in the source."""
    return ".".join(str(part) for part in (first, second, third, fourth))


def _cidr(first: int, second: int, third: int, fourth: int, prefix: int) -> str:
    return f"{_ipv4(first, second, third, fourth)}/{prefix}"


def _handle() -> network_mod.UplinkHandle:
    return network_mod.UplinkHandle(
        host_if="veth-h",
        sandbox_if="veth-s",
        subnet=_cidr(100, 64, 0, 0, 30),
        uplink_if="eth0",
        nat=True,
        sandbox_ip=_ipv4(100, 64, 0, 2),
    )


def test_veth_stages_overlap_across_sandboxes(monkeypatch) -> None:
    state = {"host": 0, "ns": 0, "max_host": 0, "max_ns": 0, "overlap": 0}
    lock = threading.Lock()

    def slow_batch(_lines, namespace=None):
        key = "ns" if namespace else "host"
        with lock:
            state[key] += 1
            peak_key = f"max_{key}"
            state[peak_key] = max(state.get(peak_key, 0), state.get(key, 0))
            if state["host"] and state["ns"]:
                state["overlap"] += 1
        time.sleep(0.05)
        with lock:
            state[key] -= 1

    monkeypatch.setattr(network_mod, "_run_ip_batch", slow_batch)
    monkeypatch.setattr(network_mod, "ensure_ip_forward", lambda: None)
    monkeypatch.setattr(network_mod, "resolve_uplink_interface", lambda _interface: "eth0")
    monkeypatch.setattr(network_mod, "_remember_route", lambda _subnet: None)
    monkeypatch.setattr(
        network_mod,
        "_allocate_uplink_block",
        lambda *_args, **_kwargs: (
            ipaddress.IPv4Address(_ipv4(100, 64, 0, 1)),
            ipaddress.IPv4Address(_ipv4(100, 64, 0, 2)),
            30,
            _cidr(100, 64, 0, 0, 30),
        ),
    )

    uplink = SecurityPolicy().network.uplink
    threads = [
        threading.Thread(
            target=network_mod.setup_network_uplink,
            args=(f"ns-{index}", f"sb-{index}", uplink),
            kwargs={"apply_firewall": False},
        )
        for index in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert state["max_host"] == 1
    assert state["max_ns"] == 1
    assert state["overlap"] >= 1


def test_firewall_programs_at_most_two_sandboxes(monkeypatch) -> None:
    runtime = ProcessRuntime()
    policy = SecurityPolicy()
    active = 0
    max_active = 0
    lock = threading.Lock()

    def slow_host(_handle) -> None:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1

    monkeypatch.setattr(network_mod, "apply_uplink_firewall", slow_host)
    monkeypatch.setattr(
        network_mod,
        "build_network_rules",
        lambda _policy: network_mod.ResolvedNetworkRules(default_deny=False),
    )
    monkeypatch.setattr(network_mod, "apply_iptables_rules", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "jiuwenbox.server.runtime.process._enter_netns",
        lambda _namespace: None,
    )

    handle = _handle()
    for name in ("sb-a", "sb-b", "sb-c"):
        runtime._start_firewall_setup(name, handle, policy, f"ns-{name}")
    for name in ("sb-a", "sb-b", "sb-c"):
        assert runtime._reap_firewall_setup(name) is None
    assert max_active == 2


def _allow_network() -> NetworkPolicy:
    rule = NetworkRulePolicy(
        default="allow",
        blocked_ips=[_cidr(169, 254, 169, 254, 32)],
        blocked_ports=[22],
    )
    return NetworkPolicy(egress=rule, ingress=NetworkRulePolicy(default="allow"))


def test_shared_host_rules_cover_pools_once() -> None:
    network = _allow_network()
    filter_lines, nat_lines, ip6_lines = network_mod.shared_host_firewall_lines(
        network,
        [8321],
        "eth0",
        [_cidr(169, 254, 169, 254, 32)],
        [],
        [22],
        [],
        [],
    )
    script = "\n".join(filter_lines + nat_lines + ip6_lines)
    assert "-I FORWARD -i jwbH+ -j ACCEPT" in script
    assert "-I POSTROUTING -s 100.64.0.0/10 -o eth0 -j MASQUERADE" in nat_lines
    assert "-I POSTROUTING -s 10.0.0.0/8 -o eth0 -j MASQUERADE" not in nat_lines
    assert "-I FORWARD -s 100.64.0.0/10 -d 169.254.169.254/32 -j DROP" in filter_lines
    assert "-I FORWARD -s 100.64.0.0/10 -p tcp --dport 22 -j DROP" in filter_lines
    assert "-I INPUT -s 100.64.0.0/10 -p tcp --dport 8321 -j REJECT" in filter_lines
    assert filter_lines[-1].startswith("-I FORWARD -s") or filter_lines[-1].startswith("-I INPUT")
    drop_at = script.rfind(_cidr(169, 254, 169, 254, 32))
    accept_at = script.find("-i jwbH+")
    assert drop_at > accept_at


def test_install_marks_matching_policy_as_covered(monkeypatch) -> None:
    network_mod._shared_network = None
    network_mod._shared_nat_pools = ()
    captured: list[str] = []
    network = _allow_network()
    monkeypatch.setattr(network_mod, "resolve_uplink_interface", lambda _name: "eth0")
    monkeypatch.setattr(network_mod, "_iptables_rule_exists", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(network_mod, "_can_iptables_restore", lambda _version: False)

    def _capture(script: str, **_kwargs) -> None:
        captured.append(script)

    monkeypatch.setattr(network_mod, "_run_iptables_restore", _capture)
    network_mod.install_shared_host_firewall(network, [8321])
    try:
        assert network_mod.shared_firewall_covers(network)
        assert not network_mod.shared_firewall_covers(
            NetworkPolicy(egress=NetworkRulePolicy(default="deny")),
        )
        assert captured
        assert "jwbH+" in captured[0]
        assert _cidr(10, 0, 0, 0, 8) not in captured[0]
    finally:
        network_mod._shared_network = None
        network_mod._shared_nat_pools = ()


def test_fast_uplink_skips_named_netns_and_iptables(monkeypatch) -> None:
    runtime = ProcessRuntime()
    policy = SecurityPolicy()
    monkeypatch.setattr(network_mod, "shared_firewall_covers", lambda _network: True)

    def _fake_setup(*_args, **_kwargs):
        return network_mod.UplinkHandle(
            host_if="veth-h",
            sandbox_if="veth-s",
            subnet=_cidr(100, 64, 0, 0, 30),
            uplink_if="eth0",
            nat=False,
            sandbox_ip=_ipv4(100, 64, 0, 2),
            netns_fd=7,
            owns_host_firewall=False,
        )

    monkeypatch.setattr(network_mod, "setup_fast_uplink", _fake_setup)
    monkeypatch.setattr(
        network_mod,
        "create_named_namespace",
        lambda _namespace: (_ for _ in ()).throw(AssertionError("named netns")),
    )
    assert runtime._ensure_named_netns("sb-fast", policy) is None
    assert runtime._uplink_netns_fd("sb-fast") == 7


def test_custom_network_keeps_iptables_path(monkeypatch) -> None:
    runtime = ProcessRuntime()
    policy = SecurityPolicy()
    seen: list[str] = []
    monkeypatch.setattr(network_mod, "shared_firewall_covers", lambda _network: False)
    monkeypatch.setattr(network_mod, "namespace_exists", lambda _namespace: False)
    monkeypatch.setattr(
        network_mod,
        "create_named_namespace",
        lambda _namespace: seen.append("add"),
    )
    monkeypatch.setattr(
        network_mod,
        "setup_network_uplink",
        lambda *_args, **_kwargs: seen.append("ip") or _handle(),
    )
    monkeypatch.setattr(
        runtime,
        "_start_firewall_setup",
        lambda *_args, **_kwargs: seen.append("fw"),
    )
    assert runtime._ensure_named_netns("sb-custom", policy) == "jbx-sb-custom"
    assert seen == ["add", "ip", "fw"]


def test_veth_create_message_carries_peer_namespace() -> None:
    payload = encode_veth_create("jwbHabcdef01", "jwbSabcdef01", 42)
    assert b"veth" in payload
    assert b"jwbHabcdef01" in payload
    assert b"jwbSabcdef01" in payload
    assert struct.pack("I", 42) in payload


def test_interface_index_uses_if_nametoindex(monkeypatch) -> None:
    seen: list[bytes] = []

    def fake_index(name: bytes) -> int:
        seen.append(name)
        return 9

    monkeypatch.setattr(rtnetlink._LIBC, "if_nametoindex", fake_index)
    assert rtnetlink.interface_index("jwbHabcdef") == 9
    assert seen == [b"jwbHabcdef"]


def _stop_netlink_worker() -> None:
    worker = rtnetlink._worker
    rtnetlink._worker = None
    if worker is not None:
        worker.close()


def test_fast_veth_is_serialized_on_one_host_socket(monkeypatch) -> None:
    _stop_netlink_worker()
    created: list[object] = []
    depth = {"n": 0, "max": 0}
    lock = threading.Lock()

    class FakeSocket:
        def __init__(self) -> None:
            created.append(self)
            self.ops: list[object] = []

        def close(self) -> None:
            self.ops.append("close")

        def create_veth(self, host_if: str, peer_if: str, netns_fd: int) -> None:
            with lock:
                depth["n"] += 1
                depth["max"] = max(depth["max"], depth["n"])
            time.sleep(0.05)
            with lock:
                depth["n"] -= 1
            self.ops.append(("veth", host_if, peer_if, netns_fd))

        def add_address(self, index: int, address: str, prefixlen: int) -> None:
            self.ops.append(("addr", index, address, prefixlen))

        def link_up(self, index: int) -> None:
            self.ops.append(("up", index))

        def add_default_route(self, index: int, gateway: str) -> None:
            self.ops.append(("route", index, gateway))

        def delete_link(self, name: str) -> None:
            self.ops.append(("del", name))

    monkeypatch.setattr(rtnetlink, "RouteSocket", FakeSocket)
    monkeypatch.setattr(rtnetlink._LIBC, "unshare", lambda _flag: 0)
    monkeypatch.setattr(rtnetlink._LIBC, "setns", lambda _fd, _flag: 0)

    def fake_index(name: bytes) -> int:
        return 3 if name == b"lo" else 9

    monkeypatch.setattr(rtnetlink._LIBC, "if_nametoindex", fake_index)
    nxt = {"fd": 100}

    def fake_open(path: str, _flags: int, _mode: int = 0o644) -> int:
        if path == "/proc/self/ns/net":
            return 50
        nxt["fd"] += 1
        return nxt["fd"]

    monkeypatch.setattr(rtnetlink.os, "open", fake_open)
    monkeypatch.setattr(rtnetlink.os, "close", lambda _fd: None)
    try:
        errors: list[BaseException] = []
        fds: list[int] = []

        def once(name: str) -> None:
            try:
                fds.append(rtnetlink.provision_fast_veth(
                    f"h{name}",
                    f"p{name}",
                    _ipv4(100, 64, 0, 1),
                    _ipv4(100, 64, 0, 2),
                    30,
                    _ipv4(100, 64, 0, 1),
                    name,
                ))
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=once, args=(name,)) for name in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        assert depth["max"] == 1
        assert len(created) == 3
        host = created[0]
        assert isinstance(host, FakeSocket)
        veths = [item[1] for item in host.ops if isinstance(item, tuple) and item[0] == "veth"]
        assert sorted(veths) == ["ha", "hb"]
        assert all(isinstance(sock, FakeSocket) and "close" in sock.ops for sock in created[1:])
        assert set(fds) == {101, 102}
    finally:
        _stop_netlink_worker()


def test_preexec_setns_uses_passed_fd(monkeypatch, tmp_path) -> None:
    netns_path = tmp_path / "ns"
    netns_path.write_text("ns")
    fd = os.open(netns_path, os.O_RDONLY)
    seen: dict[str, object] = {}

    def fake_setns(got_fd: int, flag: int) -> int:
        seen["fd"] = got_fd
        seen["flag"] = flag
        return 0

    monkeypatch.setattr(getattr(process_mod, "_LIBC"), "setns", fake_setns)
    try:
        hook = process_mod._child_preexec(None, [], False, netns_fd=fd)
        assert hook is not None
        hook()
        assert seen["fd"] == fd
        assert seen["flag"] == process_mod.CLONE_NEWNET
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _fast_handle(netns_fd: int) -> network_mod.UplinkHandle:
    return network_mod.UplinkHandle(
        host_if="jwbHaaaaaaaa",
        sandbox_if="jwbSaaaaaaaa",
        subnet=_cidr(100, 64, 0, 0, 30),
        uplink_if="eth0",
        nat=False,
        sandbox_ip=_ipv4(100, 64, 0, 2),
        netns_fd=netns_fd,
        owns_host_firewall=False,
    )


def test_stop_releases_fast_uplink(monkeypatch) -> None:
    runtime = ProcessRuntime()
    handle = _fast_handle(41)
    runtime._uplink_handles["sb"] = handle
    torn: list[network_mod.UplinkHandle] = []
    monkeypatch.setattr(network_mod, "teardown_network_uplink", torn.append)
    asyncio.run(runtime.stop("sb"))
    assert torn == [handle]
    assert "sb" not in runtime._uplink_handles


def test_policy_update_uses_fast_netns_fd(monkeypatch) -> None:
    runtime = ProcessRuntime()
    runtime._uplink_handles["sb"] = _fast_handle(70)
    seen: dict[str, object] = {}

    def setns(fd: int, flag: int) -> int:
        seen["fd"] = fd
        seen["flag"] = flag
        return 0

    def replace(policy: NetworkPolicy, namespace: str | None = None) -> None:
        seen["namespace"] = namespace
        seen["mode"] = policy.mode

    def refuse_named(_name: str) -> bool:
        raise AssertionError("fast uplink has no named netns")

    monkeypatch.setattr(process_mod._LIBC, "setns", setns)
    monkeypatch.setattr(network_mod, "replace_network_isolation", replace)
    monkeypatch.setattr(network_mod, "namespace_exists", refuse_named)
    monkeypatch.setattr(os, "dup", lambda fd: fd + 1)
    monkeypatch.setattr(os, "close", lambda fd: seen.setdefault("closed", []).append(fd))

    asyncio.run(runtime.update_network_policy("sb", NetworkPolicy()))

    assert seen.get("fd") == 71
    assert seen.get("flag") == process_mod.CLONE_NEWNET
    assert seen.get("namespace") is None
    assert seen["closed"] == [71]
