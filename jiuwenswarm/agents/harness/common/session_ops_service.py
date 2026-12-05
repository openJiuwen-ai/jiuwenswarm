# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import codecs
import copy
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING

from agent_gateway.common.session_message import SESSION_MESSAGE_ORIGIN

from jiuwenswarm.common.stage_timer import async_stage
from jiuwenswarm.common.utils import get_agent_sessions_dir, get_agent_workspace_dir
from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session.history_io import run_history_io
from jiuwenswarm.server.runtime.session.history_replay import (
    HistoryReplayCursor,
    HistoryReplayError,
    read_history_replay,
    try_prefetch_history_prefix,
)
from jiuwenswarm.server.runtime.session.recovery_budget import LegacyGroupLimit, LegacyLimitSource
from jiuwenswarm.server.runtime.session.session_history import (
    flush_history_writes,
    get_read_history_path,
    history_exists,
    load_history_records,
    write_history_records,
    _write_records_to_path,
)
from jiuwenswarm.server.runtime.session.session_metadata import init_session_metadata

if TYPE_CHECKING:
    from openjiuwen.harness import DeepAgent

logger = logging.getLogger(__name__)

# Speculative reads run alongside adapter assembly, before recovery admission.
# Larger files are decoded only by the admitted restore.
_MAX_HISTORY_PREFETCH_BYTES = 128 * 1024


@dataclass(frozen=True)
class SessionHistorySnapshot:
    """One request's pre-read history, fenced by its existing Runtime owner."""

    session_id: str
    before_request_id: str
    generation: int
    runtime_owner: tuple[int, float | int]
    path: Path
    file_identity: tuple[int, int, int, int, int]
    records: tuple[dict[str, Any], ...]
    replay_cursor: HistoryReplayCursor | None = None


def _history_file_identity(path: Path) -> tuple[int, int, int, int, int]:
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _history_runtime_owner(value: dict[str, Any]) -> tuple[int, float | int] | None:
    owner = value.get("runtime_owner") or {}
    if owner.get("pid") != os.getpid():
        return None
    identity = owner.get("started_at")
    if identity is None:
        identity = owner.get("start_ticks")
    if identity is None:
        return None
    return (owner["pid"], identity)


def prefetch_session_history(
    session_id: str, *, history_before_request_id: str | None,
) -> SessionHistorySnapshot | None:
    """Read a complete request prefix while Agent resources are prepared.

    Missing ownership or an undelivered user-history receipt keeps the original
    late read. The caller retains the session adapter lock until this I/O drains.
    No session files, transactions, metadata or ownership are changed here.
    """
    boundary = str(history_before_request_id or "").strip()
    if not boundary:
        return None
    from jiuwenswarm.server.runtime.session.context_snapshot import has_snapshot_hint

    if has_snapshot_hint(session_id):
        return None
    owner = None

    def eligible(path: Path, size: int, state: dict[str, Any]) -> bool:
        nonlocal owner
        owner = _history_runtime_owner(state)
        return (
            owner is not None and not state.get("write_blocked")
            and size <= _MAX_HISTORY_PREFETCH_BYTES
            and _path_has_recovery_prefix(path, session_id, boundary, size)
        )

    try:
        batch = try_prefetch_history_prefix(session_id, boundary, eligible)
        if batch is None or owner is None:
            return None
        if not any(record.get("role") in {"user", "human"}
                   and str(record.get("request_id") or "").strip() == boundary for record in batch.records):
            return None
        cursor = batch.prefix_cursor
        return SessionHistorySnapshot(session_id, boundary, cursor.generation, owner, cursor.path,
                                      cursor.identity, tuple(batch.records), cursor)
    except Exception as exc:
        # The admitted restore rereads the source and reports any authoritative error.
        logger.debug("session history pre-read unavailable for %s: %s", session_id, exc)
        return None


def _history_snapshot_is_current(
    snapshot: SessionHistorySnapshot, session_id: str, boundary: str,
) -> bool:
    if snapshot.session_id != session_id or snapshot.before_request_id != boundary:
        return False
    try:
        with lc.resource_lock("session", session_id):
            lc.guard(session_id)
            value = lc.state("session", session_id)
            return (
                int(value.get("generation", 0)) == snapshot.generation
                and not value.get("write_blocked")
                and _history_runtime_owner(value) == snapshot.runtime_owner
                and get_read_history_path(session_id) == snapshot.path
                and _history_file_identity(snapshot.path) == snapshot.file_identity
            )
    except Exception:
        return False


def _legacy_limit_source_is_current(source: LegacyLimitSource) -> bool:
    try:
        cursor = source.cursor
        with lc.resource_lock("session", source.session_id, blocking=False):
            lc.guard(source.session_id)
            state = lc.state("session", source.session_id)
            return (
                not state.get("write_blocked")
                and int(state.get("generation", 0)) == cursor.generation
                and get_read_history_path(source.session_id) == cursor.path
                and _history_file_identity(cursor.path) == cursor.identity
            )
    except Exception:
        # An unverifiable cached limit must defer to the admitted history reader.
        return False


def _has_recovery_prefix(session_id: str, boundary: str) -> bool:
    """Check if a restore might be needed without materializing history payloads."""
    try:
        # This speculative check runs before recovery admission. A busy lock
        # must defer to the admitted reader, never occupy the shared executor.
        with lc.resource_lock("session", session_id, blocking=False):
            if not history_exists(session_id):
                return False
            lc.guard(session_id)
            path = get_read_history_path(session_id)
            return _path_has_recovery_prefix(path, session_id, boundary, path.stat().st_size)
    except (OSError, ValueError, lc.LifecycleError):
        return True


def _path_has_recovery_prefix(path: Path, session_id: str, boundary: str, size: int) -> bool:
    from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayLimits
    from jiuwenswarm.server.runtime.session.history_stream import iter_history_rows

    if not size:
        return False
    if not boundary and size > _MAX_HISTORY_PREFETCH_BYTES:
        return True
    if size > HistoryReplayLimits().max_record_bytes:
        return True
    jsonl = path.suffix.lower() == ".jsonl"
    try:
        with closing(iter_history_rows(path, session_id=session_id, metadata_only=True, end=size)) as rows:
            first = next(rows, None)
            if first is None:
                if not jsonl:
                    return False  # The scanner consumed and validated the entire empty array.
                # A BOM on an otherwise blank JSONL line is a nonempty, invalid
                # record for the line-oriented reader. Ordinary whitespace is empty.
                with path.open("rb") as source:
                    return source.read(len(codecs.BOM_UTF8)) == codecs.BOM_UTF8
            if (not boundary or first.record.get("role") not in {"user", "human"}
                    or str(first.record.get("request_id") or "").strip() != boundary):
                return True
            if not jsonl:
                # Verify the closing array and any trailing whitespace. Leave
                # longer tails to the admitted reader.
                return size - first.end > _MAX_HISTORY_PREFETCH_BYTES or next(rows, None) is not None
            if first.end != size:
                return True
            # The migration scanner accepts multiline objects. Only bypass for
            # one complete physical JSONL record, including any leading BOM.
            with path.open("rb") as source:
                remaining = first.value_end
                while remaining:
                    chunk = source.read(min(65536, remaining))
                    if not chunk or b"\n" in chunk:
                        return True
                    remaining -= len(chunk)
            return False
    except (HistoryReplayError, ValueError, TypeError, RecursionError):
        return True

_FORK_HISTORY_SESSION_KEYS = frozenset({
    "session_id",
    "parent_session_id",
    "product_session_id",
    "execution_session_id",
    "sessionId",
    "parentSessionId",
    "productSessionId",
    "executionSessionId",
})
_FORK_CONTEXT_MARKER_METADATA_KEY = "_jiuwenswarm_fork_context_marker"


def _fork_source_from_history(history_records: list[dict[str, Any]]) -> str:
    """Return the direct fork parent recorded on copied history items."""
    for record in history_records:
        marker = record.get("forked_from")
        source_session_id = (
            marker.get("session_id") if isinstance(marker, dict) else marker
        )
        if isinstance(source_session_id, str) and source_session_id.strip():
            return source_session_id.strip()
    return ""


def _fork_source_for_session(
    session_id: str,
    history_records: list[dict[str, Any]],
) -> str:
    """Resolve the direct fork parent from canonical metadata or history."""
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )

        metadata = get_session_metadata(session_id, enable_writeback=False)
        marker = metadata.get("forked_from") if isinstance(metadata, dict) else None
        source_session_id = (
            marker.get("session_id") if isinstance(marker, dict) else marker
        )
        if isinstance(source_session_id, str) and source_session_id.strip():
            return source_session_id.strip()
    except Exception as exc:
        logger.debug(
            "failed to resolve fork parent from metadata for %s: %s",
            session_id,
            exc,
        )

    return _fork_source_from_history(history_records)


def _mark_fork_context(
    messages: list[Any],
    source_session_id: str,
) -> list[Any]:
    """Add model-visible fork provenance without duplicating ancestor markers."""
    from openjiuwen.core.foundation.llm.schema.message import SystemMessage

    inherited_messages: list[Any] = []
    for message in messages:
        metadata = getattr(message, "metadata", None)
        has_marker = (
            isinstance(metadata, dict)
            and bool(metadata.get(_FORK_CONTEXT_MARKER_METADATA_KEY))
        )
        if not has_marker:
            inherited_messages.append(message)
    marker = SystemMessage(
        content=(
            "This conversation was forked from chat "
            f"{source_session_id}. The messages that follow were inherited from "
            "that source chat and are available as prior conversation context. "
            "When the user refers to the previous or source chat, answer directly "
            "from this inherited history."
        ),
        metadata={_FORK_CONTEXT_MARKER_METADATA_KEY: source_session_id},
    )
    return [marker, *inherited_messages]


def _get_context_processors(react_agent: Any) -> list[tuple[str, Any]] | None:
    """Return the configured context processors for lifecycle-created contexts.

    Warmup and rewind run outside ``ReActAgent._init_context``.  They must
    explicitly carry the rail-populated processor chain when they create a
    context, otherwise the context is cached with no compressor/debug
    processor and later ReAct calls keep reusing that incomplete object.
    """
    config = getattr(react_agent, "_config", None)
    processors = getattr(config, "context_processors", None)
    if not isinstance(processors, (list, tuple)) or not processors:
        return None
    return list(processors)


def _derive_first_prompt(history: list[dict[str, Any]]) -> str:
    for record in history:
        if record.get("role") != "user":
            continue
        content = record.get("content", "")
        if not isinstance(content, str) or not content.strip():
            continue
        text = re.sub(r"\s+", " ", content).strip()
        return text[:100] if text else "Branched conversation"
    return "Branched conversation"


def _copy_fork_history_value(
    value: Any,
    *,
    source_session_id: str,
    target_session_id: str,
) -> Any:
    """Deep-copy history while rebinding fields that own the session boundary."""
    if isinstance(value, list):
        return [
            _copy_fork_history_value(
                item,
                source_session_id=source_session_id,
                target_session_id=target_session_id,
            )
            for item in value
        ]
    if not isinstance(value, dict):
        return value

    copied: dict[str, Any] = {}
    for key, item in value.items():
        if key == "session_usage":
            continue
        if key in _FORK_HISTORY_SESSION_KEYS and item == source_session_id:
            copied[key] = target_session_id
            continue
        copied[key] = _copy_fork_history_value(
            item,
            source_session_id=source_session_id,
            target_session_id=target_session_id,
        )
    return copied


def _fork_record_content(record: dict[str, Any]) -> str:
    content = record.get("content")
    if isinstance(content, str) and content:
        return content
    payload = record.get("event_payload")
    if isinstance(payload, dict) and isinstance(payload.get("content"), str):
        return payload["content"]
    return content if isinstance(content, str) else ""


def _fork_timestamp_seconds(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _fork_history_prefix(
    records: list[dict[str, Any]],
    *,
    message_id: str,
    role: str,
    content: str,
    timestamp: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return history through the selected visible message, inclusive."""
    normalized_role = role.strip().lower()
    candidates: list[tuple[int, dict[str, Any]]] = []
    for index, record in enumerate(records):
        record_role = str(record.get("role") or "").strip().lower()
        if not normalized_role or record_role == normalized_role:
            candidates.append((index, record))

    normalized_message_id = message_id.strip()
    if normalized_message_id:
        exact = [
            (index, record)
            for index, record in candidates
            if str(record.get("id") or "").strip() == normalized_message_id
        ]
        if content:
            exact_content = [
                item for item in exact if _fork_record_content(item[1]) == content
            ]
            if exact_content:
                exact = exact_content
        if normalized_role == "assistant":
            exact_final = [
                item
                for item in exact
                if str(item[1].get("event_type") or "").strip() in {"", "chat.final"}
            ]
            if exact_final:
                exact = exact_final
        if exact:
            index, selected = exact[-1]
            return records[: index + 1], selected

    if content:
        content_matches = [
            item for item in candidates if _fork_record_content(item[1]) == content
        ]
        if content_matches:
            cutoff_seconds = _fork_timestamp_seconds(timestamp)
            if cutoff_seconds is not None:
                content_matches.sort(
                    key=lambda item: abs(
                        (_fork_timestamp_seconds(item[1].get("timestamp")) or 0)
                        - cutoff_seconds
                    )
                )
                index, selected = content_matches[0]
            else:
                index, selected = content_matches[-1]
            return records[: index + 1], selected

    cutoff_seconds = _fork_timestamp_seconds(timestamp)
    if cutoff_seconds is not None and candidates:
        timestamp_matches: list[tuple[float, int, dict[str, Any]]] = []
        for index, record in candidates:
            record_seconds = _fork_timestamp_seconds(record.get("timestamp"))
            if record_seconds is None:
                continue
            timestamp_matches.append(
                (abs(record_seconds - cutoff_seconds), index, record)
            )
        if timestamp_matches:
            distance, index, selected = min(timestamp_matches, key=lambda item: item[0])
            if distance <= 30:
                return records[: index + 1], selected

    raise ValueError("fork cutoff message not found")


def _get_unique_fork_name(base_name: str, existing_titles: set[str]) -> str:
    """Generate a unique fork title.

    With custom name:  "custom-name (Branch)"
    Without name:      "(Branch)" or "(Branch N)"
    """
    candidate = f"{base_name} (Branch)" if base_name else "(Branch)"
    if candidate not in existing_titles:
        return candidate
    pattern = re.compile(
        r"^" + re.escape(base_name) + r" \(Branch(?: (\d+))?\)$"
        if base_name
        else r"^\(Branch(?: (\d+))?\)$"
    )
    used_numbers: set[int] = {1}
    for title in existing_titles:
        m = pattern.match(title)
        if m:
            num = int(m.group(1)) if m.group(1) else 1
            used_numbers.add(num)
    next_number = 2
    while next_number in used_numbers:
        next_number += 1
    return f"{base_name} (Branch {next_number})" if base_name else f"(Branch {next_number})"


def fork_session(
    *,
    source_session_id: str,
    target_session_id: str,
    title: str = "",
    channel_id: str = "tui",
    cutoff_message_id: str = "",
    cutoff_role: str = "",
    cutoff_content: str = "",
    cutoff_timestamp: Any = None,
    session_equipment_override: dict[str, object] | None = None,
) -> dict[str, Any]:
    lc.validate_id(source_session_id)
    lc.validate_id(target_session_id)
    from jiuwenswarm.server.runtime.session.history_artifacts import ArtifactCopyError, copy_history_artifacts

    sessions_dir = get_agent_sessions_dir()
    source_dir = sessions_dir / source_session_id
    target_dir = sessions_dir / target_session_id

    if not source_dir.exists():
        raise ValueError("source session not found")
    if target_dir.exists():
        raise ValueError("target session already exists")

    has_message_cutoff = bool(
        cutoff_message_id.strip()
        or cutoff_role.strip()
        or cutoff_content
        or cutoff_timestamp is not None
    )
    history_records: list[dict[str, Any]] | None = None
    selected_record: dict[str, Any] | None = None
    flush_history_writes()
    if history_exists(source_session_id):
        try:
            data = load_history_records(source_session_id)
            if isinstance(data, list):
                history_records = data
        except Exception as exc:
            if has_message_cutoff:
                raise ValueError("fork cutoff message not found") from exc
            logger.warning("fork: failed to read source history: %s", exc)

    if has_message_cutoff:
        if not history_records:
            raise ValueError("fork cutoff message not found")
        history_records, selected_record = _fork_history_prefix(
            history_records,
            message_id=cutoff_message_id,
            role=cutoff_role,
            content=cutoff_content,
            timestamp=cutoff_timestamp,
        )

    target_dir.mkdir(parents=True, exist_ok=True)

    if history_records is not None:
        try:
            forked_records: list[dict[str, Any]] = []
            for record in history_records:
                forked_record = _copy_fork_history_value(
                    record,
                    source_session_id=source_session_id,
                    target_session_id=target_session_id,
                )
                forked_record = copy_history_artifacts(forked_record, source_session_id, target_session_id)
                forked_record["forked_from"] = {
                    "session_id": source_session_id,
                    "original_id": record.get("id", ""),
                }
                forked_records.append(forked_record)
            if forked_records:
                write_history_records(
                    target_session_id,
                    forked_records,
                    preserve_existing_format=False,
                )
        except Exception as exc:
            if has_message_cutoff or isinstance(exc, ArtifactCopyError):
                if target_dir.resolve() == sessions_dir.resolve() / target_session_id:
                    shutil.rmtree(target_dir, ignore_errors=True)
                raise
            logger.warning("fork: failed to add forked_from to history: %s", exc)

    from jiuwenswarm.server.client_attachments.registry import conversation_app
    from jiuwenswarm.server.runtime.session.session_metadata import (
        _normalize_session_equipment_names,
        _current_timestamp,
        _enqueue_write,
        collect_all_sessions_metadata,
        get_session_metadata,
    )

    source_meta = get_session_metadata(source_session_id)

    if title:
        base_name = title
    elif source_meta.get("title"):
        base_name = source_meta["title"]
    else:
        # Don't derive from first prompt — "(Branch)" alone is cleaner
        # for the status bar. First prompt like "hi" makes an ugly title.
        base_name = ""

    existing_titles: set[str] = set()
    try:
        for session in collect_all_sessions_metadata():
            existing_title = session.get("title", "")
            if existing_title:
                existing_titles.add(existing_title)
    except Exception as exc:
        logger.debug("fork_session: failed to get existing titles: %s", exc)

    final_title = _get_unique_fork_name(base_name, existing_titles)
    source_mode = source_meta.get("mode", "code.normal")
    selected_timestamp = (
        _fork_timestamp_seconds(selected_record.get("timestamp"))
        if selected_record is not None
        else None
    )

    metadata = {
        "session_id": target_session_id,
        "channel_id": channel_id,
        "user_id": source_meta.get("user_id", ""),
        "created_at": _current_timestamp(),
        "last_message_at": (
            selected_timestamp
            if selected_timestamp is not None
            else source_meta.get("last_message_at", 0)
        ),
        "title": final_title,
        "message_count": (
            len(history_records)
            if has_message_cutoff and history_records is not None
            else source_meta.get("message_count", 0)
        ),
        "mode": source_mode,
        "forked_from": source_session_id,
        # 复制源会话的项目归属字段，确保分叉会话继承原项目归属
        "project_id": source_meta.get("project_id", ""),
        "project_dir": source_meta.get("project_dir", ""),
    }
    metadata["moa_enabled"] = source_meta.get("moa_enabled") is True
    for field in ("execution_profile", "role_instructions", "work_mode"):
        if field in source_meta:
            metadata[field] = source_meta[field]
    # NPC 主从 fork：leader 会话透传 roster 定义，并为 fork 级联
    # 创建全新 member 会话（空历史，成员历史属于原会话资产）；member 被单独
    # fork 时剥离从属标记，成为独立的单 NPC 会话。运行时绑定不随 fork 复制。
    from jiuwenswarm.runtime.app_role import APP_ROLE_PROFILE, is_app_role_team, is_npc_session

    if is_npc_session(source_meta):
        metadata["npc_session"] = True
    if source_meta.get("execution_profile") == APP_ROLE_PROFILE:
        raw_team = source_meta.get("npc_team")
        npc_team = raw_team if isinstance(raw_team, dict) else None
        is_member_session = isinstance(source_meta.get("npc_member"), dict)
        if is_app_role_team(source_meta):
            metadata["npc_team"] = copy.deepcopy(npc_team)
        elif not is_member_session and npc_team:
            metadata["npc_team"] = copy.deepcopy(npc_team)
            channel_key = str(channel_id or "web").strip() or "web"
            member_sessions = {
                str(member.get("name") or ""): (
                    f"{channel_key}_{int(time.time() * 1000):x}_{uuid.uuid4().hex[:12]}"
                )
                for member in npc_team.get("members", [])
                if isinstance(member, dict) and member.get("name")
            }
            metadata["npc_member_sessions"] = member_sessions
            for member in npc_team.get("members", []):
                member_name = str(member.get("name") or "")
                member_sid = member_sessions.get(member_name)
                if not member_sid:
                    continue
                member_title = member.get("title") or " · ".join(
                    part for part in (str(final_title or "").strip(), member_name) if part
                )
                init_session_metadata(
                    session_id=member_sid,
                    channel_id=channel_id,
                    user_id=str(source_meta.get("user_id") or ""),
                    title=member_title,
                    mode=str(source_mode or "agent"),
                    project_dir=str(source_meta.get("project_dir") or ""),
                    project_id=str(source_meta.get("project_id") or ""),
                    persist_session=False,
                    work_mode=str(source_meta.get("work_mode") or ""),
                    model=str(source_meta.get("model") or ""),
                    moa_enabled=False,
                    execution_profile=APP_ROLE_PROFILE,
                    role_instructions=str(member.get("role_instructions") or ""),
                    npc_member={
                        "leader_session_id": target_session_id,
                        "name": member_name,
                    },
                )
    if "model_selection" in source_meta:
        metadata["model_selection"] = copy.deepcopy(source_meta["model_selection"])
    if "model" in source_meta:
        metadata["model"] = source_meta["model"]
    source_equipment = source_meta.get("session_equipment")
    if isinstance(source_equipment, dict) or session_equipment_override:
        equipment = copy.deepcopy(source_equipment) if isinstance(source_equipment, dict) else {}
        for key, value in (session_equipment_override or {}).items():
            if key == "agent_template_name" and isinstance(value, str):
                equipment[key] = value.strip()
            elif key in ("plugin_names", "mcp", "preset_mcp_applied"):
                equipment[key] = _normalize_session_equipment_names(value)
        metadata["session_equipment"] = equipment
    source_app = conversation_app(source_meta)
    if source_app is not None:
        metadata["client_app"] = source_app.id
    if selected_record is not None:
        metadata["forked_at"] = {
            "message_id": str(selected_record.get("id") or ""),
            "record_count": len(history_records or []),
        }
    # 复制源会话的 channel_metadata，确保分叉会话在 /resume 按项目目录过滤时可见
    source_channel_meta = source_meta.get("channel_metadata")
    if source_channel_meta and isinstance(source_channel_meta, dict):
        metadata["channel_metadata"] = dict(source_channel_meta)
    _enqueue_write(target_session_id, metadata, sync_write=True)

    return {
        "session_id": target_session_id,
        "source_session_id": source_session_id,
        "title": final_title,
        "moa_enabled": metadata["moa_enabled"],
    }


def rewind_session(
    *,
    session_id: str,
    turn_index: int,
) -> dict[str, Any]:
    if turn_index < 1:
        raise ValueError("turn_index must be >= 1")

    history_path = get_read_history_path(session_id)
    if not history_path.exists():
        raise ValueError("session history not found")

    from jiuwenswarm.server.runtime.session.session_history import truncate_history_records

    history = load_history_records(session_id)
    if not isinstance(history, list):
        raise ValueError("invalid history format")

    user_positions = []
    for i, record in enumerate(history):
        if record.get("role") == "user":
            user_positions.append(i)

    total_turns = len(user_positions)
    if total_turns == 0:
        raise ValueError("no user messages in session")
    if turn_index > total_turns:
        raise ValueError(
            f"turn_index {turn_index} exceeds total turns ({total_turns})"
        )

    target_user_index = user_positions[turn_index - 1]
    cut_index = target_user_index

    removed_turn_content = ""
    if 0 <= target_user_index < len(history):
        content = history[target_user_index].get("content", "")
        raw = content if isinstance(content, str) else str(content)
        # 剥离 <file-content> 块（系统注入的文件元数据，非用户实际输入）
        removed_turn_content = re.sub(r"<file-content[^>]*>.*?</file-content>", "", raw, flags=re.DOTALL).strip()

    # 在截断 history 之前，记录目标 turn 的时间戳（用于后续清理 file_ops）
    cut_timestamp = history[cut_index].get("timestamp")

    # 同样必须在下面 update_session_metadata 之前解析项目目录：metadata.json 是
    # 非原子的原地覆写且走后台线程，之后再让 truncate_file_ops 自己去推断，会撞上
    # 半截文件 → JSONDecodeError → 静默返回 None → 扫不到 file_ops → 清理无声失效。
    project_dir: str | None = None
    try:
        from jiuwenswarm.server.utils.diff_service import get_diff_service

        project_dir = get_diff_service().resolve_project_dir(session_id)
    except Exception as exc:
        logger.warning("rewind_session: failed to resolve project_dir: %s", exc)

    result = truncate_history_records(session_id=session_id, cut_index=cut_index)

    from jiuwenswarm.server.runtime.session.session_metadata import update_session_metadata

    update_session_metadata(
        session_id=session_id,
        set_message_count=result["remaining_records"],
    )

    # 清理 session-specific file_ops 日志，使 turn diff 显示与截断后的 history 一致
    # 必须在 truncate_history_records 之后调用，但传入截断前获取的时间戳
    #
    # soft=True: 本函数只回退对话、不动工作区文件。硬删除快照会让这些文件永久
    # 失去回滚能力（后续 /rewind 选 code 找不到它们，却仍报告成功）。
    if cut_timestamp is not None:
        try:
            from jiuwenswarm.server.utils.diff_service import get_diff_service

            get_diff_service().truncate_file_ops_by_timestamp(
                session_id, cut_timestamp, project_dir=project_dir, soft=True,
            )
        except Exception as exc:
            logger.warning("rewind_session: failed to truncate file_ops: %s", exc)

    return {
        "session_id": session_id,
        "turn_index": turn_index,
        "content": removed_turn_content,
        "content_preview": removed_turn_content[:80] if removed_turn_content else "",
        "remaining_records": result["remaining_records"],
        "removed_records": result["removed_records"],
    }


def compact_partial_session(
    *,
    session_id: str,
    turn_index: int,
    direction: str = "from",
    llm_summary: str | None = None,
) -> dict[str, Any]:
    if turn_index < 1:
        raise ValueError("turn_index must be >= 1")

    history_path = get_read_history_path(session_id)
    if not history_path.exists():
        raise ValueError("session history not found")

    history = load_history_records(session_id)
    if not isinstance(history, list):
        raise ValueError("invalid history format")

    user_positions = []
    for i, record in enumerate(history):
        if record.get("role") == "user":
            user_positions.append(i)

    total_turns = len(user_positions)
    if total_turns == 0:
        raise ValueError("no user messages in session")
    if turn_index > total_turns:
        raise ValueError(
            f"turn_index {turn_index} exceeds total turns ({total_turns})"
        )

    target_user_index = user_positions[turn_index - 1]

    from jiuwenswarm.server.runtime.session.session_history import (
        FILE_LOCK,
        WRITE_QUEUE,
        truncate_history_records,
    )
    from jiuwenswarm.server.runtime.session.session_metadata import update_session_metadata

    removed_turn_content = ""
    if 0 <= target_user_index < len(history):
        content = history[target_user_index].get("content", "")
        raw = content if isinstance(content, str) else str(content)
        removed_turn_content = re.sub(r"<file-content[^>]*>.*?</file-content>", "", raw, flags=re.DOTALL).strip()

    if direction == "from":
        cut_timestamp = history[target_user_index].get("timestamp")
        summarized_count = len(history) - target_user_index
        # 在 update_session_metadata 之前解析（同 rewind_session，避免元数据写入竞态）
        compact_project_dir: str | None = None
        try:
            from jiuwenswarm.server.utils.diff_service import get_diff_service

            compact_project_dir = get_diff_service().resolve_project_dir(session_id)
        except Exception as exc:
            logger.warning("compact_partial_session: failed to resolve project_dir: %s", exc)

        result = truncate_history_records(session_id=session_id, cut_index=target_user_index)
        remaining = result["remaining_records"]
        removed = result["removed_records"]

        # soft=True: 摘要化同样只改对话、不动工作区文件（同 rewind_session）
        if cut_timestamp is not None:
            try:
                from jiuwenswarm.server.utils.diff_service import get_diff_service
                get_diff_service().truncate_file_ops_by_timestamp(
                    session_id, cut_timestamp,
                    project_dir=compact_project_dir, soft=True,
                )
            except Exception as exc:
                logger.warning("compact_partial_session: failed to truncate file_ops: %s", exc)

    elif direction == "up_to":
        kept = history[target_user_index:]
        summarized_count = target_user_index
        removed = summarized_count
        remaining = len(kept)

        WRITE_QUEUE.join()
        write_history_records(session_id, kept)
    else:
        raise ValueError(f"unknown direction: {direction}")

    update_session_metadata(
        session_id=session_id,
        set_message_count=remaining,
    )

    request_id = str(uuid.uuid4())
    now = time.time()

    short_text = (
        f"Summarized {summarized_count} messages from this point."
        if direction == "from"
        else f"Summarized {summarized_count} messages up to this point."
    )

    boundary_record = {
        "id": f"{request_id}:assistant",
        "role": "assistant",
        "request_id": request_id,
        "channel_id": "tui",
        "timestamp": now,
        "content": "Conversation compacted",
        "event_type": "context.compact_boundary",
        "compact_metadata": {
            "trigger": "manual_rewind",
            "direction": direction,
            "turn_index": turn_index,
            "summarized_messages": summarized_count,
        },
    }

    summary_record = {
        "id": f"{request_id}:assistant_summary",
        "role": "assistant",
        "request_id": request_id,
        "channel_id": "tui",
        "timestamp": now + 0.001,
        "content": short_text,
        "event_type": "context.rewind_summary",
        "compact_metadata": {
            "trigger": "manual_rewind",
            "direction": direction,
            "turn_index": turn_index,
            "summarized_messages": summarized_count,
        },
        "is_compact_summary": True,
    }

    WRITE_QUEUE.join()
    metadata = lc.raw_metadata(session_id)
    with (
        lc.resource_lock("project", lc.project_id_for(metadata)),
        lc.resource_lock("session", session_id),
        FILE_LOCK,
    ):
        lc.write_guard(session_id)
        existing = load_history_records(session_id) if history_path.exists() else []
        if not isinstance(existing, list):
            existing = []
        existing.append(boundary_record)
        existing.append(summary_record)

        if llm_summary:
            compact_summary_record = {
                "id": f"{request_id}:assistant_csummary",
                "role": "assistant",
                "request_id": request_id,
                "channel_id": "tui",
                "timestamp": now + 0.002,
                "content": llm_summary,
                "event_type": "context.compact_summary",
                "compact_metadata": {
                    "trigger": "manual_rewind",
                    "direction": direction,
                    "turn_index": turn_index,
                    "summarized_messages": summarized_count,
                },
                "is_compact_summary": True,
                "transcript_only": True,
            }
            existing.append(compact_summary_record)

        _write_records_to_path(history_path, existing)

    return {
        "session_id": session_id,
        "turn_index": turn_index,
        "content": removed_turn_content,
        "content_preview": removed_turn_content[:80] if removed_turn_content else "",
        "remaining_records": remaining + 2,
        "removed_records": removed,
        "summarized_messages": summarized_count,
        "direction": direction,
    }


_NON_USER_AUTHORED_TAGS = (
    "<local-command-stdout>",
    "<local-command-stderr>",
    "<bash-stdout>",
    "<bash-stderr>",
    "<task-notification>",
    "<tick>",
    "<teammate-message",
)


def _is_selectable_user_message(content: str) -> bool:
    for tag in _NON_USER_AUTHORED_TAGS:
        if tag in content:
            return False
    return True


def list_session_turns(
    *,
    session_id: str,
    project_dir: str | None = None,
) -> dict[str, Any]:
    if not history_exists(session_id):
        return {"turns": [], "total": 0}

    try:
        history = load_history_records(session_id)
    except Exception as exc:
        logger.warning("list_session_turns: failed to read history: %s", exc)
        return {"turns": [], "total": 0}

    if not isinstance(history, list):
        return {"turns": [], "total": 0}

    diff_stats_map: dict[int, dict[str, int]] = {}
    diff_files_map: dict[int, list[dict[str, Any]]] = {}
    try:
        from jiuwenswarm.server.utils.diff_service import get_diff_service

        diff_service = get_diff_service()
        turn_diffs = diff_service.get_turn_diffs(session_id, project_dir)
        if isinstance(turn_diffs, list):
            for td in turn_diffs:
                ti = td.get("turnIndex")
                if isinstance(ti, int) and ti > 0:
                    diff_stats_map[ti] = td.get("stats", {})
                    files_data: list[dict[str, Any]] = []
                    for fp, finfo in td.get("files", {}).items():
                        files_data.append({
                            "path": fp,
                            "linesAdded": finfo.get("linesAdded", 0),
                            "linesRemoved": finfo.get("linesRemoved", 0),
                            "isNewFile": finfo.get("isNewFile", False),
                        })
                    diff_files_map[ti] = files_data
    except Exception as exc:
        logger.debug("list_session_turns: diff service unavailable: %s", exc)

    turns = []
    user_count = 0
    for record in history:
        if record.get("role") != "user":
            continue
        user_count += 1
        content = record.get("content", "")
        if isinstance(content, str) and not _is_selectable_user_message(content):
            continue
        if isinstance(content, str):
            # 剥离 <file-content>...</file-content> 块（系统元数据），只保留用户实际输入
            cleaned = re.sub(r"<file-content[^>]*>.*?</file-content>", "", content, flags=re.DOTALL)
            preview = cleaned.strip()[:80]
        else:
            preview = ""
        stats = diff_stats_map.get(user_count, {
            "filesChanged": 0,
            "linesAdded": 0,
            "linesRemoved": 0,
        })
        turns.append({
            "turn_index": user_count,
            "content_preview": preview,
            "timestamp": record.get("timestamp", 0),
            "id": record.get("id", ""),
            "request_id": record.get("request_id", ""),
            "stats": stats,
            "files": diff_files_map.get(user_count, []),
        })

    return {"turns": turns, "total": user_count}


_TURN_MUTATION_LOCKS: dict[str, threading.Lock] = {}
_TURN_MUTATION_LOCKS_GUARD = threading.Lock()


@contextmanager
def turn_mutation_lock(session_id: str) -> Iterator[None]:
    """按 session 串行化 discard/redo 等轮次状态变更。

    状态校验(turn diff 的 status 检查)与状态变更(restore/mark/unmark/
    truncate)之间不是原子的:并发请求可同时通过校验各自执行——重复
    discard 会双双返回成功(违反 ``NOTHING_TO_DISCARD`` 契约),并发 redo
    会因前一个已移除 ``discarded_out`` 标记而误报 ``REDO_HISTORY_MISSING``。
    本锁在变更全程按 session 互斥;discard/redo 运行在线程池中
    (``asyncio.to_thread``),线程锁即足以覆盖真实并发。

    锁按 session_id 惰性创建、进程生命周期内复用(数量与 session 同量级,
    不做主动回收)。
    """
    with _TURN_MUTATION_LOCKS_GUARD:
        lock = _TURN_MUTATION_LOCKS.setdefault(session_id, threading.Lock())
    with lock:
        yield


def _turn_still_in_history(
    turn: dict[str, Any], record: dict[str, Any] | None
) -> bool:
    """校验候选轮是否仍对应当前 history 中的第 N 条 user 消息。

    conversation rewind / 历史重写会移除或替换 user 消息,但 change_sets 与
    snapshot 不随之清理;按 request_id → user_message_id → timestamp 三级
    身份核对(镜像 ``DiffService._entry_matches_turn`` 的规则),排除已回退
    或被替换的轮次。
    """
    from jiuwenswarm.server.utils.diff_service import DiffService

    return DiffService.turn_matches_history_record(turn, record)


def get_last_modified_turn_info(
    *,
    session_id: str,
    project_dir: str | None = None,
    extra_history_roots: list[str] | None = None,
) -> dict[str, Any]:
    """返回最后一个有文件修改的轮次的 turn_index 和 timestamp.

    用于"撤销/重新应用代码修改"(``project.git.discard_turn_changes`` /
    ``project.git.redo_turn_changes``)定位目标轮:turn diff 中 files
    非空的最新轮次(含 change_sets 持久化的 discarded 轮,其快照保留
    撤销前的文件列表)。

    纯对话轮(无文件修改)不构成撤销目标——否则新一轮对话没有任何
    文件改动时,上一轮的修改既无法撤销,discard 还会把空轮误标为
    discarded。

    已从会话回退(rewind)或被替换的轮次同样不构成撤销目标:change_sets
    与 snapshot 不随 rewind 清理,须按当前 history 的 user 消息身份校验
    排除,否则会定位到当前会话已不存在的轮次,restore 空转却返回成功。

    Returns:
        ``{"turn_index": int, "timestamp": float}``;
        无 history 或无带文件修改的轮次时返回 ``{"turn_index": 0, "timestamp": 0.0}``;
        目标轮详情缺失(change_sets 有记录但快照丢失)时返回该轮序号与
        零时间戳,由调用方按 ``DIFF_HISTORY_EXPIRED`` 拒绝——它仍是最后
        一个有修改的轮,不能降级选中更早轮次。

    Raises:
        history 读取或 turn diff 计算失败时原样向上传播。"定位目标轮失败"
        是错误态,由调用方映射为 ``INTERNAL_ERROR``;若在此吞掉并返回
        ``{"turn_index": 0}``,discard/redo 会报 ``NO_TURN_TO_DISCARD``
        ("没有可撤销的修改"),把内部错误伪装成业务空态误导用户。
    """
    from jiuwenswarm.server.utils.diff_service import get_diff_service

    user_records: list[dict[str, Any]] = []
    if history_exists(session_id):
        history = load_history_records(session_id)
        if isinstance(history, list):
            user_records = [
                r
                for r in history
                if isinstance(r, dict) and r.get("role") == "user"
            ]

    turns = get_diff_service().get_turn_diff_summaries(
        session_id,
        project_dir,
        extra_history_roots=extra_history_roots,
    )

    # get_turn_diff_summaries 按 turnIndex 倒序返回,跳过纯对话轮与已回退轮。
    for turn in turns:
        turn_index = int(turn.get("turnIndex", 0) or 0)
        if turn_index <= 0:
            continue
        record = (
            user_records[turn_index - 1]
            if 0 < turn_index <= len(user_records)
            else None
        )
        if not _turn_still_in_history(turn, record):
            continue
        if not turn.get("files"):
            # change_sets 有该轮记录但快照丢失/损坏:summaries 降级构造的
            # 摘要 files 为空而 stats.filesChanged > 0。若跳过它会误选更早
            # 轮次,后续 redo 按时间下界读日志会重新应用该轮已撤销的内容;
            # 返回零时间戳,交由调用方守卫以 DIFF_HISTORY_EXPIRED 拒绝。
            logger.warning(
                "get_last_modified_turn_info: turn %s has change_set records "
                "but no snapshot details",
                turn_index,
            )
            return {"turn_index": turn_index, "timestamp": 0.0}
        timestamp = turn.get("start_timestamp")
        if not isinstance(timestamp, (int, float)):
            # change_sets 降级构造的轮次可能缺 start_timestamp,
            # 按当前 history 的第 N 条 user 消息兜底(与 turn_index 编号规则一致)。
            ts = record.get("timestamp", 0) if record else 0
            timestamp = ts if isinstance(ts, (int, float)) else 0
        return {"turn_index": turn_index, "timestamp": float(timestamp or 0.0)}
    return {"turn_index": 0, "timestamp": 0.0}


def restore_session_files(
    *,
    session_id: str,
    turn_index: int,
    project_dir: str | None = None,
    extra_history_roots: list[str] | None = None,
) -> dict[str, Any]:
    """恢复指定 turn 之后所有被修改的文件到目标 turn 开始前的状态.

    基于 DiffService.get_files_to_restore() 确定需要恢复的文件，
    然后将每个文件写回其 old_content（或删除 agent 新建的文件）。

    Args:
        session_id: 会话 ID
        turn_index: 目标回退轮次(1-based)
        project_dir: 项目目录路径。显式传入可避免底层从 metadata 推断,
            覆盖 ``channel_metadata.cwd`` 缺失的场景(如 Web/code 模式新会话)。
            为 ``None`` 时底层从 session metadata 推断(读取顺序见
            ``DiffService._get_project_dir_from_metadata``)。

    局限性（底层暂不支持，后续迭代）：
    - bash 命令修改的文件不在 file_ops 日志中，无法恢复
    - 文件删除操作未记录在 file_ops 中，无法恢复被删除的文件
    - 多 session 共享 file_ops 日志，若其他 session 也修改了同一文件，
      时间戳匹配可能不够精确
    """
    from jiuwenswarm.server.utils.diff_service import get_diff_service

    diff_service = get_diff_service()
    files_to_restore = diff_service.get_files_to_restore(
        session_id,
        turn_index,
        project_dir=project_dir,
        extra_history_roots=extra_history_roots,
    )

    if not files_to_restore:
        return {
            "session_id": session_id,
            "turn_index": turn_index,
            "restored_files": [],
            "deleted_files": [],
            "errors": [],
        }

    restored: list[str] = []
    deleted: list[str] = []
    errors: list[dict[str, str]] = []

    for file_path, info in files_to_restore.items():
        path = Path(file_path)
        try:
            if info["action"] == "write":
                # 文件在目标 turn 前已有内容，写回 old_content
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    info["restore_content"], encoding="utf-8", newline=""
                )
                restored.append(file_path)
            elif info["action"] == "delete":
                # 文件由 agent 在目标 turn 后创建，删除
                if path.exists():
                    path.unlink()
                    deleted.append(file_path)
        except Exception as exc:
            errors.append({"file": file_path, "error": str(exc)})
            logger.warning(
                "restore_session_files: failed to restore %s: %s",
                file_path, exc,
            )

    logger.info(
        "restore_session_files: session=%s turn=%s restored=%d deleted=%d errors=%d",
        session_id, turn_index, len(restored), len(deleted), len(errors),
    )

    return {
        "session_id": session_id,
        "turn_index": turn_index,
        "restored_files": restored,
        "deleted_files": deleted,
        "errors": errors,
    }


def redo_session_files(
    *,
    session_id: str,
    turn_index: int,
    project_dir: str | None = None,
    extra_history_roots: list[str] | None = None,
) -> dict[str, Any]:
    """重新应用指定 turn 被 discard(soft) 撤销的文件修改.

    与 ``restore_session_files`` 对称:后者写回 old_content(撤销),
    本方法写回 new_content(重新应用)。

    注意:当 ``get_files_to_redo`` 返回空(例如 file_ops 缺失/损坏/没被打
    ``discarded_out`` 标记)时,本方法返回 ``redone_files=[] deleted_files=[]
    errors=[]``。这种"空成功"不应被当作真正的成功——调用方(如 redo handler)
    应自行判断空结果并返回 ``REDO_HISTORY_MISSING``,避免误清 discarded 状态。

    Args:
        session_id: 会话 ID
        turn_index: 目标重新应用轮次(1-based)
        project_dir: 项目目录路径(可选)
    """
    from jiuwenswarm.server.utils.diff_service import get_diff_service

    diff_service = get_diff_service()
    files_to_redo = diff_service.get_files_to_redo(
        session_id,
        turn_index,
        project_dir=project_dir,
        extra_history_roots=extra_history_roots,
    )

    if not files_to_redo:
        return {
            "session_id": session_id,
            "turn_index": turn_index,
            "redone_files": [],
            "deleted_files": [],
            "errors": [],
        }

    redone: list[str] = []
    deleted: list[str] = []
    errors: list[dict[str, str]] = []

    for file_path, info in files_to_redo.items():
        path = Path(file_path)
        try:
            if info["action"] == "write":
                # 写回 agent 修改后的内容(new_content)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    info["content"], encoding="utf-8", newline=""
                )
                redone.append(file_path)
            elif info["action"] == "delete":
                # 文件被 agent 删除,redo 时重新删除。
                # 文件不存在属于"目标状态已满足"(redo 后状态 == discard 前状态),
                # 仍记为已处理,避免 handler 把这种正常情况误判成 REDO_HISTORY_MISSING。
                if path.exists():
                    path.unlink()
                deleted.append(file_path)
        except Exception as exc:
            errors.append({"file": file_path, "error": str(exc)})
            logger.warning(
                "redo_session_files: failed to redo %s: %s",
                file_path, exc,
            )

    logger.info(
        "redo_session_files: session=%s turn=%s redone=%d deleted=%d errors=%d",
        session_id, turn_index, len(redone), len(deleted), len(errors),
    )

    return {
        "session_id": session_id,
        "turn_index": turn_index,
        "redone_files": redone,
        "deleted_files": deleted,
        "errors": errors,
    }


_COMPACT_BOUNDARY_EVENT = "context.compact_boundary"
_COMPACT_SUMMARY_EVENT = "context.compact_summary"
_REWIND_SUMMARY_EVENT = "context.rewind_summary"
_REWIND_COMPACT_TRIGGER = "manual_rewind"


def _is_rewind_boundary(record: dict[str, Any]) -> bool:
    """True when a compact boundary came from /rewind rather than compaction.

    ``compact_partial_session`` and the ``session.rewind`` compact path both
    truncate history.jsonl first and then append the boundary at the new tail,
    so the records *before* such a boundary are the ones deliberately kept and
    the summary after it describes records that no longer exist in the file.
    Replay must not slice there.  Both writers stamp
    ``compact_metadata.trigger`` with ``manual_rewind``.
    """
    metadata = record.get("compact_metadata")
    if not isinstance(metadata, dict):
        return False
    trigger = metadata.get("trigger")
    return isinstance(trigger, str) and trigger.strip() == _REWIND_COMPACT_TRIGGER


def _find_replay_start_index(history_records: list[Any]) -> int:
    """Index of the first record a context replay has to read.

    Compaction (``append_compact_history_records``) leaves history.jsonl
    intact and appends ``context.compact_boundary`` followed by
    ``context.compact_summary``.  The summary replaced everything before the
    boundary in the live context. Replaying those records as well gives the
    model the summary and the records it stands for, so the rebuilt context is
    larger than the one compaction produced.

    Returns the index of the last boundary that supersedes what precedes it,
    or ``0`` when there is none.  A boundary qualifies only when both of
    these hold:

      * it is not a rewind boundary (see ``_is_rewind_boundary``).
      * a ``context.compact_summary`` follows it with no intervening
        ``context.rewind_summary``.  A boundary whose summary a later
        ``/rewind`` cut away describes nothing and must not be sliced at.

    ``0`` replays every record, so an uncertain case drops nothing.

    Non-dict records and records with a non-string ``event_type`` are ignored
    so that a malformed line cannot move the start index.
    """
    start = 0
    pending: int | None = None
    for index, record in enumerate(history_records):
        if not isinstance(record, dict):
            continue
        event_type = record.get("event_type")
        if not isinstance(event_type, str):
            continue
        event_type = event_type.strip()
        if event_type == _COMPACT_BOUNDARY_EVENT:
            pending = None if _is_rewind_boundary(record) else index
        elif event_type == _REWIND_SUMMARY_EVENT:
            pending = None
        elif event_type == _COMPACT_SUMMARY_EVENT and pending is not None:
            start = pending
            pending = None
    return start


def _build_context_messages_from_history(
    history_records: list[dict[str, Any]],
) -> tuple[list[Any], int]:
    """Convert history.jsonl records into a list of openjiuwen BaseMessage.

    history.json stores raw streaming events, NOT clean messages.
    A single user turn produces many records across multiple LLM API calls:

      Per LLM call:
        chat.reasoning (N chunks)  → thinking text (concatenated)
        chat.usage_metadata         → end-of-call marker (skip)
        EITHER:
          chat.tool_call (1..N)     → AssistantMessage(reasoning + tool_calls)
          chat.tool_result (per tc) → ToolMessage (rendered_result, else legacy result)
        OR:
          chat.delta (N chunks)     → skip (fragments of chat.final)
          chat.final                → AssistantMessage(reasoning + content)

      Other events (all skipped):
        chat.tool_update            → intermediate tool progress
        chat.usage_summary          → turn-level usage stats
        chat.ask_user_question      → UI interaction event

    Aligned with claude-code's approach: preserve thinking (reasoning),
    tool_call/tool_result structure, and final text to fully reconstruct
    the conversation context for the LLM.

    State machine:
      - reasoning_buffer: accumulates chat.reasoning text chunks
      - current_tool_calls: collects tool_calls for the current LLM call
      - When a NEW reasoning chunk arrives after tool_calls were collected,
        flush the pending AssistantMessage (one LLM call boundary crossed)
      - Consecutive tool_calls without reasoning between them belong to
        the same LLM call (parallel tool execution)

    Records that a compaction superseded are dropped before the walk starts:
    see ``_find_replay_start_index``.  ``skipped_record_count`` counts only the
    records that were walked.

    Returns ``(context_messages, skipped_record_count)``.
    """
    from openjiuwen.core.foundation.llm.schema.message import (
        OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER,
        OPENJIUWEN_MESSAGE_ORIGIN_METADATA,
        OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA,
        UserMessage,
        AssistantMessage,
        ToolMessage,
    )

    replay_start = _find_replay_start_index(history_records)
    if replay_start:
        logger.info(
            "_build_context_messages_from_history: replaying from compact "
            "boundary at index %d, dropping %d superseded record(s)",
            replay_start,
            replay_start,
        )
        history_records = history_records[replay_start:]

    context_messages: list[Any] = []
    skipped = 0
    reasoning_buffer: list[str] = []
    current_tool_calls: list[dict[str, Any]] = []
    # Track all tool_call_ids that have been emitted in AssistantMessages.
    # Used to detect orphaned tool_results (e.g. ask_user's preliminary
    # empty result that arrives before the actual chat.tool_call event).
    emitted_tool_call_ids: set[str] = set()
    completed_tool_call_ids = {
        record.get("tool_call_id")
        for record in history_records
        if record.get("role") == "assistant" and record.get("event_type") == "chat.tool_result"
    }
    open_tool_call_ids: set[str] = set()
    pending_model_inputs: list[Any] = []

    def _flush_model_inputs() -> None:
        context_messages.extend(pending_model_inputs)
        pending_model_inputs.clear()

    def _flush_pending_assistant() -> None:
        """Create an AssistantMessage from buffered reasoning + tool_calls."""
        nonlocal reasoning_buffer, current_tool_calls
        reasoning = "".join(reasoning_buffer).strip()
        tool_calls = current_tool_calls
        reasoning_buffer = []
        current_tool_calls = []
        if not reasoning and not tool_calls:
            return
        # Record emitted tool_call_ids for orphan detection
        for tc in tool_calls:
            emitted_tool_call_ids.add(tc["id"])
            if tc["id"] in completed_tool_call_ids:
                open_tool_call_ids.add(tc["id"])
        context_messages.append(AssistantMessage(
            content="",
            reasoning_content=reasoning if reasoning else None,
            tool_calls=tool_calls if tool_calls else None,
        ))

    for record in history_records:
        event_type = (record.get("event_type") or "").strip()
        role = (record.get("role") or "").strip().lower()
        content = record.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                str(p) for p in content
                if isinstance(p, str) or (isinstance(p, dict) and p.get("type") == "text")
            )
        content = str(content)

        # ── User message ──
        if role == "user":
            if content.strip():
                internal_session_message = (
                    record.get("message_origin") == SESSION_MESSAGE_ORIGIN
                )
                if internal_session_message:
                    from jiuwenswarm.server.runtime.agent_adapter.session_message_input import (
                        cross_session_model_messages,
                    )
                    from jiuwenswarm.server.runtime.agent_adapter.user_turn import (
                        render_cross_session_history_content,
                    )

                    cross_session = record.get("cross_session")
                    cross_session = (
                        dict(cross_session)
                        if isinstance(cross_session, dict)
                        else {}
                    )
                    from jiuwenswarm.common.i18n import normalize_preferred_language
                    from jiuwenswarm.enterprise.config.preferred_language import (
                        resolve_preferred_language,
                    )

                    language = normalize_preferred_language(
                        cross_session.get("language")
                        if cross_session.get("language")
                        else resolve_preferred_language()
                    )
                    content = render_cross_session_history_content(
                        content,
                        cross_session,
                        language=language,
                    )
                    messages = cross_session_model_messages(content, cross_session)
                else:
                    source_kind = str(record.get("channel_id") or "history").strip()
                    messages = [UserMessage(
                        content=content,
                        metadata={
                            **({"duplex_history_id": record.get("id") or record.get("request_id")}
                               if record.get("channel_id") == "video_duplex" else {}),
                            OPENJIUWEN_MESSAGE_ORIGIN_METADATA: OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER,
                            OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA: source_kind,
                        },
                    )]
                request_id = str(record.get("request_id") or "").strip()
                if request_id:
                    for message in messages:
                        if isinstance(message, UserMessage):
                            message.metadata = {**(message.metadata or {}), "jiuwenswarm_request_ids": [request_id]}
                # UI receipt order can place a supplement inside a parallel
                # tool batch. Model consumption happens after its results.
                if open_tool_call_ids or any(
                    tc["id"] in completed_tool_call_ids for tc in current_tool_calls
                ):
                    pending_model_inputs.extend(messages)
                else:
                    _flush_pending_assistant()
                    context_messages.extend(messages)
            continue

        # ── Only process assistant events below ──
        if role != "assistant":
            skipped += 1
            continue

        if event_type == "chat.reasoning":
            # New reasoning after tool_calls → flush previous LLM call
            if current_tool_calls and reasoning_buffer == []:
                _flush_pending_assistant()
            if content:
                reasoning_buffer.append(content)

        elif event_type == "chat.tool_call":
            tc = record.get("tool_call", {})
            if not isinstance(tc, dict):
                skipped += 1
                continue
            tc_name = tc.get("name", "")
            tc_id = tc.get("tool_call_id", "")
            tc_args = tc.get("arguments", "")
            if not tc_name or not tc_id:
                skipped += 1
                continue
            if isinstance(tc_args, dict):
                tc_args = json.dumps(tc_args, ensure_ascii=False)
            elif not isinstance(tc_args, str):
                tc_args = str(tc_args)
            current_tool_calls.append({
                "type": "function",
                "id": tc_id,
                "function": {"name": tc_name, "arguments": tc_args},
            })

        elif event_type == "chat.tool_result":
            tc_id = record.get("tool_call_id", "")
            # The model read ``rendered_result``; records written before that
            # field existed only carry the compatibility ``result`` string.
            rendered_result = record.get("rendered_result")
            result_content = (
                rendered_result
                if isinstance(rendered_result, str)
                else str(record.get("result", ""))
            )
            if not tc_id:
                skipped += 1
                continue
            # Check if this tool_result has a matching tool_call — either
            # in the current buffer (pending flush) or already emitted.
            # Interactive tools like ask_user emit a preliminary empty
            # tool_result BEFORE the chat.tool_call event; skip those to
            # avoid orphaned ToolMessages (the real result arrives later
            # after the actual tool_call event and is handled correctly).
            pending_ids = {tc["id"] for tc in current_tool_calls}
            if tc_id not in pending_ids and tc_id not in emitted_tool_call_ids:
                skipped += 1
                continue
            # Flush pending AssistantMessage (reasoning + tool_calls) before
            # emitting ToolMessages — ensures correct message ordering:
            #   AssistantMessage(tool_calls) → ToolMessage(result)
            if reasoning_buffer or current_tool_calls:
                _flush_pending_assistant()
            context_messages.append(ToolMessage(
                tool_call_id=tc_id,
                content=result_content,
            ))
            open_tool_call_ids.discard(tc_id)
            if not open_tool_call_ids:
                _flush_model_inputs()

        elif event_type == "chat.final":
            # Final text response — flush any pending state first
            if current_tool_calls:
                _flush_pending_assistant()
            _flush_model_inputs()
            reasoning = "".join(reasoning_buffer).strip()
            reasoning_buffer = []
            if content.strip() or reasoning:
                context_messages.append(AssistantMessage(
                    content=content.strip() if content.strip() else "",
                    reasoning_content=reasoning if reasoning else None,
                    metadata=({"duplex_history_id": record.get("id") or record.get("request_id")}
                              if record.get("channel_id") == "video_duplex" else {}),
                ))

        elif event_type == "context.compact_summary":
            if current_tool_calls:
                _flush_pending_assistant()
            if content.strip():
                context_messages.append(UserMessage(content=content))

        elif event_type == "context.rewind_summary":
            if current_tool_calls:
                _flush_pending_assistant()
            if content.strip():
                context_messages.append(UserMessage(content=content))

        else:
            # chat.delta, chat.tool_update, chat.usage_metadata,
            # chat.usage_summary, chat.ask_user_question,
            # context.compact_boundary: the boundary itself has no content.
            # _find_replay_start_index reads it before the walk starts.
            skipped += 1

    # Flush any remaining state (e.g. interrupted turn with only reasoning)
    if reasoning_buffer or current_tool_calls:
        _flush_pending_assistant()
    # Incomplete tool calls are removed below; retain inputs received before
    # interruption without leaving their synthetic call/result pair split.
    _flush_model_inputs()

    # --- Post-processing (aligned with claude-code's deserialization pipeline) ---

    # Filter out AssistantMessages whose tool_calls have no matching ToolMessage.
    # Analogous to claude-code's filterUnresolvedToolUses — these occur when
    # the history was truncated mid-turn (e.g. interrupted stream or crash)
    # and would cause API errors (the model can't see tool results that don't exist).
    tool_result_ids: set[str] = set()
    for msg in context_messages:
        if isinstance(msg, ToolMessage) and msg.tool_call_id:
            tool_result_ids.add(msg.tool_call_id)

    filtered_messages: list[Any] = []
    removed_unresolved = 0
    for msg in context_messages:
        if isinstance(msg, AssistantMessage) and msg.tool_calls:
            # Keep only tool_calls that have a matching ToolMessage result
            resolved = [
                tc for tc in msg.tool_calls
                if (tc.model_dump() if hasattr(tc, "model_dump") else tc).get("id") in tool_result_ids
            ]
            unresolved_count = len(msg.tool_calls) - len(resolved)
            if unresolved_count > 0:
                removed_unresolved += unresolved_count
                if not resolved and not msg.content and not msg.reasoning_content:
                    # Entire message was only unresolved tool_calls — drop it
                    continue
                # Rebuild message with only resolved tool_calls
                msg = AssistantMessage(
                    content=msg.content or "",
                    reasoning_content=msg.reasoning_content,
                    tool_calls=resolved if resolved else None,
                )
        filtered_messages.append(msg)

    if removed_unresolved > 0:
        logger.info(
            "_build_context_messages_from_history: removed %d unresolved tool_call(s)",
            removed_unresolved,
        )

    return filtered_messages, skipped


@async_stage("context_warmup")
async def warmup_session_context(
    *,
    deep_agent: "DeepAgent",
    session_id: str,
    history_before_request_id: str | None = None,
    history_snapshot: SessionHistorySnapshot | None = None,
    refresh_existing: bool = False,
    prior_limit: LegacyLimitSource | None = None,
) -> bool:
    """Restart-safe restore of context_engine messages from on-disk history.

    对话消息只存在于 context_engine 的进程内存（``_context_pool``），不落
    checkpointer。server 重启或 session adapter 被空闲驱逐后重建时 pool 为
    空，而 chat.send 主路径不会把磁盘 history.jsonl 回灌给模型，导致
    "能看到历史列表但继续对话失忆"。

    在新建 session adapter（``start_interaction`` 之后）调用：若内存 context
    缺失且磁盘上有历史记录，则将 history 转换为 openjiuwen 消息并灌回
    context_engine。chat.send 会先落盘当前用户消息再创建 adapter，因此传入
    ``history_before_request_id`` 时只恢复该请求之前的记录，避免当前消息同时
    作为历史和实时 query 注入。与 ``rewind_session_context`` 的区别：不改写
    history、不清理 Session state（agent/workflow 状态已由 checkpointer 在
    pre_run 恢复）、不强写 checkpointer（消息持久化本就由 history.jsonl 承担）。

    ``refresh_existing`` replaces the cached Web context on its first follow-up
    to a cron run, retaining completed prior-round outputs after queued input.

    ``history_snapshot`` is an optional request-local pre-read. Reuse requires
    the same owner, lifecycle generation, cutoff and unchanged history file;
    otherwise this function keeps its original on-disk read and filtering.
    """
    react_agent = getattr(deep_agent, "react_agent", None)
    if react_agent is None:
        logger.warning("warmup_session_context: no react_agent for %s", session_id)
        return False
    initialize = getattr(deep_agent, "ensure_initialized", None)
    if callable(initialize):
        await initialize()

    context_engine = react_agent.context_engine
    live_session = resolve_live_agent_session(deep_agent, session_id)
    if live_session is not None:
        from jiuwenswarm.runtime.context_checkpointer import bind_context_checkpoint

        bind_context_checkpoint(context_engine, live_session)
    existing_context = context_engine.get_context(session_id=session_id)
    if existing_context is not None and existing_context.get_messages() and not refresh_existing:
        # 内存上下文已存在（进程未重启 / 已 warmup / rewind 重建过）
        return True

    from jiuwenswarm.server.runtime.session.context_snapshot import has_checkpoint_reference, restore_checkpoint_context
    from jiuwenswarm.server.runtime.session.recovery_budget import admit_context_recovery

    session = live_session
    get_state = getattr(session, "get_state", None)
    boundary_request_id = str(history_before_request_id or "").strip()
    same_failed_prefix = (
        prior_limit is not None and prior_limit.session_id == session_id
        and prior_limit.before_request_id == boundary_request_id
        and callable(get_state) and callable(getattr(session, "commit", None))
        and await run_history_io(_legacy_limit_source_is_current, prior_limit)
    )
    has_snapshot = callable(get_state) and has_checkpoint_reference(session)
    if same_failed_prefix and not has_snapshot:
        logger.info("Reused overlapping legacy group limit: session=%s", session_id)
        raise LegacyGroupLimit(prior_limit)
    from jiuwenswarm.server.runtime.session.session_history import pending_history_records

    if (not has_snapshot and not pending_history_records(session_id)
            and not await run_history_io(_has_recovery_prefix, session_id, boundary_request_id)):
        return False

    async with admit_context_recovery(session_id):
        existing_context = context_engine.get_context(session_id=session_id)
        # Initialization may publish an empty SDK context before disk recovery.
        # Its existence alone does not mean the saved conversation was restored.
        if existing_context is not None and existing_context.get_messages() and not refresh_existing:
            return True
        # Another owner may have published a checkpoint while this request waited.
        if callable(get_state) and await restore_checkpoint_context(
            context_engine=context_engine, session=session, processors=_get_context_processors(react_agent),
            before_request_id=history_before_request_id,
        ):
            return True
        return await _restore_history_prefix(
            deep_agent, session_id, react_agent, context_engine, session, existing_context,
            boundary_request_id, history_snapshot, refresh_existing,
        )


async def _restore_history_prefix(
    deep_agent: "DeepAgent", session_id: str, react_agent: Any, context_engine: Any,
    session: Any, existing_context: Any, boundary_request_id: str,
    history_snapshot: SessionHistorySnapshot | None, refresh_existing: bool,
) -> bool:
    from jiuwenswarm.server.runtime.session.session_history import (
        pending_history_records, read_session_history_replay,
    )

    replay_cursor = None
    if history_snapshot is not None and not pending_history_records(session_id) and await run_history_io(
        _history_snapshot_is_current, history_snapshot, session_id, boundary_request_id,
    ):
        history_records = list(history_snapshot.records)
        replay_cursor = history_snapshot.replay_cursor
    else:
        try:
            reader = read_session_history_replay if pending_history_records(session_id) else read_history_replay
            batch = await run_history_io(reader, session_id,
                                         before_request_id=boundary_request_id)
        except HistoryReplayError as exc:
            if exc.code != "HISTORY_RESTORE_LIMIT" or session is None:
                raise
            from jiuwenswarm.server.runtime.session.context_migration import migrate_history_context

            return await migrate_history_context(
                context_engine=context_engine, session=session, processors=_get_context_processors(react_agent),
                before_request_id=boundary_request_id,
            )
        except MemoryError as exc:
            raise HistoryReplayError("Insufficient memory while reading restored history",
                                     code="HISTORY_RESTORE_RESOURCE") from exc
        except Exception as exc:
            raise HistoryReplayError("History could not be read for context restore") from exc
        history_records = batch.records
        replay_cursor = batch.prefix_cursor

    if session is not None and callable(getattr(session, "commit", None)) and any(
        record.get("event_type") == "context.compact_summary"
        and (record.get("compact_metadata") or {}).get("trigger") != "manual_rewind"
        for record in history_records
    ):
        from jiuwenswarm.server.runtime.session.context_migration import migrate_history_context

        return await migrate_history_context(
            context_engine=context_engine, session=session, processors=_get_context_processors(react_agent),
            before_request_id=boundary_request_id,
        )

    if not isinstance(history_records, list) or not history_records:
        return False

    if boundary_request_id:
        for index, record in enumerate(history_records):
            if str(record.get("request_id") or "").strip() != boundary_request_id:
                continue
            prior_records = history_records[:index]
            if refresh_existing:
                prior_request_ids = {
                    str(item.get("request_id") or "").strip() for item in prior_records
                }
                for item in history_records[index + 1:]:
                    if item.get("role") != "assistant":
                        continue
                    request_id = str(item.get("request_id") or "").strip()
                    if request_id in prior_request_ids:
                        prior_records.append(item)
            history_records = prior_records
            break

    try:
        context_messages, skipped = _build_context_messages_from_history(history_records)
    except MemoryError as exc:
        raise HistoryReplayError("Insufficient memory while building restored messages",
                                 code="HISTORY_RESTORE_RESOURCE") from exc
    except Exception as exc:
        raise HistoryReplayError("History messages could not be reconstructed") from exc
    if not context_messages:
        logger.info(
            "warmup_session_context: no rebuildable messages in history for %s", session_id
        )
        return False

    fork_source_session_id = _fork_source_for_session(session_id, history_records)
    if fork_source_session_id:
        context_messages = _mark_fork_context(
            context_messages,
            fork_source_session_id,
        )

    session = session or resolve_live_agent_session(deep_agent, session_id)
    if session is None:
        # 正常调用点（start_interaction 之后）live session 必在；兜底临时 Session。
        try:
            from openjiuwen.core.single_agent import create_agent_session

            session = create_agent_session(
                session_id=session_id, card=getattr(deep_agent, "card", None)
            )
            await session.pre_run(inputs=None)
        except Exception as exc:
            raise HistoryReplayError("Could not initialize the restored session") from exc

    original_context_state = existing_context.save_state() if existing_context is not None else None
    previous_session_context = session.get_state("context") if callable(getattr(session, "get_state", None)) else None
    if isinstance(previous_session_context, dict):
        previous_session_context = {key: dict(value) for key, value in previous_session_context.items()}
    try:
        if existing_context is not None:
            context_state = dict(original_context_state)
            context_state["messages"] = context_messages
            existing_context.load_state({existing_context.context_id(): context_state})
        await context_engine.create_context(
            session=session,
            processors=_get_context_processors(react_agent),
            history_messages=context_messages,
        )
        restored_context = context_engine.get_context(session_id=session_id)
        if restored_context is not None:
            restored_context.duplex_history_cursor = (
                replay_cursor if replay_cursor is not None and replay_cursor.path.suffix.lower() == ".jsonl" else None
            )
            if replay_cursor is not None:
                from jiuwenswarm.server.runtime.session.context_snapshot import bind_recovery_boundary

                restored_ids = set()
                if replay_cursor.path.suffix.lower() != ".jsonl":
                    restored_ids = {
                        str(record.get("request_id"))
                        for record in history_records if record.get("request_id")
                    }
                bind_recovery_boundary(restored_context, replay_cursor, restored_ids)
            restored_context.duplex_history_ids = {
                record.get("id") or record.get("request_id")
                for record in history_records
                if record.get("channel_id") == "video_duplex"
            }
    except BaseException as exc:
        if existing_context is not None and original_context_state is not None:
            existing_context.load_state({existing_context.context_id(): original_context_state})
        if callable(getattr(session, "update_state", None)):
            session.update_state({"context": previous_session_context})
        if not isinstance(exc, Exception):
            raise
        raise HistoryReplayError("Could not install the restored context") from exc

    logger.info(
        "warmup_session_context: session=%s restored context from disk history with %d messages "
        "(skipped %d streaming/metadata records)",
        session_id, len(context_messages), skipped,
    )
    return True


async def rewind_session_context(
    *,
    deep_agent: "DeepAgent",
    session_id: str,
    turn_index: int,
) -> bool:
    """Rebuild context_engine from truncated history.json and persist to checkpointer.

    The context_engine buffer only holds a sliding window (older messages are
    compressed by ``round_level_compressor`` / ``dialogue_compressor``), so we
    cannot simply slice the in-memory buffer.  Instead we reload the truncated
    history.json, convert its records to openjiuwen messages, tear down the old
    context, and build a fresh one.

    When DeepAgent has a live ``_interaction_session`` for this session_id, the
    rebuild mutates that Session in place (commit, not post_run) so the next
    chat round does not reload stale pre-rewind messages from memory.
    """
    from openjiuwen.core.foundation.llm.schema.message import (
        UserMessage,
        AssistantMessage,
    )

    react_agent = deep_agent.react_agent
    if react_agent is None:
        logger.warning("rewind_session_context: no react_agent for %s", session_id)
        return False

    # --- 1. Load truncated history.json (already cut by caller) ---
    history_path = get_read_history_path(session_id)
    if not history_path.exists():
        logger.warning("rewind_session_context: history not found for %s", session_id)
        return False

    try:
        history_records = load_history_records(session_id)
    except OSError as exc:
        logger.warning("rewind_session_context: failed to read history for %s: %s", session_id, exc)
        return False

    if not isinstance(history_records, list):
        logger.warning("rewind_session_context: invalid history for %s", session_id)
        return False

    # Empty history (e.g. rewind removed every turn) still requires clearing the
    # live context — otherwise the next chat.send keeps the rewound turns.
    if not history_records:
        logger.info("rewind_session_context: empty history for %s; clearing live context", session_id)
        return await _apply_rewound_context(
            deep_agent=deep_agent,
            react_agent=react_agent,
            session_id=session_id,
            turn_index=turn_index,
            context_messages=[],
            skipped=0,
            restored_history_records=[],
        )

    # --- 2. Convert history.json records → openjiuwen BaseMessage list ---
    context_messages, skipped = _build_context_messages_from_history(history_records)

    # If conversation ends with an AssistantMessage, append a synthetic
    # continuation user message so the next API call has proper role
    # alternation.  Analogous to claude-code's NO_RESPONSE_REQUESTED sentinel.
    if context_messages and isinstance(context_messages[-1], AssistantMessage):
        context_messages.append(UserMessage(
            content="[Continue from where the conversation was rewound.]"
        ))

    return await _apply_rewound_context(
        deep_agent=deep_agent,
        react_agent=react_agent,
        session_id=session_id,
        turn_index=turn_index,
        context_messages=context_messages,
        skipped=skipped,
        restored_history_records=history_records,
    )


def resolve_live_agent_session(deep_agent: "DeepAgent", session_id: str) -> Any | None:
    """Return DeepAgent's long-lived Session if it matches ``session_id``.

    Chat rounds reuse ``_interaction_session`` (pre_run once). Writing through a
    fresh Session only updates the checkpointer; the next turn still reads the
    stale in-memory snapshot cached on the bound session — this bites both the
    rewound context and ``DeepAgentState.plan_mode``.
    """
    for attr in ("_interaction_session", "_loop_session"):
        session_obj = getattr(deep_agent, attr, None)
        if session_obj is None:
            continue
        get_sid = getattr(session_obj, "get_session_id", None)
        if not callable(get_sid):
            continue
        try:
            if str(get_sid()) == str(session_id):
                return session_obj
        except Exception as exc:
            # Skip this candidate and try the next attr / fall back to a temp
            # Session; a broken get_session_id must not abort the caller.
            logger.warning(
                "resolve_live_agent_session: get_session_id failed on %s for %s: %s",
                attr, session_id, exc,
            )
            continue
    return None


async def _wipe_session_runtime_state(
    *,
    session: Any,
    react_agent: Any,
    session_id: str,
) -> None:
    """Clear context / deep-agent / HITL keys on a live or temp Session."""
    from openjiuwen.harness.schema.state import _SESSION_STATE_KEY

    try:
        session.update_state({"context": None})
        from jiuwenswarm.server.runtime.session.context_snapshot import SNAPSHOT_KEY

        session.update_state({SNAPSHOT_KEY: None})
        session.update_state({_SESSION_STATE_KEY: None})
        try:
            from openjiuwen.core.single_agent.interrupt.state import (
                INTERRUPTION_KEY,
                INTERRUPT_AUTO_CONFIRM_KEY,
            )
            session.update_state({INTERRUPTION_KEY: None})
            session.update_state({INTERRUPT_AUTO_CONFIRM_KEY: None})
        except Exception as int_exc:
            logger.warning(
                "rewind_session_context: HITL interrupt wipe failed for %s: %s",
                session_id, int_exc,
            )
        try:
            hitl_handler = getattr(react_agent, "_hitl_handler", None)
            if hitl_handler is not None:
                hitl_handler.clear(session)
        except Exception as int_exc:
            logger.warning(
                "rewind_session_context: in-memory HITL clear failed for %s: %s",
                session_id, int_exc,
            )
    except Exception as exc:
        logger.warning("rewind_session_context: state wipe failed for %s: %s", session_id, exc)


async def _persist_rewound_session(
    *,
    session: Any,
    deep_agent: "DeepAgent",
    context_engine: Any,
    session_id: str,
    is_live_session: bool,
) -> bool:
    """Save rebuilt context; commit live sessions without post_run side effects."""
    try:
        await context_engine.save_contexts(session)
        try:
            deep_agent.save_state(session)
        except Exception as save_exc:
            logger.warning(
                "rewind_session_context: deep_agent.save_state failed for %s: %s",
                session_id, save_exc,
            )
        if is_live_session:
            # post_run closes the interaction stream and marks the session done;
            # chat must keep using the same Session object.
            commit = getattr(session, "commit", None)
            if callable(commit):
                await commit()
            else:
                await session.post_run()
        else:
            await session.post_run()
        return True
    except Exception as exc:
        logger.warning(
            "rewind_session_context: checkpointer persist failed for %s: %s",
            session_id, exc,
        )
        return False


async def _apply_rewound_context(
    *,
    deep_agent: "DeepAgent",
    react_agent: Any,
    session_id: str,
    turn_index: int,
    context_messages: list[Any],
    skipped: int,
    restored_history_records: list[dict[str, Any]] | None = None,
) -> bool:
    """Clear + rebuild context_engine and sync the Session the next turn will use."""
    from openjiuwen.core.single_agent import create_agent_session

    context_engine = react_agent.context_engine
    context = context_engine.get_context(session_id=session_id)
    if context is not None:
        logger.info(
            "rewind_session_context: clearing old context for %s (%d messages in buffer)",
            session_id, len(context.get_messages()),
        )
    await context_engine.clear_context(session_id=session_id)

    live_session = resolve_live_agent_session(deep_agent, session_id)
    is_live_session = live_session is not None
    if is_live_session:
        session = live_session
        logger.info(
            "rewind_session_context: reusing live interaction session for %s",
            session_id,
        )
    else:
        try:
            session = create_agent_session(session_id=session_id, card=deep_agent.card)
            await session.pre_run(inputs=None)
        except Exception as exc:
            logger.warning("rewind_session_context: pre_run failed for %s: %s", session_id, exc)
            return False

    await _wipe_session_runtime_state(
        session=session,
        react_agent=react_agent,
        session_id=session_id,
    )

    try:
        await context_engine.create_context(
            session=session,
            processors=_get_context_processors(react_agent),
            history_messages=context_messages,
        )
        rebuilt = context_engine.get_context(session_id=session_id)
        if rebuilt is not None:
            rebuilt.history_recovery_covered = {
                str(record.get("request_id")) for record in restored_history_records or () if record.get("request_id")
            }
    except Exception as exc:
        logger.warning("rewind_session_context: create_context failed for %s: %s", session_id, exc)
        return False

    persist_ok = await _persist_rewound_session(
        session=session,
        deep_agent=deep_agent,
        context_engine=context_engine,
        session_id=session_id,
        is_live_session=is_live_session,
    )

    logger.info(
        "rewind_session_context: session=%s turn=%d rebuilt context with %d messages "
        "(skipped %d streaming/metadata records) persist=%s live_session=%s",
        session_id, turn_index, len(context_messages), skipped, persist_ok, is_live_session,
    )
    return True


def _flush_source_state(deep_agent: "DeepAgent", session_id: str) -> None:
    react = deep_agent.react_agent
    if react is None:
        return
    ctx = react.context_engine.get_context(session_id=session_id)
    session_obj = getattr(ctx, "session", None)
    if session_obj is not None:
        deep_agent.save_state(session_obj)


async def copy_session_state(
    source_session_id: str,
    target_session_id: str,
    card: Any,
    deep_agent: "DeepAgent | None" = None,
) -> bool:
    """Copy DeepAgentState and unfinished Goal config via Checkpointer.

    Reads source state from the Checkpointer SQLite database, transforms it
    for a branched session (reset iteration, clear transient state, generate
    new plan slug), and writes it to the target session's Checkpointer entry.
    An active Goal becomes paused with a new identity so the fork does not
    automatically run the same objective in parallel.

    Returns True on success, False if state copy was skipped or failed.
    """
    from openjiuwen.core.single_agent import create_agent_session
    from openjiuwen.harness.goal.schema import GoalRecord, GoalStatus
    from openjiuwen.harness.goal.store import SESSION_GOAL_RECORD_KEY
    from openjiuwen.harness.schema.state import _SESSION_STATE_KEY

    # Flush source runtime state to Checkpointer if deep_agent is available
    if deep_agent is not None:
        try:
            _flush_source_state(deep_agent, source_session_id)
        except Exception as exc:
            logger.debug(
                "copy_session_state: cannot flush source state: %s", exc
            )

    # Read source state from Checkpointer
    source_session = None
    source_state_dict: Any = None
    source_goal_dict: Any = None
    try:
        source_session = create_agent_session(
            session_id=source_session_id, card=card
        )
        await source_session.pre_run()
        source_state_dict = source_session.get_state(_SESSION_STATE_KEY)
        source_goal_dict = source_session.get_state(SESSION_GOAL_RECORD_KEY)
    except Exception as exc:
        logger.warning(
            "copy_session_state: cannot read source state from Checkpointer: %s",
            exc,
        )
        return False
    finally:
        if source_session is not None:
            try:
                await source_session.post_run()
            except Exception as exc:
                logger.warning(
                    "copy_session_state: error during source session cleanup: %s", exc
                )

    if not source_state_dict and not source_goal_dict:
        logger.info(
            "copy_session_state: no DeepAgentState or GoalRecord for %s, skipping",
            source_session_id,
        )
        return False

    target_state: dict[str, Any] = {}
    if source_state_dict:
        # Transform state for branched session (deep copy to avoid mutating source)
        modified_state = copy.deepcopy(source_state_dict)
        modified_state["iteration"] = 0
        modified_state["stop_condition_state"] = None
        modified_state["pending_follow_ups"] = []

        # Generate new plan slug and copy plan file
        plan_mode = modified_state.get("plan_mode") or {}
        old_slug = plan_mode.get("plan_slug")
        if old_slug:
            try:
                from openjiuwen.harness.tools.agent_mode_tools import (
                    get_or_create_plan_slug,
                    resolve_plan_file_path,
                )

                workspace_root = str(get_agent_workspace_dir())
                new_slug = get_or_create_plan_slug(workspace_root)
                old_plan_path = resolve_plan_file_path(workspace_root, old_slug)
                new_plan_path = resolve_plan_file_path(workspace_root, new_slug)
                if old_plan_path.exists():
                    shutil.copy2(old_plan_path, new_plan_path)
                plan_mode["plan_slug"] = new_slug
                modified_state["plan_mode"] = plan_mode
                logger.info(
                    "copy_session_state: plan file copied: %s → %s",
                    old_slug, new_slug,
                )
            except Exception as exc:
                logger.debug(
                    "copy_session_state: plan file copy failed (non-critical): %s",
                    exc,
                )
        target_state[_SESSION_STATE_KEY] = modified_state

    if isinstance(source_goal_dict, dict) and source_goal_dict.get("goal_id"):
        try:
            source_goal = GoalRecord.from_dict(source_goal_dict)
            if source_goal.status is not GoalStatus.COMPLETED:
                fork_goal = GoalRecord.create(
                    session_id=target_session_id,
                    objective=source_goal.objective,
                    max_attempts=source_goal.max_attempts,
                    token_budget=source_goal.token_budget,
                )
                fork_goal.status = (
                    GoalStatus.PAUSED
                    if source_goal.status is GoalStatus.ACTIVE
                    else source_goal.status
                )
                fork_goal.active_started_at = None
                target_state[SESSION_GOAL_RECORD_KEY] = fork_goal.to_dict()
        except (KeyError, ValueError, TypeError) as exc:
            logger.warning("copy_session_state: invalid source GoalRecord: %s", exc)

    if not target_state:
        return False

    # Write transformed state to target via Checkpointer
    try:
        target_session = create_agent_session(
            session_id=target_session_id, card=card
        )
        await target_session.pre_run()
        target_session.update_state(target_state)
        await target_session.post_run()
        logger.info(
            "copy_session_state: copied DeepAgentState from %s to %s",
            source_session_id, target_session_id,
        )
        return True
    except Exception as exc:
        logger.warning(
            "copy_session_state: failed to write target state: %s", exc
        )
        return False


async def copy_session_context(
    deep_agent: "DeepAgent",
    source_session_id: str,
    target_session_id: str,
    *,
    force_history: bool = False,
) -> bool:
    """Copy conversation context from memory, falling back to forked history.

    Uses DeepAgent.get_current_context() to read the source session's
    accumulated LLM conversation history (UserMessage, AssistantMessage,
    ToolMessage objects), then calls create_new_context_engine() to
    seed the target session with identical history. If the source context was
    evicted or was never materialized, rebuild the messages from the target's
    already-copied on-disk history instead.

    Returns True on success, False if context copy was skipped or failed.
    """
    messages: list[Any] = []
    if not force_history:
        try:
            messages = deep_agent.get_current_context(
                session_id=source_session_id
            )
        except Exception as exc:
            logger.warning(
                "copy_session_context: cannot read source context, falling back to "
                "copied history: %s",
                exc,
            )

    if not messages:
        try:
            history_records = load_history_records(target_session_id)
        except OSError as exc:
            logger.warning(
                "copy_session_context: cannot read copied history for %s: %s",
                target_session_id,
                exc,
            )
            return False
        if isinstance(history_records, list):
            messages, skipped = _build_context_messages_from_history(history_records)
            if messages:
                logger.info(
                    "copy_session_context: rebuilt %d messages from copied history "
                    "for %s (skipped %d records)",
                    len(messages),
                    target_session_id,
                    skipped,
                )
        if not messages:
            logger.info(
                "copy_session_context: no rebuildable messages for %s, skipping",
                source_session_id,
            )
            return False

    messages = _mark_fork_context(messages, source_session_id)

    try:
        await deep_agent.create_new_context_engine(
            session_id=target_session_id,
            messages=messages,
        )
        logger.info(
            "copy_session_context: copied %d messages from %s to %s",
            len(messages), source_session_id, target_session_id,
        )
        return True
    except Exception as exc:
        logger.warning(
            "copy_session_context: failed to seed target context: %s", exc
        )
        return False
