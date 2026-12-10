# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-scoped registry for background command tasks."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Iterable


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


def register_background_task(task: BackgroundTask) -> BackgroundTask:
    with _LOCK:
        _TASKS[task.task_id] = task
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
    "get_background_task",
    "list_background_tasks",
    "register_background_task",
    "remove_background_tasks",
    "reset_background_tasks",
    "update_background_task",
]
