# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for Enclio Phase 1: pure-stdlib Supervisor, policy cache, and RunPayload."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from jiuwenbox.enclio import (
    CommandRequest,
    Deployment,
    EgressRules,
    Endpoint,
    LiteSandboxEngine,
    Mount,
    Network,
    RunResult,
    SandboxPolicy,
)
from jiuwenbox.enclio._mounts import build_bwrap_args, build_mounts
from jiuwenbox.enclio._policy import (
    _bootstrap_reserved_roots,
    compile_plan,
    compile_plan_from_snapshot,
    policy_cache_key,
    snapshot_deployment,
    validate_filesystem,
)
from jiuwenbox.enclio._protocol import (
    BwrapArgs,
    CgroupLimits,
    CommandPayload,
    NetworkPayload,
    PROTOCOL_VERSION,
    RunPayload,
    decode_run_payload,
    encode_run_payload,
)
from jiuwenbox.models.policy import CgroupPolicy, FilesystemPolicy, ProcessPolicy, SyscallPolicy
from jiuwenbox.server.runtime.errors import PolicyValidationError
from jiuwenbox.server.runtime.lite import LiteRuntime
from jiuwenbox.supervisor.bwrap import BwrapConfig

_PACKAGE_ROOT = str(Path(__file__).resolve().parents[2] / "src")

_FORBIDDEN_SUPERVISOR_MODULES = (
    "pydantic",
    "pydantic_core",
    "yaml",
    "uvicorn",
    "asyncio",
    "typing",
    "platform",
    "logging",
    "ipaddress",
    "jiuwenbox.enclio._engine",
    "jiuwenbox.enclio._policy",
    "jiuwenbox.enclio._mounts",
    "jiuwenbox.enclio._proxy",
    "jiuwenbox.server",
    "jiuwenbox.server.policy_engine",
    "jiuwenbox.supervisor.bwrap",
    "jiuwenbox.supervisor.cgroup",
    "jiuwenbox.models",
    "jiuwenbox.models.policy",
)


def _sample_run_payload() -> RunPayload:
    return RunPayload(
        version=PROTOCOL_VERSION,
        run_id="lite-0123456789abcdef",
        startup=15.0,
        startup_deadline=time.monotonic() + 15.0,
        cleanup=5.0,
        deadline=None,
        identity=(1000, 1000),
        service_identity=(1000, 1000),
        bwrap=BwrapArgs(
            binary="/usr/bin/bwrap",
            prefix=(
                "/usr/bin/bwrap",
                "--unshare-user",
                "--unshare-pid",
                "--unshare-net",
                "--unshare-ipc",
                "--unshare-uts",
                "--die-with-parent",
                "--as-pid-1",
                "--cap-drop",
                "ALL",
            ),
            suffix=("--new-session", "--clearenv"),
            sandbox_python="/usr/bin/python3",
        ),
        limits=CgroupLimits(memory_max=64 * 1024 * 1024, cpu_max=(50000, 100000), pids_max=64),
        network=NetworkPayload(
            mode="isolated",
            endpoints=(),
            rules_json=EgressRules(default_deny=True, allowed_ports=(443,)).to_json(),
        ),
        bpf="060000000000ff7f",
        command=CommandPayload(argv=("/bin/echo", "ok"), cwd="/workspace", env=(("FOO", "bar"),)),
        environment=(("HOME", "/tmp"),),
    )


# ---------------------------------------------------------------------------
# V01: Supervisor pure-stdlib import isolation
# ---------------------------------------------------------------------------
def test_v01_supervisor_import_is_pure_stdlib_under_isolated_python():
    probe = (
        "import json, sys; "
        f"sys.path.insert(0, {_PACKAGE_ROOT!r}); "
        "import jiuwenbox.enclio._supervisor; "
        "print(json.dumps(sorted(sys.modules)))"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", probe],
        check=True,
        capture_output=True,
        text=True,
    )
    loaded = set(json.loads(proc.stdout))
    leaked = [mod for mod in _FORBIDDEN_SUPERVISOR_MODULES if mod in loaded]
    assert leaked == [], f"Supervisor eagerly imported forbidden modules: {leaked}"


def test_v01_proxy_lazy_import_stays_pure_stdlib():
    probe = (
        "import json, sys; "
        f"sys.path.insert(0, {_PACKAGE_ROOT!r}); "
        "import jiuwenbox.enclio._proxy; "
        "print(json.dumps(sorted(sys.modules)))"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", probe],
        check=True,
        capture_output=True,
        text=True,
    )
    loaded = set(json.loads(proc.stdout))
    forbidden_for_proxy = [
        m for m in _FORBIDDEN_SUPERVISOR_MODULES
        if m not in ("jiuwenbox.enclio._proxy", "ipaddress", "platform")
    ]
    leaked = [mod for mod in forbidden_for_proxy if mod in loaded]
    assert leaked == [], f"Proxy imported forbidden modules: {leaked}"


# ---------------------------------------------------------------------------
# V02: Engine policy cache hit, miss, mutation, and single-snapshot consistency
# ---------------------------------------------------------------------------
def test_v02_engine_policy_cache_hit_miss_and_nested_mutation():
    dep = Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)
    engine = LiteSandboxEngine(dep)
    fs = FilesystemPolicy(read_write=["/tmp"])
    env = {"A": "1"}
    policy = SandboxPolicy(filesystem_policy=fs, environment=env)

    with patch("jiuwenbox.enclio._engine.compile_plan_from_snapshot", wraps=compile_plan_from_snapshot) as spy:
        plan1 = engine.prepare_policy(policy)
        plan2 = engine.prepare_policy(policy)
        assert plan1 is plan2
        assert spy.call_count == 1

        # Nested mutable field changes must invalidate the key and recompile.
        fs.read_write.append("/var/tmp")
        plan3 = engine.prepare_policy(policy)
        assert plan3 is not plan1
        assert spy.call_count == 2

        env["B"] = "2"
        plan4 = engine.prepare_policy(policy)
        assert plan4 is not plan3
        assert spy.call_count == 3


def test_v02_policy_cache_key_distinguishes_order_and_bool_vs_int():
    dep = Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)
    snap = snapshot_deployment(dep, _PACKAGE_ROOT)

    p_order_1 = SandboxPolicy(mounts=(Mount("/a", "/m1"), Mount("/b", "/m2")))
    p_order_2 = SandboxPolicy(mounts=(Mount("/b", "/m2"), Mount("/a", "/m1")))
    assert policy_cache_key(p_order_1, snap) != policy_cache_key(p_order_2, snap)

    cg_int = CgroupPolicy(pids_max=1)
    cg_bool = CgroupPolicy(pids_max=1)
    object.__setattr__(cg_bool, "pids_max", True)
    assert policy_cache_key(SandboxPolicy(limits=cg_int), snap) != policy_cache_key(
        SandboxPolicy(limits=cg_bool), snap
    )


def test_v02_invalid_policy_never_falls_back_to_cached_plan():
    dep = Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)
    engine = LiteSandboxEngine(dep)
    valid = SandboxPolicy(default_cwd="/tmp")
    cached_plan = engine.prepare_policy(valid)

    bad = SandboxPolicy(default_cwd="relative/path")
    with pytest.raises(ValueError, match="invalid_absolute_path"):
        engine.prepare_policy(bad)

    with patch(
        "jiuwenbox.enclio._engine.compile_plan_from_snapshot",
        side_effect=AssertionError("should hit cache"),
    ):
        assert engine.prepare_policy(valid) is cached_plan


def test_v02_single_snapshot_prevents_uid_and_env_skew():
    dep = Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)
    engine = LiteSandboxEngine(dep)

    class MutatingEnv(Mapping):
        def __init__(self) -> None:
            self.reads = 0

        def __getitem__(self, key):
            return f"v{self.reads}" if key == "K" else ""

        def __iter__(self):
            self.reads += 1
            return iter(("K",))

        def __len__(self):
            return 1

    env = MutatingEnv()
    policy = SandboxPolicy(
        process=ProcessPolicy(run_as_user="nobody", run_as_group="nogroup"),
        environment=env,
    )
    # First prepare_policy resolves (1001, 1001) ONCE (2 calls: user + group)
    # and must NOT re-resolve to (2002, 2002) during compilation.
    with patch("jiuwenbox.enclio._policy.resolve_posix_id", side_effect=[1001, 1001, 2002, 2002]) as resolver:
        plan1 = engine.prepare_policy(policy)
        assert plan1.identity == (1001, 1001)
        assert plan1.environment == (("K", "v1"),)
        assert resolver.call_count == 2

        # Next call resolves (2002, 2002) -> cache miss -> compiles (2002, 2002).
        plan2 = engine.prepare_policy(policy)
        assert plan2.identity == (2002, 2002)
        assert plan2 is not plan1
        assert resolver.call_count == 4


def test_v02_env_expanded_mount_path_bypasses_cache(monkeypatch):
    dep = Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)
    engine = LiteSandboxEngine(dep)
    policy = SandboxPolicy(mounts=(Mount("/tmp/test/$REVIEW_MOUNT_PART", "/work"),))

    monkeypatch.setenv("REVIEW_MOUNT_PART", "a")
    plan_a = engine.prepare_policy(policy)
    assert "/tmp/test/a" in plan_a.filesystem_json

    monkeypatch.setenv("REVIEW_MOUNT_PART", "b")
    plan_b = engine.prepare_policy(policy)
    assert "/tmp/test/b" in plan_b.filesystem_json
    assert plan_b is not plan_a


# ---------------------------------------------------------------------------
# V03: LiteRuntime precompilation, generation invalidation, and fault lock
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_v03_lite_runtime_precompile_and_cleanup_fault_isolation(tmp_path):
    fake_bwrap = tmp_path / "bwrap"
    fake_bwrap.write_text("#!/bin/sh\n")
    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        bwrap=str(fake_bwrap),
        python=sys.executable,
        backing_root=str(tmp_path / "backing"),
    )
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text(
        "name: test\n"
        "network:\n"
        "  mode: isolated\n"
        "  egress:\n"
        "    default: deny\n",
        encoding="utf-8",
    )

    runtime = LiteRuntime(deployment=dep)
    await runtime.create("sb-1", policy_file)
    prepared_plans = getattr(runtime, "_prepared_plans")
    policies = getattr(runtime, "_policies")
    assert "sb-1" in prepared_plans

    eng = getattr(runtime, "_engine_for")("sb-1")
    with patch(
        "jiuwenbox.enclio._engine.compile_plan_from_snapshot",
        side_effect=AssertionError("expected cache hit"),
    ):
        eng.prepare_policy(policies["sb-1"])

    setattr(eng, "_cleanup_failed", True)
    await runtime.stop("sb-1")
    policy_file.write_text(
        "name: test-v2\n"
        "network:\n"
        "  mode: isolated\n"
        "  egress:\n"
        "    default: deny\n"
        "environment:\n"
        "  NEXT_GEN: '1'\n",
        encoding="utf-8",
    )
    await runtime.create("sb-1", policy_file)
    assert getattr(eng, "_cleanup_failed") is True
    with patch(
        "jiuwenbox.enclio._engine.compile_plan_from_snapshot",
        side_effect=AssertionError("expected new gen cache hit"),
    ):
        plan_v2 = eng.prepare_policy(policies["sb-1"])
    assert ("NEXT_GEN", "1") in plan_v2.environment

    await runtime.cleanup("sb-1")
    assert "sb-1" not in prepared_plans


# ---------------------------------------------------------------------------
# V04: BwrapConfig._render_args_parts(), build_bwrap_args(), & reserved roots
# ---------------------------------------------------------------------------
def test_v04_bwrap_render_args_parts_matches_to_args():
    cfg = BwrapConfig(
        ro_binds=[("/usr", "/usr"), ("/etc/hosts", "/etc/hosts")],
        rw_binds=[("/tmp/ws", "/workspace")],
        symlinks=[("usr/bin", "/bin")],
        remount_ro=["/usr"],
        workdir="/workspace",
        extra_args=["--new-session", "--clearenv"],
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        seccomp_fd=42,
        command=["--", "/usr/bin/python3", "-I", "-B", "/jiuwenbox/enclio/_init.py", "5", "6", "7"],
        uid=1000,
        gid=1000,
    )
    prefix, suffix = cfg.render_args_parts()
    assembled = [*prefix, "--seccomp", "42", *suffix, *cfg.command]
    assert assembled == cfg.to_args()


def test_v04_build_bwrap_args_matches_build_mounts(tmp_path):
    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        bwrap="/usr/bin/bwrap",
        python=sys.executable,
        sandbox_python="/usr/bin/python3",
        backing_root=str(tmp_path / "backing"),
    )
    snap = snapshot_deployment(dep, _PACKAGE_ROOT)
    policy = SandboxPolicy(
        mounts=(Mount(str(tmp_path), "/workspace", mode="rw"),),
        network=Network(mode="isolated", endpoints=(Endpoint("dns", "example.com", 443),)),
        syscall=SyscallPolicy(),
        limits=CgroupPolicy(),
    )
    plan = compile_plan(policy, snap)

    bwrap_args = build_bwrap_args(snap, plan)
    bwrap_cfg = build_mounts(snap, plan)
    tail = ["--", snap["sandbox_python"], "-I", "-B", "/jiuwenbox/enclio/_init.py", "10", "11", "12"]
    bwrap_cfg.seccomp_fd = 9
    bwrap_cfg.command = tail
    expected = bwrap_cfg.to_args()
    expected[0] = snap["bwrap"]

    actual = [*bwrap_args.prefix, "--seccomp", "9", *bwrap_args.suffix, *tail]
    assert actual == expected


def test_v04_bootstrap_reserved_roots_ignores_engine_home_and_tmpdir(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "custom-home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "custom-tmp"))
    monkeypatch.setenv("JIUWENBOX_HOME", str(tmp_path / "custom-jb"))
    monkeypatch.setattr("jiuwenbox.enclio._policy.pwd.getpwuid", lambda _: (_ for _ in ()).throw(KeyError("missing")))

    expected = f"/tmp/jiuwenbox-state-{os.geteuid()}"
    assert _bootstrap_reserved_roots() == (expected,)
    with pytest.raises(PolicyValidationError):
        validate_filesystem(FilesystemPolicy(read_only=[f"{expected}/secret"]))


def test_v04_bootstrap_reserved_roots_falls_back_to_var_tmp_when_tmp_unwritable(monkeypatch, tmp_path):
    import jiuwenbox.server.workspace as workspace_mod

    monkeypatch.setenv("TMPDIR", str(tmp_path / "custom-tmp"))
    monkeypatch.setattr("jiuwenbox.enclio._policy.pwd.getpwuid", lambda _: (_ for _ in ()).throw(KeyError("missing")))
    monkeypatch.setattr(
        workspace_mod,
        "_writable_directory",
        lambda path: str(path) == "/var/tmp",
    )

    assert _bootstrap_reserved_roots() == (f"/var/tmp/jiuwenbox-state-{os.geteuid()}",)


def test_v04_nested_env_var_does_not_reexpand_to_reserved_dir(monkeypatch, tmp_path):
    from jiuwenbox.server.policy_engine import JIUWENBOX_HOME

    reserved_rel = str(JIUWENBOX_HOME).lstrip("/")
    monkeypatch.setenv("OUTER_NESTED", "$INNER_NESTED")
    monkeypatch.setenv("INNER_NESTED", reserved_rel)

    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        bwrap="/usr/bin/bwrap",
        python=sys.executable,
        sandbox_python="/usr/bin/python3",
        backing_root=str(tmp_path / "backing"),
    )
    snap = snapshot_deployment(dep, _PACKAGE_ROOT)
    # First expansion in compile_plan turns "/$OUTER_NESTED" into "/$INNER_NESTED".
    # build_mounts must NOT expand "$INNER_NESTED" a second time into JIUWENBOX_HOME.
    policy = SandboxPolicy(mounts=(Mount("/$OUTER_NESTED", "/work", mode="ro"),))
    plan = compile_plan(policy, snap)
    bwrap = build_mounts(snap, plan)
    assert all(src != str(JIUWENBOX_HOME) for src, _ in (*bwrap.ro_binds, *bwrap.rw_binds))
    assert all(dst != "/work" for _, dst in (*bwrap.ro_binds, *bwrap.rw_binds))


def test_v04_build_mounts_revalidates_expanded_bulk_bind_sources(monkeypatch, tmp_path):
    import jiuwenbox.server.policy_engine as pe_mod

    reserved_child = tmp_path / "reserved-home"
    reserved_child.mkdir()
    monkeypatch.setattr(pe_mod, "JIUWENBOX_HOME", reserved_child)

    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        bwrap="/usr/bin/bwrap",
        python=sys.executable,
        sandbox_python="/usr/bin/python3",
        backing_root=str(tmp_path / "backing"),
    )
    snap = snapshot_deployment(dep, _PACKAGE_ROOT)
    # Declared host_root is tmp_path (not reserved), but expanding its children
    # produces host_path=tmp_path/reserved-home which IS JIUWENBOX_HOME.
    policy = SandboxPolicy(
        filesystem_policy=FilesystemPolicy(bind_root_entries=[{
            "host_root": str(tmp_path),
            "sandbox_path": "/bulk",
            "mode": "ro",
        }]),
    )
    plan = compile_plan(policy, snap)
    with pytest.raises(PolicyValidationError, match="reserved"):
        build_mounts(snap, plan)


# ---------------------------------------------------------------------------
# Engine startup timeout & post-mount cleanup_failed re-check
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mount_preparation_counts_toward_startup_timeout(monkeypatch):
    import jiuwenbox.enclio._engine as engine_mod

    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        python=sys.executable,
        startup_seconds=0.1,
    )
    engine = LiteSandboxEngine(dep)
    monkeypatch.setattr(engine_mod, "platform", SimpleNamespace(system=lambda: "Linux", machine=lambda: "test"))
    monkeypatch.setattr(engine, "_compile", lambda *_: "")

    def slow_mounts(config, plan):
        time.sleep(0.25)
        return _sample_run_payload().bwrap

    executed = []

    async def fake_execute(payload, data, stop):
        executed.append(payload)
        return RunResult(payload.run_id, "exited", exit_code=0)

    monkeypatch.setattr(engine_mod, "build_bwrap_args", slow_mounts)
    monkeypatch.setattr(engine, "_execute", fake_execute)

    result = await engine.run(SandboxPolicy(), CommandRequest(("/bin/true",)))
    assert (result.status, result.error_stage, result.error_code, result.command_started) == (
        "setup_error",
        "startup",
        "startup_timeout",
        False,
    )
    assert executed == []


@pytest.mark.asyncio
async def test_payload_serialization_delay_counts_toward_startup_timeout(monkeypatch):
    import jiuwenbox.enclio._engine as engine_mod

    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        python=sys.executable,
        startup_seconds=0.1,
    )
    engine = LiteSandboxEngine(dep)
    monkeypatch.setattr(engine_mod, "platform", SimpleNamespace(system=lambda: "Linux", machine=lambda: "test"))
    monkeypatch.setattr(engine, "_compile", lambda *_: "")
    monkeypatch.setattr(engine_mod, "build_bwrap_args", lambda *_: _sample_run_payload().bwrap)

    real_encode = engine_mod.encode_run_payload

    def slow_encode(payload):
        time.sleep(0.2)
        return real_encode(payload)

    spawned = []

    async def fake_spawn(*args, **kwargs):
        spawned.append(args)
        raise AssertionError("subprocess should not be spawned after startup_deadline")

    monkeypatch.setattr(engine_mod, "encode_run_payload", slow_encode)
    monkeypatch.setattr(engine_mod.asyncio, "create_subprocess_exec", fake_spawn)

    result = await engine.run(SandboxPolicy(), CommandRequest(("/bin/true",)))
    assert (result.status, result.error_stage, result.error_code, result.command_started) == (
        "setup_error",
        "startup",
        "startup_timeout",
        False,
    )
    assert spawned == []


@pytest.mark.asyncio
async def test_cleanup_failed_during_mount_prep_blocks_launch(monkeypatch):
    import jiuwenbox.enclio._engine as engine_mod

    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        python=sys.executable,
        max_concurrent=2,
    )
    engine = LiteSandboxEngine(dep)
    monkeypatch.setattr(engine_mod, "platform", SimpleNamespace(system=lambda: "Linux", machine=lambda: "test"))
    monkeypatch.setattr(engine, "_compile", lambda *_: "")

    def mounts_while_fault_occurs(config, plan):
        # Simulate another concurrent run setting _cleanup_failed while B prepares mounts.
        setattr(engine, "_cleanup_failed", True)
        return _sample_run_payload().bwrap

    executed = []

    async def fake_execute(payload, data, stop):
        executed.append(payload)
        return RunResult(payload.run_id, "exited", exit_code=0)

    monkeypatch.setattr(engine_mod, "build_bwrap_args", mounts_while_fault_occurs)
    monkeypatch.setattr(engine, "_execute", fake_execute)

    result = await engine.run(SandboxPolicy(), CommandRequest(("/bin/true",)))
    assert (result.status, result.error_stage, result.error_code, result.command_started) == (
        "setup_error",
        "engine",
        "cleanup_required",
        False,
    )
    assert executed == []


# ---------------------------------------------------------------------------
# V10: RunPayload protocol round-trip and malformed input rejection
# ---------------------------------------------------------------------------
def test_v10_run_payload_round_trip():
    payload = _sample_run_payload()
    raw = json.loads(json.dumps(encode_run_payload(payload)))
    decoded = decode_run_payload(raw)
    assert decoded == payload


@pytest.mark.parametrize("mutator", [
    lambda d: d.__setitem__("version", PROTOCOL_VERSION + 1),
    lambda d: d.__setitem__("version", True),
    lambda d: d.pop("bpf"),
    lambda d: d.__setitem__("extra_field", 1),
    lambda d: d.__setitem__("id", ""),
    lambda d: d.__setitem__("id", "../unrelated"),
    lambda d: d.__setitem__("id", "/tmp/unrelated"),
    lambda d: d.__setitem__("bpf", "zz-not-hex"),
    lambda d: d["limits"].__setitem__("memory_max", True),
    lambda d: d["limits"].__setitem__("pids_max", 0),
    lambda d: d["bwrap"].__setitem__("prefix", ["/other/bwrap"]),
    lambda d: d["bwrap"].__setitem__("binary", "relative/bwrap"),
    lambda d: d["bwrap"]["prefix"].append("--"),
    lambda d: d["bwrap"]["suffix"].append("--"),
    lambda d: d["bwrap"]["prefix"].remove("--unshare-pid"),
    lambda d: d["bwrap"]["prefix"].remove("--unshare-net"),
    lambda d: d["bwrap"]["prefix"].remove("--die-with-parent"),
    lambda d: d["bwrap"]["prefix"].append("--share-net"),
    lambda d: d["bwrap"]["prefix"].extend(["--cap-add", "CAP_SYS_ADMIN"]),
    lambda d: (
        d["bwrap"]["prefix"].remove("--unshare-net"),
        d["bwrap"]["suffix"].extend(["--setenv", "FOO", "--unshare-net"]),
    ),
    lambda d: d["bwrap"]["suffix"].remove("--clearenv"),
    lambda d: d["network"].__setitem__("mode", "bogus"),
    lambda d: d["network"].__setitem__("endpoints", [["dns", "example.com", 443]]),
    lambda d: d["network"].update({"mode": "none", "rules_json": d["network"]["rules_json"]}),
    lambda d: d["command"].__setitem__("argv", []),
    lambda d: d["command"].__setitem__("env", {"BAD=KEY": "1"}),
    lambda d: d["command"].__setitem__("env", {"JIUWENBOX_API_TOKEN": "secret"}),
    lambda d: d["command"].__setitem__("env", {"ENCLIO_INTERNAL": "1"}),
    lambda d: d["command"].__setitem__("env", {"http_proxy": "http://evil:1"}),
    lambda d: d["environment"].__setitem__("JIUWENBOX_HOME", "/tmp/x"),
])
def test_v10_decode_run_payload_rejects_malformed_inputs(mutator):
    raw = json.loads(json.dumps(encode_run_payload(_sample_run_payload())))
    mutator(raw)
    with pytest.raises(ValueError):
        decode_run_payload(raw)


# ---------------------------------------------------------------------------
# Event-driven cleanup() tests (select.poll + cgroup retry)
# ---------------------------------------------------------------------------
def test_cleanup_wakes_immediately_on_lifetime_pipe_close():
    import threading
    from jiuwenbox.enclio._resources import cleanup

    r_fd, w_fd = os.pipe()
    try:
        def close_soon():
            time.sleep(0.003)
            os.close(w_fd)

        closer = threading.Thread(target=close_soon, daemon=True)
        closer.start()
        t0 = time.monotonic()
        ok = cleanup([], [], 1.0, r_fd)
        elapsed = time.monotonic() - t0
        closer.join(timeout=1.0)
        assert ok is True
        # Must wake on POLLHUP without hitting a 20ms fixed sleep.
        assert elapsed < 0.015, f"cleanup took too long ({elapsed*1000:.2f}ms)"
    finally:
        os.close(r_fd)


def test_cleanup_returns_false_on_timeout_when_lifetime_still_open():
    from jiuwenbox.enclio._resources import cleanup

    r_fd, w_fd = os.pipe()
    try:
        t0 = time.monotonic()
        ok = cleanup([], [], 0.03, r_fd)
        elapsed = time.monotonic() - t0
        assert ok is False
        assert 0.025 <= elapsed < 0.2
    finally:
        os.close(r_fd)
        os.close(w_fd)


def test_cleanup_retries_cgroup_v2_and_writes_kill(monkeypatch, tmp_path):
    import shutil
    import threading
    from jiuwenbox.enclio._resources import cleanup

    cg_dir = tmp_path / "cg-v2"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    kill_file = cg_dir / "cgroup.kill"
    events.write_text("populated 1\n", encoding="utf-8")
    kill_file.write_text("0", encoding="utf-8")

    orig_rmdir = Path.rmdir

    def cgroupfs_rmdir(self):
        # Real Linux cgroupfs allows rmdir() on a dir containing virtual control files.
        if self == cg_dir:
            shutil.rmtree(self)
            return
        orig_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", cgroupfs_rmdir)

    def settle():
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if kill_file.exists() and kill_file.read_text(encoding="utf-8").strip() == "1":
                events.write_text("populated 0\n", encoding="utf-8")
                return
            time.sleep(0.002)

    t = threading.Thread(target=settle, daemon=True)
    t.start()
    ok = cleanup([cg_dir], [], 0.5, None)
    t.join(timeout=1.0)
    assert ok is True
    assert not cg_dir.exists()


def test_cleanup_poll_permission_error_returns_false_and_still_cleans_cgroups(monkeypatch, tmp_path):
    import select
    import shutil
    from jiuwenbox.enclio import _resources

    cg_dir = tmp_path / "cg-empty"
    cg_dir.mkdir()
    (cg_dir / "cgroup.events").write_text("populated 0\n", encoding="utf-8")
    r_fd, w_fd = os.pipe()

    orig_rmdir = Path.rmdir

    def cgroupfs_rmdir(self):
        if self == cg_dir:
            shutil.rmtree(self)
            return
        orig_rmdir(self)

    class FailingPoller:
        @staticmethod
        def register(fd, mask):
            pass

        @staticmethod
        def unregister(fd):
            pass

        @staticmethod
        def poll(timeout_ms):
            raise PermissionError("seccomp EPERM on poll")

    monkeypatch.setattr(Path, "rmdir", cgroupfs_rmdir)
    monkeypatch.setattr(select, "poll", lambda: FailingPoller())
    try:
        ok = _resources.cleanup([cg_dir], [], 0.1, r_fd)
        assert ok is False
        # Other doable cleanup (empty cgroup rmdir) still ran.
        assert not cg_dir.exists()
    finally:
        os.close(r_fd)
        os.close(w_fd)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux SOCK_SEQPACKET")
async def test_collect_preserves_cleanup_error_when_resources_cleanup_raises():
    from jiuwenbox.enclio._linux import socket_pair

    dep = Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)
    engine = LiteSandboxEngine(dep)
    control, peer = socket_pair()
    registry, registered = socket_pair()
    with control, peer, registry, registered:
        control.setblocking(False)
        registry.setblocking(False)
        registered.close()
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stdout.feed_eof()
        stderr.feed_eof()

        async def waited():
            return 0

        process = SimpleNamespace(
            stdin=SimpleNamespace(close=lambda: None), stdout=stdout, stderr=stderr, wait=waited,
        )

        def broken_cleanup(seconds):
            raise PermissionError("simulated poll EPERM")

        resources = SimpleNamespace(cleanup=broken_cleanup)
        peer.send(json.dumps({
            "status": "exited", "exit_code": 0, "command_started": True, "cleanup_complete": True,
        }).encode())
        collect = getattr(engine, "_collect")
        result = await collect(
            process, None, control, registry, resources,
            SimpleNamespace(run_id="poll-eperm-test", deadline=None), b"", time.monotonic() + 1, asyncio.Event(),
        )
    assert (result.status, result.initial_status, result.command_started, result.cleanup_complete) == (
        "cleanup_error", "exited", True, False,
    ), result


def test_cleanup_pollnval_does_not_busy_loop(monkeypatch):
    import select
    from jiuwenbox.enclio import _resources

    poll_calls = 0
    r_fd, w_fd = os.pipe()

    class InvalidFdPoller:
        def __init__(self):
            self.registered = set()

        def register(self, fd, mask):
            self.registered.add(fd)

        def unregister(self, fd):
            self.registered.discard(fd)

        def poll(self, timeout_ms):
            nonlocal poll_calls
            poll_calls += 1
            return [(fd, select.POLLNVAL) for fd in list(self.registered)]

    monkeypatch.setattr(select, "poll", lambda: InvalidFdPoller())
    try:
        t0 = time.monotonic()
        ok = _resources.cleanup([], [], 0.05, r_fd)
        elapsed = time.monotonic() - t0
        assert ok is False
        assert poll_calls == 1, f"expected single poll call, got {poll_calls}"
        assert elapsed < 0.02
    finally:
        os.close(r_fd)
        os.close(w_fd)


def test_cleanup_lifetime_pollin_without_pollhup_does_not_confirm_exit():
    from jiuwenbox.enclio._resources import cleanup

    r_fd, w_fd = os.pipe()
    try:
        # Write 1 byte while keeping write end open -> POLLIN without POLLHUP.
        os.write(w_fd, b"x")
        assert cleanup([], [], 0.03, r_fd) is False

        # Once write end closes (even with unread byte still buffered), POLLHUP confirms exit.
        os.close(w_fd)
        w_fd = -1
        t0 = time.monotonic()
        assert cleanup([], [], 0.5, r_fd) is True
        assert (time.monotonic() - t0) < 0.015
    finally:
        os.close(r_fd)
        if w_fd >= 0:
            os.close(w_fd)


def test_run_resources_close_continues_after_ebadf_and_returns_false():
    import errno
    from jiuwenbox.enclio._resources import RunResources

    r1, w1 = os.pipe()
    r2, w2 = os.pipe()
    os.close(w1)
    # Invalidate the first FD before close() is called.
    os.close(r1)

    resources = RunResources("close-ebadf", CgroupLimits())
    resources.tracked = [r1, r2]
    resources.lifetime = w2

    assert resources.close() is False
    # Remaining valid FDs (r2 and w2) must still have been closed.
    for fd in (r2, w2):
        with pytest.raises(OSError) as exc_info:
            os.fstat(fd)
        assert exc_info.value.errno == errno.EBADF
    # Subsequent close() is an idempotent no-op.
    assert resources.close() is True


@pytest.mark.asyncio
async def test_execute_e2e_invalid_lifetime_fd_preserves_cleanup_error_and_blocks_later_runs(
    vm_engine, vm_policy, monkeypatch,
):
    orig_collect = getattr(vm_engine, "_collect")

    async def collect_with_invalid_lifetime(
        proc, supervisor_fd, channel, registry, resources, payload, data, startup_deadline, stop,
    ):
        orig_cleanup = resources.cleanup

        def invalidate_then_cleanup(seconds):
            if resources.lifetime is not None:
                os.close(resources.lifetime)
            return orig_cleanup(seconds)

        resources.cleanup = invalidate_then_cleanup
        return await orig_collect(
            proc, supervisor_fd, channel, registry, resources, payload, data, startup_deadline, stop,
        )

    monkeypatch.setattr(vm_engine, "_collect", collect_with_invalid_lifetime)

    res = await vm_engine.run(vm_policy, CommandRequest(("/bin/true",)))
    assert (res.status, res.initial_status, res.command_started, res.cleanup_complete) == (
        "cleanup_error",
        "exited",
        True,
        False,
    ), res
    assert getattr(vm_engine, "_cleanup_failed") is True

    later = await vm_engine.run(vm_policy, CommandRequest(("/bin/true",)))
    assert (later.status, later.error_stage, later.error_code, later.command_started) == (
        "setup_error",
        "engine",
        "cleanup_required",
        False,
    ), later


def test_resources_runtime_type_hints_resolve_without_name_error():
    from typing import get_type_hints
    from jiuwenbox.enclio import _resources

    for obj in (
        _resources.possible_groups,
        getattr(_resources, "_verify_limits"),
        getattr(_resources, "_clean_cgroups"),
        _resources.cleanup,
        _resources.RunResources.__init__,
        _resources.RunResources.prepare_groups,
        _resources.RunResources.cleanup,
        _resources.RunResources.close,
    ):
        hints = get_type_hints(obj)
        assert isinstance(hints, dict)


def test_supervisor_start_sandbox_prefers_command_deadline_over_startup_timeout():
    import socket
    from jiuwenbox.enclio._supervisor import Supervisor, _Stop

    base = _sample_run_payload()
    now = time.monotonic()
    expired_cmd_payload = RunPayload(
        version=base.version,
        run_id=base.run_id,
        startup=base.startup,
        startup_deadline=now + 10.0,
        cleanup=base.cleanup,
        deadline=now - 0.1,
        identity=base.identity,
        service_identity=base.service_identity,
        bwrap=base.bwrap,
        limits=base.limits,
        network=base.network,
        bpf=base.bpf,
        command=base.command,
        environment=base.environment,
    )
    c1, c2 = socket.socketpair()
    r1, r2 = socket.socketpair()
    k1, k2 = socket.socketpair()
    try:
        sup = Supervisor(expired_cmd_payload, c1, r1, k1.fileno(), 1, 2)
        try:
            with pytest.raises(_Stop) as exc_info:
                getattr(sup, "_start_sandbox")()
            assert exc_info.value.status == "timed_out"
            assert exc_info.value.stage is None
        finally:
            sup.watched.close()
            sup.stack.close()
    finally:
        for sock in (c1, c2, r1, r2, k1, k2):
            sock.close()


def test_validate_environment_enforces_protocol_budget_with_home_headroom():
    from jiuwenbox.enclio._policy import validate_environment
    from jiuwenbox.enclio._protocol import _MAX_ENV_ITEMS

    # 2047 items without HOME leaves 1 slot for Engine's HOME injection -> valid.
    ok_env = {f"K_{i}": "v" for i in range(_MAX_ENV_ITEMS - 1)}
    validate_environment(ok_env)

    # 2048 items without HOME would overflow _MAX_ENV_ITEMS once HOME is injected -> rejected.
    too_many_no_home = {f"K_{i}": "v" for i in range(_MAX_ENV_ITEMS)}
    with pytest.raises(ValueError, match="invalid_environment"):
        validate_environment(too_many_no_home)

    # 2048 items already containing HOME fits within _MAX_ENV_ITEMS -> valid.
    ok_with_home = {f"K_{i}": "v" for i in range(_MAX_ENV_ITEMS - 1)}
    ok_with_home["HOME"] = "/tmp"
    validate_environment(ok_with_home)


@pytest.mark.asyncio
async def test_mount_unexpected_exception_maps_to_setup_error_and_rejects_non_dict_fs_json(monkeypatch):
    import jiuwenbox.enclio._engine as engine_mod
    from jiuwenbox.enclio._mounts import _load_compiled_filesystem

    with pytest.raises(ValueError, match="invalid_filesystem_json"):
        _load_compiled_filesystem("[]")

    dep = Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)
    engine = LiteSandboxEngine(dep)
    monkeypatch.setattr(engine_mod, "platform", SimpleNamespace(system=lambda: "Linux", machine=lambda: "test"))
    monkeypatch.setattr(engine, "_compile", lambda *_: "")

    def explode(config, plan):
        raise RuntimeError("unexpected mount bug")

    monkeypatch.setattr(engine_mod, "build_bwrap_args", explode)
    result = await engine.run(SandboxPolicy(), CommandRequest(("/bin/true",)))
    assert (result.status, result.error_stage, result.error_code, result.command_started) == (
        "setup_error",
        "mounts",
        "source_unavailable",
        False,
    )


@pytest.mark.asyncio
async def test_hung_mount_thread_returns_timed_out_promptly_and_blocks_overlap(monkeypatch):
    import threading
    import jiuwenbox.enclio._engine as engine_mod

    dep = Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        python=sys.executable,
        startup_seconds=5.0,
    )
    engine = LiteSandboxEngine(dep)
    monkeypatch.setattr(engine_mod, "platform", SimpleNamespace(system=lambda: "Linux", machine=lambda: "test"))
    monkeypatch.setattr(engine, "_compile", lambda *_: "")

    release_hung = threading.Event()
    calls = 0

    def slow_or_ok(config, plan):
        nonlocal calls
        calls += 1
        if calls == 1:
            release_hung.wait(timeout=2.0)
        return _sample_run_payload().bwrap

    async def fake_execute(payload, data, stop):
        return RunResult(payload.run_id, "exited", exit_code=0)

    monkeypatch.setattr(engine_mod, "build_bwrap_args", slow_or_ok)
    monkeypatch.setattr(engine, "_execute", fake_execute)

    try:
        t0 = time.monotonic()
        res1 = await engine.run(SandboxPolicy(), CommandRequest(("/bin/true",), timeout_seconds=0.1))
        elapsed1 = time.monotonic() - t0
        assert (res1.status, res1.command_started) == ("timed_out", False)
        assert elapsed1 < 0.5, f"timed_out blocked on hung mount thread ({elapsed1:.2f}s)"

        # While the first mount thread is still running, a second short-deadline run
        # waits for the pending mount instead of overlapping backing_root.
        res2 = await engine.run(SandboxPolicy(), CommandRequest(("/bin/true",), timeout_seconds=0.08))
        assert (res2.status, res2.command_started) == ("timed_out", False)
        assert calls == 1

        # Once the hung thread finishes, subsequent runs proceed normally.
        release_hung.set()
        res3 = await engine.run(SandboxPolicy(), CommandRequest(("/bin/true",), timeout_seconds=2.0))
        assert (res3.status, res3.exit_code) == ("exited", 0)
        assert calls == 2
    finally:
        release_hung.set()





