# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bound-session transcript operations, independent of extension dispatch."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import copy
from dataclasses import replace
import hashlib
import json
import logging
import re
import time
from typing import Any

from agent_gateway.common.mode_matrix import is_team_mode
from agent_gateway.common.protocol_ids import is_valid_session_id
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.runtime.session.session_history import (
    HistoryAppendConflict,
    HistoryAppendOutcomeUnknown,
    HistorySnapshotChanged,
    InvalidHistoryCursor,
    PreparedHistoryRecord,
    commit_history_record,
    convert_legacy_history,
    get_history_revision,
    prepare_history_record,
    read_history_cursor_page,
    resolve_session_dir,
    use_legacy_history_json,
)
from jiuwenswarm.server.wire_truncate import is_restorable_history_record
from jiuwenswarm.server.runtime.session.history_message import message_from_dict, message_text

MAX_APPEND_BYTES = 1024 * 1024
logger = logging.getLogger(__name__)
_MESSAGE_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
# A session.history cursor: the history revision of its read, a dot, and the
# reader's own cursor (URL-safe base64, which has no dot).
_HISTORY_CURSOR = re.compile(r"(0|[1-9][0-9]{0,17})\.([A-Za-z0-9_-]+)\Z")


class SessionHistoryError(RuntimeError):
    """A stable capability failure without underlying file contents or paths."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"session history operation failed: {code}")


def require_session_id(session_id: object) -> str:
    """Validate a bound session identity before any filesystem access."""
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        raise SessionHistoryError("INVALID_SESSION")
    return session_id


def preflight_append(session_id: str, *, require_existing: bool) -> int:
    """Check session path and lifecycle before executing extension code."""
    require_session_id(session_id)
    path, error = resolve_session_dir(session_id, create=False)
    if error or path is None:
        raise SessionHistoryError("INVALID_SESSION")
    if require_existing and not path.is_dir():
        raise SessionHistoryError("SESSION_NOT_FOUND")
    try:
        with lifecycle.resource_lock("session", session_id):
            lifecycle.write_guard(session_id)
            return lifecycle.state("session", session_id).get("generation", 0)
    except lifecycle.LifecycleError as error:
        raise SessionHistoryError(error.code) from None


def public_history_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return a detached public record without the internal commit marker."""
    return copy.deepcopy({key: value for key, value in record.items() if key != "_session_append"})


def _check_page_request(session_id: object, limit: object, cursor: object) -> None:
    """Validate a page request before any filesystem access."""
    require_session_id(session_id)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise SessionHistoryError("INVALID_MESSAGE_LIMIT")
    if cursor is not None and (not isinstance(cursor, str) or not cursor.strip()):
        raise SessionHistoryError("INVALID_CURSOR")
    if use_legacy_history_json():
        raise SessionHistoryError("HISTORY_FORMAT_UNSUPPORTED")


def _read_page(
    session_id: str,
    limit: int,
    cursor: str | None,
    is_restorable: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    """Read one cursor page and map reader failures to stable codes."""
    try:
        return read_history_cursor_page(session_id, cursor=cursor, limit=limit, is_restorable=is_restorable)
    except HistorySnapshotChanged:
        raise SessionHistoryError("SNAPSHOT_CHANGED") from None
    except InvalidHistoryCursor:
        raise SessionHistoryError("INVALID_CURSOR") from None
    except OSError:
        logger.warning("Session history read failed: session_id=%s", session_id, exc_info=True)
        raise SessionHistoryError("HISTORY_IO_FAILED") from None


def read_session_messages(session_id: str, limit: int, cursor: str | None) -> dict[str, Any]:
    """Read one stable, newest-first page from the current main transcript."""
    _check_page_request(session_id, limit, cursor)
    page = _read_page(session_id, limit, cursor, is_restorable_history_record)
    return {
        "messages": [public_history_record(row) for row in page["messages"]],
        "next_cursor": page["next_cursor"], "has_more": page["has_more"], "snapshot_id": page["snapshot_id"],
    }


def is_history_page_record(record: Any) -> bool:
    """Return whether a stored record appears on a ``session.history`` page.

    Pages keep every public transcript row and add the user prompts that carry
    neither text nor media, so a reader can count every prompt as a turn.
    Team-mode prompts from channels other than web and tui stay hidden, as in
    the public transcript.

    Args:
        record: One stored history record.

    Returns:
        True when the record belongs on a page.
    """
    if is_restorable_history_record(record):
        return True
    if not isinstance(record, dict) or record.get("role") != "user":
        return False
    return not (is_team_mode(record.get("mode", "")) and record.get("channel_id", "") not in ("web", "tui"))


def is_direct_team_message(record: Any) -> bool:
    """Return whether a stored record is a Team message that is not a broadcast.

    These are the direct messages that the team ``hide_dm`` policy hides from
    ``ops.team``; ``session.history`` hides them under the same policy.
    """
    if not isinstance(record, dict) or record.get("event_type") != "team.message":
        return False
    inner = record.get("event") if isinstance(record.get("event"), dict) else {}
    return (inner.get("type") or record.get("type")) != "team.message.broadcast"


def _history_page_filter(hide_team_dm: bool) -> Callable[[dict[str, Any]], bool]:
    if not hide_team_dm:
        return is_history_page_record
    return lambda record: is_history_page_record(record) and not is_direct_team_message(record)


def _split_history_cursor(cursor: str) -> tuple[int, str]:
    """Return the revision and the reader cursor bound in a ``session.history`` cursor."""
    # Web history artifact cursors ("history-artifact:v1:...") never match.
    match = _HISTORY_CURSOR.fullmatch(cursor)
    if match is None:
        raise SessionHistoryError("INVALID_CURSOR")
    return int(match.group(1)), match.group(2)


def _history_revision(session_id: str) -> int:
    try:
        return get_history_revision(session_id)
    except lifecycle.LifecycleError as error:
        raise SessionHistoryError(error.code) from None
    except (OSError, TypeError, ValueError):
        logger.warning("Session history revision read failed: session_id=%s", session_id, exc_info=True)
        raise SessionHistoryError("HISTORY_IO_FAILED") from None


def read_session_history(
    session_id: str,
    limit: int,
    cursor: str | None,
    *,
    hide_team_dm: bool = False,
) -> dict[str, Any]:
    """Read one newest-first page of the main transcript for ``session.history``.

    The history revision is read before the page. A replacement raises the
    revision before its new file is in place, so the revision returned with a
    first page (``cursor`` None) is never newer than the rows of that read.
    Each ``next_cursor`` carries that revision; a later page whose revision
    differs before or after its read raises SNAPSHOT_CHANGED, so one read never
    mixes rows of two files.

    A first page converts a conversation kept only as the legacy
    ``history.json`` to ``history.jsonl``, with the writers' strict conversion.

    Args:
        session_id: The bound session.
        limit: Rows per page, 1 to 100.
        cursor: ``next_cursor`` of an earlier page of the same read, or None
            for the newest page.
        hide_team_dm: Leave out Team messages that are not broadcasts (the
            team ``hide_dm`` policy).

    Returns:
        ``messages`` (newest first, filtered by ``is_history_page_record``),
        ``next_cursor``, ``has_more``, ``snapshot_id`` and ``revision``.

    Raises:
        SessionHistoryError: INVALID_SESSION, INVALID_MESSAGE_LIMIT,
            INVALID_CURSOR, HISTORY_FORMAT_UNSUPPORTED, SNAPSHOT_CHANGED,
            HISTORY_IO_FAILED, a lifecycle code, or the code of a failed
            legacy history conversion (such as HISTORY_RESTORE_FAILED).
    """
    from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

    _check_page_request(session_id, limit, cursor)
    bound_revision: int | None = None
    reader_cursor: str | None = None
    if cursor is not None:
        bound_revision, reader_cursor = _split_history_cursor(cursor)
    else:
        try:
            convert_legacy_history(session_id)
        except (HistoryReplayError, lifecycle.LifecycleError) as error:
            raise SessionHistoryError(error.code) from None
        except OSError:
            logger.warning("Session history conversion failed: session_id=%s", session_id, exc_info=True)
            raise SessionHistoryError("HISTORY_IO_FAILED") from None
    revision = _history_revision(session_id)
    if bound_revision is not None and revision != bound_revision:
        raise SessionHistoryError("SNAPSHOT_CHANGED")
    try:
        page = _read_page(session_id, limit, reader_cursor, _history_page_filter(hide_team_dm))
    except (HistoryReplayError, lifecycle.LifecycleError) as error:
        raise SessionHistoryError(error.code) from None
    if bound_revision is not None and _history_revision(session_id) != bound_revision:
        # Replaced during this read: the file read may be the new one.
        raise SessionHistoryError("SNAPSHOT_CHANGED")
    next_cursor = page["next_cursor"]
    return {
        "messages": [public_history_record(row) for row in page["messages"]],
        "next_cursor": None if next_cursor is None else f"{revision}.{next_cursor}",
        "has_more": page["has_more"], "snapshot_id": page["snapshot_id"],
        "revision": revision,
    }


def original_fingerprint(value: Mapping[str, Any]) -> str:
    """Hash a canonical original request, excluding its generated timestamp."""
    original = {key: item for key, item in value.items() if key != "timestamp"}
    normalized = json.loads(json.dumps(original, ensure_ascii=False))
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def prepare_extension_append(
    session_id: str,
    package_id: str,
    message: object,
) -> tuple[PreparedHistoryRecord, str, str, str]:
    """Validate a user message and create a namespaced transcript-only record."""
    require_session_id(session_id)
    if not isinstance(message, Mapping) or set(message) not in ({"id", "role", "content"}, {"id", "message"}):
        raise SessionHistoryError("INVALID_MESSAGE")
    message_id = message["id"]
    if not isinstance(message_id, str) or _MESSAGE_ID.fullmatch(message_id) is None:
        raise SessionHistoryError("INVALID_MESSAGE")
    legacy = "message" not in message
    try:
        if legacy:
            if message["role"] not in ("user", "assistant") or not isinstance(message["content"], str):
                raise ValueError("Invalid legacy note")
            view = message_from_dict({"type": message["role"], "content": message["content"], "is_meta": True})
        else:
            view = message_from_dict(message["message"])
            if view.type not in ("user", "assistant", "system") or view.role != view.type:
                raise ValueError("Notes cannot impersonate tool messages")
            if view.tool_calls is not None or view.tool_call_id is not None:
                raise ValueError("Notes cannot impersonate tool messages")
            if any(block.get("type") != "text" for block in view.content):
                raise ValueError("Extension notes accept text blocks only")
            view = replace(view, is_meta=True)
        role = "user" if view.type == "user" else "assistant"
        content = message_text(view)
        if not legacy:
            encoded_view = json.dumps(view.to_dict(), ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(encoded_view) > MAX_APPEND_BYTES:
                raise ValueError("Note exceeds the message limit")
    except (KeyError, TypeError, ValueError):
        raise SessionHistoryError("INVALID_MESSAGE") from None
    if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
        raise SessionHistoryError("INVALID_MESSAGE")
    try:
        content_bytes = len(content.encode("utf-8"))
    except UnicodeError:
        raise SessionHistoryError("INVALID_MESSAGE") from None
    if content_bytes > MAX_APPEND_BYTES:
        raise SessionHistoryError("INVALID_MESSAGE")
    if not isinstance(package_id, str) or not package_id:
        raise SessionHistoryError("PACKAGE_CONTEXT_REQUIRED")
    key = hashlib.sha256(f"{package_id}\0{message_id}".encode("utf-8")).hexdigest()
    prepared = prepare_history_record(
        session_id=session_id, request_id="ext-" + key[:32], channel_id="extension",
        role=role, content=content, timestamp=time.time(),
        event_type="chat.final" if role == "assistant" else None,
        extra={"id": "ext:" + key, "extension_message_id": message_id,
               "extension_package_id": package_id, "message_origin": "extension", "transcript_only": True,
               "transcript_message": view.to_dict()},
    )
    if prepared is None:
        raise SessionHistoryError("INVALID_MESSAGE")
    return prepared, message_id, "extension:" + key, original_fingerprint(dict(message))


def commit_session_message(
    prepared: PreparedHistoryRecord,
    append_key: str,
    fingerprint: str,
    update_metadata: bool,
) -> tuple[dict[str, Any], bool]:
    """Wait for an actual history commit and translate storage failures."""
    try:
        record, duplicate = commit_history_record(
            prepared, append_key=append_key, fingerprint=fingerprint, update_metadata=update_metadata,
        )
    except HistoryAppendConflict:
        raise SessionHistoryError("APPEND_ID_CONFLICT") from None
    except HistoryAppendOutcomeUnknown:
        raise SessionHistoryError("APPEND_OUTCOME_UNKNOWN") from None
    except lifecycle.LifecycleError as error:
        raise SessionHistoryError(error.code) from None
    except OSError:
        logger.warning("Session history append failed: session_id=%s", prepared.session_id, exc_info=True)
        raise SessionHistoryError("HISTORY_IO_FAILED") from None
    return public_history_record(record), duplicate
