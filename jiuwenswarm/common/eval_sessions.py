"""Worker-local metadata for single-use evaluations."""

from __future__ import annotations

from copy import deepcopy
from threading import Lock
from typing import Any

from jiuwenswarm.common.eval_mode import is_eval_mode
from jiuwenswarm.common.utils import get_agent_sessions_dir

# Include the data root: tenant contexts may use identical session IDs.
_sessions: dict[tuple[str, str], dict[str, Any]] = {}
_runtime: dict[tuple[str, str], dict[str, Any]] = {}
_lock = Lock()


def contains(session_id: str) -> bool:
    """Check ownership without copying the metadata tree."""
    if not _sessions:
        return False
    key = _key(session_id)
    with _lock:
        return key in _sessions


def publish_runtime(session_id: str, state: dict[str, Any]) -> None:
    """Never resurrect a turn if a background publisher finishes late."""
    key = _key(session_id)
    with _lock:
        if key in _sessions:
            _runtime[key] = deepcopy(state)


def runtime(session_id: str) -> dict[str, Any] | None:
    """Return None only when this session uses the persistent state file."""
    if not _sessions:
        return None
    key = _key(session_id)
    with _lock:
        return deepcopy(_runtime.get(key, {})) if key in _sessions else None


def _key(session_id: str) -> tuple[str, str]:
    return str(get_agent_sessions_dir()), session_id


def register(session_id: str, metadata: dict[str, Any]) -> None:
    """Publish a newly provisioned session before returning the create receipt."""
    key = _key(session_id)
    with _lock:
        _sessions[key] = deepcopy(metadata)


def read(session_id: str) -> dict[str, Any] | None:
    """Return an isolated snapshot, including for cache-busting readers."""
    if not _sessions or not is_eval_mode():
        return None
    key = _key(session_id)
    with _lock:
        return deepcopy(_sessions.get(key))


def update(
    session_id: str,
    metadata: dict[str, Any],
    fields: frozenset[str] | None,
    *,
    expected: dict[str, tuple[bool, Any]] | None = None,
    permission_write: bool = False,
) -> dict[str, Any] | None:
    """Merge only the fields owned by this writer."""
    if not _sessions or not is_eval_mode():
        return None
    key = _key(session_id)
    with _lock:
        current = _sessions.get(key)
        if current is None:
            return None
        if expected:
            for name, previous in expected.items():
                if previous != (name in current, current.get(name)):
                    if permission_write:
                        raise RuntimeError("permission_selection_conflict")
                    return deepcopy(current)
        for name in fields if fields is not None else metadata:
            if name in metadata:
                current[name] = deepcopy(metadata[name])
        return deepcopy(current)


def release(session_id: str) -> None:
    """Forget a completed, cancelled or abandoned turn."""
    if _sessions:
        key = _key(session_id)
        with _lock:
            _sessions.pop(key, None)
            _runtime.pop(key, None)
