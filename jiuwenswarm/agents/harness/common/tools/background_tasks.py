# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-scoped registry for background command tasks."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Iterable

import psutil


@dataclass
class BackgroundTask:
    task_id: str
    session_id: str
    pid: int | None
    command: str
    cwd: str
    stdout_path: str | None = None
    stderr_path: str | None = None
    status: str = "running"
    started_at: float = field(default_factory=time.time)
    tool_call_id: str | None = None
    request_id: str = ""
    channel_id: str = ""
    metadata: dict = field(default_factory=dict)
    exit_code: int | None = None
    notified: bool = False
    read: bool = False
    monitor_started: bool = False


_TASKS: dict[str, BackgroundTask] = {}
_LOCK = threading.Lock()

# Shared policy constant: above this many bytes, reading guidance switches to
# "prefer filter / incremental offsets" (used by bash_output hints, the
# DETACHED next_actions, and completion notifications).
LARGE_OUTPUT_BYTES = 100_000

# Single source of truth for terminal task statuses across tools/notifier/rail.
TERMINAL_STATUSES = frozenset({"completed", "failed", "killed", "lost", "exited"})
# Per-session retention cap: only terminal tasks are evicted (oldest read ones
# first), live tasks are never dropped.
MAX_TASKS_PER_SESSION = 100


def pid_owned_by_task(task: BackgroundTask) -> bool:
    """True when task.pid still refers to the process this task launched.

    Windows reuses PIDs aggressively: a bare pid_exists check hits whoever
    owns the recycled PID. A recycled process always has a newer create_time
    than the task's start, so it must never be killed or reported.
    """
    if task.pid is None:
        return False
    try:
        proc = psutil.Process(task.pid)
    except psutil.Error:
        return False
    try:
        return proc.create_time() <= task.started_at + 1.0
    except psutil.Error:
        return False


def _remove_task_files(tasks: Iterable[BackgroundTask]) -> None:
    for task in tasks:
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


def _evict_terminal_tasks_locked(session_id: str) -> list[BackgroundTask]:
    session_tasks = [t for t in _TASKS.values() if t.session_id == session_id]
    excess = len(session_tasks) - MAX_TASKS_PER_SESSION
    if excess <= 0:
        return []
    terminal = sorted(
        (t for t in session_tasks if t.status in TERMINAL_STATUSES),
        key=lambda t: (0 if t.read else 1, t.started_at),
    )
    evicted = terminal[:excess]
    for task in evicted:
        _TASKS.pop(task.task_id, None)
    return evicted


def register_background_task(task: BackgroundTask) -> BackgroundTask:
    evicted: list[BackgroundTask] = []
    with _LOCK:
        _TASKS[task.task_id] = task
        evicted = _evict_terminal_tasks_locked(task.session_id)
    if evicted:
        _remove_task_files(evicted)
    return task


def get_background_task(task_id: str, session_id: str | None = None) -> BackgroundTask | None:
    with _LOCK:
        task = _TASKS.get(task_id)
    if task is None:
        return None
    if session_id is not None and task.session_id != session_id:
        return None
    return task


def list_background_tasks(session_id: str | None = None) -> list[BackgroundTask]:
    with _LOCK:
        tasks = list(_TASKS.values())
    if session_id is None:
        return tasks
    return [task for task in tasks if task.session_id == session_id]


def update_background_task(task_id: str, **changes) -> BackgroundTask | None:
    with _LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            return None
        for key, value in changes.items():
            if hasattr(task, key):
                setattr(task, key, value)
        return task


def remove_background_tasks(session_id: str) -> Iterable[BackgroundTask]:
    with _LOCK:
        removed = [task for task in _TASKS.values() if task.session_id == session_id]
        for task in removed:
            _TASKS.pop(task.task_id, None)
        return removed


def reset_background_tasks() -> None:
    with _LOCK:
        _TASKS.clear()


__all__ = [
    "BackgroundTask",
    "LARGE_OUTPUT_BYTES",
    "MAX_TASKS_PER_SESSION",
    "TERMINAL_STATUSES",
    "get_background_task",
    "list_background_tasks",
    "pid_owned_by_task",
    "register_background_task",
    "remove_background_tasks",
    "reset_background_tasks",
    "update_background_task",
]
