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
    LARGE_OUTPUT_BYTES,
    TERMINAL_STATUSES,
    BackgroundTask,
    get_background_task,
    list_background_tasks,
    pid_owned_by_task,
    update_background_task,
)

try:
    from openjiuwen.core.sys_operation.local.output_encoding import (
        decode_command_output as _decode_capture,
    )
except ImportError:  # older pinned openjiuwen before the heuristic decoder
    def _decode_capture(data: bytes, encoding: str | None = None) -> str:
        return data.decode(encoding or "utf-8", errors="replace")

_MAX_READ_BYTES = 200_000
_TERMINAL_STATUSES = TERMINAL_STATUSES
# filter scan policy (literal substring matching; no regex engine involved)
_MAX_FILTER_MATCHES = 1_000
_MAX_FILTER_LINE_CHARS = 2_000
_MAX_FILTER_CONTENT_CHARS = 60_000
_MAX_SCAN_BYTES = 50_000_000
_FILTER_CHUNK_BYTES = 1 << 16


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
        update_background_task(task.task_id, status="lost")
        return "lost"
    if pid_owned_by_task(task):
        return task.status if task.status in {"detached", "background"} else "running"
    # Process is gone or the PID has been recycled by an unrelated process.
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
    content = _decode_capture(data)
    return content, next_offset, eof, truncated, bytes_total


def _is_complete(status: str) -> bool:
    return status in _TERMINAL_STATUSES


def _count_lines_before(path: str, offset: int) -> int:
    """Count newlines in [0, offset) so filter matches can carry absolute line numbers."""
    if offset <= 0:
        return 0
    count = 0
    with open(path, "rb") as handle:
        remaining = offset
        while remaining > 0:
            chunk = handle.read(min(_FILTER_CHUNK_BYTES, remaining))
            if not chunk:
                break
            count += chunk.count(b"\n")
            remaining -= len(chunk)
    return count


def _filter_output(
    path: str | None,
    offset: int,
    needle: str,
    max_matches: int,
) -> dict:
    """Stream lines from offset, keep literal-substring matches up to max_matches.

    Scans incrementally in chunks (never loads the whole file) and stops at
    eof, the match cap, or the byte-scan cap — whichever comes first.
    ``next_offset`` is the end of the last fully consumed line, so continuing
    from there never skips or repeats content.
    """
    result = {
        "matches": [],
        "content": "",
        "next_offset": offset,
        "eof": True,
        "matches_capped": False,
        "scan_truncated": False,
        "bytes_total": 0,
    }
    if not path or not os.path.isfile(path):
        return result
    bytes_total = os.path.getsize(path)
    result["bytes_total"] = bytes_total
    if offset >= bytes_total:
        result["next_offset"] = bytes_total
        return result

    line_no = _count_lines_before(path, offset)
    matches: list[dict] = []
    content_chars = 0
    capped = False
    truncated = False
    consumed = offset
    with open(path, "rb") as handle:
        handle.seek(offset)
        buf = b""
        pos = offset
        while True:
            chunk = handle.read(_FILTER_CHUNK_BYTES)
            if not chunk:
                break
            pos += len(chunk)
            buf += chunk
            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    break
                line = buf[:nl]
                buf = buf[nl + 1:]
                consumed = pos - len(buf)
                line_no += 1
                if line.endswith(b"\r"):  # CRLF endings: keep the text clean
                    line = line[:-1]
                text = _decode_capture(line)
                if needle in text:
                    if len(text) > _MAX_FILTER_LINE_CHARS:
                        text = text[:_MAX_FILTER_LINE_CHARS] + " ...[truncated]"
                    matches.append({"line": line_no, "text": text})
                    content_chars += len(text) + 1
                    if len(matches) >= max_matches or content_chars >= _MAX_FILTER_CONTENT_CHARS:
                        capped = True
                        break
            if capped:
                break
            if pos - offset >= _MAX_SCAN_BYTES:
                truncated = True
                break
        if not capped and not truncated and buf:
            # final line without trailing newline
            line_no += 1
            consumed = pos
            if buf.endswith(b"\r"):
                buf = buf[:-1]
            text = _decode_capture(buf)
            if needle in text:
                if len(text) > _MAX_FILTER_LINE_CHARS:
                    text = text[:_MAX_FILTER_LINE_CHARS] + " ...[truncated]"
                matches.append({"line": line_no, "text": text})

    result.update(
        {
            "matches": matches,
            "content": "\n".join(f"{m['line']}: {m['text']}" for m in matches),
            "next_offset": consumed,
            "eof": not capped and not truncated,
            "matches_capped": capped,
            "scan_truncated": truncated,
        }
    )
    return result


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


def _read_hint(payload: dict, bytes_total: int, status: str) -> str:
    """Conditional reading guidance, keyed on task state.

    - Still running: do NOT poll — go do other work, the completion notification
      arrives on its own; bash_kill if the content already suffices.
    - Terminal: guide incremental/filter reads for large or truncated output.
    """
    if status in ("running", "detached", "background"):
        elapsed = int(payload.get("elapsed_seconds") or 0)
        return (
            f"Task is still running (elapsed ~{elapsed}s). Do not poll in a "
            "loop: go do other work — a completion notification arrives when "
            "it finishes. Read again later for progress, or bash_kill if you "
            "no longer need it."
        )
    if status == "lost":
        return (
            "Task has no tracked process (lost); it will not complete or "
            "notify. Existing output files may still be readable."
        )
    if (
        payload.get("stream") == "both"
        and (payload.get("matches_capped") or payload.get("scan_truncated"))
        and payload.get("next_offsets")
        and payload["next_offsets"].get("stdout") != payload["next_offsets"].get("stderr")
    ):
        # both+filter: one stream stopped mid-way (cap/scan limit) while the
        # other reached EOF, so the unified next_offset (max) would skip the
        # shorter stream's unconsumed matches. Guide per-stream continuation.
        no = payload["next_offsets"]
        return (
            "stdout and stderr read cursors diverged (one stream hit its "
            "match cap or scan limit). Continue per stream: offset="
            f"next_offsets.stdout ({no.get('stdout')}) for stdout and "
            f"offset=next_offsets.stderr ({no.get('stderr')}) for stderr — "
            "the unified next_offset would skip unread matches on the "
            "shorter stream."
        )
    if payload.get("matches_capped") or payload.get("scan_truncated"):
        return (
            "Scan stopped early (match cap or scan limit) — continue with "
            "offset=next_offset to scan the rest."
        )
    if bytes_total > LARGE_OUTPUT_BYTES:
        return (
            f"Output is large ({bytes_total} bytes). Prefer filter='error' "
            "(literal substring matching, e.g. 'error' or 'failed') to extract "
            "relevant lines, mode=tail for the latest status, and "
            "offset=next_offset to continue incrementally — avoid reading everything."
        )
    if not payload.get("eof"):
        return (
            "Output continues — call bash_output again with offset=next_offset "
            "to read more."
        )
    return "Task finished; this is the complete available output."


async def _bash_output_impl(
    task_id: str,
    stream: Literal["stdout", "stderr", "both"] = "stdout",
    mode: Literal["tail", "offset", "full"] = "offset",
    offset: int = 0,
    limit: int = 20000,
    filter: str | None = None,
    max_matches: int = 200,
) -> str:
    task = get_background_task(task_id, session_id=_session_id())
    if task is None:
        return json.dumps(
            {"error": "task_not_found", "task_id": task_id},
            ensure_ascii=False,
            indent=2,
        )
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
    requested_limit = int(limit or 20000)
    # mode="full" means "all remaining output up to the hard read cap";
    # offset/tail still honour the caller's limit.
    limit = _MAX_READ_BYTES if mode == "full" else max(1, min(requested_limit, _MAX_READ_BYTES))
    status = _refresh_status(task)
    payload = _task_payload(task, status)
    # The model has engaged with this task. Only a finished task stops the
    # completion-notice rail: reading a still-running task must not swallow
    # its completion notification — the running-task hint explicitly promises
    # the notification will arrive (see _read_hint).
    if status in _TERMINAL_STATUSES:
        task.read = True
        update_background_task(task_id, read=True)

    if filter is not None:
        needle = str(filter)
        max_matches = max(1, min(int(max_matches or 200), _MAX_FILTER_MATCHES))
        if stream == "both":
            s_out = await asyncio.to_thread(
                _filter_output, task.stdout_path, offset, needle, max_matches
            )
            s_err = await asyncio.to_thread(
                _filter_output, task.stderr_path, offset, needle, max_matches
            )
            content = "[stdout]\n" + (s_out["content"] or "")
            if s_err["content"]:
                content += f"\n\n[stderr]\n{s_err['content']}"
            payload.update(
                {
                    "stream": "both",
                    "filter": filter,
                    "content": content,
                    "matches": {"stdout": s_out["matches"], "stderr": s_err["matches"]},
                    "match_count": len(s_out["matches"]) + len(s_err["matches"]),
                    "matches_capped": s_out["matches_capped"] or s_err["matches_capped"],
                    "scan_truncated": s_out["scan_truncated"] or s_err["scan_truncated"],
                    "bytes_total": {"stdout": s_out["bytes_total"], "stderr": s_err["bytes_total"]},
                    "offset": offset,
                    "next_offset": max(s_out["next_offset"], s_err["next_offset"]),
                    "next_offsets": {"stdout": s_out["next_offset"], "stderr": s_err["next_offset"]},
                    "eof": s_out["eof"] and s_err["eof"],
                }
            )
            hint_bytes = max(s_out["bytes_total"], s_err["bytes_total"])
        else:
            path = task.stdout_path if stream == "stdout" else task.stderr_path
            s = await asyncio.to_thread(
                _filter_output, path, offset, needle, max_matches
            )
            payload.update(
                {
                    "stream": stream,
                    "filter": filter,
                    "content": s["content"],
                    "matches": s["matches"],
                    "match_count": len(s["matches"]),
                    "matches_capped": s["matches_capped"],
                    "scan_truncated": s["scan_truncated"],
                    "bytes_total": s["bytes_total"],
                    "offset": offset,
                    "next_offset": s["next_offset"],
                    "eof": s["eof"],
                }
            )
            hint_bytes = s["bytes_total"]
        payload.update(
            {
                "mode": "filter",
                "max_matches": max_matches,
                "hint": _read_hint(payload, hint_bytes, status),
            }
        )
        return json.dumps(payload, ensure_ascii=False, indent=2)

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
    hint_bytes = (
        max(payload["bytes_total"].values())
        if isinstance(payload.get("bytes_total"), dict)
        else int(payload.get("bytes_total") or 0)
    )
    payload.update(
        {
            "mode": mode,
            "limit": limit,
            "hint": _read_hint(payload, hint_bytes, status),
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
        else:
            # PID-reuse guard: a recycled PID belongs to someone else's
            # process — treat the task as exited instead of killing it.
            try:
                reused = proc.create_time() > task.started_at + 1.0
            except psutil.Error:
                reused = True
            if reused:
                status = "exited"
            else:
                try:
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
        status = "lost"
    # Killing is also how the model dismisses an already-finished task: the
    # completion notification tells it bash_kill stops the reminders, so a
    # terminal task must be marked consumed here. Without read=True the rail
    # re-injects the same notification on every model call.
    update_background_task(task_id, status=status, read=True)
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
        "and filter=<literal text> with max_matches to extract lines containing "
        "that substring (e.g. 'error' or 'failed') from large outputs. "
        "mode=full reads all remaining output up to the 200KB read cap. "
        "For long-running tasks prefer filter, mode=tail, or incremental offset "
        "reads instead of pulling everything. This is a snapshot read: if the "
        "task is still running, go do other work — a completion notification "
        "arrives when it finishes. Do not poll in a loop. "
        "Use this after a background command returns a task_id."
    ),
)
async def bash_output(
    task_id: str,
    stream: Literal["stdout", "stderr", "both"] = "stdout",
    mode: Literal["tail", "offset", "full"] = "offset",
    offset: int = 0,
    limit: int = 20000,
    filter: str | None = None,
    max_matches: int = 200,
) -> str:
    return await _bash_output_impl(
        task_id, stream, mode, offset, limit, filter, max_matches
    )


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
