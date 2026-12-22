# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Process-wide project locks for Long Horizon runs.

Each Team session owns its own ``BackgroundTaskController``, so a per-controller
lock could not stop two sessions from running LH on the same project. The lock
table here is shared by the whole process and is only taken with a
non-blocking check, because it is called from SwarmFlow's synchronous
``register`` callback.
"""

from __future__ import annotations

import os
import threading

_LOCK = threading.Lock()
_HOLDERS: dict[str, str] = {}


def _key(project_dir: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(project_dir)))


def try_acquire(project_dir: str | os.PathLike[str], run_id: str) -> bool:
    """Take the project lock for ``run_id`` without waiting.

    Args:
        project_dir: The project the run will modify.
        run_id: The SwarmFlow run id taking the lock.

    Returns:
        ``True`` when the lock is now (or already) held by ``run_id``.
    """
    key = _key(project_dir)
    with _LOCK:
        holder = _HOLDERS.get(key)
        if holder is not None and holder != run_id:
            return False
        _HOLDERS[key] = run_id
        return True


def release(project_dir: str | os.PathLike[str], run_id: str) -> None:
    """Release the project lock if ``run_id`` holds it (idempotent)."""
    key = _key(project_dir)
    with _LOCK:
        if _HOLDERS.get(key) == run_id:
            del _HOLDERS[key]


def holder(project_dir: str | os.PathLike[str]) -> str | None:
    """Return the run id holding the project lock, if any."""
    with _LOCK:
        return _HOLDERS.get(_key(project_dir))


__all__ = ["holder", "release", "try_acquire"]
