"""Swarm history boundaries carried by the native Core checkpoint.

Version 2 stores only replay metadata next to Core's context. Version 1 files
are read only when a committed legacy reference explicitly names one.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jiuwenswarm.common.edition import is_enterprise
from jiuwenswarm.common.paths import get_agent_sessions_dir
from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session.history_io import run_history_io
from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayCursor, HistoryReplayError
from jiuwenswarm.server.runtime.session.history_stream import iter_history_rows

SNAPSHOT_KEY = "jiuwenswarm_context_snapshot_v1"
MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024
MAX_COVERED_REQUESTS = 8192
_NAME = re.compile(r"[0-9a-f]{16}-[0-9a-f]{32}\.json")


@dataclass(frozen=True)
class ContextSnapshot:
    contexts: dict[str, Any]
    cursor: HistoryReplayCursor
    covered_requests: set[str]
    voice_cursor: HistoryReplayCursor
    voice_ids: set[str]


class _ContextSnapshotLock:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.owner = None
        self.depth = 0

    async def __aenter__(self):
        task = asyncio.current_task()
        if self.owner is not task:
            await self.lock.acquire()
            self.owner = task
        self.depth += 1
        return self

    async def __aexit__(self, *_args):
        self.depth -= 1
        if self.depth == 0:
            self.owner = None
            self.lock.release()


def context_snapshot_lock(context: Any) -> _ContextSnapshotLock:
    lock = getattr(context, "history_snapshot_lock", None)
    if not isinstance(lock, _ContextSnapshotLock):
        lock = _ContextSnapshotLock()
        context.history_snapshot_lock = lock
    return lock


def snapshot_directory(session_id: str) -> Path:
    return get_agent_sessions_dir() / lc.validate_id(session_id) / "context_snapshots"


def has_snapshot_hint(session_id: str) -> bool:
    return (snapshot_directory(session_id) / "checkpoint-hint.json").exists()


def invalidate_snapshot_hint(session_id: str) -> None:
    (snapshot_directory(session_id) / "checkpoint-hint.json").unlink(missing_ok=True)


def _identity(path: Path) -> tuple[int, int, int, int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _anchor(path: Path, offset: int) -> str:
    digest = hashlib.sha256()
    if not path.exists() and offset == 0:
        return digest.hexdigest()
    with path.open("rb") as stream:
        digest.update(stream.read(min(offset, 65536)))
        stream.seek(max(0, offset - 65536))
        digest.update(stream.read(min(offset, 65536)))
    return digest.hexdigest()


def bind_recovery_boundary(context: Any, cursor: HistoryReplayCursor, covered: set[str] | None = None) -> None:
    context.history_recovery_cursor = cursor
    context.history_recovery_covered = set(covered or ())
    voice_cursor = getattr(context, "duplex_history_cursor", None)
    if cursor.path.suffix.lower() != ".jsonl":
        context.duplex_history_cursor = None
        return
    if voice_cursor is None:
        context.duplex_history_cursor = cursor
        return
    if (voice_cursor.path != cursor.path or voice_cursor.generation != cursor.generation
            or voice_cursor.offset < cursor.offset):
        context.duplex_history_cursor = cursor


def _initial_boundary(session_id: str) -> dict[str, Any]:
    # The first Core step may precede the first host commit. No history prefix
    # has been consumed yet, so only explicitly admitted inputs can be skipped.
    return {"version": 2, "session_id": session_id, "source": {"from_start": True},
            "covered_requests": [], "voice_ids": []}


def stage_history_inputs(session: Any, request_ids: set[str]) -> None:
    """Attach receipt IDs to the live Session without saving or reading history."""
    if not callable(getattr(session, "update_state", None)) or not callable(getattr(session, "get_state", None)):
        return
    reference = session.get_state(SNAPSHOT_KEY)
    if reference is None:
        reference = _initial_boundary(str(session.get_session_id()))
    if not isinstance(reference, dict) or reference.get("version") != 2:
        return
    reference["covered_requests"] = sorted(set(reference["covered_requests"]) | request_ids)
    session.update_state({SNAPSHOT_KEY: reference})


def recorded_request_ids(states: dict[str, Any]) -> set[str]:
    """Remember tags from the committed window, before any new inputs are added."""
    recorded = set()
    for state in states.values():
        if not isinstance(state, dict):
            continue
        for message in state.get("messages") or ():
            metadata = getattr(message, "metadata", None) or {}
            ids = metadata.get("jiuwenswarm_request_ids") or ()
            recorded.update(item for item in ids if isinstance(item, str))
    return recorded


def bind_checkpoint_boundary(context: Any, snapshot: ContextSnapshot, cursor: HistoryReplayCursor) -> None:
    """Restore the same replay metadata for normal warmup and Team approval cleanup."""
    bind_recovery_boundary(context, cursor, snapshot.covered_requests)
    context.history_recovery_recorded_ids = recorded_request_ids(snapshot.contexts)
    if cursor.path.suffix.lower() == ".jsonl" and snapshot.voice_cursor.offset > cursor.offset:
        context.duplex_history_cursor = snapshot.voice_cursor
    else:
        context.duplex_history_cursor = cursor if cursor.path.suffix.lower() == ".jsonl" else None
    context.duplex_history_ids = set(snapshot.voice_ids)


def _cursor_payload(cursor: HistoryReplayCursor) -> dict[str, Any]:
    return {"file": cursor.path.name, "generation": cursor.generation, "identity": list(cursor.identity),
            "offset": cursor.offset, "anchor": _anchor(cursor.path, cursor.offset)}


def _read_cursor(session_id: str, value: dict[str, Any]) -> HistoryReplayCursor | None:
    from jiuwenswarm.server.runtime.session.session_history import get_read_history_path

    path = get_read_history_path(session_id)
    generation = int(lc.state("session", session_id).get("generation", 0))
    identity = _identity(path) if path.exists() else (0, 0, 0, 0, 0)
    if not isinstance(value, dict):
        raise HistoryReplayError("Invalid context snapshot boundary")
    if value == {"from_start": True}:
        return HistoryReplayCursor(path, generation, identity, 0)
    old_identity = value.get("identity")
    offset = value.get("offset")
    if not isinstance(old_identity, list) or len(old_identity) != 5:
        raise HistoryReplayError("Invalid context snapshot boundary")
    if any(type(item) is not int for item in old_identity):
        raise HistoryReplayError("Invalid context snapshot boundary")
    if type(offset) is not int or offset < 0 or offset > old_identity[2]:
        raise HistoryReplayError("Invalid context snapshot boundary")
    if value.get("file") != path.name or value.get("generation") != generation:
        return None
    if old_identity[2]:
        # A shared enterprise volume can have a different st_dev on each node.
        # Still require the same inode, generation and anchored history prefix.
        if old_identity[1] != identity[1] or (old_identity[0] != identity[0] and not is_enterprise()):
            return None
    if identity[2] < offset or _anchor(path, offset) != value.get("anchor"):
        return None
    return HistoryReplayCursor(path, generation, identity, offset)


def _decode_contexts(session_id: str, states: Any) -> dict[str, Any]:
    from openjiuwen.core.foundation.llm import AssistantMessage, BaseMessage, SystemMessage, ToolMessage, UserMessage

    if not isinstance(states, dict) or not states or len(states) > 16:
        raise HistoryReplayError("Invalid saved context collection")
    types = {"user": UserMessage, "assistant": AssistantMessage, "tool": ToolMessage, "system": SystemMessage}
    result = {}
    for context_id, state in states.items():
        if not isinstance(context_id, str) or not isinstance(state, dict):
            raise HistoryReplayError("Invalid saved context")
        messages = state.get("messages")
        if not isinstance(messages, list) or len(messages) > 8192:
            raise HistoryReplayError("Snapshot contains invalid messages")
        _validate_native_offloads(state)
        restored = []
        for message in messages:
            if not isinstance(message, dict) or message.get("role") not in types:
                raise HistoryReplayError("Invalid saved context message")
            restored.append(types.get(message["role"], BaseMessage).model_validate(message))
        offloads = {}
        for handle, items in (state.get("offload_messages") or {}).items():
            offloads[handle] = [types.get(item.get("role"), BaseMessage).model_validate(item) for item in items]
        result[context_id] = {**state, "messages": restored, "offload_messages": offloads}
    return result


def _validate_native_offloads(state: dict[str, Any]) -> None:
    # Only legacy JSON files used this bounded in-memory offload format.
    if state.get("offload_directory") or state.get("offload_versions"):
        raise HistoryReplayError("This snapshot requires a different Core offload format")
    offloads = state.get("offload_messages") or {}
    limit_message = "Native offloads exceed the snapshot budget"
    if not isinstance(offloads, dict) or len(offloads) > 8192:
        raise HistoryReplayError(limit_message, code="HISTORY_RESTORE_LIMIT")
    total_messages = 0
    for handle, items in offloads.items():
        if not isinstance(handle, str) or not handle or len(handle) > 1024:
            raise HistoryReplayError(limit_message, code="HISTORY_RESTORE_LIMIT")
        if not isinstance(items, list) or len(items) > 8192:
            raise HistoryReplayError(limit_message, code="HISTORY_RESTORE_LIMIT")
        total_messages += len(items)
    if total_messages > 8192:
        raise HistoryReplayError(limit_message, code="HISTORY_RESTORE_LIMIT")


def _read_legacy_snapshot(session_id: str, reference: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(reference.get("file"), str) or _NAME.fullmatch(reference["file"]) is None:
        raise ValueError("invalid reference")
    if type(reference.get("bytes")) is not int or not 0 < reference["bytes"] <= MAX_SNAPSHOT_BYTES:
        raise ValueError("invalid reference")
    with (snapshot_directory(session_id) / reference["file"]).open("rb") as stream:
        raw = stream.read(MAX_SNAPSHOT_BYTES + 1)
    if len(raw) != reference["bytes"] or hashlib.sha256(raw).hexdigest() != reference.get("sha256"):
        raise ValueError("snapshot checksum mismatch")
    return json.loads(raw)


def load_checkpoint_snapshot(session_id: str, reference: Any, contexts: Any = None) -> ContextSnapshot | None:
    """Read context and boundary from the same Core record or its verified v1 file."""
    if not reference:
        return None
    try:
        if not isinstance(reference, dict) or reference.get("version") not in (1, 2):
            raise ValueError("invalid reference")
        legacy = reference["version"] == 1
        with lc.resource_lock("session", session_id):
            lc.guard(session_id)
            value = _read_legacy_snapshot(session_id, reference) if legacy else reference
            if not isinstance(value, dict) or not isinstance(value.get("source"), dict):
                raise ValueError("invalid snapshot payload")
            if value.get("version") != reference["version"] or value.get("session_id") != session_id:
                raise ValueError("snapshot identity mismatch")
            cursor = _read_cursor(session_id, value["source"])
            if cursor is None:
                return None
            covered = value.get("covered_requests")
            if (not isinstance(covered, list) or len(covered) > MAX_COVERED_REQUESTS
                    or any(not isinstance(item, str) or not item or len(item) > 256 for item in covered)):
                raise ValueError("invalid covered request set")
            voice_cursor = _read_cursor(session_id, value["voice_source"]) if value.get("voice_source") else cursor
            voice_ids = value.get("voice_ids", [])
            if (not isinstance(voice_ids, list) or len(voice_ids) > 8192
                    or any(not isinstance(item, str) or len(item) > 512 for item in voice_ids)):
                raise ValueError("invalid voice identities")
        if legacy:
            contexts = _decode_contexts(session_id, value["contexts"])
        elif not isinstance(contexts, dict) or not contexts or any(
            not isinstance(state, dict) or not isinstance(state.get("messages"), list)
            for state in contexts.values()
        ):
            raise ValueError("missing native context")
        consumed = set(covered)
        if not legacy:
            # A native step can contain newer tool results than the last host
            # commit. Only tags actually in that window prove consumption.
            settled = value.get("settled_requests", [])
            if (not isinstance(settled, list) or len(settled) > MAX_COVERED_REQUESTS
                    or any(not isinstance(item, str) or not item or len(item) > 256 for item in settled)):
                raise ValueError("invalid settled request set")
            consumed.update(recorded_request_ids(contexts) - set(settled))
        return ContextSnapshot(contexts, cursor, consumed, voice_cursor or cursor, set(voice_ids))
    except MemoryError as exc:
        raise HistoryReplayError("Insufficient memory for the saved context", code="HISTORY_RESTORE_RESOURCE") from exc
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise HistoryReplayError("The committed context snapshot is missing or invalid") from exc


async def load_agent_snapshot(session_id: str, agent_id: str) -> ContextSnapshot | None:
    """Read the effective context and replay boundary from one executor's committed state.

    The native checkpoint reader uses the effective store without repairing or
    deleting persisted state. The host loader handles both legacy snapshot files
    and native version-2 context records.
    """
    from jiuwenswarm.server.runtime.agent_adapter.team_permission_recovery import _read_member_state

    state = await _read_member_state(session_id, agent_id, allow_memory=True, readonly=True)
    reference = state.get(SNAPSHOT_KEY)
    if reference is None:
        return None
    return await run_history_io(load_checkpoint_snapshot, session_id, reference, state.get("context"))


async def read_mode_context_snapshot(session_id: str, mode: str) -> dict[str, Any] | None:
    """Return detached structured messages for a native Agent or Team leader.

    The caller selects a mode of the bound Session. Executor identities are
    resolved by the host from its own state; no caller-supplied card ID or
    filesystem path is accepted.
    """
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_metadata, normalize_switchable_session_mode, session_mode_switch_blocker,
    )

    if mode not in ("agent", "team"):
        raise ValueError("context_snapshot mode must be agent or team")
    metadata = await run_history_io(get_session_metadata, session_id, cache_bust=True, enable_writeback=False)
    if (not metadata or normalize_switchable_session_mode(metadata.get("mode")) is None
            or session_mode_switch_blocker(metadata) is not None):
        return None
    if mode == "agent":
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _AGENT_CARD_ID

        agent_id = _AGENT_CARD_ID
    else:
        from jiuwenswarm.server.runtime.agent_adapter.team_permission_recovery import _read_team_namespace

        team_name = str(metadata.get("team_name") or "")
        if not team_name:
            return None
        namespace = await _read_team_namespace(session_id, team_name, readonly=True)
        leader = ((namespace.get("spec") or {}).get("agents") or {}).get("leader") or {}
        agent_id = (leader.get("card") or {}).get("id")
        if not isinstance(agent_id, str) or not agent_id:
            context = namespace.get("context") or {}
            member_name = context.get("member_name")
            if context.get("role") != "leader" or not isinstance(member_name, str) or not member_name:
                return None
            agent_id = f"{team_name}_{member_name}"
    snapshot = await load_agent_snapshot(session_id, agent_id)
    if snapshot is None:
        return None
    return {
        "mode": mode,
        "agent_id": agent_id,
        "contexts": {
            context_id: {"messages": [message.model_dump(mode="json") for message in state["messages"]]}
            for context_id, state in snapshot.contexts.items()
        },
    }


def _replay_metadata(session_id: str, cursor: HistoryReplayCursor, covered: set[str],
                     voice_cursor: HistoryReplayCursor | None, voice_ids: set[str]) -> dict[str, Any]:
    value = {"version": 2, "session_id": session_id, "source": _cursor_payload(cursor),
             "covered_requests": sorted(covered), "voice_ids": sorted(voice_ids)}
    if voice_cursor is not None and voice_cursor.offset > cursor.offset:
        value["voice_source"] = _cursor_payload(voice_cursor)
    return value


def _history_boundary(
    session_id: str,
    cursor: HistoryReplayCursor | None,
    covered: set[str],
    voice_cursor: HistoryReplayCursor | None,
    voice_ids: set[str],
) -> tuple[dict[str, Any], HistoryReplayCursor]:
    """Advance the history cursor and hash its anchors under one session lock."""
    from jiuwenswarm.common.schema.message import SESSION_REQUEST_COMPLETED_EVENT
    from jiuwenswarm.server.runtime.session.session_history import get_read_history_path

    with lc.resource_lock("session", session_id):
        lc.write_guard(session_id)
        path = get_read_history_path(session_id)
        generation = int(lc.state("session", session_id).get("generation", 0))
        identity = _identity(path) if path.exists() else (0, 0, 0, 0, 0)
        start = cursor.offset if cursor is not None else 0
        if cursor is not None:
            if cursor.path != path or cursor.generation != generation:
                raise HistoryReplayError(
                    "History revision changed before checkpoint", code="HISTORY_RESTORE_CHANGED"
                )
            if ((cursor.identity[2] and cursor.identity[:2] != identity[:2]) or identity[2] < start):
                if path.suffix.lower() == ".jsonl":
                    raise HistoryReplayError(
                        "History revision changed before checkpoint", code="HISTORY_RESTORE_CHANGED"
                    )
                start = 0  # Legacy JSON writers atomically replace the array on append.
        offset = start
        if path.exists():
            for row in iter_history_rows(path, session_id=session_id, start=start, end=identity[2], metadata_only=True):
                record = row.record
                voice_consumed = (record.get("channel_id") == "video_duplex" and (
                    (voice_cursor is not None and voice_cursor.path == path and row.end <= voice_cursor.offset)
                    or (record.get("id") or record.get("request_id")) in voice_ids))
                if (record.get("role") in {"user", "human"} and record.get("request_id") not in covered
                        and not voice_consumed):
                    offset = row.start
                    break
                offset = row.end
                if record.get("event_type") == SESSION_REQUEST_COMPLETED_EVENT:
                    covered.discard(str(record.get("request_id") or ""))
        current = HistoryReplayCursor(path, generation, identity, offset)
        if len(covered) > MAX_COVERED_REQUESTS:
            raise HistoryReplayError(
                "Too many consumed requests await a durable boundary", code="HISTORY_RESTORE_LIMIT"
            )
        return _replay_metadata(session_id, current, covered, voice_cursor, voice_ids), current


@asynccontextmanager
async def prepare_history_boundary(
    session: Any,
    context: Any,
    states: dict[str, Any],
    *,
    consumed_request_ids: set[str] | None = None,
) -> AsyncIterator[None]:
    """Stage replay metadata for Core. Only advance the live cursor after success."""
    if not states:
        raise HistoryReplayError("Core did not install the context to be committed")
    session_id = str(session.get_session_id())
    cursor = getattr(context, "history_recovery_cursor", None)
    voice_cursor = getattr(context, "duplex_history_cursor", None)
    voice_ids = {item for item in getattr(context, "duplex_history_ids", ()) if item is not None}
    admitted = set(getattr(context, "history_recovery_covered", ()))
    covered = admitted | (consumed_request_ids or set())
    remembered = set(getattr(context, "history_recovery_recorded_ids", ()))
    previous = session.get_state(SNAPSHOT_KEY)
    resumed = cursor is None and bool(previous)
    if resumed:
        # Native resume can populate a new ContextEngine before host warmup.
        # Never scan and admit its already consumed history a second time.
        loaded = await run_history_io(load_checkpoint_snapshot, session_id, previous, states)
        if loaded is None:
            raise HistoryReplayError("History revision changed before checkpoint", code="HISTORY_RESTORE_CHANGED")
        cursor = loaded.cursor
        covered.update(loaded.covered_requests)
        remembered.update(recorded_request_ids(loaded.contexts))
        voice_cursor = voice_cursor or loaded.voice_cursor
        voice_ids.update(loaded.voice_ids)
    current_ids = set()
    for state in states.values():
        for message in state.get("messages", ()):
            metadata = getattr(message, "metadata", None) or {}
            if metadata.get("duplex_history_id"):
                voice_ids.add(metadata["duplex_history_id"])
            ids = metadata.get("jiuwenswarm_request_ids")
            if ids:
                if (not isinstance(ids, list) or len(ids) > MAX_COVERED_REQUESTS
                        or any(not isinstance(item, str) or not item or len(item) > 256 for item in ids)):
                    raise HistoryReplayError("Invalid consumed request metadata")
                current_ids.update(ids)
                if not metadata.get("jiuwenswarm_recovery_recorded"):
                    covered.update(set(ids) - remembered)
    if len(voice_ids) > 8192 or any(not isinstance(item, str) or len(item) > 512 for item in voice_ids):
        raise HistoryReplayError("Invalid voice identities", code="HISTORY_RESTORE_LIMIT")

    value, current = await run_history_io(
        _history_boundary, session_id, cursor, covered, voice_cursor, voice_ids,
    )
    settled = current_ids - covered
    if len(settled) > MAX_COVERED_REQUESTS:
        raise HistoryReplayError("Too many retained request tags", code="HISTORY_RESTORE_LIMIT")
    if settled:
        value["settled_requests"] = sorted(settled)
    try:
        session.update_state({SNAPSHOT_KEY: None})
        session.update_state({SNAPSHOT_KEY: value})
        yield
    except BaseException:
        session.update_state({SNAPSHOT_KEY: None})
        session.update_state({SNAPSHOT_KEY: previous})
        raise
    # A concurrent steering message admitted during I/O belongs to the next write.
    covered.update(set(getattr(context, "history_recovery_covered", ())) - admitted)
    if resumed:
        context.duplex_history_cursor = voice_cursor
        context.duplex_history_ids = voice_ids
    bind_recovery_boundary(context, current, covered)
    context.history_recovery_recorded_ids = current_ids


async def commit_context(*, context_engine: Any, session: Any,
                         consumed_request_ids: set[str] | None = None,
                         finish_agent_steps: bool = False,
                         prepare_commit: Callable[[], None] | None = None) -> bool:
    """Commit a host-initiated edit (migration, compaction or approval cleanup)."""
    from jiuwenswarm.runtime.context_checkpointer import (
        bind_context_checkpoint, context_checkpoint_lock, prepared_context_checkpoint,
    )

    context = context_engine.get_context(session_id=str(session.get_session_id()))
    if context is None:
        return False
    binding = bind_context_checkpoint(context_engine, session)
    async with context_checkpoint_lock(binding), context_snapshot_lock(context):
        # Only a host-initiated edit needs a rollback value. Native steps bypass this path.
        previous_context = session.get_state("context")
        revision = context.message_revision() if binding is not None else None
        states = None
        try:
            states = await context_engine.save_contexts(session)
            async with prepare_history_boundary(session, context, states, consumed_request_ids=consumed_request_ids):
                with prepared_context_checkpoint(binding, states):
                    if prepare_commit is not None:
                        prepare_commit()
                    if finish_agent_steps:
                        # Only an explicitly aborted round can be finalized here.
                        await session.end_agent_steps(interrupted=False)
                        if prepare_commit is not None:
                            prepare_commit()
                    await session.commit()
            if binding is not None:
                binding.last_revision = revision
        except BaseException:
            # Do not undo a newer Core save that raced with the history read.
            if binding is None or states is None or session.get_state("context") == states:
                session.update_state({"context": None})
                session.update_state({"context": previous_context})
            raise
    return True


def has_checkpoint_reference(session: Any) -> bool:
    """Classify failures reading the native reference before entering admission."""
    try:
        if isinstance(session.get_state(SNAPSHOT_KEY), dict):
            return True
        peek = getattr(session, "peek_agent_step_resume", None)
        return callable(peek) and peek() is not None
    except HistoryReplayError:
        raise
    except MemoryError as exc:
        raise HistoryReplayError("Insufficient memory for context restore", code="HISTORY_RESTORE_RESOURCE") from exc
    except Exception as exc:
        raise HistoryReplayError("The committed context could not be restored") from exc


async def restore_checkpoint_context(*, context_engine: Any, session: Any, processors: Any,
                                      before_request_id: str | None) -> bool:
    from jiuwenswarm.server.runtime.session.recovery_budget import admit_context_recovery

    try:
        if not has_checkpoint_reference(session):
            return False
        async with admit_context_recovery(str(session.get_session_id())):
            return await _restore_checkpoint_context(context_engine=context_engine, session=session,
                                                      processors=processors, before_request_id=before_request_id)
    except HistoryReplayError:
        raise
    except MemoryError as exc:
        raise HistoryReplayError("Insufficient memory for context restore", code="HISTORY_RESTORE_RESOURCE") from exc
    except Exception as exc:
        raise HistoryReplayError("The committed context could not be restored") from exc


async def _restore_checkpoint_context(*, context_engine: Any, session: Any, processors: Any,
                                       before_request_id: str | None) -> bool:
    """Restore the committed window and only its unconsumed durable tail."""
    session_id = str(session.get_session_id())
    reference = session.get_state(SNAPSHOT_KEY) or _initial_boundary(session_id)
    native = session.get_state("context") if reference.get("version") == 2 else None
    loaded = await run_history_io(load_checkpoint_snapshot, session_id, reference, native)
    if loaded is None:
        # A rewritten/rewound source cannot leave the old SDK window as the
        # fallback for a now-empty history prefix.
        await context_engine.clear_context(session_id=session_id)
        session.update_state({"context": None, SNAPSHOT_KEY: None})
        return False
    states, cursor, covered, voice_cursor = loaded.contexts, loaded.cursor, loaded.covered_requests, loaded.voice_cursor
    from jiuwenswarm.agents.harness.common.session_ops_service import _build_context_messages_from_history

    records = []
    saved_voice_ids = set(loaded.voice_ids)
    for state in states.values():
        for message in state["messages"]:
            identity = (getattr(message, "metadata", None) or {}).get("duplex_history_id")
            if identity:
                saved_voice_ids.add(identity)
    retained = 0
    end = cursor.identity[2]
    prefix = end
    if cursor.path.exists() and cursor.offset < end:
        def read_tail() -> list[dict[str, Any]]:
            nonlocal retained, prefix
            result = []
            for row in iter_history_rows(cursor.path, session_id=session_id, start=cursor.offset, end=end):
                record = row.record
                rid = str(record.get("request_id") or "")
                if before_request_id and rid == before_request_id and record.get("role") in {"user", "human"}:
                    prefix = row.start
                    break
                if record.get("channel_id") == "video_duplex" and (
                    row.end <= voice_cursor.offset or (record.get("id") or record.get("request_id")) in saved_voice_ids
                ):
                    continue
                if rid in covered or record.get("event_type") == "context.compact_summary":
                    continue
                from jiuwenswarm.server.runtime.session.history_replay import is_context_record
                if is_context_record(record):
                    retained += len(json.dumps(record, ensure_ascii=False).encode("utf-8"))
                    if retained > 4 * 1024 * 1024 or len(result) >= 2048:
                        raise HistoryReplayError(
                            "Incremental context tail needs bounded migration", code="HISTORY_RESTORE_LIMIT"
                        )
                    result.append(record)
            return result
        try:
            records = await run_history_io(read_tail)
        except HistoryReplayError as exc:
            if exc.code != "HISTORY_RESTORE_LIMIT":
                raise
            from jiuwenswarm.server.runtime.session.context_migration import migrate_history_context

            return await migrate_history_context(
                context_engine=context_engine, session=session, processors=processors,
                before_request_id=before_request_id, base_states=states, base_cursor=cursor,
                covered_requests=covered,
            )
    additions, _ = _build_context_messages_from_history(records)
    context_id = next(iter(states))
    previous = native if native is not None else session.get_state("context")
    next_cursor = HistoryReplayCursor(cursor.path, cursor.generation, cursor.identity, prefix)
    refreshed = None
    if reference.get("version") == 1 or prefix != cursor.offset:
        # A native step may be the next durable write. Pair its restored window
        # with the replayed prefix now, without making an extra commit.
        refreshed = await run_history_io(
            _replay_metadata, session_id, next_cursor, covered, voice_cursor, saved_voice_ids,
        )
        settled = recorded_request_ids(loaded.contexts) - covered
        if settled:
            refreshed["settled_requests"] = sorted(settled)
    if additions:
        states = dict(states)
        states[context_id] = {**states[context_id], "messages": [*states[context_id]["messages"], *additions]}
    try:
        if states is not native:
            session.update_state({"context": None})
            session.update_state({"context": states})
        await context_engine.create_context(session=session, processors=processors)
        context = context_engine.get_context(session_id=session_id)
        if context is None:
            raise HistoryReplayError("Core did not install the committed context")
        if refreshed is not None:
            session.update_state({SNAPSHOT_KEY: None})
            session.update_state({SNAPSHOT_KEY: refreshed})
        bind_checkpoint_boundary(context, loaded, next_cursor)
        context.duplex_history_ids = saved_voice_ids
        for message in additions:
            identity = (getattr(message, "metadata", None) or {}).get("duplex_history_id")
            if identity:
                context.duplex_history_ids.add(identity)
        return True
    except BaseException:
        await context_engine.clear_context(session_id=session_id)
        session.update_state({"context": None})
        session.update_state({"context": previous})
        if refreshed is not None:
            session.update_state({SNAPSHOT_KEY: None})
            session.update_state({SNAPSHOT_KEY: reference})
        raise
