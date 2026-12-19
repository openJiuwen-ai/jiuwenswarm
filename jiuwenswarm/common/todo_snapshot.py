# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Todo workspace snapshot helpers for frontend restore.

Reads the session ``todo.json`` without requiring a live DeepAgent, and
formats items the same way as
``JiuSwarmStreamEventRail._format_todos_for_frontend``.

Write location follows DeepAgent ``WorkspaceNode.TODO``:

- Single-agent **code** with a locked ``project_dir`` writes
  ``{project_dir}/todo/{session_id}/todo.json``.
- Work mode, code without a project, and team members keep the default
  ``~/.jiuwenswarm/agent/workspace/todo/{session_id}/todo.json`` (team
  members additionally use their own workspace; the session restore
  panel is driven by ``team.task``, not this file).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from agent_gateway.common.mode_matrix import is_code_profile_mode, is_team_mode, normalize_work_mode
from filelock import AsyncFileLock, FileLock, Timeout

from jiuwenswarm.common.paths import get_runtime_state_dir
from jiuwenswarm.common.paths import get_deepagent_todo_dir

_TODO_SNAPSHOT_LOCK_TIMEOUT = 0.25

_STATUS_TO_FRONTEND = {
    "pending": "pending",
    "waiting": "pending",
    "in_progress": "in_progress",
    "running": "in_progress",
    "completed": "completed",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}

# Items removed via todo ``delete`` are gone from the workspace by design;
# ``cancel`` keeps the item so the progress view can file it under "cancelled".
_DELETED_STATUSES = frozenset({"deleted"})


def _status_value(status: Any) -> str:
    """Accept SDK enums through their value without importing the SDK in Front."""
    value = getattr(status, "value", status)
    return str(value or "pending").lower()


def format_todos_for_frontend(todos_data: list[Any]) -> list[dict[str, Any]]:
    """Format todo items for frontend ``todo.updated`` payload.

    Accepts OpenJiuWen ``TodoItem`` objects or raw ``todo.json`` dicts.
    Cancelled items are kept with status ``cancelled``; deleted items are
    omitted. Task descriptions are preserved for live updates and history restore.
    """
    formatted: list[dict[str, Any]] = []
    for item in todos_data:
        if item is None:
            continue

        if isinstance(item, dict):
            status_raw = item.get("status", "pending")
            status_key = _status_value(status_raw)
            if status_key in _DELETED_STATUSES:
                continue
            todo_id = item.get("id")
            if todo_id is None or todo_id == "":
                continue
            content = item.get("content") if isinstance(item.get("content"), str) else ""
            description = item.get("description")
            active_form = item.get("activeForm")
            if not isinstance(active_form, str):
                active_form = content
            formatted.append(
                {
                    "id": str(todo_id),
                    "content": content,
                    "description": description if isinstance(description, str) else "",
                    "activeForm": active_form,
                    "status": _STATUS_TO_FRONTEND.get(status_key, "pending"),
                }
            )
            continue

        status = getattr(item, "status", None)
        status_value = _status_value(status)
        if status_value in _DELETED_STATUSES:
            continue

        todo_id = getattr(item, "id", None)
        if todo_id is None or todo_id == "":
            continue
        content = getattr(item, "content", "") or ""
        description = getattr(item, "description", None)
        active_form = getattr(item, "activeForm", None)
        if not isinstance(active_form, str):
            active_form = content if isinstance(content, str) else ""

        formatted.append(
            {
                "id": str(todo_id),
                "content": content if isinstance(content, str) else "",
                "description": description if isinstance(description, str) else "",
                "activeForm": active_form,
                "status": _STATUS_TO_FRONTEND.get(status_value, "pending"),
            }
        )
    return formatted


def session_uses_project_todo_dir(
    *,
    project_dir: str | None = None,
    work_mode: str | None = None,
    mode: str | None = None,
) -> bool:
    """Whether this session's harness todos live under ``{project_dir}/todo``.

    ``project_dir`` is locked on work, code, and team sessions alike. Only
    single-agent code actually roots DeepAgent workspace (and therefore
    ``todo.json``) at that directory. Work mode keeps the agent workspace;
    team members keep a per-member workspace and only move cwd.
    """
    if not str(project_dir or "").strip():
        return False
    if is_team_mode(mode):
        return False
    if normalize_work_mode(work_mode) == "code":
        return True
    return is_code_profile_mode(mode)


def todo_snapshot_candidate_paths(
    session_id: str,
    *,
    project_dir: str | None = None,
    work_mode: str | None = None,
    mode: str | None = None,
) -> list[Path]:
    """Return todo.json paths to try, most specific first."""
    sid = (session_id or "").strip()
    if not sid:
        return []

    candidates: list[Path] = []
    locked_project = str(project_dir or "").strip()
    if session_uses_project_todo_dir(
        project_dir=locked_project,
        work_mode=work_mode,
        mode=mode,
    ):
        candidates.append(Path(locked_project) / "todo" / sid / "todo.json")
    candidates.append(get_deepagent_todo_dir() / sid / "todo.json")

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        try:
            key = str(path.expanduser().resolve())
        except OSError:
            key = str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def _todo_lock_path(path: str | Path) -> Path:
    # Filesystem paths from the sandbox are identifiers here, never resolved
    # or opened by the AgentServer writer on the host.
    identity = str(PurePosixPath(str(path).replace("\\", "/")))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    directory = get_runtime_state_dir() / ".todo-locks"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory / f"{key}.lock"


@asynccontextmanager
async def todo_storage_lock(path: str) -> AsyncIterator[None]:
    """Serialize host-mediated access to a sandbox todo file across workers."""
    async with AsyncFileLock(str(_todo_lock_path(path)), timeout=30):
        yield


def _load_todo_json(path: Path) -> list[dict[str, Any]] | None:
    try:
        # A writer may already hold the lock while creating the first snapshot.
        with FileLock(str(_todo_lock_path(path)), timeout=_TODO_SNAPSHOT_LOCK_TIMEOUT):
            raw = json.loads(path.read_text(encoding="utf-8"))
    except Timeout:
        raise
    except Exception:
        return None
    if not isinstance(raw, list):
        return None
    return format_todos_for_frontend(raw)


def load_todo_snapshot_for_frontend(
    session_id: str,
    *,
    project_dir: str | None = None,
    work_mode: str | None = None,
    mode: str | None = None,
) -> list[dict[str, Any]] | None:
    """Load and format the session todo.json snapshot.

    Missing / unreadable / empty files return ``[]`` so callers can explicitly
    clear the frontend panel on session restore. A busy file returns ``None``
    so callers can skip the update and retain the current panel state.
    """
    sid = (session_id or "").strip()
    if not sid:
        return []

    for path in todo_snapshot_candidate_paths(
        sid,
        project_dir=project_dir,
        work_mode=work_mode,
        mode=mode,
    ):
        try:
            loaded = _load_todo_json(path)
        except Timeout:
            # A lower-priority file may contain an old snapshot.
            return None
        if loaded is not None:
            return loaded
    return []
