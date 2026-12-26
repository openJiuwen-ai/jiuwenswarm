# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project a host Runtime snapshot without loading, attaching or changing a Session."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
from jiuwenswarm.extensions_v2.event_types.session_state import SessionStateView, valid_session_state_view
from jiuwenswarm.server.runtime.session.session_history import resolve_session_dir
from jiuwenswarm.server.runtime.session.session_history_ops import require_session_id

if TYPE_CHECKING:
    from openjiuwen.core.events import SessionContext
    from jiuwenswarm.runtime.session.model import RuntimeSessionSnapshot


def _read_identity(session_id: str) -> dict | None:
    """Read only the current tenant's existing Session; never infer or write metadata."""
    from jiuwenswarm.server.runtime.session import lifecycle

    directory, error = resolve_session_dir(session_id, create=False)
    if error or directory is None:
        raise SessionQueryError("STATE_ACCESS_DENIED")
    if not directory.is_dir():
        return None
    # Share the writer's process-safe fence and bounded Windows read retry.
    # Missing Sessions are checked before locking, so a query does not create them.
    with lifecycle.resource_lock("session", session_id):
        state = lifecycle.state("session", session_id)
        if lifecycle.logically_deleted(state) or lifecycle.logically_archived(state) or not directory.is_dir():
            return None
        path = directory / "metadata.json"
        try:
            path.resolve().relative_to(directory)
        except ValueError:
            raise SessionQueryError("STATE_ACCESS_DENIED") from None
        if not path.exists():
            # Legacy history-only Sessions remain readable without a migration.
            return {"session_id": session_id}
        metadata = lifecycle.read_json(path)
        if metadata.get("session_id", session_id) != session_id:
            raise SessionQueryError("STATE_BINDING_MISMATCH")
        return metadata


class SessionStateReader:
    """Read the current host's immutable runtime snapshot under trusted tenant scope.

    Args:
        snapshot: Synchronous, non-creating lookup on the owning Runtime loop.
    """

    def __init__(self, snapshot: Callable[[str], RuntimeSessionSnapshot | None]) -> None:
        self._snapshot = snapshot

    async def read(self, context: SessionContext) -> SessionStateView | None:
        """Return public state, None for an absent Session, or an explicit failure.

        Raises:
            SessionQueryError: Unavailable reader, unreadable storage or mismatched identity.
            SessionHistoryError: Invalid bound Session ID.
            asyncio.CancelledError: The caller was cancelled.
        """
        session_id = require_session_id(context.session_id)
        try:
            # This lookup has no await and runs on the Runtime's owner loop.
            snapshot = self._snapshot(session_id)
            metadata = await asyncio.to_thread(_read_identity, session_id)
            if metadata is None:
                return None
            for key in ("channel_id", "user_id"):
                # A missing identity is compatible only when both sides omit it.
                expected = context.metadata.get(key) or None
                actual = metadata.get(key) or None
                if expected != actual:
                    raise SessionQueryError("STATE_ACCESS_DENIED")
            if snapshot is None:
                return {
                    "session_id": session_id, "loaded": False, "generation": None,
                    "state": None, "executions": [],
                }
            if snapshot.session_id != session_id:
                raise SessionQueryError("STATE_BINDING_MISMATCH")
            if metadata.get("channel_id") and snapshot.channel_id != metadata["channel_id"]:
                raise SessionQueryError("STATE_BINDING_MISMATCH")
            for execution in snapshot.executions:
                if execution.session_id != session_id or execution.generation != snapshot.generation:
                    raise SessionQueryError("STATE_BINDING_MISMATCH")
            view = {
                "session_id": session_id, "loaded": True, "generation": snapshot.generation,
                "state": snapshot.state.value,
                "executions": [
                    {"execution_id": execution.execution_id, "state": execution.state.value}
                    for execution in snapshot.executions
                ],
            }
            if not valid_session_state_view(view):
                raise SessionQueryError("STATE_READ_FAILED")
            return view
        except SessionQueryError:
            raise
        except Exception:
            # Do not expose paths, metadata contents, runtime objects or exception chains.
            raise SessionQueryError("STATE_READ_FAILED") from None
