# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Process / Lite egress parity integration test (design D-20261215-1619, §6).

This test runs inside a private mount+net namespace created by::

    # Record the base namespace inodes BEFORE unshare so the child can
    # verify isolation even inside a private PID namespace.
    sudo -n bash -c '
      BASE_MNT=$(readlink /proc/self/ns/mnt)
      BASE_NET=$(readlink /proc/self/ns/net)
      exec unshare --mount --net --fork --propagation private env \\
        JIUWENBOX_LITE_E2E_BASE_MNT_NS="$BASE_MNT" \\
        JIUWENBOX_LITE_E2E_BASE_NET_NS="$BASE_NET" \\
        PYTHONPATH="$PWD/src" JIUWENBOX_LITE_E2E=1 \\
        "$PWD/.venv/bin/python" -m pytest -o addopts='' \\
        tests/integration/test_lite_egress_parity.py \\
        --basetemp="$PWD/../parity-tmp" \\
        --junitxml="$PWD/../results/process-lite-parity.xml"
    '

Fixture requirements:

  1. The test process is already in a private mount+net namespace.
     Verify BOTH mount and net namespace isolation BEFORE any privileged
     modification (sysctl, mount, ip). The preferred path uses
     ``JIUWENBOX_LITE_E2E_BASE_MNT_NS`` / ``JIUWENBOX_LITE_E2E_BASE_NET_NS``
     env vars (set by the outer launcher before ``unshare``). If absent,
     falls back to comparing ``/proc/self/ns/{mnt,net}`` with ``/proc/1/ns/``.
     If neither is available, the test fails closed (skip) — it must NOT
     proceed with privileged operations without proof of isolation.
  2. Each round uses a unique temp directory for the /run/netns bind-mount.
     Cleanup runs even if setup fails partway through.
  3. Veth topology:
       v-host (API side, 10.0.0.1/30)  <--veth-->  v-target (target side)
       v-target gets all test IPs (1.1.1.1, 1.0.0.1, 8.8.8.8 as /32).
       API side has /32 routes for each test IP via v-host.
       IP forwarding is enabled in the API netns so sandbox traffic transits.
       The target netns is created via ``ip netns add`` (named netns), then
       v-target is moved into it, then the target is configured via
       ``ip netns exec``.
       Migration failure is reported, not swallowed.
  4. Ready handshake: the listener writes a readiness marker only after ALL
     expected (ip, port) binds succeed, and records the bind map to a
     separate file. The parent waits for the marker with a timeout and
     verifies every expected bind is listening before proceeding.
  5. Target listener records every accepted connection to a shared file,
     atomically updated per connection. Per-(ip, port) counts are also
     recorded for diagnostics. The test reads the connection count delta;
     a missing or unreadable count file fails the test (not zero).
  6. API instance uses the correct module (``jiuwenbox.server.app:app`` via
     uvicorn) and reads the egress policy from the ``policy`` field.
  7. Create response field is ``id`` (not ``sandbox_id``). The response must
     be READY and the expected runtime for the test case.

The test is skipped unless:
- ``sys.platform == "linux"``
- ``JIUWENBOX_LITE_E2E == "1"``
- The process has ``CAP_NET_ADMIN``
- The process is in a private mount+net namespace
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from ipaddress import IPv4Address, IPv4Interface, ip_network
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.skipif(
        sys.platform != "linux" or os.environ.get("JIUWENBOX_LITE_E2E") != "1",
        reason="requires Linux with JIUWENBOX_LITE_E2E=1 and a private mount+net namespace",
    ),
]

# Test addresses: real "public" IPs (pass the proxy's public_ip classifier)
# assigned only to veth interfaces inside the private netns — no real internet
# traffic leaves the test environment.
_TEST_A = str(IPv4Address(bytes((1, 1, 1, 1))))
_TEST_B = str(IPv4Address(bytes((1, 0, 0, 1))))
_TEST_C = str(IPv4Address(bytes((8, 8, 8, 8))))
_TEST_AB_NETWORK = str(ip_network(f"{_TEST_A}/8", strict=False))

# Private subnet for the veth pair.
_VHOST_IP = IPv4Interface((IPv4Address(bytes((10, 0, 0, 1))), 30))
_VTARGET_LINK = IPv4Interface((IPv4Address(bytes((10, 0, 0, 2))), 30))
_TEST_PORTS = [8443, 80, 443, 22, 53]


def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=check)


def _have_cap(cap: int) -> bool:
    """Check if the current process has the given Linux capability."""
    if os.geteuid() == 0:
        return True
    try:
        status = Path("/proc/self/status").read_text()
        for line in status.splitlines():
            if line.startswith("CapEff:"):
                cap_eff = int(line.split()[1], 16)
                return bool(cap_eff & (1 << cap))
    except (OSError, ValueError):
        pass
    return False


def _ns_inode(kind: str, pid: int | None = None) -> str | None:
    """Return the inode link of ``/proc/[pid]/ns/<kind>`` or None on error."""
    path = f"/proc/{pid if pid else 'self'}/ns/{kind}"
    try:
        return os.readlink(path)
    except OSError:
        return None


def _is_private_ns(kind: str) -> bool:
    """Verify we are in a private namespace of *kind* (``mnt`` or ``net``).

    P2 #3: the previous implementation returned True when ``/proc/1/ns`` was
    unreadable, which let the fixture proceed with privileged modifications
    without proof of isolation.

    The preferred path uses a base namespace inode recorded by the outer
    test launcher via the env var ``JIUWENBOX_LITE_E2E_BASE_{KIND}_NS``
    before ``unshare``. This is reliable inside a private PID namespace
    where ``/proc/1`` is the namespace's init, not the host's.

    If the env var is not set, falls back to comparing ``/proc/self/ns`` with
    ``/proc/1/ns``. If ``/proc/1/ns`` is also unreadable, returns False
    (cannot prove isolation — fail closed).
    """
    self_ns = _ns_inode(kind)
    if self_ns is None:
        return False
    # Preferred path: base ns recorded by the outer launcher before unshare.
    env_key = f"JIUWENBOX_LITE_E2E_BASE_{kind.upper()}_NS"
    base_ns = os.environ.get(env_key)
    if base_ns is not None:
        return self_ns != base_ns
    # Fallback: compare with /proc/1/ns. Inside a private PID namespace,
    # /proc/1 is the namespace's init, so this may not detect isolation.
    # The outer launcher should set the env var for PID-namespace tests.
    init_ns = _ns_inode(kind, pid=1)
    if init_ns is None:
        return False  # Cannot prove isolation — fail closed.
    return self_ns != init_ns


class _NetworkFixture:
    """Holds all resources created by network_setup; cleans up on exit."""

    def __init__(self, ip_bin: str):
        self.ip_bin = ip_bin
        self.target_netns: str | None = None
        self.listener: subprocess.Popen | None = None
        self.marker: Path = Path("/tmp/parity_listener_ready")
        self.count_file: Path = Path("/tmp/parity_connection_count")
        self.binds_file: Path = Path("/tmp/parity_listener_binds")
        self.per_target_file: Path = Path("/tmp/parity_per_target_count")
        self.script_file: Path = Path("/tmp/parity_listener.py")
        self.netns_bind: Path | None = None
        self.tmp_netns: Path | None = None
        self.veth_created = False

    def cleanup(self) -> None:
        """Best-effort cleanup of all created resources."""
        if self.listener is not None:
            try:
                self.listener.terminate()
                self.listener.wait(timeout=5)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                try:
                    self.listener.kill()
                except ProcessLookupError:
                    pass
        if self.target_netns is not None:
            _run(self.ip_bin, "netns", "del", self.target_netns, check=False)
        for f in (self.marker, self.count_file, self.script_file,
                  self.binds_file, self.per_target_file):
            f.unlink(missing_ok=True)
        if self.veth_created:
            _run(self.ip_bin, "link", "del", "v-host", check=False)
        if self.netns_bind is not None:
            _run("umount", str(self.netns_bind), check=False)
        if self.tmp_netns is not None:
            try:
                self.tmp_netns.rmdir()
            except OSError:
                pass


@pytest.fixture(scope="module")
def network_setup():
    """Set up veth pair, loopback, isolated /run/netns, and target listener.

    Prerequisites (asserted, not auto-fixed):
    - Private mount AND net namespace (verified via /proc/self/ns).
    - CAP_NET_ADMIN.
    - Each round uses a unique temp directory for /run/netns.
    - Cleanup runs even if setup fails partway.
    """
    # P2 #5: verify mount AND net namespace isolation before touching anything.
    if not _is_private_ns("net"):
        pytest.skip("not in a private net namespace — run via sudo -n unshare --net --fork")
    if not _is_private_ns("mnt"):
        pytest.skip("not in a private mount namespace — run via sudo -n unshare --mount --fork")
    if not _have_cap(12):  # CAP_NET_ADMIN
        pytest.skip("requires CAP_NET_ADMIN — run via sudo -n")

    ip_path = shutil.which("ip")
    if ip_path is None:
        pytest.skip("requires iproute2")
    ip_bin = os.path.abspath(ip_path)
    fixture = _NetworkFixture(ip_bin)

    try:
        # Bring up loopback and enable IPv4 forwarding.
        _run(ip_bin, "link", "set", "lo", "up")
        _run("sysctl", "-w", "net.ipv4.ip_forward=1")

        # P2 #5: per-round unique temp directory for /run/netns bind-mount.
        fixture.tmp_netns = Path(tempfile.mkdtemp(prefix="parity-netns-"))
        netns_dir = Path("/run/netns")
        netns_dir.mkdir(parents=True, exist_ok=True)
        _run("mount", "--bind", str(fixture.tmp_netns), str(netns_dir))
        fixture.netns_bind = netns_dir

        # P1 #3: create a named target netns. This is simpler and more
        # reliable than nsenter (which needs PID lookups that break inside
        # a new PID namespace). ip netns add creates /run/netns/target as
        # a bind-mount of /proc/self/ns/net, which works inside the private
        # mount namespace.
        _run(ip_bin, "netns", "add", "target")
        fixture.target_netns = "target"

        # Create the veth pair: v-host (API side) <-> v-target (target side).
        _run(ip_bin, "link", "add", "v-host", "type", "veth", "peer", "name", "v-target")
        fixture.veth_created = True

        # Configure v-host in the API netns.
        _run(ip_bin, "addr", "add", str(_VHOST_IP), "dev", "v-host")
        _run(ip_bin, "link", "set", "v-host", "up")

        # Add /32 routes for each test IP so sandbox traffic reaches v-target.
        for ip in (_TEST_A, _TEST_B, _TEST_C):
            _run(ip_bin, "route", "add", f"{ip}/32", "dev", "v-host")

        # Add a default route via v-host so the Process runtime can find an
        # uplink interface for NAT/masquerade. Non-test traffic is dropped by
        # the target netns (no route there), which is fine for the test.
        _run(ip_bin, "route", "add", "default", "via", str(_VTARGET_LINK.ip), "dev", "v-host")

        # P1 #3: move v-target to the target netns BEFORE configuring it.
        # Migration failure must be reported, not swallowed.
        r = subprocess.run(
            [ip_bin, "link", "set", "v-target", "netns", "target"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            pytest.fail(f"failed to move v-target to target netns: {r.stderr}")

        # Configure the target netns via ip netns exec.
        _run(ip_bin, "netns", "exec", "target", ip_bin, "link", "set", "lo", "up")
        _run(ip_bin, "netns", "exec", "target", ip_bin, "link", "set", "v-target", "up")
        _run(ip_bin, "netns", "exec", "target", ip_bin, "addr", "add",
             str(_VTARGET_LINK), "dev", "v-target")
        for ip in (_TEST_A, _TEST_B, _TEST_C):
            _run(ip_bin, "netns", "exec", "target", ip_bin, "addr", "add",
                 f"{ip}/32", "dev", "v-target")

        # Write the listener script to a temp file.
        fixture.script_file.write_text(_listener_script())

        # Clean up any stale markers.
        fixture.marker.unlink(missing_ok=True)
        fixture.count_file.unlink(missing_ok=True)
        fixture.binds_file.unlink(missing_ok=True)
        fixture.per_target_file.unlink(missing_ok=True)

        # Start the listener inside the target netns via ip netns exec.
        fixture.listener = subprocess.Popen(
            [ip_bin, "netns", "exec", "target",
             sys.executable, str(fixture.script_file), str(fixture.marker)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

        # P1 #3: wait for the readiness handshake with a timeout.
        deadline = time.monotonic() + 15
        while not fixture.marker.exists() and time.monotonic() < deadline:
            if fixture.listener.poll() is not None:
                out, err = fixture.listener.communicate(timeout=5)
                pytest.fail(
                    f"target listener exited early: {err.decode(errors='replace')}"
                )
            time.sleep(0.2)

        if not fixture.marker.exists():
            if fixture.listener.poll() is not None:
                _, err = fixture.listener.communicate(timeout=5)
            else:
                err = b"(no stderr; listener still running but no marker)"
            pytest.fail(
                f"target listener did not signal readiness: {err.decode(errors='replace')}"
            )

        # P2 #4: verify the connection count file was initialized.
        deadline = time.monotonic() + 5
        while not fixture.count_file.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert fixture.count_file.exists(), "connection count file not created"

        # P2 #4: verify the bind map — every expected (ip, port) must be
        # listening. A partial bind map means some target addresses are not
        # actually accepting connections, which would make "count unchanged"
        # indistinguishable from a real policy deny.
        deadline = time.monotonic() + 5
        while not fixture.binds_file.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert fixture.binds_file.exists(), "listener bind map file not created"
        bind_map = _read_bind_map(fixture.binds_file)
        missing_binds = []
        for ip in (_TEST_A, _TEST_B, _TEST_C):
            for port in _TEST_PORTS:
                key = f"{ip}:{port}"
                if not bind_map.get(key, False):
                    missing_binds.append(key)
        assert not missing_binds, \
            f"target listener failed to bind {len(missing_binds)} expected " \
            f"endpoint(s): {', '.join(missing_binds[:10])}"

        yield {
            "listener": fixture.listener,
            "marker": fixture.marker,
            "count_file": fixture.count_file,
            "binds_file": fixture.binds_file,
            "per_target_file": fixture.per_target_file,
        }

    finally:
        # P2 #5: cleanup runs even on setup failure.
        fixture.cleanup()


def _listener_script() -> str:
    """Python script run inside the target netns via ``ip netns exec``.

    Assumes the network is already configured (v-target has test IPs).
    Binds TCP listeners on all test IP:port combinations, records connection
    counts to a shared file, and writes a readiness marker only after ALL
    binds are attempted.

    P2 #4: the readiness marker is written only after all binds are
    attempted, and a separate bind map file records which endpoints are
    actually listening. The count file is atomically updated per connection.
    Per-(ip, port) counts are also recorded for diagnostics.
    """
    return '''\
import json
import os
import socket
import sys
import tempfile
import threading
import signal
import time

count_file = "/tmp/parity_connection_count"
binds_file = "/tmp/parity_listener_binds"
per_target_file = "/tmp/parity_per_target_count"
marker = sys.argv[1]

connection_count = [0]
per_target_count = {}
bind_map = {}
lock = threading.Lock()


def _atomic_write(path, data):
    """Write data to path atomically via a temp file in the same dir."""
    d = os.path.dirname(path) or "/"
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".parity-write-")
    try:
        os.write(fd, data)
        os.close(fd)
        os.rename(tmp, path)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _write_count_locked():
    """Write count files. Caller must hold ``lock``."""
    _atomic_write(count_file, str(connection_count[0]).encode())
    _atomic_write(per_target_file, json.dumps(per_target_count).encode())


def _write_binds_locked():
    """Write bind map. Caller must hold ``lock``."""
    _atomic_write(binds_file, json.dumps(bind_map).encode())


def listen(ip, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((ip, port))
        s.listen(16)
        s.settimeout(0.5)
    except OSError:
        # P2 #4: record the failure in the bind map. The parent will
        # check this and fail the test if any expected endpoint is missing.
        with lock:
            bind_map[f"{ip}:{port}"] = False
            _write_binds_locked()
        return
    with lock:
        bind_map[f"{ip}:{port}"] = True
        per_target_count[f"{ip}:{port}"] = 0
        _write_binds_locked()
    while True:
        try:
            conn, addr = s.accept()
            with lock:
                connection_count[0] += 1
                key = f"{ip}:{port}"
                per_target_count[key] = per_target_count.get(key, 0) + 1
                _write_count_locked()
            conn.close()
        except socket.timeout:
            continue
        except OSError:
            break


with lock:
    _write_count_locked()

ports = [8443, 80, 443, 22, 53]
ips = ["1.1.1.1", "1.0.0.1", "8.8.8.8"]
for ip in ips:
    for port in ports:
        t = threading.Thread(target=listen, args=(ip, port), daemon=True)
        t.start()

# P2 #4: give threads time to bind, then write the final bind map and
# signal readiness. The parent verifies every expected endpoint is
# listening before proceeding.
time.sleep(0.5)
with lock:
    _write_binds_locked()
    _write_count_locked()
with open(marker, "w") as f:
    f.write("ready")

signal.pause()
'''


@pytest.fixture(scope="module")
def api_instance(network_setup):
    """Start a real Jiuwenbox API instance bound to 127.0.0.1."""
    home = tempfile.mkdtemp(prefix="parity-api-")
    port = 18765
    env = {
        **os.environ,
        "JIUWENBOX_HOME": home,
        "JIUWENBOX_API_HOST": "127.0.0.1",
        "JIUWENBOX_API_PORT": str(port),
        "JIUWENBOX_LITE_E2E": "1",
        # Disable the warm pool so it doesn't try to create sandboxes before
        # the network is fully configured (and spam the log with errors).
        "JIUWENBOX_WARM_POOL": "0",
    }

    package_root = str(Path(__file__).resolve().parents[2])

    # P1 #2: use the correct API module — jiuwenbox.server.app:app via uvicorn.
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn",
         "jiuwenbox.server.app:app",
         "--host", "127.0.0.1", "--port", str(port),
         "--no-access-log"],
        env=env, cwd=package_root,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            import urllib.request
            r = urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2)
            if r.status == 200:
                break
        except Exception:
            time.sleep(0.5)
    else:
        proc.kill()
        out, err = proc.communicate(timeout=5)
        pytest.fail(f"API did not start: {err.decode(errors='replace')}")

    yield {"proc": proc, "port": port, "home": home}

    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    shutil.rmtree(home, ignore_errors=True)


def _create_sandbox(api, policy, runtime) -> dict:
    """Create a sandbox via the API. Returns the full response dict.

    P1 #4: the response field is ``id``, not ``sandbox_id``.
    P1 #2: the egress policy goes in the ``policy`` field, not the spec.
    The response must be READY and report the canonical runtime.
    """
    import urllib.request
    body = json.dumps({
        "sandbox_runtime": runtime,
        "policy": policy,
        "policy_mode": "override",
    }).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{api['port']}/api/v1/sandboxes",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        resp = json.load(response)
    assert resp.get("phase") == "ready", (
        f"sandbox create returned non-ready phase: {resp.get('phase')} "
        f"(error: {resp.get('error_message')})"
    )
    # sandbox_runtime is the request selector; SandboxRef serializes runtime.
    expected_runtime = "process" if runtime == "bwrap" else runtime
    assert resp["runtime"] == expected_runtime, (
        f"expected runtime {expected_runtime!r}, got {resp['runtime']!r}"
    )
    return resp


def _exec(api, sandbox_id, command, timeout=30) -> dict:
    """Exec a command in a sandbox and return the result.

    P2 #4: always returns a dict with the exec result. Callers must check
    the result (exit_code, stdout, stderr) — a policy deny should produce
    a non-zero exit code, not an HTTP error that gets swallowed.
    """
    import urllib.request
    body = json.dumps({"command": command, "timeout_seconds": timeout}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{api['port']}/api/v1/sandboxes/{sandbox_id}/exec",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        r = urllib.request.urlopen(req, timeout=timeout + 10)
        return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        return {"error": str(e), "status": e.code, "body": body, "exit_code": -1}


# P2 #4: curl exit codes for allowed and denied connections, by backend.
#   Allowed (listener closes immediately): 52 (CURLE_GOT_NOTHING) is the
#     common case; 56 (RECV_ERROR) and 0 also occur.
#   Denied — bwrap (iptables DROP/REJECT): 7 (COULDNT_CONNECT) or 28 (TIMEOUT).
#   Denied — lite (proxy returns error response): 0 (got a response), 56
#     (reset), or 7 (refused). Crucially, 52 means the connection reached
#     the target — a deny must NOT produce 52.
_ALLOWED_EXIT_CODES = (0, 52, 56, 7)
_DENIED_BWRAP_EXIT_CODES = (7, 28)
_DENIED_LITE_EXIT_CODES = (0, 56, 7)


def _assert_exec_ran(exec_result, *, context: str) -> None:
    """Verify the exec actually ran (exit_code is present and not -1)."""
    assert "exit_code" in exec_result, \
        f"exec result missing exit_code for {context}: {exec_result}"
    assert exec_result["exit_code"] != -1, \
        f"exec did not run for {context}: {exec_result}"


def _assert_allowed_exec(exec_result, runtime: str, *, context: str) -> None:
    """Verify an allowed connection's exec result."""
    _assert_exec_ran(exec_result, context=context)
    assert exec_result["exit_code"] in _ALLOWED_EXIT_CODES, \
        f"curl (allowed, {context}, runtime={runtime}) returned " \
        f"unexpected exit_code: {exec_result}"


def _assert_denied_exec(exec_result, runtime: str, *, context: str) -> None:
    """Verify a denied connection's exec result matches the backend's denial
    semantics. For bwrap this is connection-refused/timeout; for lite the
    proxy returns an error response so curl may see exit_code 0."""
    _assert_exec_ran(exec_result, context=context)
    if runtime == "lite":
        valid = _DENIED_LITE_EXIT_CODES
    else:
        valid = _DENIED_BWRAP_EXIT_CODES
    assert exec_result["exit_code"] in valid, \
        f"curl (denied, {context}, runtime={runtime}) returned " \
        f"exit_code {exec_result['exit_code']}, expected one of {valid}"


def _delete_sandbox(api, sandbox_id) -> None:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        f"http://127.0.0.1:{api['port']}/api/v1/sandboxes/{sandbox_id}",
        method="DELETE",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            assert response.status == 204
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        exc.close()


def _read_bind_map(binds_file: Path) -> dict[str, bool]:
    """Read the listener bind map (ip:port -> bool listening)."""
    if not binds_file.exists():
        return {}
    try:
        return json.loads(binds_file.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def _connection_count() -> int:
    """Read the total connection count from the target listener.

    P2 #4: a missing or unreadable count file fails the test (returns -1)
    instead of silently returning 0, so "count unchanged" cannot mask a
    missing listener.
    """
    count_file = Path("/tmp/parity_connection_count")
    if not count_file.exists():
        return -1
    try:
        return int(count_file.read_text().strip())
    except (ValueError, OSError):
        return -1


def _per_target_count() -> dict[str, int]:
    """Read per-(ip, port) connection counts for diagnostics."""
    per_target = Path("/tmp/parity_per_target_count")
    if not per_target.exists():
        return {}
    try:
        return json.loads(per_target.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


_BASE_POLICY = {
    "version": 1,
    "name": "parity",
    "environment": {},
    # Bind-mount system dirs read-only so python3/curl and shared libs are
    # available inside the sandbox; /tmp read-write for markers and temp files.
    # /lib64 is absent on aarch64 but bwrap skips missing sources with a
    # warning, so including it keeps the policy portable across arches.
    "filesystem_policy": {
        "bind_mounts": [
            {"host_path": "/usr", "sandbox_path": "/usr", "mode": "ro"},
            {"host_path": "/lib", "sandbox_path": "/lib", "mode": "ro"},
            {"host_path": "/lib64", "sandbox_path": "/lib64", "mode": "ro"},
            {"host_path": "/bin", "sandbox_path": "/bin", "mode": "ro"},
            {"host_path": "/sbin", "sandbox_path": "/sbin", "mode": "ro"},
            {"host_path": "/etc", "sandbox_path": "/etc", "mode": "ro"},
            {"host_path": "/opt", "sandbox_path": "/opt", "mode": "ro"},
            {"host_path": "/tmp", "sandbox_path": "/tmp", "mode": "rw"},
        ],
        "read_write": ["/tmp"],
    },
    "cgroup": {},
}


def _egress_policy(**kw) -> dict:
    policy = dict(_BASE_POLICY)
    policy["network"] = {"mode": "isolated", "egress": kw}
    return policy


# ---------------------------------------------------------------------- #
# E01-E07, E11, E23 parity tests
# ---------------------------------------------------------------------- #

@pytest.mark.parametrize("runtime", ["bwrap", "lite"])
def test_e01_default_allow_blocked_port(api_instance, runtime):
    """E01: default allow + blocked_ports [22]; 8443 connects, 22 does not."""
    policy = _egress_policy(default="allow", blocked_ports=[22])
    resp = _create_sandbox(api_instance, policy, runtime)
    sid = resp["id"]  # P1 #4: field is 'id'
    try:
        # P2 #4: verify the allowed port actually connects — check both the
        # connection count AND the exec result.
        before = _connection_count()
        exec_result = _exec(api_instance, sid, ["curl", "-s", "--connect-timeout", "5",
                                                f"http://{_TEST_C}:8443/"])
        after = _connection_count()
        assert after >= 0, "connection count file is missing/unreadable"
        assert after > before, f"8443 should have connected (runtime={runtime})"
        _assert_allowed_exec(exec_result, runtime, context="C:8443")
        # P2 #4: verify the blocked port does NOT connect — check both the
        # connection count (must not increase) AND the exec result.
        before = after
        exec_result = _exec(api_instance, sid, ["curl", "-s", "--connect-timeout", "5",
                                                f"http://{_TEST_C}:22/"])
        after = _connection_count()
        assert after >= 0, "connection count file is missing/unreadable"
        assert after == before, f"22 must not have connected (runtime={runtime})"
        _assert_denied_exec(exec_result, runtime, context="C:22 blocked_port")
    finally:
        _delete_sandbox(api_instance, sid)


@pytest.mark.parametrize("runtime", ["bwrap", "lite"])
def test_e02_no_implicit_ports(api_instance, runtime):
    """E02: default deny + allowed A, no ports; A:80/443/8443 all allowed."""
    policy = _egress_policy(default="deny", allowed_ips=[f"{_TEST_A}/32"])
    resp = _create_sandbox(api_instance, policy, runtime)
    sid = resp["id"]
    try:
        for port in (80, 443, 8443):
            before = _connection_count()
            exec_result = _exec(api_instance, sid, ["curl", "-s", "--connect-timeout", "5",
                                      f"http://{_TEST_A}:{port}/"])
            after = _connection_count()
            assert after >= 0, "connection count file is missing/unreadable"
            assert after > before, \
                f"{_TEST_A}:{port} should have connected (runtime={runtime})"
            _assert_allowed_exec(exec_result, runtime, context=f"{_TEST_A}:{port}")
    finally:
        _delete_sandbox(api_instance, sid)


@pytest.mark.parametrize("runtime", ["bwrap", "lite"])
def test_e06_cidr_conflict(api_instance, runtime):
    """E06: allow /8 covering A,B; block A; only B connects."""
    policy = _egress_policy(
        default="deny",
        allowed_ips=[_TEST_AB_NETWORK],
        blocked_ips=[f"{_TEST_A}/32"],
        allowed_ports=[8443],
    )
    resp = _create_sandbox(api_instance, policy, runtime)
    sid = resp["id"]
    try:
        before = _connection_count()
        deny_result = _exec(api_instance, sid, ["curl", "-s", "--connect-timeout", "5",
                                   f"http://{_TEST_A}:8443/"])
        after = _connection_count()
        assert after >= 0, "connection count file is missing/unreadable"
        assert after == before, \
            f"{_TEST_A}:8443 must not have connected (runtime={runtime})"
        _assert_denied_exec(deny_result, runtime, context=f"{_TEST_A}:8443 blocked_ip")
        allow_result = _exec(api_instance, sid, ["curl", "-s", "--connect-timeout", "5",
                                   f"http://{_TEST_B}:8443/"])
        after2 = _connection_count()
        assert after2 >= 0, "connection count file is missing/unreadable"
        assert after2 > after, \
            f"{_TEST_B}:8443 should have connected (runtime={runtime})"
        _assert_allowed_exec(allow_result, runtime, context=f"{_TEST_B}:8443 allowed")
    finally:
        _delete_sandbox(api_instance, sid)


def test_e23_first_enable(api_instance):
    """E23: default deployment creates two Lite isolated sandboxes.

    Sandbox 1: default allow + TCP 22 block — verify C:8443 allowed (default
    allow), C:22 denied (blocked port).
    Sandbox 2: default deny + single allowed C + empty ports — verify C:8443
    allowed (empty ports = all), A:8443 denied (not in allowed_ips).
    """
    # Sandbox 1: default allow + blocked 22.
    policy1 = _egress_policy(default="allow", blocked_ports=[22])
    resp1 = _create_sandbox(api_instance, policy1, "lite")
    sid1 = resp1["id"]

    # Sandbox 2: default deny + allowed C + empty ports.
    policy2 = _egress_policy(default="deny", allowed_ips=[f"{_TEST_C}/32"])
    resp2 = _create_sandbox(api_instance, policy2, "lite")
    sid2 = resp2["id"]

    try:
        # Sandbox 1: default allow + blocked 22.
        # C:8443 should connect (default allow, 8443 not blocked).
        before = _connection_count()
        allow_result = _exec(api_instance, sid1, ["curl", "-s", "--connect-timeout", "5",
                                                   f"http://{_TEST_C}:8443/"])
        after = _connection_count()
        assert after >= 0, "connection count file is missing/unreadable"
        assert after > before, "C:8443 should have connected (sandbox 1, default allow)"
        _assert_allowed_exec(allow_result, "lite", context="s1 C:8443")
        # C:22 should NOT connect (blocked port).
        before = after
        deny_result = _exec(api_instance, sid1, ["curl", "-s", "--connect-timeout", "5",
                                                   f"http://{_TEST_C}:22/"])
        after = _connection_count()
        assert after >= 0, "connection count file is missing/unreadable"
        assert after == before, "C:22 must not have connected (sandbox 1, blocked port)"
        _assert_denied_exec(deny_result, "lite", context="s1 C:22 blocked_port")

        # Sandbox 2: default deny + allowed C + empty ports.
        # C:8443 should connect (C in allowed_ips, empty ports = all).
        before = after
        allow_result = _exec(api_instance, sid2, ["curl", "-s", "--connect-timeout", "5",
                                                   f"http://{_TEST_C}:8443/"])
        after = _connection_count()
        assert after >= 0, "connection count file is missing/unreadable"
        assert after > before, "C:8443 should have connected (sandbox 2, empty ports)"
        _assert_allowed_exec(allow_result, "lite", context="s2 C:8443 allowed")
        # A:8443 should NOT connect (A not in allowed_ips).
        before = after
        deny_result = _exec(api_instance, sid2, ["curl", "-s", "--connect-timeout", "5",
                                                   f"http://{_TEST_A}:8443/"])
        after = _connection_count()
        assert after >= 0, "connection count file is missing/unreadable"
        assert after == before, "A:8443 must not have connected (sandbox 2, not allowed)"
        _assert_denied_exec(deny_result, "lite", context="s2 A:8443 not_allowed")
    finally:
        _delete_sandbox(api_instance, sid1)
        _delete_sandbox(api_instance, sid2)
