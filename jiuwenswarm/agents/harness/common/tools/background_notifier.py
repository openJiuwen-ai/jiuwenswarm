# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Completion notifications for background command tasks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from xml.sax.saxutils import escape

import psutil

from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    LARGE_OUTPUT_BYTES,
    TERMINAL_STATUSES,
    BackgroundTask,
    get_background_task,
    list_background_tasks,
    pid_owned_by_task,
    remove_background_tasks,
    update_background_task,
)

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 0.5
_MONITORS: dict[str, asyncio.Task] = {}

# Dedicated executor for monitor waits: one blocked thread per live task, so
# monitor waits never compete with the default executor's other users. 64
# concurrent background tasks are supported; beyond that, waits queue (status
# updates are delayed but nothing breaks).
_MONITOR_EXECUTOR = ThreadPoolExecutor(max_workers=64, thread_name_prefix="bg-task-monitor")


def _output_bytes(task: BackgroundTask) -> int | None:
    if not task.stdout_path:
        return None
    try:
        return os.path.getsize(task.stdout_path)
    except OSError:
        return None


def build_notification(task: BackgroundTask) -> str:
    status = task.status
    if status == "running":
        status = "exited"
    summary = f'Background command "{task.command[:160]}" {status}'
    if task.exit_code is not None:
        summary += f" with exit code {task.exit_code}"
    output_bytes = _output_bytes(task)
    lines = [
        "<task-notification>",
        f"<task-id>{escape(task.task_id)}</task-id>",
        f"<status>{escape(status)}</status>",
        f"<summary>{escape(summary)}</summary>",
    ]
    if task.exit_code is not None:
        lines.append(f"<exit-code>{task.exit_code}</exit-code>")
    if output_bytes is not None:
        lines.append(f"<output-bytes>{output_bytes}</output-bytes>")
    if task.stdout_path:
        lines.append(f"<output-file>{escape(task.stdout_path)}</output-file>")
    if task.stderr_path:
        lines.append(f"<output-stderr-file>{escape(task.stderr_path)}</output-stderr-file>")
    lines.append("</task-notification>")
    read_hint = (
        f'Use bash_output(task_id="{task.task_id}") to read the output if you '
        "need it; if you no longer need it, bash_kill(task_id) to stop these "
        "reminders."
    )
    if output_bytes is not None and output_bytes > LARGE_OUTPUT_BYTES:
        read_hint += (
            f" Output is large ({output_bytes} bytes) — prefer "
            f'bash_output(task_id="{task.task_id}", filter="error") '
            "and incremental offset reads."
        )
    lines.extend(
        [
            "",
            read_hint,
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
        # Never overwrite a kill verdict — the rail excludes "killed" from
        # delivery because the model already acted on the task. Re-read the
        # registry: the local snapshot may predate a late bash_kill.
        current = get_background_task(task_id)
        if current is not None and current.status in TERMINAL_STATUSES:
            return
        update_background_task(task_id, status="exited")
        return
    except Exception:
        proc_obj = None

    exit_code: int | None = None
    if proc_obj is not None:
        # Event-driven single wait: one dedicated-executor thread blocks on the
        # process handle until it exits — the return IS the exit event, with no
        # periodic wakeups. Killing the task also makes wait() return
        # immediately, and the killed-status guard below prevents overwriting
        # that state. On POSIX this is waitpid (our tasks are children of this
        # process); on Windows it is WaitForSingleObject on the held handle.
        loop = asyncio.get_running_loop()
        try:
            exit_code = await loop.run_in_executor(_MONITOR_EXECUTOR, proc_obj.wait)
        except psutil.NoSuchProcess:
            exit_code = None  # reaped elsewhere; still mark exited below
        except asyncio.CancelledError:
            raise
        except Exception:
            return
    else:
        # Fallback for a handle we could not open: poll liveness with the
        # same create_time ownership guard used by cleanup/bash_kill, so a
        # reused PID (or a long-gone process) cannot loop forever.
        while True:
            task = get_background_task(task_id)
            if task is None or task.status in TERMINAL_STATUSES:
                return
            try:
                proc = psutil.Process(pid)
                if proc.create_time() > task.started_at + 1.0:
                    break  # PID was recycled by an unrelated process
            except psutil.NoSuchProcess:
                break
            except psutil.Error:
                try:
                    if not psutil.pid_exists(pid):
                        break
                except Exception:
                    break
            await asyncio.sleep(poll_interval)

    # The kill/refresh paths stamp terminal states themselves; never overwrite
    # an already-terminal verdict or erase a known exit code.
    task = get_background_task(task_id)
    if task is None or task.status in TERMINAL_STATUSES:
        return
    status = "completed" if exit_code == 0 else ("failed" if exit_code is not None else "exited")
    changes: dict[str, object] = {"status": status}
    if exit_code is not None:
        changes["exit_code"] = exit_code
    update_background_task(task_id, **changes)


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
    parents: set[str] = set()
    for path in (task.stdout_path, task.stderr_path):
        if not path:
            continue
        try:
            os.remove(path)
        except OSError:
            pass
        parent = os.path.dirname(path)
        if parent and os.path.basename(parent).startswith("openjiuwen-cmd-"):
            parents.add(parent)
    for parent in parents:
        try:
            os.rmdir(parent)
        except OSError:
            pass


def _pid_owned_by_task(task: BackgroundTask) -> bool:
    return pid_owned_by_task(task)


async def cleanup_background_tasks(session_id: str) -> int:
    tasks = list_background_tasks(session_id)
    for task in tasks:
        cancel_background_monitor(task.task_id)
        if task.pid is not None and task.status not in TERMINAL_STATUSES:
            # Only non-terminal tasks can still own a live process, and only
            # its own process (not a reused PID) may be killed.
            if _pid_owned_by_task(task):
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
