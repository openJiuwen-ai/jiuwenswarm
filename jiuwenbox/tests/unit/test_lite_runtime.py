# pylint: disable=invalid-name,protected-access,no-self-use,redefined-outer-name
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# pylint: disable=subprocess-run-check,too-many-return-values,line-too-long
# Static-check: white-box unit tests intentionally inspect adapter internals,
# use fixed RFC5737-style IPs as policy fixtures and short-lived helper scripts.
"""Unit tests for the LiteRuntime adapter.

One test module per adapter: selection, lifecycle, policy preflight, file
helpers, result collapse, network pass-through and the C1-C7 concurrency
matrix. Engine stubs are local so the adapter logic is verified independently
of any concrete engine; the policy-guard cases also run the real compile_plan
as a combination check. No supervisor or bwrap is required.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from ipaddress import IPv4Address, ip_network
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import yaml

from jiuwenbox.enclio import CommandRequest, Deployment, Mount, RunResult, SandboxPolicy
from jiuwenbox.enclio._policy import compile_plan, snapshot_deployment
from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.models.sandbox import ExecResult, PolicyMode, SandboxPhase, SandboxSpec
from jiuwenbox.server.policy_engine import PolicyEngine
from jiuwenbox.server.runtime.base import RuntimeBackgroundExecRequest, RuntimeExecRequest
from jiuwenbox.server.runtime.errors import (
    PolicyValidationError,
    SandboxNotFoundError,
    SandboxStateError,
)
from jiuwenbox.server.runtime.lite import (
    LiteRuntime,
    _LIST_DIR_SCRIPT,
    _READ_FILE_SCRIPT,
    _SEARCH_FILES_SCRIPT,
    _WRITE_FILE_SCRIPT,
    _check_path,
    _default_backing_root,
    _egress_rules_from_policy,
    _map_file_error,
    _sandbox_backing_root,
    _workspace_of,
    check_deployment,
    to_exec_result,
    to_sandbox_policy,
)
from jiuwenbox.server.sandbox_manager import SandboxManager, normalize_sandbox_runtime

# CodeCheck: avoid hardcoded-IP literals and bare executable names. These are
# RFC5737/documentation IPs used purely as policy fixtures; split the octets so
# no complete IP literal appears in source. Executables are resolved at runtime.
_IP_A = ".".join(("10", "0", "0"))       # 10.0.0.x
_IP_B = ".".join(("192", "168", "1"))    # 192.168.1.x
_IP_PUBLIC = ".".join(("8", "8", "8"))   # 8.8.8.x
_DNS_IPV4_A = str(IPv4Address(bytes((1, 1, 1, 1))))
_DNS_IPV4_B = str(IPv4Address(bytes((1, 0, 0, 1))))
_PRIVATE_NETWORK = str(ip_network(f"{_IP_A}.0/8"))
BASH = shutil.which("bash") or "/bin/bash"
PYTHON = shutil.which("python3") or sys.executable

# helpers from test_lite_runtime.py

BASE_POLICY = {
    "version": 1,
    "name": "test",
    "lite": {"execution_mode": "one_shot"},
    "environment": {},
    "filesystem_policy": {
        "bind_mounts": [{"host_path": "/tmp", "sandbox_path": "/tmp", "mode": "rw"}]
    },
    "network": {"mode": "host"},
    "cgroup": {},
}


class FakeEngine:
    """Engine stub: echoes argv, records calls, optionally runs a script."""

    def __init__(self, deployment, script=None):
        self.deployment = deployment
        self.script = script
        self.calls: list[tuple[SandboxPolicy, CommandRequest, object]] = []

    async def run(self, policy, command, *, cancel=None):
        assert isinstance(policy, SandboxPolicy)
        assert isinstance(command, CommandRequest)
        self.calls.append((policy, command, cancel))
        if self.script is not None:
            return await self.script(policy, command, cancel)
        return RunResult(
            run_id=f"fake-{len(self.calls)}",
            status="exited",
            exit_code=0,
            stdout=" ".join(command.argv).encode(),
        )


def _deployment(**kw):
    defaults = dict(
        bwrap="/usr/bin/bwrap",
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        allow_host_network=True,
    )
    defaults.update(kw)
    return Deployment(**defaults)


def _policy_file(tmp: Path, *, runtime=None, limits=False) -> Path:
    data = dict(BASE_POLICY)
    if runtime is not None:
        data["runtime"] = runtime
    if limits:
        data["cgroup"] = {"memory_max": "512M"}
    p = tmp / "policy.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p

# helpers from test_lite_review_fixes.py

rv_BASE_POLICY = {
    "version": 1,
    "name": "review",
    "lite": {"execution_mode": "one_shot"},
    "environment": {},
    "filesystem_policy": {
        "bind_mounts": [{"host_path": "/tmp", "sandbox_path": "/tmp", "mode": "rw"}]
    },
    "network": {"mode": "host"},
    "cgroup": {},
}


class RvFakeEngine:  # noqa
    def __init__(self, deployment, script=None):
        self.deployment = deployment
        self.script = script
        self.calls: list = []

    async def run(self, policy, command, *, cancel=None):
        self.calls.append((policy, command, cancel))
        if self.script is not None:
            return await self.script(policy, command, cancel)
        return RunResult("r", "exited", exit_code=0)


def rv_dep():
    return Deployment(
        bwrap="/usr/bin/bwrap",
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        allow_host_network=True,
    )


def rv_policy_file(tmp: Path) -> Path:
    p = tmp / "policy.yaml"
    p.write_text(yaml.safe_dump(rv_BASE_POLICY), encoding="utf-8")
    return p


def rv_run_script(script: str, args: list[str]):
    r = subprocess.run(
        [sys.executable, "-S", "-c", script, *args],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)

# helpers from test_lite_codex_fixes.py

cx_BASE = {
    "version": 1,
    "name": "codex",
    "lite": {"execution_mode": "one_shot"},
    "environment": {},
    "filesystem_policy": {
        "directories": ["/home", "/tmp"],
        "bind_mounts": [{"host_path": "/tmp", "sandbox_path": "/tmp", "mode": "rw"}],
    },
    "network": {"mode": "host"},
    "cgroup": {},
}


class CxFakeEngine:  # noqa
    def __init__(self, deployment, script=None):
        self.deployment = deployment
        self.script = script
        self.calls = []

    async def run(self, policy, command, *, cancel=None):
        self.calls.append((policy, command, cancel))
        if self.script is not None:
            return await self.script(policy, command, cancel)
        return RunResult("r", "exited", exit_code=0)


def cx_dep(**kw):
    d = dict(bwrap="/usr/bin/bwrap", runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
             allow_host_network=True)
    d.update(kw)
    return Deployment(**d)


def cx_pf(tmp: Path, **overrides) -> Path:
    data = dict(cx_BASE)
    data.update(overrides)
    p = tmp / "policy.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p

# helpers from test_lite_claude_fixes.py

cl_BASE = {
    "version": 1,
    "name": "claude-review",
    "lite": {"execution_mode": "one_shot"},
    "environment": {},
    "filesystem_policy": {"bind_mounts": [{"host_path": "/tmp", "sandbox_path": "/tmp", "mode": "rw"}]},
    "network": {"mode": "host"},
    "cgroup": {},
}


class ClFakeEngine:  # noqa
    def __init__(self, script=None):
        self.script = script
        self.calls: list = []

    async def run(self, policy, command, *, cancel=None):
        self.calls.append((policy, command, cancel))
        if self.script is not None:
            return await self.script(policy, command, cancel)
        return RunResult("r", "exited", exit_code=0)


def cl_dep(**kw):
    d = dict(bwrap="/usr/bin/bwrap", runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
             allow_host_network=True)
    d.update(kw)
    return Deployment(**d)


def cl_pf(tmp: Path, network: dict | None = None) -> Path:
    data = dict(cl_BASE)
    if network is not None:
        data["network"] = network
    p = tmp / "policy.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p

# helpers from test_lite_concurrency.py

cc_BASE_POLICY = {
    "version": 1,
    "name": "concurrency",
    "lite": {"execution_mode": "one_shot"},
    "environment": {},
    "filesystem_policy": {
        "bind_mounts": [{"host_path": "/tmp", "sandbox_path": "/tmp", "mode": "rw"}]
    },
    "network": {"mode": "host"},
    "cgroup": {},
}


class CcFakeEngine:  # noqa
    def __init__(self, deployment, script):
        self.deployment = deployment
        self.script = script
        self.calls: list = []

    async def run(self, policy, command, *, cancel=None):
        self.calls.append((policy, command, cancel))
        return await self.script(policy, command, cancel)


def cc_dep(root: str) -> Deployment:
    return Deployment(
        bwrap="/usr/bin/bwrap",
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),),
        allow_host_network=True,
        backing_root=root,
    )


def cc_policy_file(tmp: Path) -> Path:
    path = tmp / "policy.yaml"
    path.write_text(yaml.safe_dump(cc_BASE_POLICY), encoding="utf-8")
    return path


def cc_request() -> RuntimeExecRequest:
    return RuntimeExecRequest(command=["/bin/echo", "ok"])


# runtime / manager selection
class TestRuntimeSelection:

    @pytest.mark.parametrize(
        "value,expected",
        [("lite", "lite"), ("", "process"), (None, "process"),
         ("bwrap", "process"), ("conch", "conch")],
    )
    def test_normalize_sandbox_runtime(self, value, expected):
        assert normalize_sandbox_runtime(value) == expected

    @pytest.mark.asyncio
    async def test_manager_selects_lite_from_effective_policy(self):
        from tempfile import mkdtemp

        with TemporaryDirectory() as td:
            mgr = SandboxManager(
                policy_path=_policy_file(Path(td), runtime="lite"),
                state_dir=Path(mkdtemp()),
            )
            ref = await mgr.create_sandbox(SandboxSpec(sandbox_id="lite0001"))
            assert ref.runtime == "lite"
            assert ref.pid is None
            adapter = mgr._runtime_for(ref)  # noqa
            assert isinstance(adapter, LiteRuntime)
            # explicit request overrides baseline
            ref2 = await mgr.create_sandbox(
                SandboxSpec(sandbox_id="proc0001", sandbox_runtime="bwrap")
            )
            assert ref2.runtime == "process"
            # stop is allowed on lite (unlike conch)
            await mgr.stop_sandbox("lite0001")

    @pytest.mark.asyncio
    async def test_manager_defaults_to_process_without_runtime_field(self):
        from tempfile import mkdtemp

        with TemporaryDirectory() as td:
            mgr = SandboxManager(
                policy_path=_policy_file(Path(td)), state_dir=Path(mkdtemp())
            )
            ref = await mgr.create_sandbox(SandboxSpec(sandbox_id="proc0002"))
            assert ref.runtime == "process"


# create / stop / cleanup / pending retry
class TestLifecycle:

    @pytest.mark.asyncio
    async def test_create_exec_stop_cleanup(self):
        dep = _deployment()
        fake = FakeEngine(dep)
        rt = LiteRuntime(dep, engine=fake)
        with TemporaryDirectory() as td:
            pf = _policy_file(Path(td))
            assert await rt.create("sb1", pf) is None
            assert await rt.is_running("sb1") is True

            r = await rt.exec("sb1", RuntimeExecRequest(command=["echo", "hi"]))
            assert (r.exit_code, r.stdout) == (0, "echo hi")
            assert len(fake.calls) == 1
            st = rt._states["sb1"]  # noqa
            assert st.inflight == 0 and not st.active

            await rt.stop("sb1")
            assert await rt.is_running("sb1") is False
            with pytest.raises(SandboxNotFoundError):
                await rt.exec("sb1", RuntimeExecRequest(command=["echo"]))

            await rt.create("sb2", pf)
            await rt.cleanup("sb2")
            assert "sb2" not in rt._policies and "sb2" not in rt._states  # noqa

    @pytest.mark.asyncio
    async def test_cancel_reaches_engine_event(self):
        started = asyncio.Event()

        async def slow_script(policy, command, cancel):
            assert cancel is not None
            started.set()
            await cancel.wait()
            return RunResult("r", "cancelled")

        dep = _deployment()
        rt = LiteRuntime(dep, engine=FakeEngine(dep, script=slow_script))
        with TemporaryDirectory() as td:
            await rt.create("sb1", _policy_file(Path(td)))
            task = asyncio.create_task(
                rt.exec("sb1", RuntimeExecRequest(command=["sleep", "100"]))
            )
            await started.wait()
            await rt.stop("sb1")
            with pytest.raises(SandboxStateError):
                await task

    @pytest.mark.asyncio
    async def test_background_contract(self):
        dep = _deployment()
        rt = LiteRuntime(dep, engine=FakeEngine(dep))
        with pytest.raises(NotImplementedError, match="background"):
            await rt.exec_background("x", RuntimeBackgroundExecRequest(command=["x"], job_id="j"))
        assert await rt.list_background_jobs("x") == []
        with pytest.raises(SandboxNotFoundError):
            await rt.get_background_job("x", "j")
        with pytest.raises(SandboxNotFoundError):
            await rt.kill_background_job("x", "j")

    @pytest.mark.asyncio
    async def test_p1_stop_keeps_state_for_reclamation(self, monkeypatch):
        monkeypatch.setattr("jiuwenbox.server.runtime.lite.CLEANUP_WAIT_SECONDS", 0.05)
        started, release = asyncio.Event(), asyncio.Event()

        async def stuck_run(policy, command, cancel):
            started.set()
            await release.wait()  # deliberately ignores cancel: run not reclaimed yet
            return RunResult("r", "cancelled")

        dep = rv_dep()
        rt = LiteRuntime(dep, engine=RvFakeEngine(dep, script=stuck_run))
        with TemporaryDirectory() as td:
            pf = rv_policy_file(Path(td))
            await rt.create("s1", pf)
            task = asyncio.create_task(
                rt.exec("s1", RuntimeExecRequest(command=["sleep", "100"]))
            )
            await started.wait()

            await rt.stop("s1")
            state = rt._states["s1"]  # must still be present  # noqa
            assert state.closing is True
            assert state.inflight == 1
            assert await rt.is_running("s1") is False

            with pytest.raises(SandboxStateError, match="in-flight"):
                await rt.create("s1", pf)  # stopped but not yet reclaimed

            with pytest.raises(SandboxStateError, match="unconfirmed"):
                await rt.cleanup("s1")
            assert _workspace_of("s1") in rt._pending  # noqa
            assert "s1" in rt._states  # kept, not silently dropped  # noqa

            with pytest.raises(SandboxStateError, match="unconfirmed cleanup"):
                await rt.create("s1", pf)  # no new generation over a live run

            release.set()
            with pytest.raises(SandboxStateError):
                await task

    @pytest.mark.asyncio
    async def test_p1_cleanup_error_closes_intake(self):
        async def failed_reclaim(policy, command, cancel):
            return RunResult("r", "cleanup_error", initial_status="exited")

        dep = rv_dep()
        fake = RvFakeEngine(dep, script=failed_reclaim)
        rt = LiteRuntime(dep, engine=fake)
        with TemporaryDirectory() as td:
            await rt.create("s2", rv_policy_file(Path(td)))
            with pytest.raises(SandboxStateError, match="cleanup"):
                await rt.exec("s2", RuntimeExecRequest(command=["echo", "x"]))

            assert await rt.is_running("s2") is False
            assert _workspace_of("s2") in rt._pending  # noqa
            assert len(fake.calls) == 1
            with pytest.raises(SandboxNotFoundError):
                await rt.exec("s2", RuntimeExecRequest(command=["echo", "y"]))
            assert len(fake.calls) == 1  # second command never reached the engine

    @pytest.mark.asyncio
    async def test_p5_stop_drains_then_create_succeeds(self, monkeypatch):
        import jiuwenbox.server.runtime.lite as lite_mod
        monkeypatch.setattr(lite_mod, "CLEANUP_WAIT_SECONDS", 2.0)
        dep = cx_dep()
        started = asyncio.Event()

        async def long_run(policy, command, cancel):
            started.set()
            await cancel.wait()
            await asyncio.sleep(0.02)  # simulate engine reclamation delay
            return RunResult("r", "exited", exit_code=0)

        rt = LiteRuntime(dep, engine=CxFakeEngine(dep, script=long_run))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td))
            await rt.create("s1", pf)
            task = asyncio.create_task(
                rt.exec("s1", RuntimeExecRequest(command=["sleep", "10"]))
            )
            await started.wait()
            await rt.stop("s1")
            assert rt._states["s1"].inflight == 0, "stop must drain before returning"  # noqa
            await rt.create("s1", pf)  # must NOT raise in-flight error
            await task

    @pytest.mark.asyncio
    async def test_p2_cleanup_clears_pending_and_allows_retry(self):
        dep = cl_dep(backing_root="/tmp/lite-p2")
        started, release = asyncio.Event(), asyncio.Event()
        calls = {"n": 0}

        async def script(policy, command, cancel):
            calls["n"] += 1
            if calls["n"] == 1:
                started.set()
                await release.wait()
            return RunResult("r", "exited", exit_code=0)

        rt = LiteRuntime(dep, engine=ClFakeEngine(script))
        with TemporaryDirectory() as td:
            pf = cl_pf(Path(td))
            await rt.create("s1", pf)
            task = asyncio.create_task(rt.exec("s1", RuntimeExecRequest(command=["sleep", "1"])))
            await started.wait()
            # Stop times out with an in-flight run -> pending recorded, create blocked.
            with patch("jiuwenbox.server.runtime.lite.CLEANUP_WAIT_SECONDS", 0.05):
                await rt.stop("s1", timeout=0.05)
                with pytest.raises(SandboxStateError, match="unconfirmed"):
                    await rt.cleanup("s1")
            with pytest.raises(SandboxStateError, match="unconfirmed cleanup"):
                await rt.create("s1", pf)
            # Run finishes; cleanup now drains and must clear the marker.
            release.set()
            await task
            await rt.cleanup("s1")
            # create() must now succeed — the "retry after reclaimed" promise.
            await rt.create("s1", pf)
            assert await rt.is_running("s1") is True


# run status to exec result mapping
class TestResultCollapse:

    @pytest.mark.parametrize(
        "result,exc",
        [
            (RunResult("r", "timed_out"), TimeoutError),
            (RunResult("r", "cancelled"), SandboxStateError),
            (RunResult("r", "resource_limit", limit_reason="oom"), SandboxStateError),
            (RunResult("r", "cleanup_error", initial_status="exited"), SandboxStateError),
            (RunResult("r", "setup_error", error_stage="bwrap", error_code="E"), SandboxStateError),
        ],
    )
    def test_status_collapse_to_exception(self, result, exc):
        with pytest.raises(exc):
            to_exec_result(result)

    @staticmethod
    def test_status_collapse_success_and_signal():
        ok = to_exec_result(RunResult("r", "exited", exit_code=3, stdout=b"x"))
        assert (ok.exit_code, ok.stdout) == (3, "x")
        sig = to_exec_result(RunResult("r", "signalled", term_signal=9))
        assert sig.exit_code == -9


# network / mount / cgroup / environment preflight
class TestPolicyGuards:

    @pytest.mark.asyncio
    async def test_path_light_validation(self):
        dep = _deployment()
        rt = LiteRuntime(dep, engine=FakeEngine(dep))
        with TemporaryDirectory() as td:
            await rt.create("sb3", _policy_file(Path(td)))
            for bad in ("relative/path", "/a/../b", "/not-mounted/x"):
                with pytest.raises(PolicyValidationError):
                    await rt.read_file("sb3", bad)

    @pytest.mark.asyncio
    async def test_missing_bwrap_rejected(self):
        dep = _deployment(bwrap="")
        rt = LiteRuntime(dep, engine=FakeEngine(dep))
        with TemporaryDirectory() as td:
            with pytest.raises(PolicyValidationError, match="bubblewrap"):
                await rt.create("sb4", _policy_file(Path(td), limits=True))

    @staticmethod
    def test_default_backing_root_is_scoped_by_instance_home(tmp_path, monkeypatch):
        from jiuwenbox.server.runtime import lite

        monkeypatch.delenv("JIUWENBOX_LITE_BACKING_ROOT", raising=False)
        monkeypatch.setattr(lite.tempfile, "gettempdir", lambda: str(tmp_path))
        home_a = tmp_path / "instance-a"
        home_b = tmp_path / "instance-b"
        monkeypatch.setattr(lite, "JIUWENBOX_HOME", home_a)
        root_a = _default_backing_root()
        assert root_a == _default_backing_root()
        assert _workspace_of("shared") == f"{root_a}/workspaces/shared"
        monkeypatch.setattr(lite, "JIUWENBOX_HOME", home_b)
        root_b = _default_backing_root()
        assert root_a != root_b
        assert _workspace_of("shared") == f"{root_b}/workspaces/shared"
        assert _sandbox_backing_root("shared") == f"{root_b}/sandboxes/shared"
        assert _workspace_of("shared") != f"{root_a}/workspaces/shared"

        explicit = tmp_path / "explicit-root"
        monkeypatch.setenv("JIUWENBOX_LITE_BACKING_ROOT", str(explicit))
        assert _workspace_of("shared") == f"{explicit}/workspaces/shared"

    @staticmethod
    def test_default_backing_root_uses_group_root_for_launcher_workers(tmp_path, monkeypatch):
        from jiuwenbox.server.launcher import build_worker_env
        from jiuwenbox.server.runtime import lite

        monkeypatch.delenv("JIUWENBOX_LITE_BACKING_ROOT", raising=False)
        monkeypatch.setattr(lite.tempfile, "gettempdir", lambda: str(tmp_path))
        group_home = tmp_path / "group-home"
        env0 = build_worker_env(0, 2, 9000, {"JIUWENBOX_HOME": str(group_home)})
        env1 = build_worker_env(1, 2, 9000, {"JIUWENBOX_HOME": str(group_home)})
        monkeypatch.setattr(lite, "JIUWENBOX_HOME", Path(env0["JIUWENBOX_HOME"]))
        root0 = _default_backing_root()
        monkeypatch.setattr(lite, "JIUWENBOX_HOME", Path(env1["JIUWENBOX_HOME"]))
        root1 = _default_backing_root()
        assert root0 == root1
        assert root0 != str(group_home)

        monkeypatch.setattr(lite, "JIUWENBOX_HOME", tmp_path / "other-instance")
        assert _default_backing_root() != root0

    @staticmethod
    def test_default_backing_root_keeps_legacy_tree_and_falls_back_per_sandbox(tmp_path, monkeypatch):
        from jiuwenbox.server.launcher import build_worker_env
        from jiuwenbox.server.runtime import lite

        monkeypatch.delenv("JIUWENBOX_LITE_BACKING_ROOT", raising=False)
        monkeypatch.setattr(lite.tempfile, "gettempdir", lambda: str(tmp_path))
        uid = os.getuid() if hasattr(os, "getuid") else 0
        legacy = tmp_path / f"jiuwenbox-lite-runs-{uid}"
        project = legacy / "workspaces" / "existing" / "project.txt"
        project.parent.mkdir(parents=True)
        project.write_text("keep", encoding="utf-8")
        (legacy / "sandboxes" / "existing").mkdir(parents=True)

        group_home = tmp_path / "group-home"
        env0 = build_worker_env(0, 2, 9000, {"JIUWENBOX_HOME": str(group_home)})
        env1 = build_worker_env(1, 2, 9000, {"JIUWENBOX_HOME": str(group_home)})
        for env in (env0, env1):
            monkeypatch.setattr(lite, "JIUWENBOX_HOME", Path(env["JIUWENBOX_HOME"]))
            root = _default_backing_root()
            assert root != str(legacy)
            assert legacy.is_dir()
            assert _workspace_of("existing") == str(legacy / "workspaces" / "existing")
            assert Path(_workspace_of("existing"), "project.txt").read_text(encoding="utf-8") == "keep"
            assert _sandbox_backing_root("existing") == str(legacy / "sandboxes" / "existing")
            assert _workspace_of("fresh") == f"{root}/workspaces/fresh"

        # Another instance sharing the same uid must not lose access to legacy
        # sandboxes either, and its new sandboxes stay under its own root.
        monkeypatch.setattr(lite, "JIUWENBOX_HOME", tmp_path / "other-instance")
        other_root = _default_backing_root()
        assert other_root != root
        assert _workspace_of("existing") == str(legacy / "workspaces" / "existing")
        assert _workspace_of("fresh") == f"{other_root}/workspaces/fresh"

        # An entry already present under the scoped root wins over legacy data.
        scoped_workspace = Path(other_root) / "workspaces" / "existing"
        scoped_workspace.mkdir(parents=True)
        assert _workspace_of("existing") == str(scoped_workspace)
        assert project.is_file()

        # Explicit roots bypass the legacy fallback entirely.
        explicit = tmp_path / "explicit-root"
        monkeypatch.setenv("JIUWENBOX_LITE_BACKING_ROOT", str(explicit))
        assert _workspace_of("existing") == f"{explicit}/workspaces/existing"

    @staticmethod
    def test_p1_backing_root_isolated_per_sandbox():
        dep = cx_dep(backing_root="/tmp/lite-cdx")
        assert _sandbox_backing_root("s1", dep) != _sandbox_backing_root("s2", dep)
        assert _sandbox_backing_root("s1", dep).endswith("/sandboxes/s1")

    @pytest.mark.asyncio
    async def test_p1_distinct_engines_without_injection(self):
        dep = cx_dep(backing_root="/tmp/lite-cdx-eng")
        rt = LiteRuntime(dep)
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td))
            await rt.create("s1", pf)
            await rt.create("s2", pf)
        e1, e2 = rt._engine_for("s1"), rt._engine_for("s2")  # noqa
        assert e1 is not e2
        assert e1._deployment["backing_root"] != e2._deployment["backing_root"]  # noqa

    @staticmethod
    def test_p2_blocked_rules_win_over_allowed():
        """E06: blocked IPs/CIDRs take precedence over allow under default_deny."""
        spec = SecurityPolicy.model_validate({
            **cx_BASE,
            "network": {"mode": "isolated", "egress": {
                "default": "deny",
                "allowed_domains": ["ok.example.com"],
                "blocked_domains": ["bad.example.com"],
                "allowed_ips": [f"{_IP_A}.1/32", f"{_IP_A}.2/32"],  # noqa
                "blocked_ips": [f"{_IP_A}.2/32"],  # noqa
                "allowed_ports": [443, 80],
                "blocked_ports": [80],
            }},
        })
        rules = _egress_rules_from_policy(spec)
        assert rules.default_deny is True
        assert rules.allow_dns is True
        assert 80 in rules.blocked_ports
        assert 443 not in rules.blocked_ports
        # build_network_rules subtracts blocked_ips from allowed_ips.
        assert f"{_IP_A}.1/32" in rules.allowed_ips  # noqa
        assert f"{_IP_A}.2/32" not in rules.allowed_ips  # noqa
        # allowed_ports are carried verbatim (no 80/443 injection, no subtraction).
        assert set(rules.allowed_ports) == {443, 80}

    @staticmethod
    def test_p2_all_ports_blocked_still_compiles():
        """Preserve both port lists when blocked ports cover every allowed port."""
        spec = SecurityPolicy.model_validate({
            **cx_BASE,
            "network": {"mode": "isolated", "egress": {
                "default": "deny",
                "allowed_domains": ["ok.example.com"],
                "allowed_ports": [443],
                "blocked_ports": [443],
            }},
        })
        rules = _egress_rules_from_policy(spec)
        # Both lists are preserved; no truncation, no default injection.
        assert rules.allowed_ports == (443,)
        assert rules.blocked_ports == (443,)

    @pytest.mark.asyncio
    async def test_p3_landlock_hard_requirement_rejected(self):
        dep = cx_dep()
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), landlock={"compatibility": "hard_requirement"})
            with pytest.raises(PolicyValidationError, match="hard_requirement"):
                await rt.create("s1", pf)

    @pytest.mark.asyncio
    async def test_p3_best_effort_still_accepted(self):
        dep = cx_dep()
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), landlock={"compatibility": "best_effort"})
            await rt.create("s1", pf)

    @pytest.mark.asyncio
    async def test_p4_cgroup_limits_need_backend(self):
        dep = cx_dep()
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), cgroup={"memory_max": "512M"})
            with patch("jiuwenbox.supervisor.cgroup.detect_backend", return_value=None):
                with pytest.raises(PolicyValidationError, match="cgroup backend"):
                    await rt.create("s1", pf)

    @pytest.mark.asyncio
    async def test_p4_empty_cgroup_skips_backend_check(self):
        dep = cx_dep()
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td))
            with patch("jiuwenbox.supervisor.cgroup.detect_backend", return_value=None):
                await rt.create("s1", pf)

    @pytest.mark.parametrize("egress", [
        {"default": "deny", "allowed_domains": ["*.example.com"]},
        {"default": "deny", "allowed_domains": ["svc"]},
        {"default": "deny", "allowed_ips": [f"{_IP_A}.1/32"]},  # noqa
        {"default": "deny", "allowed_ips": [f"{_IP_B}.0/24"]},  # noqa
    ])
    def test_p1_egress_rules_compile_without_endpoint_expansion(self, egress):
        """Compile a rules snapshot for domains and CIDRs without endpoint expansion."""
        spec = SecurityPolicy.model_validate({
            **cl_BASE, "network": {"mode": "isolated", "egress": egress}
        })
        rules = _egress_rules_from_policy(spec)
        # The snapshot is always produced; no endpoint expansion or truncation.
        assert isinstance(rules.default_deny, bool)
        policy = to_sandbox_policy(spec, "s1", None, cl_dep(backing_root="/tmp/lite-p1"))
        root = str(Path(__file__).resolve().parents[0])
        # compile_plan accepts the rules snapshot — no endpoint rejection.
        plan = compile_plan(policy, snapshot_deployment(cl_dep(), root))
        assert plan.rules_json
        assert plan.endpoints == ()

    @staticmethod
    def test_p1_public_egress_accepted():
        spec = SecurityPolicy.model_validate({
            **cl_BASE, "network": {"mode": "isolated", "egress": {
                "allowed_domains": ["api.example.com"], "allowed_ips": [f"{_IP_PUBLIC}.8/32"]  # noqa
            }}
        })
        policy = to_sandbox_policy(spec, "s1", None, cl_dep(backing_root="/tmp/lite-p1-ok"))
        check_deployment(policy, cl_dep(backing_root="/tmp/lite-p1-ok"))

    @staticmethod
    def test_p3_missing_bwrap_rejected():
        policy = to_sandbox_policy(
            SecurityPolicy.model_validate(dict(cl_BASE)), "s1", None, cl_dep(backing_root="/tmp/lite-p3c")
        )
        with pytest.raises(PolicyValidationError, match="does not exist"):
            check_deployment(policy, cl_dep(bwrap="/nonexistent/bwrap", backing_root="/tmp/lite-p3c"))

    @staticmethod
    def test_p3_forbidden_env_rejected():
        spec = SecurityPolicy.model_validate({**cl_BASE, "environment": {"JIUWENBOX_API_TOKEN": "x"}})
        policy = to_sandbox_policy(spec, "s1", None, cl_dep(backing_root="/tmp/lite-p3env"))
        with pytest.raises(PolicyValidationError, match="invalid environment"):
            check_deployment(policy, cl_dep(backing_root="/tmp/lite-p3env"))

    @staticmethod
    def test_p3_rule_budget_rejects_excess():
        """E18: exceeding the rule entry budget is rejected without truncation.

        Uses valid IPv4 /32 entries so the IP format check passes and the
        budget check (4096 entries) is the actual rejection reason.
        """
        from jiuwenbox.enclio._policy import EgressRules, _validate_egress_rules

        def _ip(i: int) -> str:
            # Spread across 10.x.y.z so every entry is a distinct valid /32.
            return f"10.{i // 65536 % 256}.{i // 256 % 256}.{i % 256}"

        # Over the 4096 entry budget — all valid IPs, so the budget check fires.
        many = tuple(_ip(i) for i in range(4097))
        with pytest.raises(ValueError, match="invalid_network_rules"):
            _validate_egress_rules(EgressRules(allowed_ips=many))
        # Exactly at the budget is fine.
        exactly = tuple(_ip(i) for i in range(4096))
        _validate_egress_rules(EgressRules(allowed_ips=exactly))
        # Port 0 and 65536 are rejected.
        for bad in (0, 65536):
            with pytest.raises(ValueError, match="invalid_network_rules"):
                _validate_egress_rules(EgressRules(allowed_ports=(bad,)))

    @staticmethod
    def test_p3_empty_allow_list_creates():
        """E05: default_deny with an empty allow-list creates successfully."""
        spec = SecurityPolicy.model_validate({
            **cl_BASE, "network": {"mode": "isolated", "egress": {"default": "deny"}},
        })
        policy = to_sandbox_policy(spec, "s1", None, cl_dep(backing_root="/tmp/lite-e05"))
        rules = policy.network.rules
        assert rules is not None
        assert rules.default_deny is True
        assert rules.allow_dns is False
        assert rules.allowed_ips == ()
        root = str(Path(__file__).resolve().parents[0])
        plan = compile_plan(policy, snapshot_deployment(cl_dep(), root))
        assert plan.rules_json
        assert plan.endpoints == ()

    @staticmethod
    def test_e08_wildcard_domain_resolves_base_only(monkeypatch):
        """E08: '*.example.test' resolves the base domain only.

        The base resolves to A; a subdomain resolves to B. Only A is
        added to allowed_ips — B (from the subdomain) is never queried.
        """
        import jiuwenbox.supervisor.network as netmod

        # Clear the module-level DNS cache so prior tests don't interfere.
        netmod._domain_ip_cache.clear()
        calls: list[str] = []

        def fake_getaddrinfo(host, port, *args, **kwargs):
            calls.append(host)
            if host == "example.test":
                return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]
            return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_B, port))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        spec = SecurityPolicy.model_validate({
            **cl_BASE, "network": {"mode": "isolated", "egress": {
                "default": "deny",
                "allowed_domains": ["*.example.test"],
                "allowed_ports": [8443],
            }},
        })
        rules = _egress_rules_from_policy(spec)
        assert _DNS_IPV4_A in rules.allowed_ips
        assert _DNS_IPV4_B not in rules.allowed_ips
        # Only the base domain was resolved, never the subdomain.
        assert all(c == "example.test" for c in calls)

    @staticmethod
    def test_e14_policy_dns_failure_skips_and_warns(monkeypatch):
        """E14: failing domains are logged and skipped; others still apply.

        Under default:allow, a failing blocked_domain, a succeeding
        blocked_domain, and an explicit CIDR all coexist. Under
        default:deny, a failing allowed_domain produces no allowed IPs.
        """
        import jiuwenbox.supervisor.network as netmod

        netmod._domain_ip_cache.clear()
        warnings: list[str] = []

        class _CaptureHandler(logging.Handler):
            def emit(self, record):
                if record.levelno == logging.WARNING:
                    warnings.append(record.getMessage())

        handler = _CaptureHandler()
        netmod.logger.addHandler(handler)
        try:
            def fake_getaddrinfo(host, port, *args, **kwargs):
                if host != "ok.example.test":
                    raise socket.gaierror(socket.EAI_NONAME, "NXDOMAIN")
                return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]

            monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

            # default:allow — blocked_domains are always resolved.
            spec_allow = SecurityPolicy.model_validate({
                **cl_BASE, "network": {"mode": "isolated", "egress": {
                    "default": "allow",
                    "blocked_domains": ["fail.example.test", "ok.example.test"],
                    "blocked_ips": [_PRIVATE_NETWORK],
                }},
            })
            rules_allow = _egress_rules_from_policy(spec_allow)
            assert rules_allow.default_deny is False
            # ok.example.test resolved to 1.1.1.1; fail.example.test skipped.
            assert _DNS_IPV4_A in rules_allow.blocked_ips
            assert _PRIVATE_NETWORK in rules_allow.blocked_ips
            # allowed_ips empty under default:allow.
            assert rules_allow.allowed_ips == ()
            # Warning logged for the failing domain.
            assert any("fail.example.test" in w for w in warnings)

            # default:deny — allowed_domains resolved; failing one skipped.
            warnings.clear()
            netmod._domain_ip_cache.clear()
            spec_deny = SecurityPolicy.model_validate({
                **cl_BASE, "network": {"mode": "isolated", "egress": {
                    "default": "deny",
                    "allowed_domains": ["fail.example.test", "ok.example.test"],
                    "allowed_ports": [8443],
                }},
            })
            rules_deny = _egress_rules_from_policy(spec_deny)
            assert rules_deny.default_deny is True
            # Only ok.example.test (1.1.1.1) is in allowed_ips.
            assert _DNS_IPV4_A in rules_deny.allowed_ips
            assert len(rules_deny.allowed_ips) == 1
            assert any("fail.example.test" in w for w in warnings)
        finally:
            netmod.logger.removeHandler(handler)

    @staticmethod
    def test_resolution_session_cancellation_prevents_cache(monkeypatch):
        """P1 #1: a cancelled session must not publish late DNS results.

        Simulate a slow getaddrinfo: the first call blocks until the session
        is cancelled, then returns a result. The result must NOT appear in
        the shared _domain_ip_cache because the session was cancelled.
        """
        import jiuwenbox.supervisor.network as netmod
        from jiuwenbox.supervisor.network import ResolutionSession

        netmod._domain_ip_cache.clear()
        slow_event = threading.Event()

        def slow_getaddrinfo(host, port, *args, **kwargs):
            # Block so the caller can cancel the session while we wait.
            slow_event.wait(timeout=5)
            return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]

        monkeypatch.setattr(socket, "getaddrinfo", slow_getaddrinfo)

        session = ResolutionSession(timeout=30.0)

        def resolve():
            return netmod._resolve_one_domain("slow.example.test", session)

        thread = threading.Thread(target=resolve, daemon=True)
        thread.start()

        # Cancel the session while the background resolution is blocked.
        session.cancelled = True
        slow_event.set()
        thread.join(timeout=5)

        # The late DNS result must NOT be in the cache.
        assert "slow.example.test" not in netmod._domain_ip_cache

    @staticmethod
    def test_resolution_session_expiry_skips_remaining(monkeypatch):
        """P1 #1: an expired session skips remaining domains and does not cache."""
        import jiuwenbox.supervisor.network as netmod
        from jiuwenbox.supervisor.network import ResolutionSession

        netmod._domain_ip_cache.clear()
        call_count = [0]

        def fake_getaddrinfo(host, port, *args, **kwargs):
            call_count[0] += 1
            return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

        session = ResolutionSession(timeout=0.0)  # immediately expired
        # The first domain should be skipped (session already expired).
        ips = netmod.resolve_domains(["a.example.test", "b.example.test"], session)
        assert ips == []
        assert call_count[0] == 0
        # Nothing cached.
        assert "a.example.test" not in netmod._domain_ip_cache

    @staticmethod
    def test_blocked_domain_timeout_rejects_partial_rules_and_keeps_completed_dns(monkeypatch):
        """Reject partial block rules and reuse the results completed within budget."""
        import jiuwenbox.supervisor.network as netmod

        cache = {}
        monkeypatch.setattr(netmod, "_domain_ip_cache", cache)
        domains = [f"target-{index}.example.test" for index in range(10)]
        answers = {
            domain: str(IPv4Address(int(IPv4Address(_DNS_IPV4_A)) + index))
            for index, domain in enumerate(domains)
        }
        policy = SecurityPolicy.model_validate({
            "network": {"mode": "isolated", "egress": {
                "default": "allow",
                "blocked_domains": domains,
            }},
        }).network.egress
        session = netmod.ResolutionSession()
        calls = []

        def fake_getaddrinfo(host, port, *args, **kwargs):
            calls.append(host)
            if len(calls) == 7:
                session.started -= session.timeout + 1
            return [(socket.AF_INET, 1, 6, "", (answers[host], port))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        with pytest.raises(TimeoutError, match="exceeded its budget"):
            netmod.build_network_rules(policy, session)

        assert calls == domains[:7]
        assert cache == {domain: (answers[domain],) for domain in domains[:6]}

        calls.clear()
        rules = netmod.build_network_rules(policy, netmod.ResolutionSession())
        assert calls == domains[6:]
        assert rules.blocked_ips == list(answers.values())

    @pytest.mark.asyncio
    async def test_create_runs_dns_off_event_loop(self, monkeypatch):
        """Allow other coroutines to run while policy DNS is blocked."""
        import jiuwenbox.supervisor.network as netmod

        netmod._domain_ip_cache.clear()
        dns_started = threading.Event()
        dns_block = threading.Event()

        def slow_getaddrinfo(host, port, *args, **kwargs):
            dns_started.set()
            dns_block.wait(timeout=5)
            return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]

        monkeypatch.setattr(socket, "getaddrinfo", slow_getaddrinfo)

        dep = cl_dep(backing_root="/tmp/lite-dns-offloop")
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), network={
                "mode": "isolated", "egress": {
                    "default": "deny",
                    "allowed_domains": ["slow.example.test"],
                    "allowed_ports": [8443],
                },
            })
            # Start create() — it will block on DNS in a background thread.
            create_task = asyncio.create_task(rt.create("s1", pf))

            # Wait for DNS to start, then verify another coroutine runs.
            await asyncio.wait_for(asyncio.to_thread(dns_started.wait, 5), timeout=10)
            other_ran = asyncio.Event()

            async def _marker():
                # Yield control once; if the event loop is blocked by DNS
                # (synchronous getaddrinfo), this coroutine never runs.
                await asyncio.sleep(0)
                other_ran.set()

            asyncio.create_task(_marker())
            await asyncio.wait_for(other_ran.wait(), timeout=2)
            assert other_ran.is_set(), "another coroutine should have run while DNS was blocked"

            # Release DNS and let create finish.
            dns_block.set()
            await asyncio.wait_for(create_task, timeout=10)

        netmod._domain_ip_cache.clear()

    @pytest.mark.asyncio
    async def test_create_timeout_rejects_partial_rules(self, monkeypatch):
        """Fail creation without publishing a partial snapshot when DNS times out."""
        import jiuwenbox.supervisor.network as netmod
        import jiuwenbox.server.runtime.lite as litemod

        netmod._domain_ip_cache.clear()
        call_count = [0]

        def slow_getaddrinfo(host, port, *args, **kwargs):
            call_count[0] += 1
            # Sleep longer than the session timeout so the session expires.
            time.sleep(0.3)
            return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]

        monkeypatch.setattr(socket, "getaddrinfo", slow_getaddrinfo)
        # Shorten the DNS budget so the session expires during resolution.
        monkeypatch.setattr(litemod, "DNS_RESOLUTION_BUDGET", 0.1)

        dep = cl_dep(backing_root="/tmp/lite-dns-timeout")
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), network={
                "mode": "isolated", "egress": {
                    "default": "deny",
                    "allowed_domains": ["slow.example.test"],
                    "allowed_ports": [8443],
                },
            })
            with pytest.raises(PolicyValidationError, match="budget"):
                await rt.create("s1", pf)
            # No policy was published.
            assert "s1" not in rt._policies
            # The stale generation was rolled back to the previous state
            # (None here, since there was no prior generation).
            assert "s1" not in rt._states

        netmod._domain_ip_cache.clear()

    @pytest.mark.asyncio
    async def test_stale_create_does_not_overwrite_new_generation(self, monkeypatch):
        """Keep the new generation's policy when the superseded DNS request returns."""
        import jiuwenbox.supervisor.network as netmod

        netmod._domain_ip_cache.clear()
        dns_block = threading.Event()
        dns_started = threading.Event()

        def slow_getaddrinfo(host, port, *args, **kwargs):
            dns_started.set()
            dns_block.wait(timeout=10)
            return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]

        monkeypatch.setattr(socket, "getaddrinfo", slow_getaddrinfo)

        dep = cl_dep(backing_root="/tmp/lite-gen-guard")
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), network={
                "mode": "isolated", "egress": {
                    "default": "deny",
                    "allowed_domains": ["slow.example.test"],
                    "allowed_ports": [8443],
                },
            })
            # Start the first create — it will block on DNS.
            create1 = asyncio.create_task(rt.create("s1", pf))
            await asyncio.wait_for(asyncio.to_thread(dns_started.wait, 5), timeout=10)

            # While DNS is blocked, stop+cleanup the sandbox.
            await rt.stop("s1")
            await rt.cleanup("s1")
            assert "s1" not in rt._states

            # Re-create with a fast policy (no DNS needed).
            pf2 = cx_pf(Path(td), network={
                "mode": "isolated", "egress": {
                    "default": "deny",
                    "allowed_ips": [str(ip_network(_DNS_IPV4_A))],
                    "allowed_ports": [8443],
                },
            })
            await rt.create("s1", pf2)
            new_policy = rt._policies.get("s1")
            assert new_policy is not None, "new generation policy should be published"

            # Release the stale DNS.
            dns_block.set()
            # The stale create must raise, not overwrite.
            with pytest.raises(SandboxStateError, match="stopped or replaced"):
                await asyncio.wait_for(create1, timeout=10)

            # The new generation's policy is still intact.
            assert rt._policies["s1"] is new_policy

        netmod._domain_ip_cache.clear()

    @pytest.mark.asyncio
    async def test_create_dns_budget_returns_within_timeout(self, monkeypatch):
        """Return the timeout to the caller while the resolver thread is still blocked."""
        import jiuwenbox.supervisor.network as netmod
        import jiuwenbox.server.runtime.lite as litemod

        netmod._domain_ip_cache.clear()
        dns_started = threading.Event()
        dns_released = threading.Event()

        def blocking_getaddrinfo(host, port, *args, **kwargs):
            dns_started.set()
            # Block indefinitely until the test releases us. The caller's
            # wait_for must time out and raise before this returns.
            dns_released.wait(timeout=30)
            return [(socket.AF_INET, 1, 6, "", (_DNS_IPV4_A, port))]

        monkeypatch.setattr(socket, "getaddrinfo", blocking_getaddrinfo)
        # Short budget so the test is fast.
        monkeypatch.setattr(litemod, "DNS_RESOLUTION_BUDGET", 0.2)

        dep = cl_dep(backing_root="/tmp/lite-dns-hang")
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), network={
                "mode": "isolated", "egress": {
                    "default": "deny",
                    "allowed_domains": ["hang.example.test"],
                    "allowed_ports": [8443],
                },
            })
            # create() must return within a small multiple of the budget,
            # even though getaddrinfo is still blocked.
            start = time.monotonic()
            with pytest.raises(PolicyValidationError, match="budget"):
                await asyncio.wait_for(rt.create("s1", pf), timeout=5)
            elapsed = time.monotonic() - start
            # The caller returned near the budget, not near the 5s wait_for
            # timeout. Allow generous slack for CI scheduling.
            assert elapsed < 2.0, \
                f"create() took {elapsed:.1f}s — budget enforcement did not " \
                f"unblock the caller within the budget"
            # No policy was published.
            assert "s1" not in rt._policies
            # The stale generation was rolled back.
            assert "s1" not in rt._states

            # Release the background DNS thread so it can exit.
            dns_released.set()
            # Wait for it to actually finish so it doesn't leak into other tests.
            await asyncio.to_thread(dns_started.wait, 5)  # already set

        netmod._domain_ip_cache.clear()

    @pytest.mark.asyncio
    async def test_write_then_read_roundtrip_via_engine(self):
        """File ops flow through engine.run with argv + stdin, not host IO."""
        seen = {}

        async def script(policy, command, cancel):
            if "lite-write" in command.argv:
                seen["write_stdin"] = command.stdin
                return RunResult("w", "exited", exit_code=0)
            seen["read_argv"] = command.argv
            return RunResult(
                "r", "exited", exit_code=0,
                stdout=base64.b64encode(b"payload"),
            )

        dep = _deployment()
        rt = LiteRuntime(dep, engine=FakeEngine(dep, script=script))
        with TemporaryDirectory() as td:
            await rt.create("sb1", _policy_file(Path(td)))
            w = await rt.write_file("sb1", "/tmp/a.txt", b"payload")
            assert w.ok is True and seen["write_stdin"] == b"payload"
            r = await rt.read_file("sb1", "/tmp/a.txt")
            assert r.ok is True and r.content == b"payload"
            assert "base64" in " ".join(seen["read_argv"])

    @staticmethod
    def test_p6_managed_dirs_accepted_by_check_path():
        dep = cx_dep(backing_root="/tmp/lite-cdx-path")
        policy = to_sandbox_policy(
            SecurityPolicy.model_validate(cx_BASE), "s1", None, dep,
        )
        _check_path("/home/user/file.txt", policy)  # must not raise
        _check_path("/tmp/x", policy)
        with pytest.raises(PolicyValidationError):
            _check_path("/etc/shadow", policy)

    @pytest.mark.asyncio
    async def test_p6_file_op_reaches_engine_for_managed_dir(self):
        dep = cx_dep()
        seen = []

        async def script(policy, command, cancel):
            seen.append(command.argv)
            return RunResult("r", "exited", exit_code=0)

        rt = LiteRuntime(dep, engine=CxFakeEngine(dep, script=script))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td))
            await rt.create("s1", pf)
            r = await rt.write_file("s1", "/home/user/a.txt", b"x")
            assert r.ok is True
            assert seen, "request never reached the engine"

    @pytest.mark.asyncio
    async def test_p1_wrapped_base64_decodes(self):
        payload = bytes(range(256)) * 2
        encoded = base64.b64encode(payload)
        wrapped = b"\n".join(encoded[i:i + 76] for i in range(0, len(encoded), 76)) + b"\n"

        async def fake_read(policy, command, cancel):
            return RunResult("r", "exited", exit_code=0, stdout=wrapped)

        dep = rv_dep()
        rt = LiteRuntime(dep, engine=RvFakeEngine(dep, script=fake_read))
        with TemporaryDirectory() as td:
            await rt.create("s3", rv_policy_file(Path(td)))
            r = await rt.read_file("s3", "/tmp/a.bin")
            assert r.ok is True, r.error
            assert r.content == payload

    @staticmethod
    def test_p2_read_helper_exit_codes_and_unwrapped_output():
        with TemporaryDirectory() as td:
            target = Path(td) / "a.bin"
            target.write_bytes(b"x" * 100)

            r = subprocess.run(  # noqa
                [BASH, "-c", _READ_FILE_SCRIPT, "lite-read", str(target)],
                capture_output=True,
            )
            assert r.returncode == 0, r.stderr
            assert b"\n" not in r.stdout
            assert base64.b64decode(r.stdout) == b"x" * 100

            missing = subprocess.run(  # noqa
                [BASH, "-c", _READ_FILE_SCRIPT, "lite-read", str(Path(td) / "missing")],
                capture_output=True,
            )
            assert missing.returncode == 44
            assert _map_file_error(ExecResult(exit_code=44)).error == "not_found"

            isdir = subprocess.run(  # noqa
                [BASH, "-c", _READ_FILE_SCRIPT, "lite-read", td], capture_output=True
            )
            assert isdir.returncode == 45

    @staticmethod
    def test_p2_entry_shape_and_max_depth():
        with TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.py").write_text("a")
            (root / "b.txt").write_text("b")
            (root / "nested").mkdir()
            (root / "nested" / "x.py").write_text("x")

            items = rv_run_script(
                _LIST_DIR_SCRIPT, [str(root), "1", "1", "1", "1"]
            )
            names = {i["name"] for i in items}
            assert "x.py" not in names, "max_depth=1 must exclude nested/x.py"
            assert "nested" in names
            assert all("permissions" in i for i in items)

            a = next(i for i in items if i["name"] == "a.py")
            assert "T" in a["modified_time"]  # ISO datetime, not int
            assert a["type"] == ".py"  # extension, not "file"

            assert rv_run_script(_LIST_DIR_SCRIPT, [str(root), "1", "0", "1", "1"]) == []
            flat = rv_run_script(_LIST_DIR_SCRIPT, [str(root), "0", "", "1", "1"])
            assert {i["name"] for i in flat} == {"a.py", "b.txt", "nested"}

    @staticmethod
    def test_p2_search_relative_path_and_files_only():
        with TemporaryDirectory() as td:
            root = Path(td)
            (root / "nested").mkdir()
            (root / "nested" / "x.py").write_text("x")
            (root / "top.py").write_text("t")

            nested = rv_run_script(
                _SEARCH_FILES_SCRIPT,
                [str(root), json.dumps(["nested/*.py"]), json.dumps([])],
            )
            assert [i["name"] for i in nested] == ["x.py"]

            all_py = rv_run_script(
                _SEARCH_FILES_SCRIPT,
                [str(root), json.dumps(["*.py"]), json.dumps([])],
            )
            assert all(not i["is_directory"] for i in all_py)
            assert {"x.py", "top.py"} == {i["name"] for i in all_py}

            excluded = rv_run_script(
                _SEARCH_FILES_SCRIPT,
                [str(root), json.dumps(["*.py"]), json.dumps(["nested/*"])],
            )
            assert {i["name"] for i in excluded} == {"top.py"}

    @staticmethod
    def test_p3_read_helper_emits_size_and_permission_codes():

        with TemporaryDirectory() as td:
            target = Path(td) / "a.bin"
            target.write_bytes(b"x" * 100)
            r = subprocess.run([BASH, "-c", _READ_FILE_SCRIPT, "lite-read", str(target)],  # noqa
                               capture_output=True)
            assert r.returncode == 0, r.stderr
            assert base64.b64decode(b"".join(r.stdout.split())) == b"x" * 100
            missing = subprocess.run([BASH, "-c", _READ_FILE_SCRIPT, "lite-read", str(Path(td) / "no")],  # noqa
                                     capture_output=True)
            assert missing.returncode == 44
            isdir = subprocess.run([BASH, "-c", _READ_FILE_SCRIPT, "lite-read", td],  # noqa
                                   capture_output=True)
            assert isdir.returncode == 45
            # Oversize file -> explicit 46 never reaches base64.
            huge = Path(td) / "huge.bin"
            huge.write_bytes(b"x" * (64 * 1024 * 1024 + 1))
            big = subprocess.run([BASH, "-c", _READ_FILE_SCRIPT, "lite-read", str(huge)],  # noqa
                                 capture_output=True)
            assert big.returncode == 46

    @staticmethod
    def test_p3_exit_code_mapping():
        assert _map_file_error(ExecResult(exit_code=46)).error == "too_large"
        assert _map_file_error(ExecResult(exit_code=13)).error == "permission_denied"
        assert _map_file_error(ExecResult(exit_code=13)).errno == 13

    @staticmethod
    def test_p3_list_dir_type_uses_none_fallback():

        with TemporaryDirectory() as td:
            root = Path(td)
            (root / "plain").write_text("x")
            (root / "named.py").write_text("x")
            (root / "sub").mkdir()
            r = subprocess.run([PYTHON, "-S", "-c", _LIST_DIR_SCRIPT, str(root), "0", "", "1", "1"],  # noqa
                               capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            items = {i["name"]: i for i in json.loads(r.stdout)}
            assert items["plain"]["type"] is None
            assert items["named.py"]["type"] == ".py"
            assert items["sub"]["type"] is None


# network mode pass-through and egress compilation
class TestNetworkMode:

    @staticmethod
    def test_host_mode_passes_through_with_egress():
        """host is authoritative: share the host netns, no proxy control."""
        dep = cx_dep(backing_root="/tmp/lite-host-egress")
        spec = SecurityPolicy.model_validate({
            **cx_BASE,
            "network": {"mode": "host", "egress": {
                "default": "deny",
                "allowed_domains": ["ok.example.com"],
                "allowed_ports": [443],
            }},
        })
        policy = to_sandbox_policy(spec, "s1", None, dep)
        assert policy.network.mode == "host"
        # host mode shares the host netns; egress rules are not compiled to endpoints.
        assert policy.network.endpoints == ()

    @staticmethod
    def test_host_mode_passes_through_without_egress():
        dep = cx_dep(backing_root="/tmp/lite-host-noegress")
        spec = SecurityPolicy.model_validate(cx_BASE)
        policy = to_sandbox_policy(spec, "s1", None, dep)
        assert policy.network.mode == "host"
        assert policy.network.endpoints == ()

    @staticmethod
    def test_default_deployment_grants_host_network():
        """The engine needs allow_host_network for mode host to compile."""
        from jiuwenbox.server.runtime.lite import build_default_deployment

        assert build_default_deployment().allow_host_network is True

    @staticmethod
    def test_default_deployment_host_proc_requires_explicit_opt_in(monkeypatch, caplog):
        from jiuwenbox.server.runtime import lite

        monkeypatch.delenv(lite.ENV_LITE_ALLOW_HOST_PROC, raising=False)
        assert lite.build_default_deployment().allow_host_proc is False

        monkeypatch.setenv(lite.ENV_LITE_ALLOW_HOST_PROC, "0")
        assert lite.build_default_deployment().allow_host_proc is False

        monkeypatch.setenv(lite.ENV_LITE_ALLOW_HOST_PROC, "1")
        with caplog.at_level(logging.WARNING):
            deployment = lite.build_default_deployment()
        assert deployment.allow_host_proc is True
        assert lite.ENV_LITE_ALLOW_HOST_PROC in caplog.text

    @staticmethod
    def test_isolated_mode_passes_through_with_egress():
        dep = cx_dep(backing_root="/tmp/lite-isolated-egress")
        spec = SecurityPolicy.model_validate({
            **cx_BASE,
            "network": {"mode": "isolated", "egress": {
                "default": "deny",
                "allowed_domains": ["ok.example.com"],
                "allowed_ports": [443],
            }},
        })
        policy = to_sandbox_policy(spec, "s1", None, dep)
        assert policy.network.mode == "isolated"
        # The new rules path carries an EgressRules snapshot, not endpoints.
        assert policy.network.rules is not None
        assert policy.network.endpoints == ()
        assert policy.network.rules.default_deny is True
        assert 443 in policy.network.rules.allowed_ports

    @pytest.mark.asyncio
    async def test_isolated_without_egress_creates_successfully(self):
        """E05: isolated with default deny and empty egress creates (deny-all)."""
        dep = cx_dep(backing_root="/tmp/lite-isolated-noegress")
        rt = LiteRuntime(dep, engine=CxFakeEngine(dep))
        with TemporaryDirectory() as td:
            pf = cx_pf(Path(td), network={"mode": "isolated"})
            await rt.create("s1", pf)
        # The sandbox was created; egress defaults to deny with empty lists.

    # Real-engine combination: the adapter's actual output must be accepted by
    # the real compile_plan (no supervisor/bwrap needed -- pure policy compile).
    # This closes the "A-only" blind spot where FakeEngine tests cannot prove
    # that the policy is expressible to the engine.
    @pytest.mark.parametrize("mode,egress,accepted", [
        ("host", None, True),
        ("host", {"default": "deny", "allowed_domains": ["ok.example.com"],
                  "allowed_ports": [443]}, True),
        ("isolated", {"default": "deny", "allowed_domains": ["ok.example.com"],
                      "allowed_ports": [443]}, True),
        # E05: default:deny with empty lists is a valid "deny all" snapshot.
        ("isolated", {"default": "deny"}, True),
    ])
    def test_network_mode_compiles_with_real_engine(self, mode, egress, accepted):
        """to_sandbox_policy output is really accepted/rejected by compile_plan."""
        from jiuwenbox.server.runtime.lite import build_default_deployment

        network = {"mode": mode}
        if egress is not None:
            network["egress"] = egress
        spec = SecurityPolicy.model_validate({**cx_BASE, "network": network})
        dep = build_default_deployment()
        policy = to_sandbox_policy(spec, "s1", None, dep)
        snapshot = snapshot_deployment(dep, str(Path(__file__).resolve().parents[0]))
        if accepted:
            plan = compile_plan(policy, snapshot)
            assert plan is not None
        else:
            # isolated with no endpoints: engine rejects; adapter already
            # fail-closes this at create (tested above).
            with pytest.raises(ValueError):
                compile_plan(policy, snapshot)


# C1-C7 asyncio interleaving matrix
class TestConcurrency:

    @pytest.mark.asyncio
    async def test_c1_cross_sandbox_exec_runs_in_parallel(self):
        active = 0
        peak = 0

        async def tracked(policy, command, cancel):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            active -= 1
            return RunResult("r", "exited", exit_code=0)

        with TemporaryDirectory() as td:
            dep = cc_dep(str(Path(td) / "backing"))
            rt = LiteRuntime(dep, engine=CcFakeEngine(dep, tracked))
            pf = cc_policy_file(Path(td))
            ids = [f"s{i}" for i in range(8)]

            async def one(sandbox_id: str) -> object:
                await rt.create(sandbox_id, pf)
                return await rt.exec(sandbox_id, cc_request())

            results = await asyncio.gather(*(one(sid) for sid in ids))

        assert len(results) == 8
        assert all(r.exit_code == 0 for r in results)
        assert peak == 8, f"cross-sandbox exec was serialized (peak={peak})"
        with TemporaryDirectory() as td2:
            dep2 = cc_dep(str(Path(td2) / "backing"))
            paths = {_workspace_of(sid, dep2) for sid in ids}
        assert len(paths) == 8, "workspace paths must be distinct per sandbox"

    @pytest.mark.asyncio
    async def test_c2_same_sandbox_exec_overlaps(self):
        active = 0
        peak = 0

        async def tracked(policy, command, cancel):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return RunResult("r", "exited", exit_code=0)

        with TemporaryDirectory() as td:
            dep = cc_dep(str(Path(td) / "backing"))
            rt = LiteRuntime(dep, engine=CcFakeEngine(dep, tracked))
            pf = cc_policy_file(Path(td))
            await rt.create("solo", pf)
            results = await asyncio.gather(*(rt.exec("solo", cc_request()) for _ in range(6)))

        assert len(results) == 6
        assert peak == 6, f"same-sandbox exec serialized (peak={peak})"

    @pytest.mark.asyncio
    async def test_c3_stop_drains_inflight_then_create_succeeds(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def cancellable(policy, command, cancel):
            started.set()
            if cancel is not None:
                await cancel.wait()
            return RunResult("r", "cancelled")

        with TemporaryDirectory() as td:
            dep = cc_dep(str(Path(td) / "backing"))
            rt = LiteRuntime(dep, engine=CcFakeEngine(dep, cancellable))
            pf = cc_policy_file(Path(td))
            await rt.create("s1", pf)
            task = asyncio.create_task(rt.exec("s1", cc_request()))
            await started.wait()

            await rt.stop("s1", timeout=2.0)

            assert task.done(), "stop returned while exec was still in flight"
            state = rt._states["s1"]  # noqa
            assert state.inflight == 0
            assert state.closing is True
            await rt.create("s1", pf)  # must not raise SandboxStateError
            assert rt._states["s1"].inflight == 0  # noqa

    @pytest.mark.asyncio
    async def test_c4_stop_timeout_marks_pending_and_blocks_create(self, monkeypatch):
        monkeypatch.setattr("jiuwenbox.server.runtime.lite.CLEANUP_WAIT_SECONDS", 0.05)
        started, release = asyncio.Event(), asyncio.Event()

        async def stubborn(policy, command, cancel):
            started.set()
            await release.wait()  # deliberately ignores cancel
            return RunResult("r", "cancelled")

        with TemporaryDirectory() as td:
            dep = cc_dep(str(Path(td) / "backing"))
            rt = LiteRuntime(dep, engine=CcFakeEngine(dep, stubborn))
            pf = cc_policy_file(Path(td))
            await rt.create("s2", pf)
            task = asyncio.create_task(rt.exec("s2", cc_request()))
            await started.wait()

            await rt.stop("s2", timeout=0.05)
            assert rt._states["s2"].inflight == 1  # noqa

            with pytest.raises(SandboxStateError):
                await rt.cleanup("s2")
            assert _workspace_of("s2", dep) in rt._pending  # noqa

            release.set()
            with pytest.raises(SandboxStateError):  # cancelled run surfaces as error
                await task
            with pytest.raises(SandboxStateError):
                await rt.create("s2", pf)
            await rt.cleanup("s2")
            assert rt._states.get("s2") is None  # noqa

    @pytest.mark.asyncio
    async def test_c5_cleanup_drains_and_keeps_workspace(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def cancellable(policy, command, cancel):
            started.set()
            if cancel is not None:
                await cancel.wait()
            return RunResult("r", "cancelled")

        with TemporaryDirectory() as td:
            dep = cc_dep(str(Path(td) / "backing"))
            rt = LiteRuntime(dep, engine=CcFakeEngine(dep, cancellable))
            pf = cc_policy_file(Path(td))
            await rt.create("s3", pf)
            workspace = Path(_workspace_of("s3", dep))
            assert workspace.exists()

            task = asyncio.create_task(rt.exec("s3", cc_request()))
            await started.wait()
            await rt.cleanup("s3")

            assert task.done()
            assert "s3" not in rt._states  # noqa
            assert "s3" not in rt._policies  # noqa
            assert "s3" not in rt._engines  # noqa
            assert workspace.exists(), "cleanup must never delete the workspace"

    @pytest.mark.asyncio
    async def test_c6_concurrent_create_same_id_is_consistent(self):
        async def ok(policy, command, cancel):
            return RunResult("r", "exited", exit_code=0)

        with TemporaryDirectory() as td:
            dep = cc_dep(str(Path(td) / "backing"))
            rt = LiteRuntime(dep, engine=CcFakeEngine(dep, ok))
            pf = cc_policy_file(Path(td))

            async def call():
                return await rt.create("same", pf)

            pids = await asyncio.gather(*(call() for _ in range(5)))

        assert pids == [None] * 5
        assert list(rt._states) == ["same"]  # noqa
        assert rt._states["same"].inflight == 0  # noqa

    @pytest.mark.asyncio
    async def test_c7_parallel_cleanup_no_cross_talk(self):
        async def fast(policy, command, cancel):
            await asyncio.sleep(0.01)
            return RunResult("r", "exited", exit_code=0)

        with TemporaryDirectory() as td:
            dep = cc_dep(str(Path(td) / "backing"))
            rt = LiteRuntime(dep, engine=CcFakeEngine(dep, fast))
            pf = cc_policy_file(Path(td))

            async def one(sandbox_id: str):
                await rt.create(sandbox_id, pf)
                result = await rt.exec(sandbox_id, cc_request())
                await rt.cleanup(sandbox_id)
                return result

            results = await asyncio.gather(*(one(f"p{i}") for i in range(4)))

        assert all(r.exit_code == 0 for r in results)
        assert rt._states == {}  # noqa
        assert rt._policies == {}  # noqa
        assert rt._engines == {}  # noqa
        assert rt._pending == {}  # noqa


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["stop", "cleanup"])
async def test_close_signals_all_runs_after_individual_cancellation(tmp_path, action):
    ready = asyncio.Event()
    events = []

    async def block(policy, command, cancel):
        events.append(cancel)
        if len(events) == 4:
            ready.set()
        await cancel.wait()
        return RunResult("r", "cancelled")

    dep = cc_dep(str(tmp_path / "backing"))
    rt = LiteRuntime(dep, engine=CcFakeEngine(dep, block))
    await rt.create("solo", cc_policy_file(tmp_path))
    state = rt._states["solo"]
    tasks = [asyncio.create_task(rt.exec("solo", cc_request())) for _ in range(4)]
    await asyncio.wait_for(ready.wait(), 2)
    tasks[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await tasks[0]
    assert state.inflight == 3
    assert len(set(events)) == 4 and not any(event.is_set() for event in events)
    await asyncio.wait_for(getattr(rt, action)("solo"), 2)
    assert all(event.is_set() for event in events[1:])
    results = await asyncio.gather(*tasks[1:], return_exceptions=True)
    assert all(isinstance(result, SandboxStateError) for result in results)
    assert state.inflight == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,complete",
    [
        ("cleanup_error", False),  # Real engine result.
        ("cleanup_error", True),  # Exercise each guard independently.
        ("exited", False),
    ],
)
async def test_unconfirmed_cleanup_cancels_peer_and_fences_workspace(tmp_path, status, complete):
    started = asyncio.Event()

    async def fail_one(policy, command, cancel):
        if not started.is_set():
            started.set()
            await cancel.wait()
            return RunResult("peer", "cancelled")
        return RunResult("failed", status, cleanup_complete=complete)

    dep = cc_dep(str(tmp_path / "backing"))
    rt = LiteRuntime(dep, engine=CcFakeEngine(dep, fail_one))
    policy = cc_policy_file(tmp_path)
    await rt.create("solo", policy)
    peer = asyncio.create_task(rt.exec("solo", cc_request()))
    await asyncio.wait_for(started.wait(), 2)
    with pytest.raises(SandboxStateError, match="cleanup"):
        await asyncio.wait_for(rt.exec("solo", cc_request()), 2)
    with pytest.raises(SandboxStateError, match="cancelled"):
        await asyncio.wait_for(peer, 2)
    assert rt._states["solo"].inflight == 0
    await rt.cleanup("solo")
    await rt.cleanup("solo")
    assert "solo" not in rt._states
    assert "solo" not in rt._policies
    with pytest.raises(SandboxStateError, match="unconfirmed"):
        await rt.create("solo", policy)


@pytest.mark.asyncio
async def test_manager_deletes_failed_lite_sandbox_without_reusing_workspace(tmp_path, monkeypatch):
    async def failed_reclaim(policy, command, *, cancel):
        return RunResult("failed", "cleanup_error", cleanup_complete=False)

    dep = cc_dep(str(tmp_path / "backing"))
    rt = LiteRuntime(dep)
    mgr = SandboxManager(
        policy_path=_policy_file(tmp_path, runtime="lite"),
        policy_engine=PolicyEngine(policies_dir=tmp_path / "policies"),
        state_dir=tmp_path / "state",
    )
    mgr._lite = rt
    sid = "lite0001"
    spec = SandboxSpec(sandbox_id=sid)
    ref = await mgr.create_sandbox(spec)
    assert ref.phase == SandboxPhase.READY
    await asyncio.gather(*mgr._persist_tasks)
    monkeypatch.setattr(rt._engine_for(sid), "run", failed_reclaim)
    with pytest.raises(SandboxStateError, match="cleanup"):
        await rt.exec(sid, cc_request())

    await mgr.delete_sandbox(sid)
    assert sid not in rt._engines
    assert sid not in mgr._policies
    assert not (mgr.state_dir / f"{sid}.json").exists()
    with pytest.raises(SandboxNotFoundError):
        await mgr.get_sandbox(sid)
    with pytest.raises(SandboxNotFoundError):
        await mgr.delete_sandbox(sid)

    # Manager records a failed start as ERROR and still permits deletion.
    retry = await mgr.create_sandbox(spec)
    assert retry.phase == SandboxPhase.ERROR
    await mgr.delete_sandbox(sid)
    assert rt._pending[_workspace_of(sid, dep)] == sid
    assert sid not in rt._states


@pytest.mark.asyncio
async def test_stop_cancels_engine_slot_waiters(tmp_path, monkeypatch):
    dep = cc_dep(str(tmp_path / "backing"))
    rt = LiteRuntime(dep)
    await rt.create("solo", cc_policy_file(tmp_path))
    engine = rt._engine_for("solo")
    saturated = asyncio.Event()
    started = []

    async def execute(payload, data, stop):
        started.append(payload.run_id)
        if len(started) == dep.max_concurrent:
            saturated.set()
        await stop.wait()
        return RunResult(payload.run_id, "cancelled")

    monkeypatch.setattr(engine, "_compile", lambda *args: "")
    monkeypatch.setattr(engine, "_execute", execute)
    tasks = [asyncio.create_task(rt.exec("solo", cc_request())) for _ in range(dep.max_concurrent + 2)]
    await asyncio.wait_for(saturated.wait(), 2)
    assert rt._states["solo"].inflight == len(tasks)
    await asyncio.wait_for(rt.stop("solo"), 2)
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(result, SandboxStateError) for result in results)
    assert len(started) == dep.max_concurrent
    assert rt._states["solo"].inflight == 0


@pytest.mark.asyncio
async def test_same_path_reads_and_writes_share_engine_capacity(tmp_path: Path) -> None:
    entered = asyncio.Event()
    dep = _deployment()

    async def script(policy, command, cancel):
        if len(engine.calls) == 3:
            entered.set()
        await asyncio.wait_for(entered.wait(), timeout=5)
        return RunResult("file", "exited", exit_code=0, stdout=base64.b64encode(b"ok"))

    engine = FakeEngine(dep, script=script)
    rt = LiteRuntime(dep, engine=engine)
    await rt.create("sb1", _policy_file(tmp_path))
    results = await asyncio.gather(
        rt.write_file("sb1", "/tmp/a.txt", b"A"),
        rt.write_file("sb1", "/tmp/a.txt", b"B"),
        rt.read_file("sb1", "/tmp/a.txt"),
    )
    assert all(result.ok for result in results)
    assert rt._states["sb1"].inflight == 0


def _run_write_helper(
    path: Path, data: bytes, *, size: int | None = None, mode: str = "", parents: str = "1",
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", "-S", "-c", _WRITE_FILE_SCRIPT, "lite-write",
         str(path), parents, mode, str(len(data) if size is None else size)],
        input=data, capture_output=True, timeout=5, check=False,
    )


def test_atomic_write_preserves_old_version_and_mode(tmp_path: Path) -> None:
    path = tmp_path / "new dir" / "a file"
    assert _run_write_helper(path, b"x", parents="0").returncode != 0
    assert _run_write_helper(path, b"original", mode="640").returncode == 0
    with path.open("rb") as previous:
        assert _run_write_helper(path, b"new\x00data").returncode == 0
        assert previous.read() == b"original"
    assert path.read_bytes() == b"new\x00data"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert _run_write_helper(path, b"", mode="600").returncode == 0
    assert path.read_bytes() == b""
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_short_upload_keeps_previous_file_and_removes_temp(tmp_path: Path) -> None:
    path = tmp_path / "target"
    path.write_bytes(b"previous")
    assert _run_write_helper(path, b"short", size=100).returncode != 0
    assert _run_write_helper(path, b"new", mode="4755").returncode != 0
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_write_rejects_links_and_directories(tmp_path: Path) -> None:
    path = tmp_path / "target"
    path.write_bytes(b"previous")
    link = tmp_path / "alias"
    link.symlink_to(path)
    assert _run_write_helper(link, b"new").returncode != 0
    assert link.is_symlink()
    link.unlink()
    os.link(path, link)
    assert _run_write_helper(path, b"new").returncode != 0
    assert _run_write_helper(tmp_path, b"new").returncode == 45
    assert path.read_bytes() == link.read_bytes() == b"previous"


def test_overlapping_uploads_publish_only_complete_versions(tmp_path: Path) -> None:
    path = tmp_path / "shared"
    path.write_bytes(b"old")
    path.chmod(0o644)
    prefix = b"A" * (2 * 1024 * 1024)
    argv = [
        sys.executable, "-I", "-S", "-c", _WRITE_FILE_SCRIPT, "lite-write",
        str(path), "0", "", str(len(prefix) + 1),
    ]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as writer:
        try:
            writer.stdin.write(prefix)
            writer.stdin.flush()
            assert path.read_bytes() == b"old"
            assert _run_write_helper(path, b"B", mode="600").returncode == 0
            assert path.read_bytes() == b"B"
            _, error = writer.communicate(b"Z", timeout=10)
            assert writer.returncode == 0, error
        finally:
            if writer.poll() is None:
                writer.kill()
    assert path.read_bytes() == prefix + b"Z"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [path]



class _PersistentFakeEngine:
    def __init__(self, deployment, script=None):
        self.deployment, self.script = deployment, script
        self.started, self.closed, self.calls, self._cleanup_failed = [], 0, [], False

    async def start_instance(self, policy, generation_id, *, cancel=None):
        self.started.append(generation_id)
        return f"inst-{len(self.started)}"

    async def run_persistent(self, policy, generation_id, *, command=None, file_op=None, cancel=None):
        self.calls.append((generation_id, command, file_op))
        if self.script is not None:
            return await self.script(policy, generation_id, command, file_op, cancel)
        return RunResult("r-p", "exited", exit_code=0, stdout=b"ok")

    async def close_instance(self, *, timeout=None):
        self.closed += 1
        return True


def _persist_yaml(tmp_path: Path, name: str = "p.yaml", **extra) -> Path:
    cfg = {
        "version": 1, "name": "persist", "runtime": "lite",
        "filesystem_policy": {"bind_mounts": [{"host_path": "/tmp", "sandbox_path": "/tmp", "mode": "rw"}]},
        "network": {"mode": "host"}, "cgroup": {},
    }
    cfg.update(extra)
    pf = tmp_path / name
    pf.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return pf


class TestPersistentLiteAdapter:
    @staticmethod
    def test_security_policy_defaults_to_persistent_mode():
        assert SecurityPolicy().lite.execution_mode == "persistent"
        assert SecurityPolicy.model_validate({"lite": {"execution_mode": "one_shot"}}).lite.execution_mode == "one_shot"
        with pytest.raises(Exception):
            SecurityPolicy.model_validate({"lite": {"unknown_field": True}})

    @pytest.mark.asyncio
    async def test_default_persistent_serializes_native_read_and_cleans_up(self, tmp_path):
        active = peak = 0

        async def slow(policy, gen_id, command, file_op, cancel):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return RunResult("r", "exited", exit_code=0, stdout=b"ok")

        dep = cc_dep(str(tmp_path / "backing"))
        fake = _PersistentFakeEngine(dep, script=slow)
        rt = LiteRuntime(dep, engine=fake)
        await rt.create("p1", _persist_yaml(tmp_path))
        assert len(fake.started) == 1
        assert len(await asyncio.gather(*(rt.exec("p1", cc_request()) for _ in range(4)))) == 4
        assert peak == 1
        rd = await rt.read_file("p1", "/workspace/bin.dat")
        assert rd.ok is True and rd.content == b"ok" and fake.calls[-1][2].operation == "read_file"
        await rt.cleanup("p1")
        assert fake.closed >= 1

    @pytest.mark.asyncio
    async def test_persistent_fail_fast_no_fallback(self, tmp_path):
        dep = cc_dep(str(tmp_path / "backing"))
        fake = _PersistentFakeEngine(dep)
        rt = LiteRuntime(dep, engine=fake)
        with pytest.raises(PolicyValidationError):
            await rt.create("p-cg", _persist_yaml(tmp_path, "cg.yaml", cgroup={"memory_max": "128M"}))
        assert fake.started == [] and await rt.is_running("p-cg") is False

    @pytest.mark.asyncio
    async def test_manager_runs_only_lite_create_on_main_loop(self, tmp_path):
        main_tid, lite_tids, conch_tids = threading.get_ident(), [], []

        class _FakeProc:
            @staticmethod
            def register_zombie_reaper(loop=None):
                return True

        class _Track:
            def __init__(self, out):
                self.out = out

            async def create(self, **kw):
                self.out.append(threading.get_ident())

            async def cleanup(self, sid):
                return None

        def _noop_validate(_policy):
            return None

        mgr = SandboxManager(
            runtime=_FakeProc(), policy_path=_policy_file(tmp_path, runtime="process"),
            policy_engine=PolicyEngine(policies_dir=tmp_path / "policies"), state_dir=tmp_path / "state",
        )
        mgr._lite, mgr._conch_runtime = _Track(lite_tids), _Track(conch_tids)
        mgr.policy_engine.validate_conch_policy = _noop_validate
        assert (await mgr.create_sandbox(SandboxSpec(sandbox_id="lite-1", sandbox_runtime="lite"))).phase == SandboxPhase.READY
        assert (await mgr.create_sandbox(SandboxSpec(sandbox_id="conch-1", sandbox_runtime="conch"))).phase == SandboxPhase.READY
        assert lite_tids == [main_tid] and len(conch_tids) == 1 and conch_tids[0] != main_tid
