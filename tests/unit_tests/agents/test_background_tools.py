# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys

import pytest

from jiuwenswarm.agents.harness.common.tools import background_tools
from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    BackgroundTask,
    get_background_task,
    register_background_task,
    reset_background_tasks,
    update_background_task,
)
from jiuwenswarm.agents.harness.common.rails.background_notification_rail import (
    collect_pending_notifications,
)


@pytest.fixture(autouse=True)
def _reset_background_tasks():
    reset_background_tasks()
    yield
    reset_background_tasks()


def _register(tmp_path, task_id: str = "t1", session_id: str = "default", pid: int | None = None):
    stdout_path = tmp_path / f"{task_id}.stdout.log"
    stderr_path = tmp_path / f"{task_id}.stderr.log"
    stdout_path.write_text("abcdef", encoding="utf-8")
    stderr_path.write_text("err", encoding="utf-8")
    register_background_task(
        BackgroundTask(
            task_id=task_id,
            session_id=session_id,
            pid=pid if pid is not None else os.getpid(),
            command="echo test",
            cwd=str(tmp_path),
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
        )
    )
    return stdout_path, stderr_path


@pytest.mark.asyncio
async def test_bash_output_reads_incrementally(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    _register(tmp_path)

    first = json.loads(await background_tools._bash_output_impl("t1", limit=3))
    assert first["content"] == "abc"
    assert first["next_offset"] == 3
    assert first["eof"] is False

    second = json.loads(
        await background_tools._bash_output_impl(
            "t1", offset=first["next_offset"], limit=10
        )
    )
    assert second["content"] == "def"
    assert second["eof"] is True

    stderr = json.loads(await background_tools._bash_output_impl("t1", stream="stderr"))
    assert stderr["content"] == "err"


@pytest.mark.asyncio
async def test_bash_output_rejects_other_session(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "session-a")
    _register(tmp_path, session_id="session-b")

    payload = json.loads(await background_tools._bash_output_impl("t1"))
    assert payload["error"] == "task_not_found"


@pytest.mark.asyncio
async def test_bash_output_rejects_invalid_stream(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    _register(tmp_path)

    payload = json.loads(await background_tools._bash_output_impl("t1", stream="invalid"))
    assert payload["error"] == "invalid_stream"


@pytest.mark.asyncio
async def test_bash_output_running_read_keeps_completion_notification(monkeypatch, tmp_path) -> None:
    """Reading a still-running task must not stop the completion-notice rail."""
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    _register(tmp_path, task_id="t_run")

    await background_tools._bash_output_impl("t_run")
    assert get_background_task("t_run").read is False

    # once the task reaches a terminal state, the read stops the nudges
    update_background_task("t_run", status="completed")
    await background_tools._bash_output_impl("t_run")
    assert get_background_task("t_run").read is True


def test_bash_output_both_filter_divergence_hint(monkeypatch, tmp_path) -> None:
    """both+filter with divergent per-stream cursors must guide per-stream reads."""
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    stdout_path = tmp_path / "t_div.stdout.log"
    stderr_path = tmp_path / "t_div.stderr.log"
    stdout_path.write_text("\n".join(f"match {i}" for i in range(500)), encoding="utf-8")
    stderr_path.write_text("noise\n" * 300, encoding="utf-8")
    register_background_task(
        BackgroundTask(
            task_id="t_div",
            session_id="default",
            pid=None,
            command="x",
            cwd=str(tmp_path),
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            status="completed",
        )
    )

    payload = json.loads(
        asyncio.run(background_tools._bash_output_impl("t_div", stream="both", filter="match", max_matches=200))
    )
    assert payload["match_count"] == 200
    assert payload["matches_capped"] is True
    assert payload["next_offsets"]["stdout"] != payload["next_offsets"]["stderr"]
    assert "next_offsets.stdout" in payload["hint"]
    assert "next_offsets.stderr" in payload["hint"]


@pytest.mark.asyncio
async def test_bash_output_rejects_invalid_mode(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    _register(tmp_path)

    payload = json.loads(await background_tools._bash_output_impl("t1", mode="invalid"))
    assert payload["error"] == "invalid_mode"


@pytest.mark.asyncio
async def test_bash_output_reads_both_streams(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    _register(tmp_path)

    payload = json.loads(await background_tools._bash_output_impl("t1", stream="both"))
    assert payload["stdout"] == "abcdef"
    assert payload["stderr"] == "err"
    assert payload["next_offsets"] == {"stdout": 6, "stderr": 3}
    assert payload["eof"] is True


@pytest.mark.asyncio
async def test_bash_kill_terminates_process_tree(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _register(tmp_path, pid=proc.pid)
        payload = json.loads(await background_tools._bash_kill_impl("t1"))
        assert payload["killed"] is True
        assert payload["status"] == "killed"
        proc.wait(timeout=5)
        assert proc.returncode is not None
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.asyncio
async def test_bash_kill_rejects_other_session(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "session-a")
    _register(tmp_path, session_id="session-b")

    payload = json.loads(await background_tools._bash_kill_impl("t1"))
    assert payload["error"] == "task_not_found"


@pytest.mark.asyncio
async def test_bash_kill_dismisses_finished_task_notification(
    monkeypatch, tmp_path
) -> None:
    """Killing an already-finished task marks it consumed: the rail stops
    re-injecting its completion notification on every model call."""
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    _register(tmp_path)
    update_background_task("t1", status="completed", exit_code=0)
    assert collect_pending_notifications("default")  # delivered before the kill

    payload = json.loads(await background_tools._bash_kill_impl("t1"))
    assert payload["killed"] is False
    assert payload["status"] == "completed"

    task = get_background_task("t1")
    assert task is not None
    assert task.read is True
    assert collect_pending_notifications("default") == []


@pytest.mark.asyncio
async def test_filter_is_literal_not_regex(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    stdout_path = tmp_path / "t_lit.stdout.log"
    stdout_path.write_text("a.b\naXb\nerror: boom\n", encoding="utf-8")
    register_background_task(
        BackgroundTask(
            task_id="t_lit",
            session_id="default",
            pid=None,
            command="x",
            cwd=str(tmp_path),
            stdout_path=str(stdout_path),
            status="completed",
        )
    )

    payload = json.loads(
        await background_tools._bash_output_impl("t_lit", filter="a.b")
    )
    assert payload["match_count"] == 1
    assert payload["matches"][0]["text"] == "a.b"


@pytest.mark.asyncio
async def test_full_mode_reads_remaining_up_to_read_cap(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    stdout_path = tmp_path / "t_full.stdout.log"
    stdout_path.write_text("x" * 50, encoding="utf-8")
    register_background_task(
        BackgroundTask(
            task_id="t_full",
            session_id="default",
            pid=None,
            command="x",
            cwd=str(tmp_path),
            stdout_path=str(stdout_path),
            status="completed",
        )
    )

    payload = json.loads(
        await background_tools._bash_output_impl("t_full", mode="full", limit=10)
    )
    assert len(payload["content"]) == 50
    assert payload["eof"] is True


@pytest.mark.asyncio
async def test_pidless_task_becomes_lost_and_not_reminded(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(background_tools, "resolve_shell_session_id", lambda: "default")
    _register(tmp_path, task_id="t_lost", pid=None)
    # _register passes pid if not None; force None by updating.
    update_background_task("t_lost", pid=None)

    payload = json.loads(await background_tools._bash_output_impl("t_lost"))
    assert payload["status"] == "lost"
    task = get_background_task("t_lost")
    assert task is not None
    assert task.read is True
    from jiuwenswarm.agents.harness.common.rails.background_notification_rail import (
        collect_session_task_context,
    )

    notifications, reminder = collect_session_task_context("default")
    assert notifications == []
    assert reminder is None


def test_background_task_registry_evicts_old_terminal_tasks(tmp_path) -> None:
    from jiuwenswarm.agents.harness.common.tools.background_tasks import (
        MAX_TASKS_PER_SESSION,
        list_background_tasks,
    )

    for index in range(MAX_TASKS_PER_SESSION + 3):
        task = BackgroundTask(
            task_id=f"evict_{index}",
            session_id="session-evict",
            pid=None,
            command="x",
            cwd=str(tmp_path),
            status="completed",
            read=(index < 2),
            started_at=float(index),
        )
        register_background_task(task)
    tasks = list_background_tasks("session-evict")
    assert len(tasks) == MAX_TASKS_PER_SESSION
    # Oldest read terminal tasks were evicted first.
    assert "evict_0" not in {t.task_id for t in tasks}
    assert "evict_1" not in {t.task_id for t in tasks}
