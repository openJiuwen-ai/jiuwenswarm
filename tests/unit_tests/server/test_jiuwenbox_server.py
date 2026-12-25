# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import uvicorn
from jiuwenbox.models.sandbox import ExecResult
from jiuwenbox.server import policy_engine
from jiuwenbox.server.runtime.base import RuntimeExecRequest, RuntimeInstance
from jiuwenbox.server.runtime.errors import SandboxCreateError
from jiuwenbox.server.runtime.windows.runtime import WindowsRuntime
from jiuwenbox.supervisor import win_setup

from jiuwenswarm.server.sandbox import jiuwenbox_runner, jiuwenbox_server

# These cases exercise the Windows-only JiuwenBox glue (ACL preflight,
# WindowsRuntime contracts). Linux CI runners have no Windows setup to
# validate and the runtime imports are fragile there, so skip them outright.
pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows JiuwenBox glue tests",
)


def test_windows_service_loads_acl_paths_from_utf8_policy(monkeypatch, tmp_path):
    policy = tmp_path / "windows-policy.yaml"
    workspace = str(tmp_path / "工作区")
    policy.write_text(f"windows:\n  filesystem:\n    allow_write:\n      - '{workspace}'\n", encoding="utf-8")
    monkeypatch.setattr(jiuwenbox_server.sys, "platform", "win32")
    monkeypatch.setattr(policy_engine, "read_policy_text", None, raising=False)
    monkeypatch.delattr(policy_engine, "read_policy_text")
    monkeypatch.setattr(WindowsRuntime, "create", WindowsRuntime.create)
    monkeypatch.setattr(WindowsRuntime, "exec", WindowsRuntime.exec)
    checked = []
    monkeypatch.setattr(uvicorn, "main", lambda: checked.extend(win_setup._load_policy_acl_paths(str(policy))))

    jiuwenbox_server.main()

    assert checked == [workspace]


@pytest.mark.asyncio
async def test_windows_create_adapts_manager_arguments_and_returns_pid(monkeypatch, tmp_path):
    policy = tmp_path / "policy.yaml"
    calls = []

    async def create(runtime, sandbox_id, policy_path, env):
        calls.append((sandbox_id, policy_path, env))
        return RuntimeInstance(runtime_name="windows", instance_id=sandbox_id, pid=123)

    monkeypatch.setattr(WindowsRuntime, "create", create)
    monkeypatch.setattr(WindowsRuntime, "exec", WindowsRuntime.exec)
    monkeypatch.setattr(policy_engine, "read_policy_text", lambda _: "", raising=False)
    jiuwenbox_server._adapt_windows_jiuwenbox()

    runtime = WindowsRuntime.__new__(WindowsRuntime)
    assert await runtime.create("test-id", policy, {}, stdout="", stderr="") == 123
    with pytest.raises(SandboxCreateError, match="redirects"):
        await runtime.create("test-id", policy, {}, stdout="redirect.txt")
    assert calls == [("test-id", policy, {})]


@pytest.mark.asyncio
async def test_windows_exec_routes_core_bash_through_native_shell_resolver(monkeypatch):
    calls = []

    async def execute(runtime, sandbox_id, request):
        calls.append(request)
        return ExecResult(exit_code=0)

    monkeypatch.setattr(WindowsRuntime, "exec", execute)
    monkeypatch.setattr(WindowsRuntime, "create", WindowsRuntime.create)
    monkeypatch.setattr(policy_engine, "read_policy_text", lambda _: "", raising=False)
    system_root = jiuwenbox_server.Path("test-windows")
    monkeypatch.setenv("SystemRoot", str(system_root))
    jiuwenbox_server._adapt_windows_jiuwenbox()

    runtime = WindowsRuntime.__new__(WindowsRuntime)
    core_request = RuntimeExecRequest(command=["bash", "-lc", "whoami"], workdir="project", env={"MODE": "test"})
    explicit_request = RuntimeExecRequest(command=["cmd.exe", "/c", "echo ok"], env={"Path": ""})
    await runtime.exec("test-id", core_request)
    await runtime.exec("test-id", explicit_request)

    assert calls[0] == RuntimeExecRequest(
        command=["/bin/bash", "-lc", "whoami"], workdir="project",
        env={"MODE": "test", "PATH": str(system_root / "System32")},
    )
    assert core_request.command[0] == "bash"
    assert core_request.env == {"MODE": "test"}
    assert calls[1] is explicit_request


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["external", "internal"])
async def test_existing_windows_jiuwenbox_skips_environment_setup(monkeypatch, mode):
    runner = jiuwenbox_runner.JiuwenBoxRunner()
    monkeypatch.setattr(jiuwenbox_runner.sys, "platform", "win32")
    monkeypatch.setattr(runner, "health_check", AsyncMock(return_value=True))
    spawn = AsyncMock(side_effect=AssertionError("a healthy service needs no subprocess"))
    monkeypatch.setattr(jiuwenbox_runner.asyncio, "create_subprocess_exec", spawn)
    if mode == "internal":
        runner._process = SimpleNamespace(returncode=None)
        runner._owns_process = True

    assert await runner.ensure_running(startup_mode=mode)
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_windows_preparation_reaps_the_setup_child(monkeypatch):
    runner = jiuwenbox_runner.JiuwenBoxRunner()
    monkeypatch.setattr(jiuwenbox_runner.sys, "platform", "win32")
    monkeypatch.setattr(jiuwenbox_runner.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    setup = SimpleNamespace(
        returncode=None,
        communicate=AsyncMock(side_effect=asyncio.CancelledError),
        terminate=Mock(),
        wait=AsyncMock(),
    )
    spawn = AsyncMock(return_value=setup)
    monkeypatch.setattr(jiuwenbox_runner.asyncio, "create_subprocess_exec", spawn)

    with pytest.raises(asyncio.CancelledError):
        await runner.ensure_running()

    spawn.assert_awaited_once()
    setup.terminate.assert_called_once()
    setup.wait.assert_awaited_once()


@pytest.mark.asyncio
async def test_windows_preparation_timeout_reaps_the_child_without_starting_the_service(monkeypatch):
    runner = jiuwenbox_runner.JiuwenBoxRunner()
    monkeypatch.setattr(jiuwenbox_runner.sys, "platform", "win32")
    monkeypatch.setattr(jiuwenbox_runner.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(jiuwenbox_runner, "_WINDOWS_SETUP_TIMEOUT", 0.01)
    communication_cancelled = asyncio.Event()

    async def communicate():
        try:
            await asyncio.Future()
        finally:
            communication_cancelled.set()

    setup = SimpleNamespace(returncode=None, communicate=communicate, terminate=Mock(), wait=AsyncMock())
    spawn = AsyncMock(return_value=setup)
    monkeypatch.setattr(jiuwenbox_runner.asyncio, "create_subprocess_exec", spawn)

    assert not await runner.ensure_running()

    spawn.assert_awaited_once()
    setup.terminate.assert_called_once()
    setup.wait.assert_awaited_once()
    assert communication_cancelled.is_set()
    assert "Windows JiuwenBox setup timed out" in runner.get_stderr_tail()


@pytest.mark.asyncio
async def test_isolated_launcher_reports_missing_swarm_installation(monkeypatch):
    runner = jiuwenbox_runner.JiuwenBoxRunner()
    monkeypatch.setattr(runner, "_prepare_windows_environment", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "_register_atexit_once", Mock())
    monkeypatch.setattr(runner, "_pump_stream", AsyncMock())
    spawn = AsyncMock(return_value=SimpleNamespace(stdout=None, stderr=None, returncode=1))
    monkeypatch.setattr(jiuwenbox_runner.asyncio, "create_subprocess_exec", spawn)

    async def fail_readiness(*_args, **_kwargs):
        runner._stderr_tail.append("ModuleNotFoundError: No module named 'jiuwenswarm'")
        return False

    monkeypatch.setattr(runner, "_wait_until_ready", fail_readiness)

    assert not await runner.ensure_running()
    assert "run uv sync" in runner.get_stderr_tail()
    await runner.stop()
