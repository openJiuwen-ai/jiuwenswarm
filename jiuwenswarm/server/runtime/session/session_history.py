from __future__ import annotations

import asyncio
import base64
import contextvars
import copy
import datetime
import hashlib
import json
import logging
import math
import os
import queue
import re
import stat
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, InvalidStateError
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_gateway.common.mode_matrix import is_team_mode
from agent_gateway.common.protocol_ids import is_valid_session_id
from agent_gateway.common.session_message import SESSION_MESSAGE_ORIGIN

from jiuwenswarm.common.paths import get_agent_sessions_dir
from jiuwenswarm.common.schema.message import SESSION_REQUEST_COMPLETED_EVENT

logger = logging.getLogger(__name__)
FILE_LOCK = threading.Lock()
WRITE_QUEUE: queue.Queue[
    tuple[
        str, dict[str, Any] | QueuedHistoryCommit | _PlatformHistoryCommit,
        str | None, Future[Any] | None, int, contextvars.Context | None,
    ]
] = queue.Queue(maxsize=20000)
_QUEUE_ENQUEUE_LOCK = threading.Lock()
_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()
_LEGACY_HISTORY_FILENAME = "history.json"
_JSONL_HISTORY_FILENAME = "history.jsonl"
_LEGACY_HISTORY_ENV = "JIUWENSWARM_USE_LEGACY_HISTORY_JSON"
_BOOTSTRAP_ERRORS: OrderedDict[Path, tuple[tuple[int, int, int, int, int], str, str]] = OrderedDict()
_BOOTSTRAP_ERROR_LOCK = threading.Lock()
_PROBE_OK_TOKENS = {"HEALTH_CHECK_OK", "HEARTBEAT_OK"}
SESSION_REQUEST_TERMINAL_STATUSES = frozenset({
    "success",
    "error",
    "cancelled",
    "failed",
    "waiting_user",
    "unknown",
})
# Gateway may inline @path as <file-content>...</file-content> before chat.send.
# History should keep the short @path form so jsonl rows stay one physical line
# and refresh UI does not load megabytes of file body.
_FILE_CONTENT_BLOCK_RE = re.compile(
    r"\n?<file-content\s+path=\"([^\"]*)\">.*?</file-content>\n?",
    re.DOTALL,
)
_HISTORY_CURSOR_VERSION = 1
_HISTORY_CURSOR_READ_BLOCK_BYTES = 64 * 1024


class InvalidHistoryCursor(ValueError):
    """The cursor is malformed or belongs to a different history stream."""


class HistorySnapshotChanged(RuntimeError):
    """The history file was replaced or truncated after the snapshot began."""


@dataclass(frozen=True, slots=True)
class SessionCompletionBoundary:
    """Exact durable history row that closes a completed session prefix."""

    session_id: str
    event_id: str
    request_id: str
    ordinal: int
    completed_at: float
    status: str

    def __post_init__(self) -> None:
        _rejected = (
            not self.session_id
            or not self.event_id
            or not self.request_id
            or type(self.ordinal) is not int
            or self.ordinal < 0
            or type(self.completed_at) not in (int, float)
            or not math.isfinite(float(self.completed_at))
            or self.completed_at < 0
            or self.status not in SESSION_REQUEST_TERMINAL_STATUSES
        )
        if (
            _rejected
        ):
            raise ValueError("invalid session completion boundary")

    def as_payload(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "event_id": self.event_id,
            "request_id": self.request_id,
            "ordinal": self.ordinal,
            "completed_at": self.completed_at,
            "status": self.status,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> SessionCompletionBoundary:
        if not isinstance(payload, dict) or set(payload) != {
            "session_id",
            "event_id",
            "request_id",
            "ordinal",
            "completed_at",
            "status",
        }:
            raise ValueError("invalid session completion boundary payload")
        return cls(**payload)


@dataclass(frozen=True, slots=True)
class CompletedSessionPrefix:
    """Contiguous request-complete user history for one session revision."""

    boundary: SessionCompletionBoundary
    completed_request_ids: tuple[str, ...]
    completed_user_ordinals: tuple[int, ...]


def is_agent_initiated_record(record: dict[str, Any]) -> bool:
    """The row belongs to a turn another Session's Agent or a Heartbeat started.

    Such a turn is stored with a ``user`` row, but the person did not type it.
    """

    metadata = record.get("metadata")
    automation = metadata.get("automation") if isinstance(metadata, dict) else None
    return record.get("message_origin") in (SESSION_MESSAGE_ORIGIN, "background_tool_notification") or (
        isinstance(automation, dict) and automation.get("kind") == "heartbeat"
    )


def _is_terminal_completion_row(
    *,
    request_id: str,
    completion_ordinal: Any,
    last_ordinal: Any,
    completion: dict[str, Any],
    event_id: str,
    status: str,
    completed_at: Any,
) -> bool:
    """The row closes its request only when it is the group's last, fully shaped one."""

    return (
        completion_ordinal == last_ordinal
        and completion.get("role") == "assistant"
        and completion.get("feedback_only") is True
        and event_id == f"{request_id}:request_completed"
        and status in SESSION_REQUEST_TERMINAL_STATUSES
        and type(completed_at) in (int, float)
        and math.isfinite(float(completed_at))
        and completed_at >= 0
    )


def project_completed_session_prefix(
    session_id: str,
    records: list[dict[str, Any]],
    *,
    allow_gaps: bool = False,
) -> CompletedSessionPrefix | None:
    """Return the exact completed request prefix without inferring quiescence.

    A request is complete only when its group ends in a valid
    ``chat.request_completed`` row; a request closed more than once is judged
    by its last such row in write order.  A later completed request cannot
    leapfrog an earlier user request that has no durable completion row.
    Recommendation consumers may explicitly allow gaps; invalid requests remain
    excluded.
    """

    sid = str(session_id or "").strip()
    if not sid:
        return None

    groups: dict[str, dict[str, Any]] = {}
    for ordinal, record in enumerate(records):
        if not isinstance(record, dict):
            continue
        if record.get("transcript_only") is True:
            continue
        request_id = str(record.get("request_id") or "").strip()
        role = str(record.get("role") or "").strip().lower()
        if not request_id:
            if role not in {"user", "human"}:
                continue
            request_id = f"__missing_request_id__:{ordinal}"
        group = groups.setdefault(
            request_id,
            {
                "last_ordinal": ordinal,
                "user_ordinals": [],
                "completion_rows": [],
            },
        )
        group["last_ordinal"] = ordinal
        if role in {"user", "human"} and not record.get("is_goal_objective_message"):
            group["user_ordinals"].append(ordinal)
        if record.get("event_type") == SESSION_REQUEST_COMPLETED_EVENT:
            group["completion_rows"].append((ordinal, record))

    completed_request_ids: list[str] = []
    completed_user_ordinals: list[int] = []
    boundaries: list[SessionCompletionBoundary] = []
    for request_id, group in groups.items():
        user_ordinals = group["user_ordinals"]
        if not user_ordinals:
            continue
        completion_rows = group["completion_rows"]
        if not completion_rows:
            if allow_gaps:
                continue
            break
        completion_ordinal, completion = completion_rows[-1]
        status = str(completion.get("status") or "").strip().lower()
        event_id = str(completion.get("id") or "").strip()
        completed_at = completion.get("timestamp")
        _closes_request = _is_terminal_completion_row(
            request_id=request_id,
            completion_ordinal=completion_ordinal,
            last_ordinal=group["last_ordinal"],
            completion=completion,
            event_id=event_id,
            status=status,
            completed_at=completed_at,
        )
        if not _closes_request:
            if allow_gaps:
                continue
            break
        completed_request_ids.append(request_id)
        completed_user_ordinals.extend(user_ordinals)
        boundaries.append(
            SessionCompletionBoundary(
                session_id=sid,
                event_id=event_id,
                request_id=request_id,
                ordinal=completion_ordinal,
                completed_at=float(completed_at),
                status=status,
            )
        )

    if not boundaries:
        return None
    boundary = max(boundaries, key=lambda item: item.ordinal)
    return CompletedSessionPrefix(
        boundary=boundary,
        completed_request_ids=tuple(completed_request_ids),
        completed_user_ordinals=tuple(completed_user_ordinals),
    )


def project_completed_session_prefixes(
    session_id: str,
    records: list[dict[str, Any]],
    *,
    allow_gaps: bool = False,
) -> tuple[CompletedSessionPrefix, ...]:
    """Return every immutable completed-prefix revision in physical row order.

    A request closed again starts a revision of its own, ending on its later row.
    """

    revisions: list[CompletedSessionPrefix] = []
    for ordinal, record in enumerate(records):
        if (
            not isinstance(record, dict)
            or record.get("event_type") != SESSION_REQUEST_COMPLETED_EVENT
        ):
            continue
        prefix = project_completed_session_prefix(session_id, records[: ordinal + 1], allow_gaps=allow_gaps)
        if prefix is None or prefix.boundary.ordinal != ordinal:
            continue
        revisions.append(prefix)
    return tuple(revisions)


def project_completed_session_records(
    session_id: str,
    records: list[dict[str, Any]],
    *,
    allow_gaps: bool = False,
) -> list[dict[str, Any]]:
    """Preserve physical ordinals while hiding non-completed user requests."""

    prefix = project_completed_session_prefix(session_id, records, allow_gaps=allow_gaps)
    completed_ordinals = (
        set(prefix.completed_user_ordinals) if prefix is not None else set()
    )
    projected: list[dict[str, Any]] = []
    for ordinal, record in enumerate(records):
        if not isinstance(record, dict):
            continue
        role = str(record.get("role") or "").strip().lower()
        if role in {"user", "human"} and ordinal not in completed_ordinals:
            hidden = dict(record)
            hidden["role"] = "request_pending"
            projected.append(hidden)
        else:
            projected.append(record)
    return projected


@dataclass(frozen=True)
class PreparedHistoryRecord:
    """A canonical record and host-only facts for its metadata update."""

    session_id: str
    record: dict[str, Any]
    metadata: dict[str, Any]


@dataclass(frozen=True)
class QueuedHistoryCommit:
    prepared: PreparedHistoryRecord
    append_key: str
    fingerprint: str
    receipt: Future[None]


@dataclass(frozen=True)
class _PlatformHistoryCommit:
    prepared: PreparedHistoryRecord
    append_key: str
    fingerprint: str
    update_metadata: bool


_ACCEPTED_HISTORY: OrderedDict[tuple[Path, int, str], QueuedHistoryCommit] = OrderedDict()
_ACCEPTED_HISTORY_LOCK = threading.Lock()


def enqueue_history_commit(
    prepared: PreparedHistoryRecord, *, append_key: str, fingerprint: str,
) -> Future[None]:
    """Accept an idempotent append on the original writer, without a global barrier."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    sid = prepared.session_id
    generation = lc.state("session", sid).get("generation", 0)
    prepared = replace(prepared, metadata={**prepared.metadata, "append_generation": generation})
    key = (_history_jsonl_file(sid, create=False).parent, generation, append_key)
    with _ACCEPTED_HISTORY_LOCK:
        previous = _ACCEPTED_HISTORY.get(key)
        if previous is not None:
            if previous.fingerprint != fingerprint:
                raise HistoryAppendConflict("append identity already has different content")
            if not previous.receipt.done() or previous.receipt.exception() is None:
                return previous.receipt
        _precheck_workspace_quota_for_history_append(prepared.record)
        commit = QueuedHistoryCommit(prepared, append_key, fingerprint, Future())
        _ACCEPTED_HISTORY[key] = commit
        # Completed entries are only a cache; their marker also lives on disk.
        for old_key, old in list(_ACCEPTED_HISTORY.items()):
            if len(_ACCEPTED_HISTORY) <= 1024:
                break
            if old.receipt.done() and old.receipt.exception() is None:
                del _ACCEPTED_HISTORY[old_key]
    try:
        _enqueue_history_item(sid, commit, receipt=commit.receipt)
    except BaseException as exc:
        _settle_history_receipt(commit.receipt, error=exc)
        raise
    return commit.receipt


def history_commit_receipt(session_id: str, append_key: str) -> Future[None] | None:
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    key = (
        _history_jsonl_file(session_id, create=False).parent,
        lc.state("session", session_id).get("generation", 0),
        append_key,
    )
    with _ACCEPTED_HISTORY_LOCK:
        commit = _ACCEPTED_HISTORY.get(key)
        return commit.receipt if commit else None


def _guard_commit_order(commit: QueuedHistoryCommit) -> None:
    """A failed earlier append must not be overtaken when a session retries."""
    scope = _history_jsonl_file(commit.prepared.session_id, create=False).parent
    with _ACCEPTED_HISTORY_LOCK:
        for (path, _, _), previous in _ACCEPTED_HISTORY.items():
            if previous is commit:
                return
            same_session = (
                path == scope
                and previous.prepared.session_id == commit.prepared.session_id
                and previous.prepared.metadata.get("append_generation")
                == commit.prepared.metadata.get("append_generation")
            )
            if not same_session:
                continue
            if not previous.receipt.done() or previous.receipt.exception() is not None:
                raise HistoryAppendOutcomeUnknown("An earlier session event must be saved first; retry in order")


def pending_history_records(session_id: str) -> list[dict[str, Any]]:
    """Return accepted records, independent of their storage acknowledgement.

    Callers hold the native session resource lock while reading disk and this
    view. A failed write remains visible and retryable until the event commits.
    """
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    generation = lc.state("session", session_id).get("generation", 0)
    scope = _history_jsonl_file(session_id, create=False).parent
    with _ACCEPTED_HISTORY_LOCK:
        records = []
        for (path, epoch, _), commit in _ACCEPTED_HISTORY.items():
            if path != scope or epoch != generation:
                continue
            if not commit.receipt.done() or commit.receipt.exception() is not None:
                records.append(copy.deepcopy(commit.prepared.record))
        return records


def load_session_history_snapshot(session_id: str) -> list[dict[str, Any]]:
    """Read this session's saved and accepted history without waiting for others."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    with lc.resource_lock("session", session_id):
        lc.guard(session_id)
        records = load_history_records(session_id)
        seen = {record.get("id") for record in records}
        return records + [row for row in pending_history_records(session_id) if row.get("id") not in seen]


def read_session_history_replay(session_id: str, **kwargs):
    """Overlay accepted records on a bounded replay without advancing its disk cursor."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    from jiuwenswarm.server.runtime.session.history_replay import (
        HistoryReplayError,
        HistoryReplayLimits,
        is_context_record,
        read_history_replay,
    )

    with lc.resource_lock("session", session_id):
        batch = read_history_replay(session_id, **kwargs)
        seen = {row.get("id") for row in batch.records}
        predicate = kwargs.get("is_restorable", is_context_record)
        pending = [row for row in pending_history_records(session_id)
                   if row.get("id") not in seen and predicate(row)]
        records = [*batch.records, *pending]
        limits = kwargs.get("limits") or HistoryReplayLimits()
        if (len(records) > limits.max_records
                or sum(len(json.dumps(row, ensure_ascii=False).encode("utf-8")) for row in records)
                > limits.max_retained_bytes):
            raise HistoryReplayError("Accepted history exceeds restore limits", code="HISTORY_RESTORE_LIMIT")
        return replace(batch, records=records)


class HistoryAppendConflict(ValueError):
    """An existing append identity has a different original request."""


class HistoryAppendOutcomeUnknown(OSError):
    """A failed write could not be rolled back to its original length."""


def collapse_file_content_blocks(content: str) -> str:
    """Replace inlined ``<file-content>`` bodies with ``@path`` references.

    Used when persisting / serving user history so the agent-facing inline
    expansion is not stored as the user-visible transcript.
    """
    if not content or "<file-content" not in content:
        return content

    def _replacer(match: re.Match[str]) -> str:
        path = match.group(1) or ""
        if not path:
            return "\n"
        ref = f'@"{path}"' if any(ch.isspace() for ch in path) else f"@{path}"
        return f"\n{ref}\n"

    collapsed = _FILE_CONTENT_BLOCK_RE.sub(_replacer, content)
    return re.sub(r"\n{3,}", "\n\n", collapsed).strip()


def subagent_history_dir_name(subagent_id: str) -> str:
    """Return a safe directory name for a subagent history bucket."""
    normalized = (subagent_id or "").strip()
    if is_valid_session_id(normalized):
        return normalized
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"sub_{digest}"


def resolve_subagent_history_path(
    parent_session_id: str,
    subagent_id: str,
    *,
    create: bool = False,
) -> tuple[Path | None, str | None]:
    """Resolve the durable history file for one subagent under a parent session."""
    parent_dir, error = resolve_session_dir(parent_session_id, create=create)
    if error is not None or parent_dir is None:
        return None, error or "invalid session_id"
    if not (subagent_id or "").strip():
        return None, "invalid subagent_id"

    subagents_root = parent_dir / "subagents"
    sub_dir = subagents_root / subagent_history_dir_name(subagent_id.strip())
    try:
        resolved = sub_dir.resolve(strict=False)
        resolved.relative_to(parent_dir.resolve(strict=False))
    except (ValueError, OSError):
        return None, "invalid subagent_id"
    if create:
        resolved.mkdir(parents=True, exist_ok=True)
    if use_legacy_history_json():
        return resolved / _LEGACY_HISTORY_FILENAME, None
    return resolved / _JSONL_HISTORY_FILENAME, None


def _peek_subagent_id_from_history_dir(sub_dir: Path) -> str | None:
    """Best-effort read of ``subagent_id`` from a per-subagent history bucket."""
    candidates: list[Path] = []
    jsonl_path = sub_dir / _JSONL_HISTORY_FILENAME
    legacy_path = sub_dir / _LEGACY_HISTORY_FILENAME
    if jsonl_path.is_file():
        candidates.append(jsonl_path)
    if legacy_path.is_file():
        candidates.append(legacy_path)
    for path in candidates:
        try:
            records = (
                _read_history_jsonl(path)
                if path.suffix.lower() == ".jsonl"
                else _read_history(path)
            )
        except Exception:  # noqa: BLE001
            continue
        for record in records:
            if not isinstance(record, dict):
                continue
            sid = str(record.get("subagent_id") or "").strip()
            if sid:
                return sid
            nested = record.get("subagent_activity")
            if isinstance(nested, dict):
                sid = str(nested.get("subagent_id") or "").strip()
                if sid:
                    return sid
    return None


def list_session_subagent_ids(session_id: str) -> list[str]:
    """Return durable subagent ids discovered under a parent session directory.

    Per-subagent history lives in ``sessions/<parent>/subagents/<id|hash>/``.
    Parent history often lacks roster frames (empty-shell filter historically
    dropped ``chat.subtask_update``), so cold refresh must rediscover ids from
    disk before it can call ``history.get`` with ``subagent_id``.
    """
    parent_dir, error = resolve_session_dir(session_id, create=False)
    if error is not None or parent_dir is None:
        return []
    root = parent_dir / "subagents"
    if not root.is_dir():
        return []

    discovered: list[str] = []
    seen: set[str] = set()
    try:
        children = sorted(root.iterdir(), key=lambda path: path.name)
    except OSError:
        return []
    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        sid = _peek_subagent_id_from_history_dir(child)
        if not sid and is_valid_session_id(child.name):
            sid = child.name
        if not sid or sid in seen:
            continue
        seen.add(sid)
        discovered.append(sid)
    return discovered


_TOOL_RESULT_TERMINAL_FIELDS = frozenset(
    {"result", "error", "status", "success", "is_error"}
)


def _is_ephemeral_heartbeat_session(session_id: str) -> bool:
    """Heartbeat sessions are one-shot and should not pollute history.json(l)."""
    return (session_id or "").startswith(("health_check_", "heartbeat_"))


def _has_persistable_assistant_payload(
    *,
    content_text: str,
    event_type: str | None,
    extra: dict[str, Any] | None,
) -> bool:
    """Return False for blank assistant shells that would show as empty history rows."""
    content = (content_text or "").strip()
    if content.upper() in _PROBE_OK_TOKENS:
        return False

    et = str(event_type or "").strip()
    payload = extra if isinstance(extra, dict) else {}
    if et == "chat.tool_result":
        return _is_structurally_valid_tool_result(payload)
    if et == "chat.client_tool_request":
        return bool(payload.get("tool_call_id") and payload.get("interrupt_id") and payload.get("tool_name"))
    if content:
        return True
    if str(payload.get("reasoning_content") or "").strip():
        return True
    if et == "context.usage":
        # context.usage is a blank assistant event whose complete structured
        # payload must survive history restore. Reject the legacy invalid
        # fallback frame, which has no canonical context snapshot fields.
        return isinstance(payload.get("context_window"), dict) and isinstance(
            payload.get("parts"), dict
        )
    if et == "chat.usage_summary" and isinstance(payload.get("usage"), dict):
        return bool(payload["usage"])
    if et == "chat.file" and payload.get("files"):
        return True
    if et == "chat.tool_call" and (
        payload.get("tool_call") or payload.get("tool_calls")
    ):
        return True
    if payload.get("error") or payload.get("files"):
        return True
    if payload.get("tool_call") or payload.get("tool_calls"):
        return True
    if et == "chat.subagent_activity" and isinstance(payload.get("subagent_activity"), dict):
        return True
    if et == "chat.ptc_activity" and isinstance(payload.get("ptc_activity"), dict):
        return True
    # chat.subtask_update carries roster identity in subagent_id / description
    # (content is often empty). Without this exception the empty-shell rule drops
    # parent-stream roster frames, so refresh cannot rediscover subagent ids
    # (GitCode #4887).
    if et == "chat.subtask_update":
        if str(payload.get("subagent_id") or payload.get("subagentId") or "").strip():
            return True
        if str(payload.get("description") or "").strip():
            return True
        return False
    # chat.ask_user_question 的载荷在 questions[] 数组里（无 content），
    # 否则会被下面的「空 chat.* 壳」规则丢弃，导致问题澄清对话框刷新后无法恢复。
    if et == "chat.ask_user_question":
        questions = payload.get("questions")
        return isinstance(questions, list) and bool(questions)
    # chat.ask_user_answer 的载荷在 answers[] 数组里（无 content），同理需要放行。
    if et == "chat.ask_user_answer":
        answers = payload.get("answers")
        return isinstance(answers, list) and bool(answers)
    # Persist lifecycle and usage records even without a prompt body.
    if et == "chat.llm_call_start":
        return True
    if et == "chat.usage_metadata" and payload.get("metadata"):
        return True
    # llm_call_end closes a model call; keep it even when the call produced no
    # text (e.g. a tool-calling call) so start/end stay symmetric in the timeline.
    if et == "chat.llm_call_end":
        return True
    # Empty chat.final / chat.* status shells and other blank assistants: skip.
    if et.startswith("chat.") or et in {"", "chat.final"}:
        return False
    # team.* / context.* monitor events may carry structured extras without content.
    return bool(payload)


def _is_structurally_valid_tool_result(payload: dict[str, Any]) -> bool:
    """Accept only exact-id tool results carrying a terminal result field."""

    missing = object()
    nested = payload.get("tool_result", missing)
    if nested is not missing and not isinstance(nested, dict):
        return False
    nested_payload = nested if isinstance(nested, dict) else {}

    def _candidate_id(candidate: dict[str, Any]) -> tuple[str | None, bool]:
        raw_id = candidate.get("tool_call_id", missing)
        if raw_id is missing:
            return None, True
        if not isinstance(raw_id, str) or not raw_id.strip():
            return None, False
        return raw_id.strip(), True

    flat_id, flat_valid = _candidate_id(payload)
    nested_id, nested_valid = _candidate_id(nested_payload)
    if not flat_valid or not nested_valid:
        return False
    if flat_id is not None and nested_id is not None and flat_id != nested_id:
        return False

    def _is_complete(candidate: dict[str, Any], tool_call_id: str | None) -> bool:
        return tool_call_id is not None and any(
            field in candidate for field in _TOOL_RESULT_TERMINAL_FIELDS
        )

    if nested is not missing:
        return _is_complete(nested_payload, nested_id)
    return _is_complete(payload, flat_id)


def _serialize_value_with_flag(obj: Any) -> tuple[Any, bool]:
    """将对象转换为 JSON 可序列化的格式，并返回是否发生降级处理."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj, False
    if isinstance(obj, datetime.datetime):
        return obj.isoformat(), True
    if isinstance(obj, datetime.date):
        return obj.isoformat(), True
    if callable(obj):
        name = (
            getattr(obj, "__qualname__", None)
            or getattr(obj, "__name__", None)
            or type(obj).__name__
        )
        return f"<callable:{name}>", True
    if isinstance(obj, dict):
        changed = False
        serialized: dict[Any, Any] = {}
        for k, v in obj.items():
            serialized_value, value_changed = _serialize_value_with_flag(v)
            serialized[k] = serialized_value
            changed = changed or value_changed
        return serialized, changed
    if isinstance(obj, (list, tuple, set, frozenset)):
        changed = not isinstance(obj, list)
        serialized_items = []
        for item in obj:
            serialized_item, item_changed = _serialize_value_with_flag(item)
            serialized_items.append(serialized_item)
            changed = changed or item_changed
        return serialized_items, changed
    try:
        json.dumps(obj, ensure_ascii=False)
    except TypeError:
        return repr(obj), True
    return obj, False


def _serialize_value(obj: Any) -> Any:
    return _serialize_value_with_flag(obj)[0]


def _session_dir(
    session_id: str, *, create: bool = True, fenced: bool = True
) -> Path:
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    if not create:
        return lc.resolve_session(
            session_id, must_exist=False, sessions_root=get_agent_sessions_dir()
        )
    session_dir = get_agent_sessions_dir() / session_id
    # ``fenced`` is the default: take the session lock and pass the write guard
    # before creating anything. A caller that already holds the lock behind
    # ``write_guard`` passes ``False``; the repeat could not observe a change.
    if fenced:
        with lc.resource_lock("session", session_id):
            lc.write_guard(session_id)
            session_dir.mkdir(parents=True, exist_ok=True)
            return session_dir
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


# Sessions roots with their resolved path. A root is resolved once per path;
# a real directory under it cannot move the result.
_RESOLVED_ROOTS: dict[str, Path] = {}
_RESOLVED_ROOTS_LOCK = threading.Lock()
_RESOLVED_ROOTS_MAX = 64


def _resolved_within_root(session_dir: Path, sessions_root: Path) -> Path | None:
    """Return ``session_dir`` resolved and inside the resolved root, else ``None``.

    A real directory or file under the root needs no walk of its ancestors: the
    root is resolved once and the entry cannot redirect the result. Links,
    reparse points and missing entries keep the full resolution.
    """
    try:
        entry = os.lstat(session_dir)
    except OSError:
        entry = None
    if (
        entry is not None
        and not stat.S_ISLNK(entry.st_mode)
        and not getattr(entry, "st_reparse_tag", 0)
    ):
        key = str(sessions_root)
        with _RESOLVED_ROOTS_LOCK:
            root = _RESOLVED_ROOTS.get(key)
        if root is None:
            try:
                root = sessions_root.resolve(strict=False)
            except OSError:
                root = None
            else:
                with _RESOLVED_ROOTS_LOCK:
                    _RESOLVED_ROOTS[key] = root
                    while len(_RESOLVED_ROOTS) > _RESOLVED_ROOTS_MAX:
                        _RESOLVED_ROOTS.pop(next(iter(_RESOLVED_ROOTS)))
        if root is not None:
            return root / session_dir.name
    try:
        resolved = session_dir.resolve(strict=False)
        resolved.relative_to(sessions_root.resolve(strict=False))
    except (ValueError, OSError):
        return None
    return resolved


def resolve_session_dir(
    session_id: str,
    *,
    create: bool = False,
    sessions_root: Path | None = None,
) -> tuple[Path | None, str | None]:
    """安全解析 session 目录路径（防路径遍历）。

    采用严格白名单判据：session id 只能包含 ASCII 字母、数字、点、横线和下划线，
    长度不超过 80；首尾允许下划线，以兼容 ``__cron__`` 等内部会话 ID，
    但点和横线仍只允许出现在中间。不合法输入直接拒绝，根本不拼路径。

    再用 ``resolve()`` + ``relative_to`` 做纵深防御，兜底白名单逻辑被绕过的极端情况。

    Args:
        session_id: 待校验的 session id（调用方应先 ``.strip()``）。
        create: 是否创建目录（delete 流程传 False）。
        sessions_root: sessions 根目录。由调用方传入

    Returns:
        ``(resolved_path, None)`` —— 合法，返回解析后的绝对路径（确认在 sessions 目录内）。
        ``(None, error_reason)`` —— 非法，根本未触碰磁盘路径。
    """
    if not session_id or not is_valid_session_id(session_id):
        return None, "invalid session_id"

    if sessions_root is None:
        sessions_root = get_agent_sessions_dir()
    session_dir = sessions_root / session_id
    # 纵深防御必须在 mkdir 之前：先 resolve + relative_to 确认路径仍在 sessions
    # 目录内，通过后才允许创建。否则白名单一旦被绕过，mkdir(parents=True) 会
    # 先在 sessions 根目录之外越界创建目录，relative_to 才事后检测到——此时
    # 副作用已发生，越界空目录残留在磁盘上（虽不触发 rmtree，但仍是文件系统泄漏）。
    resolved = _resolved_within_root(session_dir, sessions_root)
    if resolved is None:
        return None, "invalid session_id"
    if create:
        resolved.mkdir(parents=True, exist_ok=True)
    return resolved, None


def _history_file(
    session_id: str, *, create: bool = True, fenced: bool = True
) -> Path:
    return _session_dir(session_id, create=create, fenced=fenced) / _LEGACY_HISTORY_FILENAME


def _history_jsonl_file(
    session_id: str, *, create: bool = True, fenced: bool = True
) -> Path:
    return _session_dir(session_id, create=create, fenced=fenced) / _JSONL_HISTORY_FILENAME


def use_legacy_history_json() -> bool:
    raw = str(os.environ.get(_LEGACY_HISTORY_ENV, "") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def get_write_history_path(session_id: str) -> Path:
    """Return the preferred durable history write target for a session."""
    if use_legacy_history_json():
        return _history_file(session_id)
    return _history_jsonl_file(session_id)


def get_read_history_path(session_id: str, *, subagent_id: str | None = None) -> Path:
    """Return the preferred history source, falling back to legacy json."""
    if subagent_id:
        path, error = resolve_subagent_history_path(session_id, subagent_id, create=False)
        if path is not None:
            return path
        parent_dir, _ = resolve_session_dir(session_id, create=False)
        if parent_dir is None:
            return _history_jsonl_file(session_id, create=False)
        return parent_dir / "subagents" / ".invalid" / _JSONL_HISTORY_FILENAME
    if use_legacy_history_json():
        legacy_path = _history_file(session_id, create=False)
        if legacy_path.exists():
            return legacy_path
        jsonl_path = _history_jsonl_file(session_id, create=False)
        if jsonl_path.exists():
            return jsonl_path
        return legacy_path

    jsonl_path = _history_jsonl_file(session_id, create=False)
    if jsonl_path.exists():
        return jsonl_path
    legacy_path = _history_file(session_id, create=False)
    if legacy_path.exists():
        return legacy_path
    return jsonl_path


def history_exists(session_id: str, *, subagent_id: str | None = None) -> bool:
    return get_read_history_path(session_id, subagent_id=subagent_id).exists()


def get_history_mtime(session_id: str) -> float | None:
    path = get_read_history_path(session_id)
    if not path.exists():
        return None
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _read_history(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 history.json 失败，已忽略并重建: %s", exc)
        return []
    if isinstance(data, list):
        return data
    return []


def iter_history_jsonl_rows(path: Path) -> Iterator[dict[str, Any]]:
    """Yield one parsed, file-content-collapsed row per JSONL line.

    Iterating the file keeps a transcript out of memory. JSONL records are
    delimited by "\\n" only — do NOT use str.splitlines(): inlined file bodies
    may contain Unicode line separators (U+2028 etc.) that splitlines() treats
    as breaks, corrupting one JSON object into fragments and dropping the user
    turn on refresh.
    """
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as source:
        for lineno, raw_line in enumerate(source, start=1):
            line = raw_line.rstrip("\r").strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "读取 history.jsonl 第 %d 行失败，已跳过: %s", lineno, exc
                )
                continue
            if not isinstance(item, dict):
                logger.warning(
                    "读取 history.jsonl 第 %d 行不是对象记录，已跳过: %s",
                    lineno,
                    type(item).__name__,
                )
                continue
            content = item.get("content")
            if (
                item.get("role") in {"user", "human"}
                and isinstance(content, str)
                and "<file-content" in content
            ):
                item = dict(item)
                item["content"] = collapse_file_content_blocks(content)
            yield item


def _read_history_jsonl(path: Path) -> list[dict[str, Any]]:
    return _collect_history_records(iter_history_jsonl_rows(path))


def _collect_history_records(records: list[dict[str, Any]] | Iterator[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(records, list):
        return records
    try:
        return list(records)
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 history.jsonl 失败，已忽略: %s", exc)
        return []


def _history_records_from_path(path: Path) -> list[dict[str, Any]] | Iterator[dict[str, Any]]:
    if path.suffix.lower() == ".jsonl":
        return iter_history_jsonl_rows(path)
    return _read_history(path)


def load_history_records(session_id: str, *, subagent_id: str | None = None) -> list[dict[str, Any]]:
    path = get_read_history_path(session_id, subagent_id=subagent_id)
    return _collect_history_records(_history_records_from_path(path))


def iter_history_records(session_id: str) -> Iterator[dict[str, Any]]:
    """Iterate session history, propagating JSONL read errors to the caller."""
    records = _history_records_from_path(get_read_history_path(session_id))
    try:
        yield from records
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 history.jsonl 失败，已忽略: %s", exc)
        raise


def flush_history_writes() -> None:
    """Wait until all history records queued before this call are durable."""
    WRITE_QUEUE.join()


def _iter_strict_history_jsonl(lines: Iterator[str]) -> Iterator[dict[str, Any]]:
    """Strict counterpart of ``iter_history_jsonl_rows``.

    Streams one record per line instead of materializing the transcript, and
    fails on unusable lines instead of skipping them.
    """
    has_non_object = False
    for line in lines:
        if not line.strip():
            continue
        record = json.loads(line)
        if isinstance(record, dict):
            yield record
        else:
            has_non_object = True
    if has_non_object:
        # Preserve JSON parsing errors ahead of record shape errors.
        raise ValueError("session history must contain object records")


class _StrictSnapshot:
    """Streamed snapshot that records whether iteration reached the end."""

    def __init__(self, records: Iterator[dict[str, Any]]) -> None:
        self._records = records
        self.exhausted = False

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return self

    def __next__(self) -> dict[str, Any]:
        try:
            record = next(self._records)
        except StopIteration:
            self.exhausted = True
            raise
        return record


@contextmanager
def open_committed_main_history(session_id: str) -> Iterator[Iterable[dict[str, Any]] | None]:
    """Open a strict snapshot after the queued-write boundary.

    Validation completes only at the end of iteration, so the snapshot must be
    consumed inside the context: leaving early fails instead of returning a
    partial transcript. FILE_LOCK is held for the whole body and is not
    reentrant, so consumers must not call other history readers or writers here.
    No session directory is created. Call from a worker thread.
    """
    if not session_id or not is_valid_session_id(session_id):
        raise ValueError("invalid session_id")
    if not flush_pending_writes():
        raise TimeoutError("session history write boundary timed out")
    with FILE_LOCK:
        path = get_read_history_path(session_id)
        if not path.parent.is_dir():
            yield None
            return
        if not path.exists():
            yield iter(())
            return
        if path.resolve().parent != path.parent.resolve():
            raise ValueError("session history path escapes managed storage")
        with path.open("r", encoding="utf-8") as source:
            if path.suffix.lower() == ".jsonl":
                snapshot = _StrictSnapshot(_iter_strict_history_jsonl(source))
                completed = False
                try:
                    yield snapshot
                    completed = True
                finally:
                    if completed and not snapshot.exhausted:
                        raise ValueError("session history snapshot must be consumed fully")
            else:
                records = json.load(source)
                if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
                    raise ValueError("session history must contain object records")
                yield records


def read_committed_main_history(session_id: str) -> list[dict[str, Any]] | None:
    """Read a strict main-transcript snapshot after the queued-write boundary."""
    with open_committed_main_history(session_id) as records:
        if records is None or isinstance(records, list):
            return records
        return list(records)


def _write_records_to_path(path: Path, records: list[dict[str, Any]]) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    sid = _managed_history_session_id(path)
    if sid is None:
        return _write_records_unfenced(path, records)
    with lc.resource_lock("session", sid):
        lc.write_guard(sid)
        return _write_records_unfenced(path, records)


def _managed_history_session_id(path: Path) -> str | None:
    for root in (get_agent_sessions_dir(), get_agent_sessions_dir().parent / "sessions_archived"):
        try:
            relative = path.relative_to(root)
            if len(relative.parts) > 1:
                return relative.parts[0]
        except ValueError:
            pass
    return None


def _write_records_unfenced(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".jsonl":
        payload = "\n".join(json.dumps(record, ensure_ascii=False) for record in records)
        if payload:
            payload += "\n"
    else:
        payload = json.dumps(records, ensure_ascii=False, indent=2)

    with tempfile.TemporaryDirectory(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    ) as temporary_dir:
        temporary_path = Path(temporary_dir) / path.name
        temporary_path.touch(mode=0o600, exist_ok=False)
        with temporary_path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary_path, path)
    from jiuwenswarm.server.runtime.session.history_replay import (
        invalidate_history_head,
    )

    invalidate_history_head(path)
    sid = _managed_history_session_id(path)
    if sid is not None:
        from jiuwenswarm.server.runtime.session.context_snapshot import (
            invalidate_snapshot_hint,
        )

        invalidate_snapshot_hint(sid)


def _append_record_jsonl(path: Path, record: dict[str, Any], *, durable: bool = False) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    sid = _managed_history_session_id(path)
    if sid is None:
        return _append_record_unfenced(path, record, durable=durable)
    with lc.resource_lock("session", sid):
        lc.write_guard(sid)
        return _append_record_unfenced(path, record, durable=durable)


def _append_record_unfenced(path: Path, record: dict[str, Any], *, durable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sid = _managed_history_session_id(path)
    if sid is not None:
        from jiuwenswarm.server.runtime.session.history_artifacts import (
            externalize_history_record,
        )

        record = externalize_history_record(sid, record)
    before = path.stat() if path.exists() else None
    payload = (json.dumps(record, ensure_ascii=False) + os.linesep).encode("utf-8")
    with path.open("ab") as fh:
        fh.write(payload)
        if durable:
            # A confirmed success-promise record must survive power loss, not
            # merely process exit; match the execution projection's durability.
            fh.flush()
            os.fsync(fh.fileno())
    from jiuwenswarm.server.runtime.session.history_replay import note_history_append

    note_history_append(path, record, before, written_bytes=len(payload))


def _ensure_jsonl_bootstrap(session_id: str, *, fenced: bool = True) -> Path:
    """Return the JSONL history file, converting a legacy JSON history once.

    Args:
        session_id: Session whose main transcript is written.
        fenced: Take the session lock and pass the write guard before creating
            the directory. Callers that already hold both pass ``False``.
    """
    jsonl_path = _history_jsonl_file(session_id, fenced=fenced)
    if jsonl_path.exists():
        return jsonl_path

    legacy_path = _history_file(session_id, fenced=fenced)
    if legacy_path.exists():
        from jiuwenswarm.server.runtime.session.history_replay import (
            HistoryReplayError,
            _identity,
        )
        from jiuwenswarm.server.runtime.session.history_stream import (
            convert_legacy_jsonl,
        )

        identity = _identity(legacy_path.stat())
        with _BOOTSTRAP_ERROR_LOCK:
            failure = _BOOTSTRAP_ERRORS.get(legacy_path)
        if failure is not None and failure[0] == identity:
            raise HistoryReplayError("Legacy conversion remains blocked until the source changes: " + failure[2],
                                     code=failure[1])
        try:
            convert_legacy_jsonl(session_id, legacy_path, jsonl_path)
        except HistoryReplayError as exc:
            if exc.code in {"HISTORY_RESTORE_FAILED", "HISTORY_RESTORE_LIMIT"}:
                with _BOOTSTRAP_ERROR_LOCK:
                    _BOOTSTRAP_ERRORS[legacy_path] = (identity, exc.code, str(exc))
                    _BOOTSTRAP_ERRORS.move_to_end(legacy_path)
                    while len(_BOOTSTRAP_ERRORS) > 128:
                        _BOOTSTRAP_ERRORS.popitem(last=False)
            logger.error("Legacy history conversion failed; original preserved: session=%s code=%s error=%s",
                         session_id, exc.code, exc)
            raise
        except OSError as exc:
            logger.error(
                "Legacy history conversion I/O failed; original preserved: "
                "session=%s code=HISTORY_RESTORE_FAILED",
                session_id,
                exc_info=True,
            )
            raise HistoryReplayError("Legacy history conversion I/O failed") from exc
        with _BOOTSTRAP_ERROR_LOCK:
            _BOOTSTRAP_ERRORS.pop(legacy_path, None)
    else:
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    return jsonl_path


def _cursor_stream_key(session_id: str, subagent_id: str | None) -> str:
    raw = f"{session_id}\0{subagent_id or ''}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def read_history_index_page(
    session_id: str,
    *,
    page_idx: int,
    page_size: int,
    is_restorable: Callable[[dict[str, Any]], bool],
    subagent_id: str | None = None,
) -> dict[str, Any] | None:
    """Drain writes and read one legacy page without materializing all history."""
    from jiuwenswarm.server.runtime.session.history_paging import read_indexed_history

    def restorable_record(record: dict[str, Any]) -> bool:
        content = record.get("content")
        if record.get("role") in {"user", "human"} and isinstance(content, str):
            record["content"] = collapse_file_content_blocks(content)
        return is_restorable(record)

    with _QUEUE_ENQUEUE_LOCK:
        WRITE_QUEUE.join()
        with FILE_LOCK:
            path = get_read_history_path(session_id, subagent_id=subagent_id)
            source_stat = path.stat()
    # Release global locks before scanning the committed prefix.
    return read_indexed_history(
        path, session_id=session_id, page_idx=page_idx, page_size=page_size,
        is_restorable=restorable_record, source_stat=source_stat,
    )


def _encode_history_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return base64.urlsafe_b64encode(raw.encode("ascii")).decode("ascii").rstrip("=")


def _decode_history_cursor(cursor: str) -> dict[str, Any]:
    if not isinstance(cursor, str) or not cursor.strip():
        raise InvalidHistoryCursor("history cursor must be a non-empty string")
    token = cursor.strip()
    try:
        padding = "=" * (-len(token) % 4)
        decoded = base64.urlsafe_b64decode((token + padding).encode("ascii"))
        payload = json.loads(decoded.decode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise InvalidHistoryCursor("history cursor is malformed") from exc
    if not isinstance(payload, dict) or payload.get("v") != _HISTORY_CURSOR_VERSION:
        raise InvalidHistoryCursor("history cursor version is unsupported")
    return payload


def _history_snapshot_id(*, stream_key: str, device: int, inode: int, snapshot_end: int) -> str:
    raw = f"{stream_key}:{device}:{inode}:{snapshot_end}".encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def _ensure_cursor_jsonl_path(
    session_id: str,
    *,
    subagent_id: str | None,
) -> Path:
    """Return a JSONL source, atomically migrating an old JSON history once."""
    path = get_read_history_path(session_id, subagent_id=subagent_id)
    if path.suffix.lower() == ".jsonl":
        return path
    if use_legacy_history_json():
        raise InvalidHistoryCursor(
            "cursor history requires JSONL storage; disable JIUWENSWARM_USE_LEGACY_HISTORY_JSON"
        )
    records = _read_history(path)
    jsonl_path = path.with_name(_JSONL_HISTORY_FILENAME)
    _write_records_to_path(jsonl_path, records)
    return jsonl_path


def _iter_reverse_jsonl_lines(
    fh: Any,
    *,
    start_position: int,
    read_block_bytes: int,
    bytes_read: list[int],
) -> Iterator[tuple[bytes, int, int]]:
    """Yield ``(line, start, end)`` from newest to oldest without splitting UTF-8."""
    position = start_position
    tail = b""
    while position > 0:
        read_start = max(0, position - read_block_bytes)
        fh.seek(read_start)
        chunk = fh.read(position - read_start)
        bytes_read[0] += len(chunk)
        data = chunk + tail
        search_end = len(data)
        while True:
            newline = data.rfind(b"\n", 0, search_end)
            if newline < 0:
                break
            line_start = newline + 1
            yield (
                data[line_start:search_end].rstrip(b"\r"),
                read_start + line_start,
                read_start + search_end,
            )
            search_end = newline
        tail = data[:search_end]
        position = read_start

    if tail:
        yield tail.rstrip(b"\r"), 0, len(tail)


def read_history_cursor_page(
    session_id: str,
    *,
    cursor: str | None,
    limit: int,
    is_restorable: Callable[[dict[str, Any]], bool],
    subagent_id: str | None = None,
    read_block_bytes: int = _HISTORY_CURSOR_READ_BLOCK_BYTES,
) -> dict[str, Any]:
    """Read one newest-to-oldest JSONL batch from a fixed file snapshot.

    The initial call drains already-enqueued writes before fixing ``snapshot_end``.
    Later calls validate the same file identity and never inspect appended bytes.
    Repeated calls with the same cursor are therefore idempotent.
    """
    normalized_session_id = (session_id or "").strip()
    normalized_subagent_id = (subagent_id or "").strip() or None
    if not normalized_session_id or not is_valid_session_id(normalized_session_id):
        raise InvalidHistoryCursor("invalid session_id")
    if limit <= 0:
        raise InvalidHistoryCursor("history limit must be positive")
    if read_block_bytes <= 0:
        raise InvalidHistoryCursor("history read block size must be positive")

    from jiuwenswarm.server.runtime.session.history_artifacts import (
        ARTIFACT_CURSOR_PREFIX,
        read_artifact_cursor,
    )

    if isinstance(cursor, str) and cursor.startswith(ARTIFACT_CURSOR_PREFIX):
        return read_artifact_cursor(normalized_session_id, cursor)

    stream_key = _cursor_stream_key(normalized_session_id, normalized_subagent_id)
    cursor_payload = _decode_history_cursor(cursor) if cursor is not None else None
    if cursor_payload is not None and cursor_payload.get("stream") != stream_key:
        raise InvalidHistoryCursor("history cursor belongs to a different session")

    queue_guard = _QUEUE_ENQUEUE_LOCK if cursor_payload is None else None
    if queue_guard is not None:
        queue_guard.acquire()
    try:
        if cursor_payload is None:
            WRITE_QUEUE.join()
        with FILE_LOCK:
            path = _ensure_cursor_jsonl_path(
                normalized_session_id,
                subagent_id=normalized_subagent_id,
            )
            if not path.exists():
                return {
                    "messages": [],
                    "next_cursor": None,
                    "has_more": False,
                    "snapshot_id": None,
                    "snapshot_end": 0,
                    "scanned_bytes": 0,
                }

            file_stat = path.stat()
            device = int(file_stat.st_dev)
            inode = int(file_stat.st_ino)
            if cursor_payload is None:
                snapshot_end = int(file_stat.st_size)
                start_position = snapshot_end
            else:
                try:
                    expected_device = int(cursor_payload["dev"])
                    expected_inode = int(cursor_payload["ino"])
                    snapshot_end = int(cursor_payload["end"])
                    start_position = int(cursor_payload["pos"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise InvalidHistoryCursor("history cursor fields are invalid") from exc
                if (
                    device != expected_device
                    or inode != expected_inode
                    or file_stat.st_size < snapshot_end
                ):
                    raise HistorySnapshotChanged("history snapshot changed during restore")
                if not 0 <= start_position <= snapshot_end:
                    raise InvalidHistoryCursor("history cursor position is outside the snapshot")

            snapshot_id = _history_snapshot_id(
                stream_key=stream_key,
                device=device,
                inode=inode,
                snapshot_end=snapshot_end,
            )
            records: list[dict[str, Any]] = []
            next_position = start_position
            has_more = False
            bytes_read = [0]
            with path.open("rb") as fh:
                for raw_line, line_start, line_end in _iter_reverse_jsonl_lines(
                    fh,
                    start_position=start_position,
                    read_block_bytes=read_block_bytes,
                    bytes_read=bytes_read,
                ):
                    next_position = line_start
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line.decode("utf-8"))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "读取 history.jsonl 游标记录失败，已跳过: session_id=%s error=%s",
                            normalized_session_id,
                            exc,
                        )
                        continue
                    if not isinstance(item, dict) or not is_restorable(item):
                        continue
                    if len(records) >= limit:
                        has_more = True
                        next_position = line_end
                        break

                    content = item.get("content")
                    if (
                        item.get("role") in {"user", "human"}
                        and isinstance(content, str)
                        and "<file-content" in content
                    ):
                        item = dict(item)
                        item["content"] = collapse_file_content_blocks(content)
                    records.append(item)

            next_cursor = None
            if has_more:
                next_cursor = _encode_history_cursor(
                    {
                        "v": _HISTORY_CURSOR_VERSION,
                        "stream": stream_key,
                        "dev": device,
                        "ino": inode,
                        "end": snapshot_end,
                        "pos": next_position,
                    }
                )
            return {
                "messages": records,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "snapshot_id": snapshot_id,
                "snapshot_end": snapshot_end,
                "scanned_bytes": bytes_read[0],
            }
    finally:
        if queue_guard is not None:
            queue_guard.release()


def _ensure_legacy_json_bootstrap(session_id: str, *, fenced: bool = True) -> Path:
    legacy_path = _history_file(session_id, fenced=fenced)
    if legacy_path.exists():
        return legacy_path

    jsonl_path = _history_jsonl_file(session_id, fenced=fenced)
    if jsonl_path.exists():
        from jiuwenswarm.server.runtime.session.history_stream import (
            rewrite_legacy_json,
        )

        rewrite_legacy_json(session_id, jsonl_path, legacy_path)
    else:
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
    return legacy_path


def write_history_records(
    session_id: str,
    records: list[dict[str, Any]],
    *,
    preserve_existing_format: bool = True,
) -> Path:
    """Rewrite a session's history in its current format, defaulting new sessions to jsonl."""
    path = (
        get_read_history_path(session_id)
        if preserve_existing_format
        else get_write_history_path(session_id)
    )
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    metadata = lc.raw_metadata(session_id)
    with lc.resource_lock("project", lc.project_id_for(metadata)), lc.resource_lock("session", session_id):
        lc.write_guard(session_id)
        with FILE_LOCK:
            _replace_main_history_locked(session_id, path, records)
    return path


def get_history_revision(session_id: str) -> int:
    """Return the durable replacement revision for an admitted chat request."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    return int(lc.state("session", session_id).get("history_revision", 0))


def _replace_main_history_locked(session_id: str, path: Path, records: list[dict[str, Any]]) -> None:
    """Replace main history while holding project, session and history locks."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    from jiuwenswarm.server.runtime.session.session_metadata import (
        reconcile_session_history_error,
    )

    state = lc.state("session", session_id)
    state["history_revision"] = int(state.get("history_revision", 0)) + 1
    # Fence old Front writers before publishing the replacement transcript.
    lc.save_locked("session", session_id, state)
    _write_records_unfenced(path, records)
    reconcile_session_history_error(session_id, records)


_TEAM_RELEVANT_EVENT_TYPES = frozenset(
    {
        "team.message",
        "team.member",
        "team.task",
        "team.event",
        "chat.tool_call",
        "chat.tracer_agent",
        "chat.final",
        "chat.tool_result",
        "chat.file",
    }
)


def _is_team_relevant(item: dict[str, Any]) -> bool:
    et = item.get("event_type")
    if not isinstance(et, str):
        return False
    if et in _TEAM_RELEVANT_EVENT_TYPES:
        if et == "chat.file":
            role = item.get("role")
            return isinstance(role, str) and role.strip().lower() in {
                "assistant",
                "teammate",
            }
        if et in ("chat.tool_call", "chat.tracer_agent"):
            mode = item.get("mode")
            # history 落盘的 mode 是前端原始发送值（resolve_request_mode 上游的 wire
            # 值），Web 现统一发三段命名 team.work.normal / team.code.normal 等，
            # 裸 == "team" 会漏判，用 is_team_mode 谓词覆盖全部 team canonical 变体。
            return is_team_mode(mode)
        if et in ("chat.final", "chat.tool_result"):
            role = item.get("role")
            return isinstance(role, str) and role.strip().lower() == "teammate"
        return True
    return False


def _load_history_records_with_retry(
    session_id: str,
    *,
    label: str,
) -> list[dict[str, Any]]:
    """Read all records, retrying the non-atomic write window.

    ``write_text`` truncates before writing, so a read landing in that window
    sees an empty file; retry with increasing waits instead of mistaking a
    rewrite for a deleted session.
    """
    fpath = get_read_history_path(session_id)
    all_records = load_history_records(session_id)
    if all_records or not fpath.exists():
        return all_records
    for attempt in range(1, 6):
        time.sleep(0.2 * attempt)
        all_records = load_history_records(session_id)
        if all_records:
            logger.info("%s: recovered on retry %d", label, attempt)
            break
    if not all_records:
        logger.warning(
            "%s: all retries exhausted, file_size=%d", label, fpath.stat().st_size
        )
    return all_records


def read_team_history_records(session_id: str) -> list[dict[str, Any]]:
    """读取指定会话的历史记录，仅返回 team 模式相关的记录。"""
    records = _load_history_records_with_retry(
        session_id, label="read_team_history_records"
    )
    return [
        item for item in records
        if isinstance(item, dict) and _is_team_relevant(item)
    ]


def _is_member_relevant(item: dict[str, Any], member_name: str) -> bool:
    """判断一条 team 历史记录是否与指定 member 相关（用于飞书 /join 历史推送）。

    与实时 fan_out 投递语义一致：每个 member 只看到"涉及自己的对话"：
    - team.message.p2p 且 to_member 或 from_member == member_name →
      发给/由该成员发出的私聊（与 fan_out
      [godview, mention(to_member), private(from_member)] 对齐：收件人和
      发送方都能看到 P2P 卡片）
    - team.message.broadcast → @all 广播，所有人都能看到
    - chat.* teammate 流式输出 且 member_name == 该成员 →
      该成员扮演的 agent 的输出（与 fan_out [godview, private(member)] 对齐）

    不含 team.member/team.task 上下文事件（不会发给飞书，避免刷屏）。
    """
    et = item.get("event_type")
    if not isinstance(et, str):
        return False

    if et == "team.message":
        inner = item.get("event", {}) if isinstance(item.get("event"), dict) else {}
        msg_type = inner.get("type", "") or item.get("type", "")
        if msg_type == "team.message.broadcast":
            return True
        if msg_type == "team.message.p2p":
            to_m = item.get("to_member", "") or inner.get("to_member", "")
            from_m = item.get("from_member", "") or inner.get("from_member", "")
            return member_name in {to_m, from_m}
        return False

    # chat.* teammate outputs: 已在 _is_team_relevant 中按 role/mode 过滤。
    # 实时投递只发给该 member 的 private 席位，历史同样只对该 member 可见。
    if et in {
        "chat.final",
        "chat.tool_call",
        "chat.tool_result",
        "chat.file",
        "chat.tracer_agent",
    }:
        src_member = str(item.get("member_name", "") or "").strip()
        return bool(src_member) and src_member == member_name

    # 注意：team.member / team.task / team.event 不包含，
    # 这些是上下文事件，飞书端不需要看到，避免刷屏。
    return False


def read_member_history_records(
    session_id: str, member_name: str
) -> list[dict[str, Any]]:
    """读取 team 历史记录，仅返回与指定 member 相关的记录。

    与实时 fan_out 投递语义一致：
    - 发给/由该 member 发出的 p2p 消息
    - @all 广播消息
    - 该 member 扮演的 teammate 的流式输出

    不含 team.member/team.task 上下文事件，也不含其他 member 的输出。
    无 member_name 时回退到 read_team_history_records（供 web 前端面板恢复用）。
    """
    if not member_name or not isinstance(member_name, str):
        return read_team_history_records(session_id)
    all_team_records = read_team_history_records(session_id)
    mn = member_name.strip()
    return [item for item in all_team_records if _is_member_relevant(item, mn)]


def read_session_history_records(session_id: str) -> list[dict[str, Any]]:
    """读取指定会话的历史记录，返回所有记录。

    用于 auto memory 功能提取对话消息。
    """
    records = _load_history_records_with_retry(
        session_id, label="read_session_history_records"
    )
    return [item for item in records if isinstance(item, dict)]


def _write_item(
    session_id: str,
    item: dict[str, Any],
    *,
    subagent_id: str | None = None,
    require_write: bool = False,
) -> None:
    with FILE_LOCK:
        if subagent_id:
            target_path, error = resolve_subagent_history_path(
                session_id,
                subagent_id,
                create=True,
            )
            if error is not None or target_path is None:
                if require_write:
                    raise ValueError(error or "invalid subagent history target")
                logger.warning(
                    "skip subagent history write: session_id=%s subagent_id=%s error=%s",
                    session_id,
                    subagent_id,
                    error,
                )
                return
            if target_path.suffix.lower() == ".jsonl":
                _append_record_jsonl(target_path, item, durable=require_write)
            else:
                records = _read_history(target_path)
                records.append(item)
                _write_records_to_path(target_path, records)
            return

        if use_legacy_history_json():
            target_path = _ensure_legacy_json_bootstrap(session_id)
            from jiuwenswarm.server.runtime.session.history_artifacts import (
                externalize_history_record,
            )
            from jiuwenswarm.server.runtime.session.history_stream import (
                rewrite_legacy_json,
            )

            item = externalize_history_record(session_id, item)
            rewrite_legacy_json(session_id, target_path, target_path, append_record=item,
                                skip_append=_legacy_duplicate_predicate(item))
            return

        target_path = _ensure_jsonl_bootstrap(session_id)
        if _is_error_record(item) and _has_request_error(_iter_error_records(target_path), item):
            return
        if _is_failure_completion(item) and _has_request_failure_completion(
            _iter_error_records(target_path, include_completions=True), item,
        ):
            return
        _append_record_jsonl(target_path, item, durable=require_write)


_FAILURE_COMPLETION_STATUSES = frozenset({"error", "failed"})


def _is_failure_completion(item: dict[str, Any]) -> bool:
    """A failure terminal row for a request that may already have closed."""
    return (
        item.get("event_type") == SESSION_REQUEST_COMPLETED_EVENT
        and bool(item.get("request_id"))
        and str(item.get("status") or "").strip().lower() in _FAILURE_COMPLETION_STATUSES
    )


def _is_request_failure_completion(record: Any, item: dict[str, Any]) -> bool:
    return (
        isinstance(record, dict)
        and record.get("event_type") == SESSION_REQUEST_COMPLETED_EVENT
        and record.get("request_id") == item.get("request_id")
        and str(record.get("status") or "").strip().lower() in _FAILURE_COMPLETION_STATUSES
    )


def _has_request_failure_completion(
    records: Iterator[dict[str, Any]] | list[dict[str, Any]],
    item: dict[str, Any],
) -> bool:
    return any(_is_request_failure_completion(record, item) for record in records)


def _legacy_duplicate_predicate(item: dict[str, Any]) -> Callable[[Any], bool] | None:
    """Skip a row already persisted when rewriting legacy JSON history."""
    if _is_error_record(item):
        def skip_error(record: Any) -> bool:
            return _has_request_error([record], item)
        return skip_error
    if _is_failure_completion(item):
        def skip_failure_completion(record: Any) -> bool:
            return _is_request_failure_completion(record, item)
        return skip_failure_completion
    return None


def _is_error_record(item: dict[str, Any]) -> bool:
    return bool(item.get("cron_failure_record")) or item.get("event_type") in {
        "chat.error", "execution.error", "team.error",
    }


def _iter_error_records(path: Path, *, include_completions: bool = False) -> Iterator[dict[str, Any]]:
    """Error persistence must not load a failing session's full audit history."""
    if not path.exists():
        return
    from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayLimits

    limit = HistoryReplayLimits().max_record_bytes
    with path.open("rb") as source:
        while True:
            raw = source.readline(limit + 1)
            if not raw:
                return
            if len(raw) > limit:
                while raw and not raw.endswith(b"\n"):
                    raw = source.readline(64 * 1024)
                continue
            try:
                record = json.loads(raw)
            except (json.JSONDecodeError, UnicodeError):
                continue
            if not isinstance(record, dict):
                continue
            if _is_error_record(record):
                yield record
            elif include_completions and record.get("event_type") == SESSION_REQUEST_COMPLETED_EVENT:
                yield record


def _has_request_error(records: Iterator[dict[str, Any]] | list[dict[str, Any]], item: dict[str, Any]) -> bool:
    """Deduplicate cron fallback and primary error regardless of write order."""
    if not item.get("request_id") or item.get("role") != "assistant":
        return False
    # The legacy JSON reader returns its array verbatim, so a corrupted file can
    # carry non-object entries; they must not fail the write.
    return any(
        record.get("request_id") == item.get("request_id")
        and record.get("role") == "assistant"
        and _is_error_record(record)
        and (item.get("cron_failure_record") or record.get("cron_failure_record"))
        for record in records
        if isinstance(record, dict)
    )


def _find_committed_request_error(
    path: Path,
    item: dict[str, Any],
    *,
    legacy_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Return a persisted duplicate error for the same request, if any."""
    if not _is_error_record(item):
        return None
    if path.suffix == ".jsonl":
        records: Iterable[dict[str, Any]] = _iter_error_records(path)
    else:
        records = legacy_records if legacy_records is not None else _read_history(path)
    for record in records:
        if isinstance(record, dict) and _has_request_error([record], item):
            return record
    return None


def _ensure_worker_started() -> None:
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return

        def _worker() -> None:
            while True:
                sid, item, subagent_id, receipt, generation, context = WRITE_QUEUE.get()
                try:
                    if sid is None:
                        item.set()
                        continue

                    def write(
                        item=item, sid=sid, subagent_id=subagent_id, receipt=receipt,
                    ) -> tuple[dict[str, Any], bool] | None:
                        from jiuwenswarm.server.runtime.session import lifecycle as lc
                        if isinstance(item, _PlatformHistoryCommit):
                            return commit_history_record(
                                item.prepared, append_key=item.append_key, fingerprint=item.fingerprint,
                                update_metadata=item.update_metadata, from_writer=True,
                            )
                        with lc.resource_lock("session", sid):
                            lc.write_guard(sid, generation)
                            if isinstance(item, QueuedHistoryCommit):
                                _guard_commit_order(item)
                                commit_history_record(
                                    item.prepared, append_key=item.append_key, fingerprint=item.fingerprint,
                                    update_metadata=True, from_writer=True,
                                )
                            else:
                                _write_item(sid, item, subagent_id=subagent_id, require_write=receipt is not None)
                        return None
                    result = context.run(write)
                except Exception as exc:  # noqa: BLE001
                    _settle_history_receipt(receipt, error=exc)
                    logger.warning("history 异步写入失败: %s", exc)
                else:
                    _settle_history_receipt(receipt, result=result)
                finally:
                    WRITE_QUEUE.task_done()

        t = threading.Thread(target=_worker, name="session-history-writer", daemon=True)
        t.start()
        _WORKER_STARTED = True


def flush_pending_writes(timeout: float = 10) -> bool:
    _ensure_worker_started()
    deadline = time.monotonic() + timeout
    barrier = threading.Event()
    try:
        WRITE_QUEUE.put((None, barrier, None, None, 0, None), timeout=timeout)
    except queue.Full:
        return False
    return barrier.wait(max(0, deadline - time.monotonic()))


def _settle_history_receipt(
    receipt: Future[Any] | None,
    *,
    error: BaseException | None = None,
    result: Any = None,
) -> None:
    """Complete a writer receipt without letting caller cancellation kill the worker."""

    if receipt is None or receipt.done():
        return
    try:
        if error is None:
            receipt.set_result(result)
        else:
            receipt.set_exception(error)
    except InvalidStateError:
        # A concurrent caller may cancel or complete the receipt after the
        # ``done`` check.  Receipt state must never terminate the global writer.
        logger.debug("history receipt was already completed", exc_info=True)


async def wait_for_history_receipt(
    receipt: Future[None],
    *,
    timeout: float = 5.0,
) -> None:
    """Wait for a history barrier without cancelling the writer-owned receipt."""

    wrapped = asyncio.wrap_future(receipt)
    await asyncio.wait_for(asyncio.shield(wrapped), timeout=timeout)


def _enqueue_history_item(
    session_id: str,
    item: dict[str, Any] | QueuedHistoryCommit | _PlatformHistoryCommit,
    *,
    subagent_id: str | None = None,
    receipt: Future[Any] | None = None,
) -> None:
    """Keep all history records on one FIFO path, including under pressure."""

    _ensure_worker_started()
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    generation = lc.state("session", session_id).get("generation", 0)
    normalized_subagent_id = (subagent_id or "").strip() or None
    context = contextvars.copy_context()
    with _QUEUE_ENQUEUE_LOCK:
        try:
            WRITE_QUEUE.put_nowait(
                (session_id, item, normalized_subagent_id, receipt, generation, context)
            )
        except queue.Full:
            # A synchronous disk-write fallback can overtake queued records.
            # Block only under backpressure so request boundaries remain FIFO.
            WRITE_QUEUE.put(
                (session_id, item, normalized_subagent_id, receipt, generation, context)
            )


def append_session_mode_changed(
    *, session_id: str, channel_id: str, previous_mode: str | None, mode: str,
) -> None:
    """Record a routing transition without creating a chat turn."""
    _enqueue_history_item(
        session_id,
        {
            "id": f"mode:{uuid.uuid4().hex}",
            "event_type": "session.mode_changed",
            "request_id": "",
            "channel_id": channel_id,
            "timestamp": time.time(),
            "previous_mode": previous_mode,
            "mode": mode,
        },
    )


def resolve_final_record_timestamp(
    *,
    event_type: str,
    segment_started_at: float | None,
    extra_fields: dict[str, Any] | None,
) -> float:
    """chat.final 落盘用「气泡出现的时刻」，收尾时刻另存 completed_at。"""
    completed_at = time.time()
    if event_type != "chat.final" or not segment_started_at:
        return completed_at
    if segment_started_at >= completed_at:
        return completed_at
    if isinstance(extra_fields, dict):
        extra_fields.setdefault("completed_at", completed_at)
    return segment_started_at


def prepare_history_record(
    *,
    session_id: str,
    request_id: str,
    channel_id: str,
    role: str,
    content: Any,
    timestamp: float,
    event_type: str | None = None,
    extra: dict[str, Any] | None = None,
    channel_metadata: dict[str, Any] | None = None,
    mode: str | None = None,
    subagent_id: str | None = None,
) -> PreparedHistoryRecord | None:
    """Build a canonical history record without performing persistence."""
    from jiuwenswarm.enterprise.config.preferred_language import (
        persistable_session_language,
    )

    sid = (session_id or "default").strip() or "default"
    if _is_ephemeral_heartbeat_session(sid):
        logger.debug(
            "skip heartbeat session history: session_id=%s event_type=%s",
            sid,
            event_type,
        )
        return None
    rid = str(request_id or "").strip()
    cid = str(channel_id or "").strip()
    role_norm = role if role in {"assistant", "tool"} else "user"
    content_text = content if isinstance(content, str) else str(content)
    if role_norm == "assistant" and not _has_persistable_assistant_payload(
        content_text=content_text,
        event_type=event_type,
        extra=extra,
    ):
        logger.debug(
            "skip empty assistant history: session_id=%s event_type=%s",
            sid,
            event_type or "",
        )
        return None

    item: dict[str, Any] = {
        "id": f"{rid}:{role_norm}",
        "role": role_norm,
        "request_id": rid,
        "channel_id": cid,
        "timestamp": float(timestamp),
        "content": content_text,
    }
    if subagent_id:
        item["subagent_id"] = subagent_id.strip()
    if event_type and (
        role_norm == "assistant" or event_type.startswith("design.")
    ):
        item["event_type"] = event_type
    if isinstance(extra, dict) and extra:
        serialized_extra, extra_changed = _serialize_value_with_flag(extra)
        if isinstance(serialized_extra, dict):
            item.update(serialized_extra)
            if extra_changed:
                logger.debug(
                    "history payload sanitized: session_id=%s request_id=%s event_type=%s extra_keys=%s",
                    sid,
                    rid,
                    event_type or "",
                    list(serialized_extra.keys()),
                )
    if mode:
        item["mode"] = str(mode)
    segment_id = item.get("team_output_segment_id")
    if event_type == "chat.final" and isinstance(segment_id, str) and segment_id:
        item["id"] = f"segment-{segment_id}"

    return PreparedHistoryRecord(sid, item, {
        "request_id": rid, "channel_id": cid, "role": role_norm,
        "content": content_text, "timestamp": float(timestamp), "extra": extra,
        "channel_metadata": channel_metadata, "mode": mode, "subagent_id": subagent_id,
        "session_language": persistable_session_language(),
    })


def _update_history_record_metadata(prepared: PreparedHistoryRecord) -> None:
    facts = prepared.metadata
    sid, rid, cid = prepared.session_id, facts["request_id"], facts["channel_id"]
    role_norm, content_text = facts["role"], facts["content"]
    timestamp, extra = facts["timestamp"], facts["extra"]
    channel_metadata, subagent_id = facts["channel_metadata"], facts["subagent_id"]
    session_language = facts.get("session_language")
    is_cross_session_user = bool(
        role_norm == "user"
        and isinstance(extra, dict)
        and extra.get("message_origin") == SESSION_MESSAGE_ORIGIN
    )

    # 更新会话元数据
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            update_session_metadata,
        )

        update_session_metadata(
            session_id=sid,
            channel_id=cid,
            increment_message_count=True,
            session_language=session_language,
            # 传入用户消息内容,用于自动生成标题
            user_content=(
                content_text
                if role_norm == "user" and not is_cross_session_user
                else None
            ),
            # 传入渠道元数据,首次写入时持久化
            channel_metadata=channel_metadata,
            # A child transcript or cross-session message must not reroute
            # the parent conversation's server push.
            delivery_request_id=(
                rid if role_norm == "user" and not subagent_id and not is_cross_session_user else None
            ),
            # ``mode`` only labels this record (``_is_team_relevant`` filters team history by it); it is
            # not the route. A late team or subagent record writing it back would revive a route that
            # mode.set replaced, past the revision guard. Only mode.set and session create set the route.
            # 用户消息时刷新 last_user_message_at(用消息时间戳,比请求到达时刻更精确;
            # 与 AgentServer 的 _sync_chat_request_metadata 互补,覆盖所有记录用户消息的路径)
            last_user_message_at=(
                float(timestamp)
                if role_norm == "user" and not is_cross_session_user
                else None
            ),
        )
    except Exception as exc:
        logger.warning("更新会话元数据失败: %s", exc)


def enqueue_ask_user_stop(
    *,
    session_id: str,
    request_id: str,
    timestamp: float,
    question_ids: set[str] | None = None,
) -> Future[None] | None:
    """Persist a confirmed stop boundary in the session history."""
    if question_ids == set() or not history_exists(session_id):
        return None
    record = {
        "id": f"{request_id}:ask_user_closed",
        "role": "assistant",
        "request_id": request_id,
        "channel_id": "web",
        "timestamp": timestamp,
        "content": "",
        "event_type": "chat.ask_user_closed",
    }
    if question_ids is not None:
        record["question_request_ids"] = sorted(question_ids)
    receipt: Future[None] = Future()
    _enqueue_history_item(session_id, record, receipt=receipt)
    return receipt


def persist_cua_cancellation_in_parent_history(payload: dict[str, Any]) -> bool:
    """Persist the CUA terminal roster even when the parent stream has closed."""
    updated_at_ms = payload.get("updated_at_ms") or payload.get("updated_at")
    prepared = prepare_history_record(
        session_id=payload["parent_session_id"],
        request_id=f"subagent-roster-{payload['subagent_id']}:{payload['revision']}",
        channel_id="subagent",
        role="assistant",
        content=payload["description"],
        timestamp=float(updated_at_ms) / 1000 if updated_at_ms else time.time(),
        event_type="chat.subtask_update",
        extra=payload,
    )
    if prepared is None:
        return False
    try:
        _precheck_workspace_quota_for_history_append(prepared.record)
        receipt: Future[None] = Future()
        _enqueue_history_item(prepared.session_id, prepared.record, receipt=receipt)
        receipt.result()
    except Exception as exc:
        logger.warning("CUA cancellation could not be written to parent history: %s", exc)
        return False
    return True


def _precheck_workspace_quota_for_history_append(item: dict[str, Any]) -> None:
    """会话历史追加前的配额门禁（设计 §2.3）。

    满额抛 ``WorkspaceQuotaExceeded``；特性关闭或门禁依赖不可用时不阻断。
    """
    try:
        from jiuwenswarm.enterprise.capabilities.workspace.quota import (
            WorkspaceQuotaExceeded,
            check_workspace_write,
            is_workspace_quota_enabled,
        )
    except Exception:  # noqa: BLE001
        return
    if not is_workspace_quota_enabled():
        return
    try:
        approx = len(
            json.dumps(item, ensure_ascii=False, default=str).encode("utf-8")
        ) + 1  # jsonl 换行
        check_workspace_write(additional_bytes=max(64, approx))
    except WorkspaceQuotaExceeded:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.debug("[workspace.quota] history precheck skipped: %s", exc)


def append_history_record(
    *,
    session_id: str,
    request_id: str,
    channel_id: str,
    role: str,
    content: Any,
    timestamp: float,
    event_type: str | None = None,
    extra: dict[str, Any] | None = None,
    channel_metadata: dict[str, Any] | None = None,
    mode: str | None = None,
    subagent_id: str | None = None,
    wait_for_write: bool = False,
) -> None:
    """Queue a canonical record using the existing asynchronous writer."""
    prepared = prepare_history_record(
        session_id=session_id, request_id=request_id, channel_id=channel_id,
        role=role, content=content, timestamp=timestamp, event_type=event_type,
        extra=extra, channel_metadata=channel_metadata, mode=mode, subagent_id=subagent_id,
    )
    if prepared is None:
        return
    # §2.3：会话历史落盘前查配额；满额拒绝本条追加（与 origin/dev-stable 对齐）。
    _precheck_workspace_quota_for_history_append(prepared.record)
    if wait_for_write:
        receipt: Future[None] = Future()
        _enqueue_history_item(prepared.session_id, prepared.record, subagent_id=subagent_id, receipt=receipt)
        receipt.result()
    else:
        _enqueue_history_item(prepared.session_id, prepared.record, subagent_id=subagent_id)
    _update_history_record_metadata(prepared)


def _iter_committed_history(path: Path) -> Iterator[dict[str, Any]]:
    if path.suffix != ".jsonl":
        yield from (row for row in _read_history(path) if isinstance(row, dict))
        return
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(row, dict):
                yield row


_APPEND_INDEX: OrderedDict[Path, tuple[tuple[int, int, int, int], dict[str, int]]] = OrderedDict()


def _find_committed_append(path: Path, append_key: str) -> dict[str, Any] | None:
    """Index only append identities/offsets; extend the index for newly saved rows.

    Access is serialized by FILE_LOCK. Replacement/truncation invalidates the
    cache; a restart rebuilds it from the markers stored beside their content.
    """
    if not path.exists():
        return None
    if path.suffix != ".jsonl":
        for row in _iter_committed_history(path):
            marker = row.get("_session_append")
            if isinstance(marker, dict) and marker.get("key") == append_key:
                return row
            if row.get("channel_id") == "video_duplex" and row.get("request_id") == append_key:
                return row
        return None
    file_stat = path.stat()
    signature = (file_stat.st_dev, file_stat.st_ino, file_stat.st_size, file_stat.st_mtime_ns)
    old_signature, offsets = _APPEND_INDEX.get(path, ((0, 0, 0, 0), {}))
    changed_in_place = signature[2] == old_signature[2] and signature != old_signature
    if old_signature[:2] != signature[:2] or signature[2] < old_signature[2] or changed_in_place:
        old_signature, offsets = (0, 0, 0, 0), {}
    with path.open("rb") as stream:
        stream.seek(old_signature[2])
        while stream.tell() < signature[2]:
            offset = stream.tell()
            raw = stream.readline()
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            marker = row.get("_session_append")
            key = marker.get("key") if isinstance(marker, dict) else (
                row.get("request_id") if row.get("channel_id") == "video_duplex" else None)
            if isinstance(key, str):
                offsets.setdefault(key, offset)
        _APPEND_INDEX[path] = (signature, offsets)
        _APPEND_INDEX.move_to_end(path)
        while len(_APPEND_INDEX) > 32:
            _APPEND_INDEX.popitem(last=False)
        if append_key in offsets:
            stream.seek(offsets[append_key])
            return json.loads(stream.readline())
    return None


def enqueue_platform_history_commit(
    prepared: PreparedHistoryRecord,
    *,
    append_key: str,
    fingerprint: str,
    update_metadata: bool,
) -> Future[tuple[dict[str, Any], bool]]:
    """Queue a platform append and return its individual durable result."""
    if prepared.metadata.get("subagent_id"):
        raise ValueError("committed appends only support main session history")
    receipt: Future[tuple[dict[str, Any], bool]] = Future()
    item = _PlatformHistoryCommit(prepared, append_key, fingerprint, update_metadata)
    _enqueue_history_item(prepared.session_id, item, receipt=receipt)
    return receipt


def commit_history_record(
    prepared: PreparedHistoryRecord,
    *,
    append_key: str,
    fingerprint: str,
    update_metadata: bool,
    from_writer: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Commit after queued writes, returning the stored record and duplicate flag.

    No extension code executes while queue/file/lifecycle locks are held.
    The deduplication marker is written in the same record as its content.
    """
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    sid = prepared.session_id
    if prepared.metadata.get("subagent_id"):
        raise ValueError("committed appends only support main session history")
    with nullcontext() if from_writer else _QUEUE_ENQUEUE_LOCK:
        if not from_writer:
            WRITE_QUEUE.join()
        with lc.resource_lock("session", sid), FILE_LOCK:
            lc.write_guard(sid, generation=prepared.metadata.get("append_generation"))
            path = (
                _ensure_legacy_json_bootstrap(sid, fenced=False)
                if use_legacy_history_json()
                else _ensure_jsonl_bootstrap(sid, fenced=False)
            )
            previous = _find_committed_append(path, append_key)
            if previous is not None:
                marker = previous.get("_session_append")
                conflict = (marker.get("fingerprint") != fingerprint) if isinstance(marker, dict) else any(
                    previous.get(key) != value for key, value in prepared.record.items()
                    if key not in {"timestamp", "mode"}
                )
                if conflict:
                    raise HistoryAppendConflict("append identity already has different content")
                return copy.deepcopy(previous), True
            legacy_records = (
                _read_history(path)
                if path.suffix != ".jsonl" and _is_error_record(prepared.record)
                else None
            )
            duplicate = _find_committed_request_error(
                path, prepared.record, legacy_records=legacy_records,
            )
            if duplicate is not None:
                duplicate = copy.deepcopy(duplicate)
                duplicate.setdefault("id", prepared.record.get("id"))
                return duplicate, True
            record = copy.deepcopy(prepared.record)
            record["_session_append"] = {"key": append_key, "fingerprint": fingerprint}
            if path.suffix == ".jsonl":
                previous_size = path.stat().st_size if path.exists() else 0
                try:
                    _append_record_unfenced(path, record)
                except OSError:
                    try:
                        if path.exists():
                            with path.open("r+b") as stream:
                                stream.truncate(previous_size)
                    except OSError as rollback_error:
                        raise HistoryAppendOutcomeUnknown("history append rollback failed") from rollback_error
                    raise
            else:
                records = legacy_records if legacy_records is not None else _read_history(path)
                records.append(record)
                _write_records_unfenced(path, records)
    if update_metadata:
        _update_history_record_metadata(prepared)
    return record, False


def _iter_worker_failure_history(path: Path, session_id: str, request_id: str) -> Iterator[dict[str, Any]]:
    if not path.exists():
        return
    if path.suffix == ".jsonl":
        yield from _iter_error_records(path, include_completions=True)
        return
    from jiuwenswarm.server.runtime.session.history_stream import iter_history_rows

    # Decode only this request's errors; skip large unrelated legacy payloads.
    for row in iter_history_rows(
        path, session_id=session_id,
        include_record=lambda value: value.get("request_id") == request_id and _is_error_record(value),
    ):
        yield row.record


def persist_worker_failure(
    *, session_id: str, request_id: str, channel_id: str, error: str, code: str, timestamp: float,
    history_revision: int = 0,
) -> dict[str, Any] | None:
    """Commit a Front-observed failure even when the Runtime Worker is gone.

    Use the same cross-process fence as normal history writes. A completed
    request or an already recorded error must not acquire a second failure.
    """
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    from jiuwenswarm.server.runtime.session.session_metadata import (
        record_session_turn_error,
    )

    lc.validate_id(session_id)
    request_id = str(request_id or "").strip()
    if not request_id:
        return None
    prepared = prepare_history_record(
        session_id=session_id, request_id=request_id, channel_id=channel_id,
        role="assistant", content=error, timestamp=timestamp, event_type="chat.error",
        extra={"id": f"{request_id}:worker-error", "error": error, "code": code,
               "supervisor_failure_record": True, "is_complete": True},
    )
    if prepared is None:
        return None
    record = prepared.record
    _precheck_workspace_quota_for_history_append(record)
    # Front has no normal Runtime history queue to drain. Use the cross-process
    # session fence without blocking other sessions on this process's FILE_LOCK.
    with lc.resource_lock("session", session_id):
        lc.write_guard(session_id)
        # Never recreate a deleted or never-created conversation on a late error.
        if not lc.raw_metadata(session_id):
            return None
        revision = get_history_revision(session_id)
        if revision != history_revision:
            from jiuwenswarm.server.runtime.session.history_stream import (
                history_request_id,
                iter_history_rows,
            )

            retained_path = get_read_history_path(session_id)
            retained_request = retained_path.exists() and any(
                row.record.get("role") == "user" and history_request_id(row.record) == request_id
                for row in iter_history_rows(retained_path, session_id=session_id, metadata_only=True)
            )
            if not retained_request:
                return None
        path = (
            _ensure_legacy_json_bootstrap(session_id, fenced=False)
            if use_legacy_history_json()
            else _ensure_jsonl_bootstrap(session_id, fenced=False)
        )
        for previous in _iter_worker_failure_history(path, session_id, request_id):
            if previous.get("request_id") != request_id:
                continue
            if previous.get("supervisor_failure_record"):
                record = previous
                break
            if previous.get("event_type") == SESSION_REQUEST_COMPLETED_EVENT or _is_error_record(previous):
                return None
        else:
            if path.suffix == ".jsonl":
                previous_size = path.stat().st_size if path.exists() else 0
                try:
                    _append_record_unfenced(path, record)
                except OSError:
                    try:
                        if path.exists():
                            with path.open("r+b") as stream:
                                stream.truncate(previous_size)
                    except OSError as rollback_error:
                        raise HistoryAppendOutcomeUnknown("history append rollback failed") from rollback_error
                    raise
            else:
                from jiuwenswarm.server.runtime.session.history_stream import (
                    rewrite_legacy_json,
                )

                rewrite_legacy_json(session_id, path, path, append_record=record)
    # Metadata owns project -> session lock order; update after releasing the
    # history writer's locks. Repeating this also repairs an interrupted projection.
    record_session_turn_error(session_id, {
        "request_id": request_id, "error": record["content"], "code": record["code"],
        "timestamp": record["timestamp"],
    }, history_revision=revision)
    return record


def enqueue_history_request_completion(
    session_id: str,
    request_id: str,
    *,
    terminal_status: str = "success",
) -> Future[None] | None:
    """Persist a request boundary after its previously enqueued history."""

    sid = (session_id or "default").strip() or "default"
    rid = str(request_id or "").strip()
    if not rid or _is_ephemeral_heartbeat_session(sid):
        return None
    status = str(terminal_status or "").strip().lower()
    if status not in SESSION_REQUEST_TERMINAL_STATUSES:
        raise ValueError(f"unsupported request terminal status: {terminal_status!r}")
    receipt: Future[None] = Future()
    _enqueue_history_item(
        sid,
        {
            "id": f"{rid}:request_completed",
            "role": "assistant",
            "request_id": rid,
            "channel_id": "",
            "timestamp": time.time(),
            "content": "",
            "event_type": SESSION_REQUEST_COMPLETED_EVENT,
            "feedback_only": True,
            "status": status,
        },
        receipt=receipt,
    )
    return receipt


def append_compact_history_records(
    *,
    session_id: str,
    request_id: str,
    channel_id: str,
    summary: str | None,
    timestamp: float,
    trigger: str = "auto",
    stats: dict[str, Any] | None = None,
    mode: str | None = None,
) -> None:
    """Persist a compact boundary and optional transcript-only summary."""
    clean_summary = (summary or "").strip()
    metadata = {
        "compact_metadata": {
            "trigger": trigger,
            **(_serialize_value(stats) if isinstance(stats, dict) else {}),
        },
    }

    append_history_record(
        session_id=session_id,
        request_id=request_id,
        channel_id=channel_id,
        role="assistant",
        event_type="context.compact_boundary",
        content="Conversation compacted",
        timestamp=timestamp,
        extra=metadata,
        mode=mode,
    )

    if not clean_summary:
        return

    append_history_record(
        session_id=session_id,
        request_id=request_id,
        channel_id=channel_id,
        role="assistant",
        event_type="context.compact_summary",
        content=clean_summary,
        timestamp=timestamp + 0.001,
        extra={
            **metadata,
            "is_compact_summary": True,
            "transcript_only": True,
        },
        mode=mode,
    )


def truncate_history_records(*, session_id: str, cut_index: int) -> dict[str, Any]:
    """截断会话历史到指定位置（线程安全）。

    先等待异步写入队列刷盘，再持锁截断当前激活的历史文件。
    返回截断结果 dict，包含 remaining / removed 计数。
    """
    sid = (session_id or "default").strip() or "default"
    WRITE_QUEUE.join()

    from jiuwenswarm.server.runtime.session import lifecycle as lc

    fpath = get_read_history_path(sid)
    metadata = lc.raw_metadata(sid)
    with lc.resource_lock("project", lc.project_id_for(metadata)), lc.resource_lock("session", sid):
        lc.write_guard(sid)
        return _truncate_history_records_locked(sid, fpath, cut_index)


def _truncate_history_records_locked(sid: str, fpath: Path, cut_index: int) -> dict[str, Any]:
    with FILE_LOCK:
        if not fpath.exists():
            return {"remaining_records": 0, "removed_records": 0}
        history = load_history_records(sid)
        if not isinstance(history, list):
            return {"remaining_records": 0, "removed_records": 0}
        total = len(history)
        if cut_index < 0:
            cut_index = 0
        if cut_index > total:
            cut_index = total
        truncated = history[:cut_index]
        _replace_main_history_locked(sid, fpath, truncated)
        return {
            "remaining_records": len(truncated),
            "removed_records": total - len(truncated),
        }
