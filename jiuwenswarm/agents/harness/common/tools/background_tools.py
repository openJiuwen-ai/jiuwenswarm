# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Model-facing tools for inspecting and stopping background command tasks."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Literal

import psutil
from openjiuwen.core.foundation.tool import tool
from openjiuwen.core.sys_operation.shell_process_registry import (
    resolve_shell_session_id,
)

from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    BackgroundTask,
    get_background_task,
    list_background_tasks,
    update_background_task,
)

_MAX_READ_BYTES = 200_000
_MAX_WAIT_MS = 30_000
_TERMINAL_STATUSES = frozenset({"completed", "failed", "killed", "lost", "exited"})


def _session_id() -> str:
    return resolve_shell_session_id() or "default"


def _probe_exit_code(pid: int) -> int | None:
    try:
        return psutil.Process(pid).wait(timeout=0)
    except (psutil.NoSuchProcess, psutil.TimeoutExpired):
        return None
    except Exception:
        return None


def _refresh_status(task: BackgroundTask) -> str:
    if task.status in _TERMINAL_STATUSES:
        return task.status
    if task.pid is None:
        update_background_task(task.task_id, status="unknown")
        return "unknown"
    try:
        alive = psutil.pid_exists(task.pid)
    except Exception:
        alive = False
    if alive:
        return task.status if task.status in {"detached", "background"} else "running"
    exit_code = _probe_exit_code(task.pid)
    status = (
        "completed"
        if exit_code == 0
        else ("failed" if exit_code is not None else "exited")
    )
    changes: dict[str, object] = {"status": status}
    if exit_code is not None:
        changes["exit_code"] = exit_code
    update_background_task(task.task_id, **changes)
    task.status = status
    task.exit_code = exit_code if exit_code is not None else task.exit_code
    return status


def _read_output(
    path: str | None,
    offset: int,
    limit: int,
    mode: Literal["tail", "offset", "full"],
) -> tuple[str, int, bool, bool, int]:
    if not path or not os.path.isfile(path):
        return "", max(0, offset), True, False, 0
    bytes_total = os.path.getsize(path)
    if mode == "tail":
        start = max(0, bytes_total - limit)
        end = bytes_total
        eof = True
        truncated = False
    else:
        start = max(0, offset)
        end = min(bytes_total, start + limit)
        eof = end >= bytes_total
        truncated = not eof
    with open(path, "rb") as handle:
        handle.seek(start)
        data = handle.read(end - start)
        next_offset = handle.tell()
    content = data.decode("utf-8", errors="replace")
    return content, next_offset, eof, truncated, bytes_total


def _is_complete(status: str) -> bool:
    return status in _TERMINAL_STATUSES


def _task_payload(task: BackgroundTask, status: str) -> dict:
    return {
        "task_id": task.task_id,
        "session_id": task.session_id,
        "pid": task.pid,
        "status": status,
        "is_complete": _is_complete(status),
        "exit_code": task.exit_code,
        "elapsed_seconds": max(0.0, round(time.time() - task.started_at, 3)),
        "command": task.command,
        "cwd": task.cwd,
        "stdout_path": task.stdout_path,
        "stderr_path": task.stderr_path,
        "output_file": task.stdout_path,
        "output_stderr_file": task.stderr_path,
    }


async def _wait_for_terminal(task: BackgroundTask, wait_ms: int) -> int:
    wait_ms = max(0, min(int(wait_ms or 0), _MAX_WAIT_MS))
    deadline = time.monotonic() + wait_ms / 1000
    while wait_ms and not _is_complete(_refresh_status(task)):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(0.1, remaining))
    return wait_ms


async def _bash_output_impl(
    task_id: str,
    stream: Literal["stdout", "stderr", "both"] = "stdout",
    mode: Literal["tail", "offset", "full"] = "offset",
    offset: int = 0,
    limit: int = 20000,
    wait_ms: int = 0,
) -> str:
    task = get_background_task(task_id, session_id=_session_id())
    if task is None:
        return json.dumps(
            {"error": "task_not_found", "task_id": task_id},
            ensure_ascii=False,
            indent=2,
        )
    # The model has engaged with this task, so the completion-notice rail must
    # not keep nudging about it (see BackgroundTaskNotificationRail).
    task.read = True
    update_background_task(task_id, read=True)
    if stream not in ("stdout", "stderr", "both"):
        return json.dumps(
            {"error": "invalid_stream", "stream": stream},
            ensure_ascii=False,
            indent=2,
        )
    if mode not in ("tail", "offset", "full"):
        return json.dumps(
            {"error": "invalid_mode", "mode": mode},
            ensure_ascii=False,
            indent=2,
        )
    offset = max(0, int(offset or 0))
    limit = max(1, min(int(limit or 20000), _MAX_READ_BYTES))
    waited_ms = await _wait_for_terminal(task, wait_ms)
    status = _refresh_status(task)
    payload = _task_payload(task, status)
    if stream == "both":
        stdout, stdout_next, stdout_eof, stdout_trunc, stdout_total = _read_output(
            task.stdout_path, offset, limit, mode
        )
        stderr, stderr_next, stderr_eof, stderr_trunc, stderr_total = _read_output(
            task.stderr_path, offset, limit, mode
        )
        content = f"[stdout]\n{stdout}" if stdout else "[stdout]\n"
        if stderr:
            content += f"\n\n[stderr]\n{stderr}"
        payload.update(
            {
                "stream": "both",
                "content": content,
                "stdout": stdout,
                "stderr": stderr,
                "bytes_total": {"stdout": stdout_total, "stderr": stderr_total},
                "offset": offset,
                "next_offset": max(stdout_next, stderr_next),
                "next_offsets": {
                    "stdout": stdout_next,
                    "stderr": stderr_next,
                },
                "eof": stdout_eof and stderr_eof,
                "truncated": stdout_trunc or stderr_trunc,
            }
        )
    else:
        path = task.stdout_path if stream == "stdout" else task.stderr_path
        content, next_offset, eof, truncated, bytes_total = _read_output(
            path, offset, limit, mode
        )
        payload.update(
            {
                "stream": stream,
                "content": content,
                "bytes_total": bytes_total,
                "offset": offset,
                "next_offset": next_offset,
                "eof": eof,
                "truncated": truncated,
            }
        )
    payload.update(
        {
            "mode": mode,
            "limit": limit,
            "wait_ms": waited_ms,
            "hint": (
                "Call bash_output again with offset=next_offset to read more."
                if not payload.get("eof")
                else "No more output currently available for this stream."
            ),
        }
    )
    return json.dumps(payload, ensure_ascii=False, indent=2)


async def _bash_kill_impl(task_id: str) -> str:
    task = get_background_task(task_id, session_id=_session_id())
    if task is None:
        return json.dumps(
            {"error": "task_not_found", "task_id": task_id},
            ensure_ascii=False,
            indent=2,
        )
    pid = task.pid
    killed = False
    status = _refresh_status(task)
    if status in {"running", "detached", "background"} and pid is not None:
        try:
            proc = psutil.Process(pid)
            for child in reversed(proc.children(recursive=True)):
                try:
                    child.kill()
                except psutil.Error:
                    pass
            proc.kill()
            killed = True
            status = "killed"
        except psutil.NoSuchProcess:
            status = "exited"
        except psutil.Error as exc:
            return json.dumps(
                {
                    "error": "kill_failed",
                    "task_id": task_id,
                    "pid": pid,
                    "message": str(exc),
                },
                ensure_ascii=False,
                indent=2,
            )
    elif status in {"running", "detached", "background"} and pid is None:
        status = "unknown"
    update_background_task(task_id, status=status)
    payload = _task_payload(task, status)
    payload.update({"killed": killed})
    return json.dumps(payload, ensure_ascii=False, indent=2)


async def _bash_list_impl(include_finished: bool = True) -> str:
    session_id = _session_id()
    tasks = sorted(list_background_tasks(session_id), key=lambda item: item.started_at)
    items = []
    for task in tasks:
        # Refresh from the live process first: a finished task whose monitor
        # has not fired yet (or was never started) still gets an up-to-date
        # status, exit code included.
        status = _refresh_status(task)
        if not include_finished and status in _TERMINAL_STATUSES:
            continue
        payload = _task_payload(task, status)
        payload["read"] = task.read
        items.append(payload)
    result = {
        "session_id": session_id,
        "count": len(items),
        "tasks": items,
        "hint": (
            "Use bash_output(task_id=...) to read a task's output, or "
            "bash_kill(task_id=...) to stop and dismiss it."
        ),
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


@tool(
    name="bash_output",
    description=(
        "Read stdout/stderr from a background bash task by task_id. "
        "Supports stream=stdout|stderr|both, mode=tail|offset|full, offset, limit, "
        "and wait_ms to briefly wait for completion. "
        "Use this after a background command returns a task_id."
    ),
)
async def bash_output(
    task_id: str,
    stream: Literal["stdout", "stderr", "both"] = "stdout",
    mode: Literal["tail", "offset", "full"] = "offset",
    offset: int = 0,
    limit: int = 20000,
    wait_ms: int = 0,
) -> str:
    return await _bash_output_impl(task_id, stream, mode, offset, limit, wait_ms)


@tool(
    name="bash_kill",
    description=(
        "Terminate a background bash task and its process tree by task_id. "
        "Only tasks in the current session can be stopped."
    ),
)
async def bash_kill(task_id: str) -> str:
    return await _bash_kill_impl(task_id)


@tool(
    name="bash_list",
    description=(
        "List background bash tasks for the current session with task_id, command, "
        "status, exit code and output file paths. Use it to discover tasks that "
        "finished or are still running, e.g. before finishing your answer or when "
        "a task notification arrives."
    ),
)
async def bash_list(include_finished: bool = True) -> str:
    return await _bash_list_impl(include_finished)


__all__ = [
    "bash_kill",
    "bash_list",
    "bash_output",
    "_bash_kill_impl",
    "_bash_list_impl",
    "_bash_output_impl",
]
