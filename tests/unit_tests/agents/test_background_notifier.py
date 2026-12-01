# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys

import pytest

from jiuwenswarm.agents.harness.common.tools import background_notifier
from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    BackgroundTask,
    get_background_task,
    list_background_tasks,
    register_background_task,
    reset_background_tasks,
)


@pytest.fixture(autouse=True)
def _reset_background_tasks():
    reset_background_tasks()
    yield
    reset_background_tasks()


def _task(task_id: str, pid: int | None, status: str = "running", session_id: str = "default") -> BackgroundTask:
    task = BackgroundTask(
        task_id=task_id,
        session_id=session_id,
        pid=pid,
        command="echo background",
        cwd="/tmp",
        stdout_path=f"/tmp/{task_id}.stdout.log",
        stderr_path=f"/tmp/{task_id}.stderr.log",
        status=status,
    )
    return register_background_task(task)


@pytest.mark.asyncio
async def test_cleanup_background_tasks_removes_registry_and_files(tmp_path) -> None:
    session_id = "session-cleanup"
    stdout_path = tmp_path / "cleanup.stdout.log"
    stderr_path = tmp_path / "cleanup.stderr.log"
    stdout_path.write_text("stdout", encoding="utf-8")
    stderr_path.write_text("stderr", encoding="utf-8")
    task = BackgroundTask(
        task_id="cmd_cleanup",
        session_id=session_id,
        pid=None,
        command="echo cleanup",
        cwd=str(tmp_path),
        stdout_path=str(stdout_path),
        stderr_path=str(stderr_path),
    )
    register_background_task(task)
    monitor = asyncio.create_task(asyncio.sleep(60))
    background_notifier._MONITORS[task.task_id] = monitor

    removed = await background_notifier.cleanup_background_tasks(session_id)

    assert removed == 1
    assert list_background_tasks(session_id) == []
    assert task.task_id not in background_notifier._MONITORS
    with contextlib.suppress(asyncio.CancelledError):
        await monitor
    assert monitor.cancelled()
    assert not stdout_path.exists()
    assert not stderr_path.exists()


def test_build_notification_contains_task_and_output_files() -> None:
    task = _task("cmd_notify", 123)

    text = background_notifier.build_notification(task)

    assert "<task-id>cmd_notify</task-id>" in text
    assert "<output-file>/tmp/cmd_notify.stdout.log</output-file>" in text
    assert "<output-stderr-file>/tmp/cmd_notify.stderr.log</output-stderr-file>" in text
    assert "bash_output" in text
    assert "SYSTEM NOTIFICATION" in text


@pytest.mark.asyncio
async def test_watch_task_does_not_push_or_wake_model(monkeypatch) -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
    _task("cmd_watch", proc.pid)
    pushed: list[BackgroundTask] = []

    async def _push(task: BackgroundTask, text: str) -> None:
        pushed.append(task)

    monkeypatch.setattr(background_notifier, "_send_frontend_notification", _push, raising=False)
    monkeypatch.setattr(background_notifier, "_send_agent_notification", _push, raising=False)

    await background_notifier._watch_task("cmd_watch", poll_interval=0.05)
    proc.wait(timeout=5)

    task = get_background_task("cmd_watch")
    assert task is not None
    assert task.status in {"completed", "exited"}
    assert task.notified is True
    assert pushed == []


@pytest.mark.asyncio
async def test_watch_task_skips_killed_task(monkeypatch) -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _task("cmd_killed", proc.pid, status="killed")
        pushed: list[BackgroundTask] = []

        async def _push(task: BackgroundTask, text: str) -> None:
            pushed.append(task)

        monkeypatch.setattr(background_notifier, "_send_frontend_notification", _push, raising=False)
        monkeypatch.setattr(background_notifier, "_send_agent_notification", _push, raising=False)

        await background_notifier._watch_task("cmd_killed", poll_interval=0.05)

        assert pushed == []
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


@pytest.mark.asyncio
async def test_deliver_notification_is_idempotent(monkeypatch) -> None:
    task = _task("cmd_once", 123)
    task.notified = True
    pushed: list[BackgroundTask] = []

    async def _push(item: BackgroundTask, text: str) -> None:
        pushed.append(item)

    monkeypatch.setattr(background_notifier, "_send_frontend_notification", _push, raising=False)
    monkeypatch.setattr(background_notifier, "_send_agent_notification", _push, raising=False)

    await background_notifier._deliver_notification(task)

    assert pushed == []
