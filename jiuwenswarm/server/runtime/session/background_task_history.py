# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded, redacted display history for one Web session. Never restores processes."""

from typing import Any

from jiuwenswarm.server.runtime.session import lifecycle

_FILENAME = "background_tasks.json"
_MAX_FINISHED = 128


def load(session_id: str, user_id: str) -> tuple[str, list[dict[str, Any]]]:
    path = lifecycle.resolve_session(session_id, must_exist=False) / _FILENAME
    if path.is_symlink():
        raise PermissionError
    data = lifecycle.read_json(path)
    if not data:
        return "", []
    if data.get("user_id") != user_id:
        raise PermissionError
    return data["agent_id"], data["tasks"]


def update(
    session_id: str, user_id: str, agent_id: str, *,
    finished: tuple[dict[str, Any], ...] = (), remove: str | None = None,
) -> bool:
    """Merge completed rows or remove one, without recreating a deleted session."""
    with lifecycle.resource_lock("session", session_id):
        owner, rows = load(session_id, user_id)
        if owner and owner != agent_id:
            raise PermissionError
        tasks = {row["task_id"]: row for row in rows}
        if remove is not None:
            if tasks.pop(remove, None) is None:
                return False
        else:
            tasks.update((row["task_id"], row) for row in finished)
        retained = list(tasks.values())[-_MAX_FINISHED:]
        if retained == rows:
            return False
        lifecycle.write_guard(session_id)
        path = lifecycle.resolve_session(session_id) / _FILENAME
        lifecycle.atomic_json(path, {"user_id": user_id, "agent_id": agent_id, "tasks": retained})
        return True
