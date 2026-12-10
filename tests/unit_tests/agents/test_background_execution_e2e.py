# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import json
import os
import time

import psutil
import pytest
import pytest_asyncio

from openjiuwen.core.runner import Runner
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperationCard
from openjiuwen.core.sys_operation.cwd import init_cwd
from openjiuwen.harness.tools.shell.bash._tool import BashTool

# GC of sockets left open by earlier test files surfaces here as an unraisable
# ResourceWarning ExceptionGroup during Runner.start() — it is a test-isolation
# artifact of the combo run, not a background-execution failure.
pytestmark = pytest.mark.filterwarnings("ignore::ResourceWarning")

from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    get_background_task,
    reset_background_tasks,
)
from jiuwenswarm.agents.harness.common.tools.background_tools import (
    _bash_kill_impl,
    _bash_output_impl,
)
from jiuwenswarm.agents.harness.common.tools.bash_tool_safety import (
    install_shell_tool_safety_hooks,
    reset_installed_flag,
)


@pytest_asyncio.fixture(name="bash_tool")
async def bash_tool_fixture(tmp_path, monkeypatch):
    await Runner.start()
    card_id = "test_background_execution_e2e_op"
    card = SysOperationCard(
        id=card_id,
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(shell_allowlist=[]),
    )
    Runner.resource_mgr.add_sys_operation(card)
    operation = Runner.resource_mgr.get_sys_operation(card_id)
    init_cwd(str(tmp_path), workspace=str(tmp_path))
    reset_installed_flag()
    install_shell_tool_safety_hooks()
    reset_background_tasks()
    try:
        yield BashTool(operation), tmp_path
    finally:
        reset_background_tasks()
        Runner.resource_mgr.remove_sys_operation(sys_operation_id=card_id)
        await Runner.stop()


async def _wait_for_output(task_id: str, text: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        payload = json.loads(await _bash_output_impl(task_id))
        last = str(payload.get("content") or "")
        if text in last:
            return payload
        await asyncio.sleep(0.2)
    raise AssertionError(f"{text!r} not found in background output: {last!r}")


async def _wait_for_pid_exit(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not psutil.pid_exists(pid):
            return True
        await asyncio.sleep(0.1)
    return not psutil.pid_exists(pid)


@pytest.mark.asyncio
async def test_background_execution_output_and_kill(bash_tool) -> None:
    tool, tmp_path = bash_tool

    result = await tool.invoke(
        {"command": "echo bg-out; sleep 5; echo bg-done", "run_in_background": True}
    )
    assert result.success is True
    data = result.data
    task_id = data["task_id"]
    assert data["session_id"] == "default"
    assert isinstance(data["pid"], int)
    assert data["pid"] > 0
    assert os.path.isdir(os.path.dirname(data["stdout_path"]))
    assert os.path.isdir(os.path.dirname(data["stderr_path"]))

    first = await _wait_for_output(task_id, "bg-out")
    # On a slow environment the whole command (incl. sleep) may finish before
    # the first read lands; _refresh_status then reports "completed".
    assert first["status"] in {"background", "running", "exited", "completed"}
    assert first["stdout_path"] == data["stdout_path"]
    assert first["stderr_path"] == data["stderr_path"]

    second = await _wait_for_output(task_id, "bg-done")
    assert second["status"] in {"background", "running", "exited", "completed"}
    assert second["eof"] is True or second["status"] in {"exited", "completed"}

    task = get_background_task(task_id, session_id="default")
    assert task is not None
    assert task.pid == data["pid"]
    assert task.stdout_path == data["stdout_path"]
    assert task.stderr_path == data["stderr_path"]

    kill_result = json.loads(await _bash_kill_impl(task_id))
    assert kill_result["task_id"] == task_id
    # "completed" covers the slow-environment case where the command already
    # finished on its own before the kill arrives.
    assert kill_result["status"] in {"killed", "exited", "completed"}


@pytest.mark.asyncio
async def test_foreground_timeout_detaches_and_can_be_killed(bash_tool) -> None:
    tool, _ = bash_tool

    result = await tool.invoke(
        {"command": "echo detached-out; sleep 30; echo detached-done", "timeout": 1}
    )
    assert result.success is True
    data = result.data
    assert data["timed_out"] is True
    assert data["kind"] == "background_task"
    assert data["status"] == "detached"
    assert data["is_complete"] is False
    assert data["foreground_budget_seconds"] == 1
    assert data["task_id"]
    assert data["session_id"] == "default"
    assert "detached-out" in data["partial_stdout"]
    assert data["pid"] > 0

    task = get_background_task(data["task_id"], session_id="default")
    assert task is not None
    assert task.pid == data["pid"]

    payload = await _wait_for_output(data["task_id"], "detached-out")
    assert payload["status"] in {"detached", "running", "exited"}

    kill_result = json.loads(await _bash_kill_impl(data["task_id"]))
    assert kill_result["killed"] is True
    assert await _wait_for_pid_exit(data["pid"])


@pytest.mark.asyncio
async def test_background_kill_long_running_command(bash_tool) -> None:
    tool, _ = bash_tool

    result = await tool.invoke(
        {"command": "echo start; sleep 30; echo end", "run_in_background": True}
    )
    assert result.success is True
    data = result.data
    task_id = data["task_id"]
    pid = data["pid"]

    await _wait_for_output(task_id, "start")

    kill_result = json.loads(await _bash_kill_impl(task_id))
    assert kill_result["killed"] is True
    assert kill_result["status"] == "killed"
    assert await _wait_for_pid_exit(pid)

    task = get_background_task(task_id, session_id="default")
    assert task is not None
    assert task.status == "killed"
