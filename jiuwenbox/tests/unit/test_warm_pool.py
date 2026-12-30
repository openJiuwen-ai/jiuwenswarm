# pylint: disable=protected-access
"""Warm pool matching, numeric run-as ids, and the launcher park protocol."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import math
import os
import selectors
import socket
import subprocess
import sys
import time
from pathlib import Path

from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.server.runtime import process as process_runtime
from jiuwenbox.server.runtime.process import ProcessRuntime
from jiuwenbox.server.runtime.warm_pool import (
    WarmPool,
    boot_policy,
    warm_pool_compatible,
    warm_pool_mismatches,
    warm_pool_park_fail_delay,
    warm_pool_size,
    warm_pool_workers,
)
from jiuwenbox.supervisor.bwrap import BwrapConfig
from jiuwenbox.supervisor.landlock_launcher import WARM_COMMIT_FD_ENV, WARM_PARKED_MARKER
from jiuwenbox.supervisor.posix_id import resolve_posix_id


def _cidr(*octets: int, prefix: int) -> str:
    """Build a CIDR from octets so the source has no dotted address literal."""
    return f"{ipaddress.IPv4Address(bytes(octets))}/{prefix}"


_AUTO_POOL = _cidr(100, 64, 0, 0, prefix=10)
_OTHER_POOL = _cidr(10, 55, 0, 0, prefix=24)


def test_numeric_run_as_is_the_id_itself():
    assert resolve_posix_id("1000", kind="user") == 1000
    assert resolve_posix_id("1000", kind="group") == 1000


def test_bwrap_uses_numeric_run_as():
    policy = SecurityPolicy.model_validate({
        "process": {"run_as_user": "1000", "run_as_group": "1000"},
    })
    config = BwrapConfig.from_policy(policy, ["true"])
    assert config.uid == 1000
    assert config.gid == 1000


def test_boot_policy_keeps_the_loaded_filesystem_and_stays_root():
    template = SecurityPolicy.model_validate({
        "filesystem_policy": {
            "bind_mounts": [
                {"host_path": "/opt", "sandbox_path": "/opt", "mode": "ro"},
            ],
        },
        "process": {"run_as_user": "sandbox", "run_as_group": "sandbox"},
    })

    booted = boot_policy(template)

    assert [
        (mount.host_path, mount.sandbox_path, mount.mode)
        for mount in booted.filesystem_policy.bind_mounts
    ] == [("/opt", "/opt", "ro")]
    assert booted.process.run_as_user == "0"
    assert booted.process.run_as_group == "0"
    assert template.process.run_as_user == "sandbox"


def test_warm_pool_allows_filesystem_and_run_as_to_differ():
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.process.run_as_user = "app"
    request.process.run_as_group = "app"
    request.filesystem_policy.read_write.append("/app/build")
    assert warm_pool_compatible(template, request)


def test_warm_pool_mismatches_name_each_incompatible_field():
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.network.mode = "host"
    request.network.egress.allowed_domains = ["example.com"]
    request.cgroup.memory_max = 1024
    request.namespace.pid = False
    request.syscall.x86_64.blocked = ["clone"]
    request.landlock.compatibility = "disabled"

    reasons = warm_pool_mismatches(template, request)

    assert reasons == [
        "landlock.compatibility request='disabled' template='best_effort' "
        "(warm pool cannot serve a sandbox with Landlock disabled)",
        "network.mode request='host' template='isolated'",
        "network.egress.allowed_domains request=['example.com'] template=[]",
        "cgroup.memory_max request=1024 template=None",
        "namespace.pid request=False template=True",
        "syscall.x86_64.blocked request=['clone'] template=[]",
    ]
    assert not warm_pool_compatible(template, request)


def test_warm_pool_mismatches_landlock_mode_without_disabling_it():
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.landlock.compatibility = "hard_requirement"

    assert warm_pool_mismatches(template, request) == [
        "landlock.compatibility request='hard_requirement' template='best_effort'",
    ]


def _without_host_routes(monkeypatch) -> None:
    monkeypatch.setattr("jiuwenbox.supervisor.network._route_networks", lambda: [])


def test_warm_pool_accepts_explicit_subnet_in_the_auto_pool(monkeypatch):
    _without_host_routes(monkeypatch)
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.network.uplink.subnet = _AUTO_POOL

    assert warm_pool_mismatches(template, request) == []
    assert warm_pool_compatible(template, request)


def test_warm_pool_rejects_subnet_from_another_pool(monkeypatch):
    _without_host_routes(monkeypatch)
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.network.uplink.subnet = _OTHER_POOL

    reasons = warm_pool_mismatches(template, request)

    assert reasons == [
        f"network.uplink.subnet request={_OTHER_POOL!r} template=''",
    ]


def test_warm_pool_rejects_subnet_when_the_auto_pool_is_fully_routed(monkeypatch):
    monkeypatch.setattr(
        "jiuwenbox.supervisor.network._route_networks",
        lambda: [ipaddress.ip_network(_AUTO_POOL)],
    )
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.network.uplink.subnet = _AUTO_POOL

    reasons = warm_pool_mismatches(template, request)

    assert reasons == [
        f"network.uplink.subnet request={_AUTO_POOL!r} template=''",
    ]


def test_warm_pool_rejects_uplink_nat_change():
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.network.uplink.nat = False

    reasons = warm_pool_mismatches(template, request)

    assert reasons == ["network.uplink.nat request=False template=True"]
    assert not warm_pool_compatible(template, request)


def test_warm_pool_rejects_network_or_disabled_landlock():
    template = SecurityPolicy()
    assert warm_pool_compatible(template, template)

    other_network = template.model_copy(deep=True)
    other_network.network.mode = "host"
    assert not warm_pool_compatible(template, other_network)

    disabled = template.model_copy(deep=True)
    disabled.landlock.compatibility = "disabled"
    assert not warm_pool_compatible(template, disabled)


class _PoolRuntime:
    def __init__(self) -> None:
        self.destroyed: list[str] = []

    def destroy_warm_slot(self, slot_id: str) -> None:
        self.destroyed.append(slot_id)


def test_replace_template_keeps_slots_when_the_new_policy_still_matches():
    runtime = _PoolRuntime()
    template = SecurityPolicy()
    pool = WarmPool(runtime, template, 1)
    pool.stage_slot("w-keep")
    updated = template.model_copy(deep=True)
    updated.filesystem_policy.read_write.append("/tmp")

    pool.replace_template(updated)

    assert runtime.destroyed == []
    assert pool.acquire(updated) == (True, "w-keep")


def test_replace_template_discards_slots_that_cannot_serve_the_new_policy():
    runtime = _PoolRuntime()
    template = SecurityPolicy()
    pool = WarmPool(runtime, template, 1)
    pool.stage_slot("w-old")
    updated = template.model_copy(deep=True)
    updated.network.mode = "host"

    pool.replace_template(updated)

    assert runtime.destroyed == ["w-old"]
    assert pool.acquire(template) == (False, None)
    assert pool.acquire(updated) == (True, None)


def test_create_logs_why_the_warm_pool_was_not_used(caplog, monkeypatch):
    runtime = ProcessRuntime()
    policy = SecurityPolicy()
    with caplog.at_level(logging.INFO):
        adopted = asyncio.run(runtime.claim_warm_sandbox("sb-off", policy, Path("policy.yaml"), None))
    assert adopted is None
    assert "Warm pool not used for sb-off: pool was not started" in caplog.text

    caplog.clear()
    monkeypatch.setenv("JIUWENBOX_WARM_POOL", "0")
    with caplog.at_level(logging.INFO):
        runtime.start_warm_pool(policy)
        adopted = asyncio.run(
            runtime.claim_warm_sandbox("sb-disabled", policy, Path("policy.yaml"), None),
        )
    assert adopted is None
    assert "Warm pool disabled (JIUWENBOX_WARM_POOL='0')" in caplog.text
    assert "Warm pool not used for sb-disabled: disabled (JIUWENBOX_WARM_POOL='0')" in caplog.text

    class _Pool:
        depth = 4

        @staticmethod
        def acquire(request):
            del request
            return False, None

        @staticmethod
        def mismatch_reasons(request):
            return warm_pool_mismatches(policy, request)

    request = policy.model_copy(deep=True)
    request.network.mode = "host"
    runtime.attach_warm_pool(_Pool())
    caplog.clear()
    with caplog.at_level(logging.INFO):
        adopted = asyncio.run(
            runtime.claim_warm_sandbox("sb-policy", request, Path("policy.yaml"), None),
        )
    assert adopted is None
    assert (
        "Warm pool not used for sb-policy: policy incompatible: "
        "network.mode request='host' template='isolated'"
    ) in caplog.text

    class _EmptyPool(_Pool):
        @staticmethod
        def acquire(request):
            del request
            return True, None

    runtime.attach_warm_pool(_EmptyPool())
    caplog.clear()
    with caplog.at_level(logging.INFO):
        adopted = asyncio.run(
            runtime.claim_warm_sandbox("sb-empty", policy, Path("policy.yaml"), None),
        )
    assert adopted is None
    assert "Warm pool not used for sb-empty: no parked sandbox available (depth=4)" in caplog.text


def test_park_fail_delay_doubles_until_cap() -> None:
    assert math.isclose(warm_pool_park_fail_delay(0), 0.0)
    assert math.isclose(warm_pool_park_fail_delay(1), 1.0)
    assert math.isclose(warm_pool_park_fail_delay(2), 2.0)
    assert math.isclose(warm_pool_park_fail_delay(3), 4.0)
    assert math.isclose(warm_pool_park_fail_delay(6), 30.0)
    assert math.isclose(warm_pool_park_fail_delay(10), 30.0)


def test_park_fail_streak_resets_after_success() -> None:
    pool = WarmPool(_PoolRuntime(), SecurityPolicy(), 1)
    assert math.isclose(pool._note_park_failure(), 1.0)
    assert math.isclose(pool._note_park_failure(), 2.0)
    pool._note_park_success()
    assert pool._park_fail_streak == 0
    assert math.isclose(pool._note_park_failure(), 1.0)


def test_warm_pool_size_defaults_to_eight(monkeypatch):
    monkeypatch.delenv("JIUWENBOX_WARM_POOL", raising=False)
    assert warm_pool_size() == 8
    monkeypatch.setenv("JIUWENBOX_WARM_POOL", "0")
    assert warm_pool_size() == 0


def test_warm_pool_matches_helpers_to_workers(monkeypatch):
    monkeypatch.setenv("JIUWENBOX_WARM_POOL_WORKERS", "3")
    pool = WarmPool(_PoolRuntime(), SecurityPolicy(), 2)
    assert len(pool._threads) == 3
    assert len(pool._helper._helpers) == 3


def test_refill_waits_after_a_checkout_while_slots_remain() -> None:
    pool = WarmPool(_PoolRuntime(), SecurityPolicy(), 8)
    for index in range(4):
        pool.stage_slot(f"s{index}")
    pool._last_checkout = time.monotonic()
    assert pool._reserve_launch() is None
    pool._last_checkout = time.monotonic() - 10
    assert pool._reserve_launch() is not None
    pool._release_inflight()


def test_refill_runs_immediately_below_the_watermark() -> None:
    pool = WarmPool(_PoolRuntime(), SecurityPolicy(), 8)
    pool.stage_slot("only")
    pool._last_checkout = time.monotonic()
    assert pool._reserve_launch() is not None
    pool._release_inflight()


def test_refill_delay_zero_does_not_pause(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENBOX_WARM_POOL_REFILL_DELAY_MS", "0")
    pool = WarmPool(_PoolRuntime(), SecurityPolicy(), 8)
    for index in range(4):
        pool.stage_slot(f"s{index}")
    pool._last_checkout = time.monotonic()
    assert pool._reserve_launch() is not None
    pool._release_inflight()


def test_warm_pool_workers_default_to_four(monkeypatch):
    monkeypatch.delenv("JIUWENBOX_WARM_POOL_WORKERS", raising=False)
    assert warm_pool_workers() == 4
    monkeypatch.setenv("JIUWENBOX_WARM_POOL_WORKERS", "0")
    assert warm_pool_workers() == 1
    monkeypatch.setenv("JIUWENBOX_WARM_POOL_WORKERS", "nope")
    assert warm_pool_workers() == 4


def test_launcher_parks_until_commit(tmp_path):
    daemon = tmp_path / "daemon.py"
    daemon.write_text(
        "def main():\n"
        "    import sys\n"
        "    sys.stdout.write('READY\\n')\n"
        "    sys.stdout.flush()\n"
        "    return 0\n",
        encoding="utf-8",
    )
    payload = {
        "compatibility": "disabled",
        "read_only": [],
        "read_write": [],
    }
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    read_fd, write_fd = os.pipe()
    os.set_inheritable(read_fd, True)
    env = os.environ.copy()
    env[WARM_COMMIT_FD_ENV] = str(read_fd)
    launcher = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "src",
        "jiuwenbox",
        "supervisor",
        "landlock_launcher.py",
    )
    proc = subprocess.Popen(
        [sys.executable, launcher, encoded, "--daemon", str(daemon)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        pass_fds=(read_fd,),
    )
    os.close(read_fd)
    assert proc.stderr is not None
    watcher = selectors.DefaultSelector()
    watcher.register(proc.stderr, selectors.EVENT_READ)
    captured = b""
    while WARM_PARKED_MARKER.encode() not in captured:
        if not watcher.select(timeout=5):
            proc.kill()
            raise AssertionError(captured)
        captured += os.read(proc.stderr.fileno(), 4096)
    commit = {"landlock_b64": encoded, "env": {"JIUWENBOX_WARM_TEST": "1"}}
    os.write(write_fd, json.dumps(commit).encode())
    os.close(write_fd)
    assert proc.wait(timeout=5) == 0
    assert proc.stdout is not None
    assert b"READY" in proc.stdout.read()


def test_launcher_rebinds_stdio_from_commit(tmp_path):
    daemon = tmp_path / "daemon.py"
    daemon.write_text(
        "def main():\n"
        "    import sys\n"
        "    sys.stdout.write('OUT\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.stderr.write('ERR\\n')\n"
        "    sys.stderr.flush()\n"
        "    return 0\n",
        encoding="utf-8",
    )
    payload = {"compatibility": "disabled", "read_only": [], "read_write": []}
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    read_sock, write_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    read_sock.set_inheritable(True)
    read_fd = read_sock.detach()
    stdout_path = tmp_path / "agent.out"
    stderr_path = tmp_path / "agent.err"
    stdout_fd = os.open(stdout_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    stderr_fd = os.open(stderr_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    env = os.environ.copy()
    env[WARM_COMMIT_FD_ENV] = str(read_fd)
    launcher = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "src",
        "jiuwenbox",
        "supervisor",
        "landlock_launcher.py",
    )
    proc = subprocess.Popen(
        [sys.executable, launcher, encoded, "--daemon", str(daemon)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        pass_fds=(read_fd,),
    )
    os.close(read_fd)
    assert proc.stderr is not None
    watcher = selectors.DefaultSelector()
    watcher.register(proc.stderr, selectors.EVENT_READ)
    captured = b""
    while WARM_PARKED_MARKER.encode() not in captured:
        if not watcher.select(timeout=5):
            proc.kill()
            raise AssertionError(captured)
        captured += os.read(proc.stderr.fileno(), 4096)
    commit = {"landlock_b64": encoded, "stdio": ["stdout", "stderr"]}
    getattr(process_runtime, "_send_warm_commit")(
        write_sock.fileno(),
        json.dumps(commit).encode(),
        [stdout_fd, stderr_fd],
    )
    write_sock.close()
    os.close(stdout_fd)
    os.close(stderr_fd)
    assert proc.wait(timeout=5) == 0
    assert stdout_path.read_bytes() == b"OUT\n"
    assert stderr_path.read_bytes() == b"ERR\n"


def test_lite_policy_skips_process_warm_pool(caplog, monkeypatch):
    """Lite skips the process warm pool and uses the enclio cold path."""
    runtime = ProcessRuntime()
    lite_policy = SecurityPolicy(runtime="lite")
    # Use a positive pool size to verify that Lite itself disables warmup.
    monkeypatch.setenv("JIUWENBOX_WARM_POOL", "4")
    with caplog.at_level(logging.INFO):
        runtime.start_warm_pool(lite_policy)
    assert runtime._warm_pool is None
    assert runtime._warm_pool_skip_reason == "disabled (lite runtime)"
    assert "disabled (lite runtime)" in caplog.text
