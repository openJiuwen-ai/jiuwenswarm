# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Migrate local SQLite checkpoint state into the JSONL backend."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any

from openjiuwen.core.context_engine.context.context_utils import CONTEXT_MESSAGE_ID_KEY
from openjiuwen.core.context_engine.processor.compressor.full_compact_processor import (
    FULL_COMPACT_BOUNDARY_MARKER,
    FULL_COMPACT_STATE_MARKER,
    SESSION_MEMORY_BOUNDARY_MARKER,
)
from openjiuwen.core.graph.pregel import TASK_STATUS_INTERRUPT
from openjiuwen.core.graph.store import GraphState
from openjiuwen.core.session.checkpointer.base import SESSION_NAMESPACE_AGENT
from openjiuwen.core.session.checkpointer.jsonl.engine import _fsync_dir
from openjiuwen.core.session.checkpointer.jsonl.lock import SessionFileLock, SessionLockConflictError
from openjiuwen.core.session.checkpointer.jsonl.migration_markers import deletion_marker
from openjiuwen.core.session.checkpointer.jsonl.path_security import resolve_session_files
from openjiuwen.core.session.checkpointer.jsonl.serde import from_json_safe
from openjiuwen.core.session.checkpointer.migration import (
    EntityTable,
    JsonlMigrationTarget,
    LegacySession,
    MigrationConflict,
    has_published_snapshot,
    publish_jsonl_snapshot,
    read_jsonl_target,
    read_legacy_sqlite,
    stage_jsonl_snapshot,
)
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY, BaseInterruptionState

from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_db import CheckpointMigrationError

logger = logging.getLogger(__name__)

DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS = 30.0

_PENDING_KEYS = frozenset({INTERRUPTION_KEY, TASK_STATUS_INTERRUPT})
_COMPACTION_MARKERS = (FULL_COMPACT_BOUNDARY_MARKER, FULL_COMPACT_STATE_MARKER, SESSION_MEMORY_BOUNDARY_MARKER)
_OFFLOAD = re.compile(r"\[\[OFFLOAD: handle=([^,\]]+), type=([^,\]]+)(?:, path=([^\]]+))?\]\]")


def _migration_settings(config: dict[str, Any]) -> dict:
    section = config.get("checkpointer")
    settings = section.get("migration") if isinstance(section, dict) else None
    if settings is not None and not isinstance(settings, dict):
        raise ValueError("checkpointer.migration must be a mapping")
    return settings or {}


def migration_mode(config: dict[str, Any]) -> str:
    """Resolve the migration setting outside the JSONL provider conf."""
    configured = _migration_settings(config).get("mode")
    # The YAML 1.1 loader resolves an unquoted off to False.
    if configured is False:
        configured = "off"
    explicit = os.getenv("CHECKPOINT_MIGRATION_MODE", "").strip()
    mode = str(explicit or ("startup" if configured is None else configured)).strip().lower()
    if mode not in {"off", "verify", "startup"}:
        raise ValueError(f"Unsupported checkpointer migration mode {mode!r}; expected off, verify or startup")
    return mode


def migration_lock_timeout(config: dict[str, Any]) -> float:
    """Resolve the maximum time to wait for another process to migrate this root."""
    configured = _migration_settings(config).get("lock_timeout_seconds", DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS)
    raw = os.getenv("CHECKPOINT_MIGRATION_LOCK_TIMEOUT_SECONDS", "").strip() or configured
    try:
        value = float(raw) if not isinstance(raw, bool) else math.nan
    except (ValueError, TypeError) as exc:
        raise ValueError("checkpoint migration lock_timeout_seconds must be a finite positive number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError("checkpoint migration lock_timeout_seconds must be a finite positive number")
    return value


async def migrate_checkpoint_on_startup(root: Path, source: Path, config: dict[str, Any]) -> None:
    """Wait for the root migration pass before publishing a ready checkpointer."""
    mode = migration_mode(config)
    if mode == "off":
        return
    lock_timeout = migration_lock_timeout(config)
    try:
        report = await asyncio.to_thread(_migrate_root, root, source, mode, lock_timeout)
        if "source_error" in report:
            raise CheckpointMigrationError(
                f"cannot read legacy checkpoint {source}: {report['source_error']} "
                f"(report: {root / '.migration' / f'{mode}-report.json'})"
            )
    except CheckpointMigrationError:
        raise
    except Exception as exc:
        raise CheckpointMigrationError(f"checkpoint migration failed for JSONL root {root}: {exc}") from exc


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".record-", delete=False) as handle:
        staged = Path(handle.name)
        try:
            handle.write(json.dumps(data, ensure_ascii=True, indent=2).encode("utf-8") + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(staged, path)
            _fsync_dir(path.parent)
        finally:
            handle.close()
            staged.unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _take_root_lock(lock: SessionFileLock, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            lock.acquire()
            return
        except SessionLockConflictError as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CheckpointMigrationError(
                    f"checkpoint migration lock timed out after {timeout:g}s: {lock.lock_path}"
                ) from exc
            time.sleep(min(0.05, remaining))


def _source_binding(root: Path, source: Path) -> dict:
    binding = {"source": os.path.normcase(str(source.resolve()))}
    current = _read_json(root / ".migration" / "source.json")
    if current and current != binding:
        raise CheckpointMigrationError(
            f"JSONL root {root} is already bound to a different SQLite migration source: {current.get('source')}"
        )
    return binding


def _migrate_root(root: Path, source: Path, mode: str, lock_timeout: float) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    ledger = root / ".migration"
    ledger.mkdir(exist_ok=True)
    _fsync_dir(root)
    lock = SessionFileLock(ledger / "root.lock", "<migration>")
    _take_root_lock(lock, lock_timeout)
    try:
        binding = _source_binding(root, source)
        report = _collect_report(root, source, mode, binding=binding)
        report_file = ledger / f"{mode}-report.json"
        _atomic_json(report_file, report)
        counts = dict(Counter(item["status"] for item in report["sessions"]))
        log = logger.warning if report.get("source_error") or counts.get("conflict") else logger.info
        log("Checkpoint migration root=%s mode=%s sessions=%s report=%s", root, mode, counts, report_file)
        return report
    finally:
        lock.release()


def run_offline_migration(root: Path, source: Path, mode: str) -> dict:
    """Inspect or verify without touching checkpoint files, or apply with writer locks."""
    if mode == "apply":
        return _migrate_root(root, source, mode, lock_timeout=0)
    _source_binding(root, source)
    with TemporaryDirectory(prefix="checkpoint-migrate-") as temp:
        return _collect_report(root, source, mode, staging_dir=Path(temp))


def _collect_report(
    root: Path, source: Path, mode: str, *, binding: dict | None = None, staging_dir: Path | None = None,
) -> dict:
    ledger = root / ".migration"
    report = {"mode": mode, "source": str(source), "root": str(root), "sessions": []}
    try:
        sessions, source_mtime = read_legacy_sqlite(source)
    except Exception as exc:
        report["source_error"] = f"{type(exc).__name__}: {exc}"
        return report

    if binding is not None and mode in {"startup", "apply"} and not (ledger / "source.json").exists():
        _atomic_json(ledger / "source.json", binding)
    names = Counter(os.path.normcase(sid) for sid in sessions)
    for sid, legacy in sessions.items():
        try:
            if names[os.path.normcase(sid)] > 1:
                raise MigrationConflict("legacy session IDs collide on this filesystem")
            if mode == "inspect":
                result = _inspect_session(root, source.parent, legacy)
            else:
                result = _migrate_session(root, source.parent, ledger, legacy, source_mtime, mode, staging_dir)
        except Exception as exc:
            result = {"status": "conflict", "reason": f"{type(exc).__name__}: {exc}"}
        report["sessions"].append({"session_id": sid, "source": legacy.fingerprint, **result})
    return report


def _deleted(root: Path, source_root: Path, sid: str, agent_id: str | None = None) -> bool:
    return any(deletion_marker(path, sid, agent_id).exists() for path in {root, source_root})


def _inspect_session(root: Path, source_root: Path, legacy: LegacySession) -> dict:
    if legacy.ambiguous:
        raise MigrationConflict("ambiguous legacy checkpoint namespace in key")
    paths = resolve_session_files(root, legacy.session_id)
    return {
        "status": "deleted" if _deleted(root, source_root, legacy.session_id) else "inspected",
        "legacy_rows": sum(map(len, legacy.rows.values())),
        "legacy_namespaces": sorted({namespace for namespace, _ in legacy.rows}),
        "has_target": paths.active.is_file() or bool(paths.list_archives()),
    }


def _migrate_session(
    root: Path, source_root: Path, ledger: Path, legacy: LegacySession, source_mtime: float, mode: str,
    staging_dir: Path | None,
) -> dict:
    sid = legacy.session_id
    paths = resolve_session_files(root, sid)
    key = hashlib.sha256(sid.encode("utf-8")).hexdigest()
    receipt = ledger / "sessions" / f"{key}.json"
    apply = mode in {"startup", "apply"}
    # Completed session receipts are immutable and can be read even when a
    # process that already passed the root barrier now holds the session lock.
    if _deleted(root, source_root, sid):
        return {"status": "deleted"}
    previous = _read_json(receipt)
    if previous.get("status") == "completed":
        if previous["source"] != legacy.fingerprint:
            raise MigrationConflict("SQLite session changed after migration; existing JSONL retained")
        if mode == "verify" and not read_jsonl_target(paths).entities:
            raise MigrationConflict("completed migration receipt has no live JSONL target")
        return {"status": "already_completed", "target": previous["target"]}

    # The offline verify command snapshots only into a private temporary directory.
    scope = SessionFileLock(paths.lock, sid) if staging_dir is None else nullcontext()
    with scope:
        if os.name == "nt" and paths.active.is_file() and any(
            name.name != paths.active.name and name.name.casefold() == paths.active.name.casefold()
            for name in root.iterdir()
        ):
            raise MigrationConflict("legacy session ID differs in case from the existing JSONL log")
        if _deleted(root, source_root, sid):
            return {"status": "deleted"}
        target = read_jsonl_target(paths)
        if previous.get("status") == "publishing":
            if previous["source"] != legacy.fingerprint:
                raise MigrationConflict("SQLite session changed after an interrupted publication")
            if has_published_snapshot(paths, previous["target"]):
                if apply:
                    _atomic_json(receipt, {**previous, "status": "completed"})
                return {"status": "already_published", "target": previous["target"]}
            if target.fingerprint != previous["before"]:
                raise MigrationConflict("target changed after interrupted publication; existing JSONL retained")

        original = legacy.entities()
        for ns, entity_id in original:
            if ns == SESSION_NAMESPACE_AGENT and _deleted(root, source_root, sid, entity_id):
                raise MigrationConflict("legacy agent was explicitly cleared")
        entities, added_messages = _merge_session(original, target, source_mtime, source_root.parent)
        if entities == target.entities:
            if apply:
                _atomic_json(receipt, {
                    "status": "completed", "session_id": sid, "source": legacy.fingerprint,
                    "target": target.fingerprint,
                })
            return {"status": "already_present", "target": target.fingerprint}

        with stage_jsonl_snapshot(target, entities, staging_dir=staging_dir) as (staged, fingerprint):
            if not apply:
                if staging_dir is not None and read_jsonl_target(paths).fingerprint != target.fingerprint:
                    raise MigrationConflict("JSONL changed during verification; retry with writers stopped")
                return {"status": "would_import", "target": target.fingerprint, "added_messages": added_messages}
            record = {
                "status": "publishing", "session_id": sid, "source": legacy.fingerprint,
                "before": target.fingerprint, "target": fingerprint,
            }
            _atomic_json(receipt, record)
            backup = ledger / f"{key}.{target.fingerprint}.backup.jsonl"
            publish_jsonl_snapshot(target, staged, backup)
            _atomic_json(receipt, {**record, "status": "completed"})
        return {"status": "imported", "target": fingerprint, "added_messages": added_messages}


def _has_pending_state(state: Any) -> bool:
    if isinstance(state, BaseInterruptionState):
        return True
    if isinstance(state, dict):
        return any((key in _PENDING_KEYS and bool(value)) or _has_pending_state(value) for key, value in state.items())
    if isinstance(state, (tuple, list)):
        return any(_has_pending_state(value) for value in state)
    return False


def _check_idle(entities: EntityTable, side: str) -> None:
    for (ns, entity_id), entity in entities.items():
        if entity.status in {"active", "interrupted", "resume_pending"} or entity.resume is not None:
            raise MigrationConflict(f"{side} {ns}/{entity_id} has an unfinished agent step ({entity.status})")
        if ns == SESSION_NAMESPACE_AGENT:
            state = entity.snapshot["state"]
        else:
            state = from_json_safe(entity.snapshot)
            if isinstance(state, GraphState):
                if any(node.status == TASK_STATUS_INTERRUPT for node in (state.pending_node or {}).values()):
                    raise MigrationConflict(f"{side} {ns}/{entity_id} has an interrupted workflow graph")
                state = state.channel_values
        if _has_pending_state(state):
            raise MigrationConflict(f"{side} {ns}/{entity_id} has unresolved human input")


def _has_offload_file(workspace: Path, session: str, handle: str, raw_path: str) -> bool:
    if not raw_path or not Path(raw_path).is_absolute():
        return False
    path = Path(raw_path).resolve()
    if not path.is_relative_to(workspace.resolve()):
        return False
    if path.parent.parts[-3:] not in (("context", f"{session}_context", "offload"), ("memory", "offloads", session)):
        return False
    if path.name != f"{handle}.json" and not path.name.endswith(f"_{handle}.json"):
        return False
    payload = _read_json(path)
    return payload.get("offload_handle") == handle and isinstance(payload.get("messages"), list)


def _check_offload(contexts: dict, workspace: Path, session: str) -> None:
    for context_id, context in contexts.items():
        table = context.get("offload_messages") or {}
        for message in context["messages"]:
            content = message.get("content")
            if isinstance(content, list):
                content = "\n".join(
                    part if isinstance(part, str) else str(part.get("text") or "") for part in content
                )
            matches = _OFFLOAD.findall(content) if isinstance(content, str) else []
            if isinstance(content, str) and content.count("[[OFFLOAD:") != len(matches):
                raise MigrationConflict(f"context {context_id}: unrecognized checkpoint offload reference")
            verified = set()
            for handle, kind, path in matches:
                if kind == "in_memory" and handle in table:
                    verified.add(handle)
                elif kind == "filesystem" and _has_offload_file(workspace, session, handle, path):
                    verified.add(handle)
                else:
                    raise MigrationConflict(f"context {context_id}: cannot verify {kind} offload handle {handle}")
            metadata = message.get("metadata") or {}
            handle = message.get("offload_handle") or metadata.get("offload_handle")
            if handle and handle not in table and handle not in verified:
                raise MigrationConflict(f"context {context_id}: offload metadata has no content for handle {handle}")


def _merge_session(
    legacy: EntityTable, target: JsonlMigrationTarget, source_mtime: float, workspace: Path,
) -> tuple[EntityTable, int]:
    for side, table in (("SQLite", legacy), ("JSONL", target.entities)):
        _check_idle(table, side)
        for (ns, entity_id), entity in table.items():
            if ns == SESSION_NAMESPACE_AGENT:
                try:
                    _check_offload(entity.snapshot["context"], workspace, target.paths.session_id)
                except MigrationConflict as exc:
                    raise MigrationConflict(f"{side} {ns}/{entity_id}: {exc}") from exc
    merged = dict(target.entities)
    added = 0
    separated_in_time = target.first_timestamp is not None and target.first_timestamp > source_mtime
    for key, old in legacy.items():
        current = target.entities.get(key)
        if current is None:
            merged[key] = old
            if key[0] == SESSION_NAMESPACE_AGENT:
                added += sum(len(ctx["messages"]) for ctx in old.snapshot["context"].values())
        elif key[0] == SESSION_NAMESPACE_AGENT:
            contexts = dict(current.snapshot["context"])
            for cid, old_context in old.snapshot["context"].items():
                if not old_context["messages"]:
                    continue
                new_context = contexts.get(cid)
                if new_context is None or not new_context["messages"]:
                    raise MigrationConflict(f"existing JSONL agent {key[1]} context {cid} is absent or empty")
                old_offload = old_context.get("offload_messages") or {}
                new_offload = new_context.get("offload_messages") or {}
                if any(handle in new_offload and new_offload[handle] != rows for handle, rows in old_offload.items()):
                    raise MigrationConflict("conflicting offload handle")
                try:
                    prefix = _legacy_prefix(old_context["messages"], new_context["messages"], separated_in_time)
                except MigrationConflict as exc:
                    raise MigrationConflict(f"agent {key[1]} context {cid}: {exc}") from exc
                if prefix:
                    contexts[cid] = {
                        **new_context,
                        "messages": prefix + new_context["messages"],
                        "offload_messages": {**old_offload, **new_offload},
                    }
                    added += len(prefix)
            if contexts != current.snapshot["context"]:
                merged[key] = replace(current, snapshot={**current.snapshot, "context": contexts})
    if merged != target.entities and not target.append_only:
        raise MigrationConflict("JSONL has a clear, context rewrite or incomplete segment chain; inspect its history")
    return merged, added


def _message_ids(message: dict) -> set[tuple[str, str]]:
    role = message["role"]
    metadata = message.get("metadata") or {}
    ids = {
        ("message", value) for value in (metadata.get(CONTEXT_MESSAGE_ID_KEY), message.get("id"))
        if isinstance(value, str) and value
    }
    if role == "assistant":
        ids.update(("call", call["id"]) for call in message.get("tool_calls") or [])
        if message.get("response_id"):
            ids.add(("response", message["response_id"]))
    elif role == "tool":
        ids.add(("result", message["tool_call_id"]))
    return ids


def _signature(message: dict) -> tuple:
    fields = ("role", "name", "content", "tool_calls", "tool_call_id", "reasoning_content")
    return tuple(message.get(key) for key in fields)


def _turns(messages: list[dict]) -> list[list[dict]]:
    turns: list[list[dict]] = []
    pending: set[str] = set()
    for message in messages:
        role = message["role"]
        content = message.get("content")
        if isinstance(content, str) and content.startswith(_COMPACTION_MARKERS):
            raise MigrationConflict("round contains a compaction boundary")
        if role == "user":
            if turns and (pending or turns[-1][-1]["role"] != "assistant"):
                raise MigrationConflict("incomplete round at user message")
            turns.append([message])
        elif not turns or role not in {"assistant", "tool"}:
            raise MigrationConflict("cannot identify complete user-led rounds")
        elif role == "assistant":
            if pending:
                raise MigrationConflict("assistant turn has unresolved tool results")
            pending = {call["id"] for call in message.get("tool_calls") or []}
            turns[-1].append(message)
        else:
            result_id = message["tool_call_id"]
            if result_id not in pending:
                raise MigrationConflict("orphan or repeated tool result in a round")
            pending.remove(result_id)
            turns[-1].append(message)
    if not turns or pending or turns[-1][-1]["role"] != "assistant":
        raise MigrationConflict("checkpoint ends with an incomplete round")
    return turns


def _same_turn(old: list[dict], new: list[dict]) -> bool:
    if len(old) != len(new):
        return False
    anchored = False
    for left, right in zip(old, new):
        if _signature(left) != _signature(right):
            return False
        left_ids, right_ids = _message_ids(left), _message_ids(right)
        if left_ids and right_ids:
            if not left_ids & right_ids:
                return False
            anchored = True
    return anchored


def _legacy_prefix(old: list[dict], new: list[dict], separated_in_time: bool) -> list[dict]:
    """Find a complete old prefix that precedes the first surviving JSONL round."""
    old_turns, new_turns = _turns(old), _turns(new)
    old_ids = Counter(identity for message in old for identity in _message_ids(message))
    new_ids = Counter(identity for message in new for identity in _message_ids(message))
    shared = old_ids.keys() & new_ids.keys()
    if any(count != 1 for counts in (old_ids, new_ids) for count in counts.values()):
        raise MigrationConflict("repeated checkpoint message or tool identity")
    if shared:
        for count in range(min(len(old_turns), len(new_turns)), 0, -1):
            overlap = old_turns[-count:]
            pairs = list(zip(overlap, new_turns))
            aligned = set()
            for old_turn, new_turn in pairs:
                for left, right in zip(old_turn, new_turn):
                    aligned.update(_message_ids(left) & _message_ids(right))
            if shared == aligned and all(_same_turn(a, b) for a, b in pairs):
                return [message for turn in old_turns[:-count] for message in turn]
        raise MigrationConflict("message identities do not align at a complete round boundary")
    if separated_in_time:
        # A history rebuild can assign fresh message IDs to the same round.
        # Equal complete payloads without a shared identity remain ambiguous.
        for left in old_turns:
            for right in new_turns:
                if [_signature(msg) for msg in left] == [_signature(msg) for msg in right]:
                    raise MigrationConflict("identical complete round content has no shared message identity")
        return old
    raise MigrationConflict("no reliable round overlap or SQLite-to-JSONL time boundary")
