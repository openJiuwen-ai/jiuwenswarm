# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-scoped state for the delayed-commit content-moderation gate.

The sidecar next to ``history.jsonl`` keeps the committed boundary plus the
exact dropped markers (request ids, tool call ids and request-scoped content
fingerprints) so a restart can rebuild only the rounds the gateway accepted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from jiuwenswarm.server.runtime.session.session_history import resolve_session_dir

logger = logging.getLogger(__name__)

_STATE_FILENAME = "content_moderation_state.json"
_STATE_VERSION = 4
_STATE_LOCK = threading.RLock()
_MAX_EXCLUDED_HASHES = 4096
_MAX_EXCLUDED_TOOL_CALL_IDS = 1024
_MAX_EXCLUDED_REQUEST_IDS = 1024
_MAX_EXCLUDED_FINAL_REQUEST_IDS = 1024
_MAX_USER_REQUEST_IDS = 1024


@dataclass
class ModerationState:
    """Persistent moderation-gate metadata for one session."""

    initialized: bool = False
    committed_count: int = 0
    committed_last_fingerprint: str = ""
    # Request-less/legacy fallback; normal drops are scoped by request id so
    # identical text in another round is not filtered.
    excluded_hashes: list[str] = field(default_factory=list)
    excluded_hashes_by_request: dict[str, list[str]] = field(default_factory=dict)
    excluded_tool_call_ids: list[str] = field(default_factory=list)
    excluded_request_ids: list[str] = field(default_factory=list)
    excluded_final_request_ids: list[str] = field(default_factory=list)
    user_request_ids: dict[str, str] = field(default_factory=dict)
    # Latest drop time: earlier summaries may paraphrase dropped content.
    dropped_since_ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"version": _STATE_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, raw: Any) -> ModerationState:
        if not isinstance(raw, dict):
            return cls()
        raw_by_request = raw.get("excluded_hashes_by_request")
        by_request: dict[str, list[str]] = {}
        for key, value in (raw_by_request.items() if isinstance(raw_by_request, dict) else []):
            items = _clean_list(value)
            if isinstance(key, str) and key and items:
                by_request[key] = items
        raw_user_map = raw.get("user_request_ids")
        user_map = {
            key: value
            for key, value in (raw_user_map.items() if isinstance(raw_user_map, dict) else [])
            if isinstance(key, str) and key and isinstance(value, str) and value
        }
        try:
            committed = max(0, int(raw.get("committed_count") or 0))
            since = max(0.0, float(raw.get("dropped_since_ts") or 0.0))
        except (TypeError, ValueError):
            committed, since = 0, 0.0
        return cls(
            initialized=bool(raw.get("initialized")),
            committed_count=committed,
            committed_last_fingerprint=str(raw.get("committed_last_fingerprint") or ""),
            excluded_hashes=_clean_list(raw.get("excluded_hashes")),
            excluded_hashes_by_request=by_request,
            excluded_tool_call_ids=_clean_list(raw.get("excluded_tool_call_ids")),
            excluded_request_ids=_clean_list(raw.get("excluded_request_ids")),
            excluded_final_request_ids=_clean_list(raw.get("excluded_final_request_ids")),
            user_request_ids=user_map,
            dropped_since_ts=since,
        )

    def has_exclusions(self) -> bool:
        return bool(
            self.excluded_hashes
            or self.excluded_hashes_by_request
            or self.excluded_tool_call_ids
            or self.excluded_request_ids
            or self.excluded_final_request_ids
        )

    def has_state(self) -> bool:
        return bool(self.initialized or self.committed_count or self.has_exclusions() or self.user_request_ids)


def _clean_list(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str) and item] if isinstance(value, list) else []


def _state_path(
    session_id: str,
    *,
    scope: str = "",
    sessions_root: str | Path | None = None,
    create: bool = False,
) -> Path | None:
    session_dir, error = resolve_session_dir(
        session_id,
        create=create,
        sessions_root=Path(sessions_root) if sessions_root is not None else None,
    )
    if error or session_dir is None:
        return None
    token = str(scope or "").strip()
    if not token:
        return session_dir / _STATE_FILENAME
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    return session_dir / f"content_moderation_state.{digest}.json"


def load_moderation_state(
    session_id: str,
    sessions_root: str | Path | None = None,
    *,
    scope: str = "",
) -> ModerationState:
    """Read gate state; any unreadable/corrupt file degrades to empty."""
    path = _state_path(session_id, scope=scope, sessions_root=sessions_root)
    if path is None or not path.exists():
        return ModerationState()
    with _STATE_LOCK:
        try:
            return ModerationState.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return ModerationState()


def save_moderation_state(
    session_id: str,
    state: ModerationState,
    sessions_root: str | Path | None = None,
    *,
    scope: str = "",
) -> None:
    """Atomically persist gate state, creating the session dir if needed."""
    path = _state_path(session_id, scope=scope, sessions_root=sessions_root, create=True)
    if path is None:
        return
    payload = json.dumps(state.to_dict(), ensure_ascii=False)
    with _STATE_LOCK:
        tmp = path.parent / (path.name + ".tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("save moderation state failed for session %s: %s", session_id, exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def normalize_message_content(content: Any) -> str:
    """Plain text of one message content, shared by the rail and history rebuild."""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = [
            part if isinstance(part, str) else part["text"]
            for part in content
            if isinstance(part, str) or (isinstance(part, dict) and isinstance(part.get("text"), str))
        ]
        return " ".join(parts)
    return "" if content is None else str(content)


def content_fingerprint(role: str, content: Any) -> str:
    """Whitespace-insensitive stable fingerprint of one message."""
    normalized = "".join(normalize_message_content(content).split())
    if not normalized:
        return ""
    material = f"{str(role or '').strip().lower()}\x00{normalized}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _touch_drop(state: ModerationState) -> None:
    state.dropped_since_ts = max(state.dropped_since_ts, time.time())


def _trim_tail(values: list[str], limit: int) -> None:
    if len(values) > limit:
        del values[: len(values) - limit]


def _mark_strings(
    values: list[str],
    items: Iterable[Any],
    limit: int,
    *,
    touch_state: ModerationState | None = None,
) -> int:
    existing = set(values)
    added = 0
    seen = False
    for item in items:
        if not isinstance(item, str) or not item:
            continue
        seen = True
        if item in existing:
            continue
        existing.add(item)
        values.append(item)
        added += 1
    if added:
        _trim_tail(values, limit)
    if seen and touch_state is not None:
        _touch_drop(touch_state)
    return added


def mark_content_excluded(
    state: ModerationState,
    entries: Iterable[tuple[str, Any] | tuple[str, Any, str]],
) -> int:
    """Add fingerprints for dropped content; entries carry an optional request id."""
    added = 0
    seen = False
    for entry in entries:
        role, content, request_id = entry if len(entry) == 3 else (*entry, "")
        fingerprint = content_fingerprint(role, content)
        if not fingerprint:
            continue
        seen = True
        request_id = str(request_id or "").strip()
        target = (
            state.excluded_hashes_by_request.setdefault(request_id, [])
            if request_id
            else state.excluded_hashes
        )
        if fingerprint in target:
            continue
        target.append(fingerprint)
        added += 1
    if seen:
        _touch_drop(state)
    if added:
        _trim_tail(state.excluded_hashes, _MAX_EXCLUDED_HASHES)
        total = sum(len(bucket) for bucket in state.excluded_hashes_by_request.values())
        for key in list(state.excluded_hashes_by_request):
            if total <= _MAX_EXCLUDED_HASHES:
                break
            total -= len(state.excluded_hashes_by_request.pop(key))
    return added


def mark_tool_calls_excluded(state: ModerationState, tool_call_ids: Iterable[str]) -> int:
    return _mark_strings(
        state.excluded_tool_call_ids,
        tool_call_ids,
        _MAX_EXCLUDED_TOOL_CALL_IDS,
        touch_state=state,
    )


def mark_request_ids_excluded(state: ModerationState, request_ids: Iterable[str]) -> int:
    return _mark_strings(
        state.excluded_request_ids,
        request_ids,
        _MAX_EXCLUDED_REQUEST_IDS,
        touch_state=state,
    )


def mark_final_request_ids_excluded(state: ModerationState, request_ids: Iterable[str]) -> int:
    return _mark_strings(
        state.excluded_final_request_ids,
        request_ids,
        _MAX_EXCLUDED_FINAL_REQUEST_IDS,
        touch_state=state,
    )


def mark_user_request_ids(state: ModerationState, entries: Iterable[tuple[str, str]]) -> int:
    changed = 0
    for fingerprint, request_id in entries:
        if fingerprint and request_id and state.user_request_ids.get(fingerprint) != request_id:
            state.user_request_ids[fingerprint] = request_id
            changed += 1
    if changed and len(state.user_request_ids) > _MAX_USER_REQUEST_IDS:
        overflow = len(state.user_request_ids) - _MAX_USER_REQUEST_IDS
        for key in list(state.user_request_ids)[:overflow]:
            state.user_request_ids.pop(key, None)
    return changed


def is_summary_invalidated(state: ModerationState, record: dict[str, Any]) -> bool:
    """True for a summary written before the latest drop."""
    if not state.has_exclusions() or state.dropped_since_ts <= 0:
        return False
    if str(record.get("event_type") or "").strip() not in {
        "context.compact_summary",
        "context.rewind_summary",
    }:
        return False
    try:
        return float(record.get("timestamp") or 0.0) <= state.dropped_since_ts
    except (TypeError, ValueError):
        return False


__all__ = [
    "ModerationState",
    "content_fingerprint",
    "is_summary_invalidated",
    "load_moderation_state",
    "mark_content_excluded",
    "mark_final_request_ids_excluded",
    "mark_request_ids_excluded",
    "mark_tool_calls_excluded",
    "mark_user_request_ids",
    "normalize_message_content",
    "save_moderation_state",
]
