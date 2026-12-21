# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import contextlib
import psutil
import subprocess
import sys
import time

import pytest

from jiuwenswarm.agents.harness.common.tools import background_notifier
from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    BackgroundTask,
    get_background_task,
    list_background_tasks,
    register_background_task,
    reset_background_tasks,
    update_background_task,
)
from jiuwenswarm.agents.harness.common.rails.background_notification_rail import (
    collect_session_task_context,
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


@pytest.mark.asyncio
async def test_cleanup_background_tasks_removes_self_created_capture_dir(tmp_path) -> None:
    session_id = "session-capture-dir"
    capture_dir = tmp_path / "openjiuwen-cmd-test"
    capture_dir.mkdir()
    stdout_path = capture_dir / "cmd_1.stdout.log"
    stderr_path = capture_dir / "cmd_1.stderr.log"
    stdout_path.write_text("stdout", encoding="utf-8")
    stderr_path.write_text("stderr", encoding="utf-8")
    task = BackgroundTask(
        task_id="cmd_capture_dir",
        session_id=session_id,
        pid=None,
        command="echo cleanup",
        cwd=str(tmp_path),
        stdout_path=str(stdout_path),
        stderr_path=str(stderr_path),
    )
    register_background_task(task)

    removed = await background_notifier.cleanup_background_tasks(session_id)

    assert removed == 1
    assert not stdout_path.exists()
    assert not stderr_path.exists()
    assert not capture_dir.exists()


def test_build_notification_contains_task_and_output_files() -> None:
    task = _task("cmd_notify", 123)

    text = background_notifier.build_notification(task)

    assert "<task-id>cmd_notify</task-id>" in text
    assert "<output-file>/tmp/cmd_notify.stdout.log</output-file>" in text
    assert "<output-stderr-file>/tmp/cmd_notify.stderr.log</output-stderr-file>" in text
    assert "bash_output" in text
    assert "SYSTEM NOTIFICATION" in text


@pytest.mark.asyncio
async def test_watch_task_preserves_killed_status() -> None:
    """A killed task whose process is already gone must stay killed.

    The NoSuchProcess branch of _watch_task fires when the monitor starts
    after the process (or a kill) removed it — it must not overwrite the
    kill verdict with "exited", or the rail re-notifies a dead request.
    """
    _task("cmd_k_dead", 99999999, status="killed")
    await background_notifier._watch_task("cmd_k_dead")
    assert get_background_task("cmd_k_dead").status == "killed"


def test_cleanup_skips_terminal_tasks_with_recycled_pid() -> None:
    """Cleanup must not kill by bare PID for terminal tasks.

    A terminal task's real process is long gone; pid_exists hitting an
    unrelated live process means the PID was recycled — killing it would be
    an unrecoverable mistake (see CR-11886-003).
    """
    victim = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(0.3)
        assert psutil.pid_exists(victim.pid)
        _task("cmd_term_victim", victim.pid, status="exited")

        removed = asyncio.run(background_notifier.cleanup_background_tasks("default"))

        assert removed == 1
        time.sleep(0.3)
        assert psutil.pid_exists(victim.pid), "cleanup killed an unrelated process"
    finally:
        if victim.poll() is None:
            victim.kill()
        victim.wait(timeout=5)


@pytest.mark.asyncio
async def test_watch_task_does_not_push_or_wake_model(monkeypatch) -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
    _task("cmd_watch", proc.pid)
    rendered: list[str] = []

    def _record_build(task: BackgroundTask) -> str:
        rendered.append(task.task_id)
        return ""

    monkeypatch.setattr(background_notifier, "build_notification", _record_build)

    await background_notifier._watch_task("cmd_watch", poll_interval=0.05)
    proc.wait(timeout=5)

    task = get_background_task("cmd_watch")
    assert task is not None
    assert task.status in {"completed", "exited"}
    # The watcher only updates registry status. Notification rendering and
    # delivery belong to BackgroundTaskNotificationRail (per-model-call
    # injection), so the monitor never touches them.
    assert rendered == []
    assert task.notified is False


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


def test_collect_notifications_stop_after_consumption() -> None:
    """Notifications repeat per model call until consumed, then stop."""
    task = _task("cmd_once", 123, status="completed")

    notifications, reminder = collect_session_task_context(task.session_id)
    assert len(notifications) == 1
    assert reminder is None
    assert get_background_task("cmd_once").notified is True

    # Model consumed the output -> no further delivery.
    update_background_task("cmd_once", read=True)
    notifications, reminder = collect_session_task_context(task.session_id)
    assert notifications == []
    assert reminder is None


@pytest.mark.asyncio
async def test_watch_task_preserves_existing_terminal_state() -> None:
    _task("cmd_done", 99999999)
    update_background_task("cmd_done", status="completed", exit_code=7)

    await background_notifier._watch_task("cmd_done", poll_interval=0.05)

    current = get_background_task("cmd_done")
    assert current is not None
    assert current.status == "completed"
    assert current.exit_code == 7
