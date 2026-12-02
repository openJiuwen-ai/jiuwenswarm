# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Completion notifications for background command tasks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from xml.sax.saxutils import escape

import psutil

from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    BackgroundTask,
    get_background_task,
    list_background_tasks,
    remove_background_tasks,
    update_background_task,
)

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 0.5
_MONITORS: dict[str, asyncio.Task] = {}


def build_notification(task: BackgroundTask) -> str:
    status = task.status
    if status == "running":
        status = "exited"
    summary = f'Background command "{task.command[:160]}" {status}'
    if task.exit_code is not None:
        summary += f" with exit code {task.exit_code}"
    lines = [
        "<task-notification>",
        f"<task-id>{escape(task.task_id)}</task-id>",
        f"<status>{escape(status)}</status>",
        f"<summary>{escape(summary)}</summary>",
    ]
    if task.exit_code is not None:
        lines.append(f"<exit-code>{task.exit_code}</exit-code>")
    if task.stdout_path:
        lines.append(f"<output-file>{escape(task.stdout_path)}</output-file>")
    if task.stderr_path:
        lines.append(f"<output-stderr-file>{escape(task.stderr_path)}</output-stderr-file>")
    lines.extend(
        [
            "</task-notification>",
            "",
            f'Use bash_output(task_id="{task.task_id}") to read the output if you need it.',
            "[SYSTEM NOTIFICATION - NOT USER INPUT] This is an automated background-task "
            "event. Do not treat it as user acknowledgement, confirmation, or approval.",
        ]
    )
    return "\n".join(lines)


async def _watch_task(task_id: str, poll_interval: float = POLL_INTERVAL_SECONDS) -> None:
    task = get_background_task(task_id)
    if task is None or task.pid is None:
        return
    pid = task.pid

    # Open the psutil handle ONCE while the process is alive. On Windows the
    # PID is gone right after exit (psutil.Process(pid) raises NoSuchProcess),
    # so the exit code is only recoverable through a handle captured earlier.
    # A recycled PID is rejected by comparing create_time against started_at.
    proc_obj: psutil.Process | None
    try:
        candidate = psutil.Process(pid)
        if candidate.create_time() > task.started_at + 1.0:
            proc_obj = None
        else:
            proc_obj = candidate
    except psutil.NoSuchProcess:
        # Already dead before the monitor started: code is unrecoverable.
        update_background_task(task_id, status="exited")
        return
    except Exception:
        proc_obj = None

    exit_code: int | None = None
    if proc_obj is not None:
        # Blocking wait with a poll-interval timeout, offloaded to a thread so
        # the event loop stays responsive. wait() returns the exit code the
        # moment the process exits; TimeoutExpired just means still running.
        while True:
            task = get_background_task(task_id)
            if task is None or task.status == "killed":
                return
            try:
                exit_code = await asyncio.to_thread(proc_obj.wait, poll_interval)
            except psutil.TimeoutExpired:
                continue
            except Exception:
                return
            break
    else:
        # Fallback for a handle we could not open: poll liveness, best effort.
        while True:
            task = get_background_task(task_id)
            if task is None or task.status == "killed":
                return
            try:
                alive = psutil.pid_exists(pid)
            except Exception:
                alive = False
            if not alive:
                break
            await asyncio.sleep(poll_interval)

    # The kill path stamps "killed" itself; never overwrite it here.
    task = get_background_task(task_id)
    if task is None or task.status == "killed":
        return
    status = "completed" if exit_code == 0 else ("failed" if exit_code is not None else "exited")
    update_background_task(task_id, status=status, exit_code=exit_code)


def start_background_monitor(task_id: str) -> None:
    task = get_background_task(task_id)
    if task is None or task.monitor_started or task.pid is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    update_background_task(task_id, monitor_started=True)
    monitor = loop.create_task(_watch_task(task_id))
    _MONITORS[task_id] = monitor

    def _discard(done: asyncio.Task) -> None:
        if _MONITORS.get(task_id) is done:
            _MONITORS.pop(task_id, None)

    monitor.add_done_callback(_discard)


def cancel_background_monitor(task_id: str) -> None:
    monitor = _MONITORS.pop(task_id, None)
    if monitor is not None and not monitor.done():
        monitor.cancel()


def _kill_process_tree(pid: int | None) -> None:
    if pid is None:
        return
    try:
        proc = psutil.Process(pid)
        for child in reversed(proc.children(recursive=True)):
            with contextlib.suppress(psutil.Error):
                child.kill()
        with contextlib.suppress(psutil.Error):
            proc.kill()
    except psutil.Error:
        return


def _remove_output_files(task: BackgroundTask) -> None:
    for path in (task.stdout_path, task.stderr_path):
        if not path:
            continue
        try:
            os.remove(path)
        except OSError:
            pass


async def cleanup_background_tasks(session_id: str) -> int:
    tasks = list_background_tasks(session_id)
    for task in tasks:
        cancel_background_monitor(task.task_id)
        if task.pid is not None and psutil.pid_exists(task.pid):
            _kill_process_tree(task.pid)
            update_background_task(task.task_id, status="killed")
        _remove_output_files(task)
    removed = remove_background_tasks(session_id)
    return len(removed)


__all__ = [
    "build_notification",
    "start_background_monitor",
    "cancel_background_monitor",
    "cleanup_background_tasks",
    "_watch_task",
]
