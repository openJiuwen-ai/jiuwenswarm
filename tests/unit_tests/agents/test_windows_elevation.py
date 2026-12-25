# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Windows consent policy; all process launch points are simulated."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import SystemPromptBuilder
from openjiuwen.harness.tools.base_tool import ToolOutput

from jiuwenswarm.agents.harness.common.rails import runtime_prompt_rail
from jiuwenswarm.agents.harness.common.tools import bash_tool_safety, command_tools, windows_elevation
from jiuwenswarm.agents.harness.common.tools.command_execution_context import (
    bind_command_execution,
    reset_command_execution,
)
from jiuwenswarm.runtime.run_context import CURRENT_RUN_CONTEXT, RunContext

_COMMAND = (
    "Start-Process -Verb RunAs -Wait -PassThru -FilePath 'fixture.exe' "
    "-ArgumentList 'check name' | Select-Object -ExpandProperty ExitCode"
)


@pytest.fixture(autouse=True)
def windows_request(monkeypatch):
    monkeypatch.setattr(windows_elevation, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(windows_elevation, "_ATTEMPTS", OrderedDict())
    token = CURRENT_RUN_CONTEXT.set(RunContext(session_id="one", request_id="a"))
    try:
        yield
    finally:
        CURRENT_RUN_CONTEXT.reset(token)


def _check(command: str = _COMMAND) -> str | None:
    return windows_elevation.check_elevation(command, foreground_shell=True)


@pytest.mark.parametrize("command", [
    _COMMAND, "saps fixture -Verb RunAs", "runas.exe /user:admin fixture",
    "Set-Service fixture", "sc.exe config fixture", "REG ADD fixture",
    "Set-ItemProperty fixture", "schtasks.exe /create", "Register-ScheduledTask fixture",
    'powershell -Command "reg add fixture"',
    'cmd /c "schtasks /create fixture"',
    'powershell -Command "sc config fixture"',
    "pwsh -Command 'Set-Service fixture'",
    'cmd /c "runas.exe /user:fixture fixture"',
])
def test_repeated_prompt_or_alternate_write_is_stopped(command):
    assert _check() is None
    assert "already requested" in (_check(command) or "")


@pytest.mark.parametrize("command", [
    "Get-Service fixture", "reg query fixture", "sc.exe qc fixture", "schtasks /query", "echo ok",
    'powershell -Command "reg query fixture"', 'cmd /c "schtasks /query"',
    "pwsh -Command 'Get-Service fixture'", 'cmd /c "sc.exe qc fixture"',
])
def test_read_only_commands_remain_available_after_rejection(command):
    assert windows_elevation.elevation_approval_block("bash", {"command": _COMMAND}, rejected=True)
    assert windows_elevation.elevation_approval_block("powershell", {"command": command}) is None
    assert _check(command) is None


def test_no_attempt_charged_for_ordinary_error_or_invalid_launch():
    assert _check("Set-Service fixture") is None
    assert _check('powershell -Command "reg add fixture"') is None
    assert "Not started" in _check("runas.exe /user:fixture fixture")
    assert "Not started" in _check("Start-Process fixture -Verb RunAs")
    assert "Not started" in _check(_COMMAND + "; Write-Output 0")
    assert "Not started" in windows_elevation.check_elevation(_COMMAND)
    assert _check() is None


def test_new_request_and_other_sessions_are_independent():
    assert _check() is None
    for context in (RunContext(session_id="one", request_id="b"), RunContext(session_id="two", request_id="a")):
        token = CURRENT_RUN_CONTEXT.set(context)
        try:
            assert _check() is None
        finally:
            CURRENT_RUN_CONTEXT.reset(token)
    assert "already requested" in _check()


def test_other_platforms_and_sandbox_do_not_share_host_policy(monkeypatch):
    token = bind_command_execution(object(), sandboxed=True)
    try:
        assert _check() is None
        assert _check() is None
    finally:
        reset_command_execution(token)
    assert _check() is None
    monkeypatch.setattr(windows_elevation, "sys", SimpleNamespace(platform="linux"))
    assert _check() is None


@pytest.mark.asyncio
async def test_parallel_calls_and_cancelled_attempt_share_one_request(monkeypatch, tmp_path):
    monkeypatch.setattr(command_tools, "_context_cwd", lambda: tmp_path)
    monkeypatch.setattr(command_tools, "_context_project_root", lambda: tmp_path)
    monkeypatch.setattr(command_tools, "_run_command_sync", lambda *args: pytest.fail("unexpected launch"))
    cancelled = ToolOutput(
        success=False, error="cancelled", data={"content": "cancelled", "windows_elevation": {"status": "cancelled"}},
    )

    async def launch(*args):
        await asyncio.sleep(0)
        return cancelled

    async def stream(*args):
        pytest.fail("retried via stream")
        yield cancelled

    original = AsyncMock(side_effect=launch)
    invoke = bash_tool_safety._wrap_invoke(original)
    agent = SimpleNamespace(_parse_inputs=lambda inputs: SimpleNamespace(**inputs))
    inputs = {"command": _COMMAND}
    first, second = await asyncio.gather(invoke(agent, inputs), invoke(agent, inputs))
    assert first is cancelled and "already requested" in second.error
    original.assert_awaited_once()
    denied, = [result async for result in bash_tool_safety._wrap_stream(stream)(agent, inputs)]
    assert "already requested" in denied.error
    alternative = await command_tools.mcp_exec_command._func(command="reg add fixture")
    assert "already requested" in alternative


@pytest.mark.asyncio
@pytest.mark.parametrize(("output", "expected"), [("0", ""), ("5", "Child exit code 5"), ("", "unknown")])
async def test_old_sdk_uses_child_not_outer_exit_code(output, expected):
    text = f"Command: {_COMMAND}\nStdout: {output}\n\nStderr: (empty)\nExit Code: 0"
    progress = ToolOutput(success=True, data={"stdout": output})
    terminal = ToolOutput(success=True, data={"content": text})

    async def stream(*args):
        yield progress
        yield terminal

    tool = SimpleNamespace(_parse_inputs=lambda inputs: SimpleNamespace(**inputs))
    chunks = [item async for item in bash_tool_safety._wrap_stream(stream)(tool, {"command": _COMMAND})]
    assert chunks[0] is progress
    assert chunks[-1].success is (not expected)
    if expected:
        assert expected in chunks[-1].error


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["bash", "powershell"])
async def test_real_shell_tool_reports_child_failure_on_both_sdk_contracts(name):
    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation
    from openjiuwen.harness.tools import BashTool, PowerShellTool

    async def run(command, *, options=None, **kwargs):
        assert command == _COMMAND
        stdout = '{"stage":"child","code":5}' if options and options.get("observe_windows_elevation") else "5\n"
        data = SimpleNamespace(stdout=stdout, stderr="", exit_code=0)
        return SimpleNamespace(code=StatusCode.SUCCESS.code, message="", data=data)

    operation = MagicMock(work_dir=None)
    shell = MagicMock(spec=ShellOperation)
    shell.execute_cmd = AsyncMock(side_effect=run)
    operation.shell.return_value = shell
    tool_class = BashTool if name == "bash" else PowerShellTool
    invoke = tool_class.invoke
    if not getattr(invoke, "jiuwenswarm_safety_wrapped", False):
        invoke = bash_tool_safety._wrap_invoke(invoke)
    result = await invoke(tool_class(operation), {"command": _COMMAND})
    assert not result.success
    assert "Child exit code 5" in result.error
    assert "Child exit code 5" in result.data["content"]
    shell.execute_cmd.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_windows_prompt_is_platform_specific(monkeypatch, language):
    for platform in ("win32", "linux"):
        monkeypatch.setattr(runtime_prompt_rail, "sys", SimpleNamespace(platform=platform))
        builder = SystemPromptBuilder(language=language)
        rail = runtime_prompt_rail.RuntimePromptRail(language=language, channel="web")
        agent = SimpleNamespace(system_prompt_builder=builder)
        rail.init(agent)
        state = {}
        session = SimpleNamespace(get_session_id=lambda: "one", get_state=state.get, update_state=state.update)
        await rail.before_model_call(AgentCallbackContext(agent=agent, inputs=None, session=session, extra={}))
        content = builder.build()
        assert ("-Verb RunAs -Wait -PassThru" in content) == (platform == "win32")
        assert ("UAC" in content) == (platform == "win32")
