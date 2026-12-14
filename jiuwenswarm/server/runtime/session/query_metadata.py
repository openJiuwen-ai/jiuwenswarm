# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read existing session metadata without inference, migration or runtime loading."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from agent_gateway.common.work_mode import DEFAULT_WEB_WORK_MODE
from jiuwenswarm.extensions_v2.event_types.session_metadata import (
    METADATA_FIELDS, SessionMetadataView, valid_session_metadata_view,
)
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
from jiuwenswarm.server.runtime.session.session_history import resolve_session_dir
from jiuwenswarm.server.runtime.session.session_history_ops import require_session_id
from jiuwenswarm.server.runtime.session.session_info import session_type_from_metadata, to_session_info
from jiuwenswarm.server.runtime.session import lifecycle, session_metadata

if TYPE_CHECKING:
    from openjiuwen.core.events import SessionContext


def _public_view(metadata: dict, session_id: str) -> SessionMetadataView:
    """Reuse SessionInfo defaults after excluding every non-public field."""
    safe = {name: metadata[name] for name in METADATA_FIELDS if name in metadata}
    safe["session_id"] = session_id
    safe["type"] = session_type_from_metadata(metadata)
    # Validate before the legacy display projection can coerce an object or
    # credential-bearing dict into a public string, bool or integer.
    candidate = {
        "session_id": session_id, "title": safe.get("title", ""), "type": safe["type"],
        "mode": safe.get("mode", "unknown"),
        "work_mode": DEFAULT_WEB_WORK_MODE if safe.get("work_mode") in (None, "") else safe["work_mode"],
        "project_id": safe.get("project_id", ""), "created_at": safe.get("created_at", 0),
        "last_message_at": safe.get("last_message_at", 0),
        "last_user_message_at": safe.get("last_user_message_at"),
        "message_count": safe.get("message_count", 0), "pinned": safe.get("pinned", False),
        "pin_order": safe.get("pin_order", 0), "tags": safe.get("tags", []),
    }
    if not valid_session_metadata_view(candidate):
        raise SessionQueryError("METADATA_READ_FAILED")
    view = to_session_info(candidate)
    view["tags"] = list(candidate["tags"])
    return {name: view[name] for name in METADATA_FIELDS}


def _read_bound_metadata(context: SessionContext) -> SessionMetadataView | None:
    session_id = require_session_id(context.session_id)
    directory, error = resolve_session_dir(session_id, create=False)
    if error or directory is None:
        raise SessionQueryError("METADATA_ACCESS_DENIED")
    if not directory.is_dir():
        return None
    # The existing writer and lifecycle operations use the same process-safe
    # resource fence. Do all waiting and disk I/O on the caller's worker thread.
    with lifecycle.resource_lock("session", session_id):
        state = lifecycle.state("session", session_id)
        if lifecycle.logically_deleted(state) or lifecycle.logically_archived(state) or not directory.is_dir():
            return None
        path = directory / "metadata.json"
        try:
            path.resolve().relative_to(directory)
        except ValueError:
            raise SessionQueryError("METADATA_ACCESS_DENIED") from None
        # Status-aware existing service distinguishes missing/empty metadata
        # from corruption. cache_bust excludes uncommitted cache overlays.
        metadata, failed = session_metadata._read_metadata_with_status(
            session_id, cache_bust=True, lifecycle_state=state, archived=False,
        )
        if failed or not isinstance(metadata, dict):
            raise SessionQueryError("METADATA_READ_FAILED")
        if not metadata:
            return None
        if metadata.get("session_id") not in (None, "", session_id):
            raise SessionQueryError("METADATA_BINDING_MISMATCH")
        for field in ("channel_id", "user_id"):
            expected, actual = context.metadata.get(field), metadata.get(field)
            if ((expected is not None and not isinstance(expected, str))
                    or (actual is not None and not isinstance(actual, str))):
                raise SessionQueryError("METADATA_ACCESS_DENIED")
            if (expected or None) != (actual or None):
                raise SessionQueryError("METADATA_ACCESS_DENIED")
        return _public_view(metadata, session_id)


async def read_session_metadata_view(context: SessionContext) -> SessionMetadataView | None:
    """Return the current bound session's public stored fields, or an explicit error.

    Missing, archived, deleted or metadata-less sessions return None. Read or
    identity failures never pretend to be an empty successful snapshot.
    """
    try:
        return await asyncio.to_thread(_read_bound_metadata, context)
    except Exception as failure:
        code = failure.code if isinstance(failure, SessionQueryError) else "METADATA_READ_FAILED"
        raise SessionQueryError(code) from None
