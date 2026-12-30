# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Rebuildable session projections for project display queries only."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future
from contextvars import copy_context
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, TypeVar

from jiuwenswarm.common import paths
from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session import session_metadata as sm
from jiuwenswarm.server.runtime.session.project_store import file_lock
from jiuwenswarm.server.runtime.session.session_info import session_pin_order

logger = logging.getLogger(__name__)
_T = TypeVar("_T")
_SCHEMA = 1
_SHARDS = 32
_FIELDS = (
    "project_id", "project_dir", "work_mode", "channel_id", "client_app", "pinned", "pin_order",
    "cron_id", "created_at", "last_message_at", "last_user_message_at",
)


class _Snapshot(NamedTuple):
    shards: list[dict]
    manifest: dict


_guard = threading.Lock()
_building: set[Path] = set()
_reads: dict[Path, Future[_Snapshot | None]] = {}
# A local batch of 100 dirty sessions took ~320 ms on Windows. Bound
# followers without making each launch its own fallback during that batch.
_JOIN_TIMEOUT_SECONDS = 0.5
_checked: dict[Path, tuple[float, int]] = {}
_retry_after: dict[Path, float] = {}


def mark_dirty(sid: str) -> None:
    """Called before source replacement under the session lock, never take the index lock here."""
    root = None
    try:
        root = paths.get_agent_sessions_index_dir()
        lc.atomic_json(root / "dirty" / lc.validate_id(sid), {"token": uuid.uuid4().hex})
    except Exception:
        logger.warning("Could not record project index change", exc_info=True)
        if root is None:
            return
        try:
            with _guard:
                _checked.pop(root, None)
            (root / "meta.json").unlink(missing_ok=True)
        except Exception:
            logger.warning("Could not invalidate project index", exc_info=True)


def _bucket(sid: str) -> int:
    return hashlib.sha256(sid.encode()).digest()[0] % _SHARDS


def _stamp(path: Path) -> list[int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return [st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino]


def _source(sid: str, previous: dict | None = None) -> dict | None:
    active, archived = lc.session_paths(sid)
    if archived.exists() or not active.is_dir() or sm.is_non_listable_session_id(sid):
        return None
    try:
        metadata_stamp = _stamp(active / "metadata.json")
    except OSError:
        # A stat failure is not proof of absence. Let the metadata reader decide.
        metadata_stamp = []
    stamp = [metadata_stamp, _stamp(lc.resource_path("session", sid)), _stamp(active)]
    if stamp[0] is None and (active.parent / ".prewarm" / f"{sid}.json").is_file():
        return None
    if previous is not None and not previous.get("_retry_read") and previous.get("_stamp") == stamp:
        return previous
    state = lc.state("session", sid)
    if lc.logically_deleted(state) or lc.logically_archived(state):
        return None
    raw, failed = sm.read_metadata_with_status(sid, True, lifecycle_state=state, archived=False)
    # A failed read has the same directory-time fallback as the full scan.
    # Retry it on the next reconciliation even if the stamp did not change.
    if failed:
        raw = {}
    if raw.get("ephemeral") is True:
        return None
    if not raw:
        stat = active.stat()
        raw = {"created_at": stat.st_ctime, "last_user_message_at": stat.st_ctime,
               "last_message_at": stat.st_mtime, "work_mode": sm.DEFAULT_WEB_WORK_MODE}
    result = {key: raw[key] for key in _FIELDS if key in raw}
    if failed or metadata_stamp == []:
        result["_retry_read"] = True
    if raw.get("session_id") and raw["session_id"] != sid:
        # Keep the scan's public ID separate from the physical directory key.
        result["session_id"] = raw["session_id"]
    result["_stamp"] = stamp
    return result


@lru_cache(maxsize=256)
def _load(path: Path, digest: str, stamp: tuple[int, ...]) -> dict:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Invalid projection shard")
    return json.loads(data)


def _read(root: Path) -> tuple[list[dict], dict]:
    meta = json.loads((root / "meta.json").read_bytes())
    if meta["schema"] != _SCHEMA or meta["sessions_root"] != str(paths.get_agent_sessions_dir()):
        raise ValueError("Incompatible project index")
    if not meta["backfill_done"] or len(meta["shards"]) != _SHARDS:
        raise ValueError("Incompatible project index")
    shards = []
    for number, digest in enumerate(meta["shards"]):
        path = root / f"{number:02x}.json"
        st = path.stat()
        shards.append(_load(path, digest, (st.st_mtime_ns, st.st_size, st.st_ino)))
    return shards, meta


def _publish(root: Path, shards: list[dict], meta: dict, changed: set[int]) -> None:
    # One cross-process lock covers all shard replacements and the final checksum manifest.
    # If interrupted, the previous manifest rejects any partially replaced set.
    for number in changed:
        path = root / f"{number:02x}.json"
        lc.atomic_json(path, shards[number])
        meta["shards"][number] = hashlib.sha256(path.read_bytes()).hexdigest()
    lc.atomic_json(root / "meta.json", meta)


def _build(root: Path) -> None:
    with file_lock(root / "meta.json", blocking=False):
        try:
            previous, meta = _read(root)
        except (OSError, ValueError, TypeError, KeyError):
            previous = [{} for _ in range(_SHARDS)]
            meta = {"schema": _SCHEMA, "sessions_root": str(paths.get_agent_sessions_dir()),
                    "backfill_done": True, "shards": [""] * _SHARDS}
        shards = [{} for _ in range(_SHARDS)]
        sessions = paths.get_agent_sessions_dir()
        for directory in sessions.iterdir() if sessions.is_dir() else ():
            sid = directory.name
            if not directory.is_dir() or sm.is_non_listable_session_id(sid):
                continue
            row = _source(sid, previous[_bucket(sid)].get(sid))
            if row is not None:
                shards[_bucket(sid)][sid] = row
        changed = {i for i in range(_SHARDS) if not meta["shards"][i] or shards[i] != previous[i]}
        if changed:
            _publish(root, shards, meta, changed)
        # Changes racing the scan retain their dirty tokens for the first reader.
        with _guard:
            _checked[root] = time.monotonic(), 0


def start_background_build() -> None:
    """Prepare existing roots at Front startup without blocking request admission."""
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise():
        _schedule(paths.get_agent_sessions_index_dir())
        return

    def prepare_tenants() -> None:
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        for key, _directory in paths.iter_enterprise_tenant_profile_dirs():
            try:
                with TenantContext.scoped(key):
                    # Bound startup I/O to one tenant at a time.
                    _schedule(paths.get_agent_sessions_index_dir(), inline=True)
            except Exception:
                logger.warning("Tenant index preparation failed", exc_info=True)

    threading.Thread(target=prepare_tenants, name="tenant-project-index", daemon=True).start()


def _schedule(root: Path, *, inline: bool = False) -> None:
    with _guard:
        if root in _checked or root in _building or time.monotonic() < _retry_after.get(root, 0):
            return
        _building.add(root)

    def build() -> None:
        try:
            _build(root)
            with _guard:
                _retry_after.pop(root, None)
        except BlockingIOError:
            pass
        except Exception:
            with _guard:
                _retry_after[root] = time.monotonic() + 30
            logger.warning("Project index build failed", exc_info=True)
        finally:
            with _guard:
                _building.discard(root)

    if inline:
        build()
        return
    try:
        threading.Thread(target=copy_context().run, args=(build,), name="project-index", daemon=True).start()
    except RuntimeError:
        with _guard:
            _building.discard(root)
        raise


def _refresh(
    root: Path, shards: list[dict], meta: dict, check: tuple[float, int], refresh_ids: tuple[str, ...],
) -> None:
    dirty = root / "dirty"
    pending = {}
    if dirty.exists():
        pending = {lc.validate_id(p.name): p for p in dirty.iterdir() if not p.name.startswith(".")}
    changed = set()
    tokens = {}
    now = time.monotonic()
    last, bucket = check
    if now - last >= 10:
        # Revisit even existing IDs to catch in-place writes from older clients.
        previous = shards[bucket]
        shards[bucket] = {}
        sessions = paths.get_agent_sessions_dir()
        for directory in sessions.iterdir() if sessions.is_dir() else ():
            sid = directory.name
            if _bucket(sid) != bucket or sm.is_non_listable_session_id(sid) or not directory.is_dir():
                continue
            row = _source(sid, previous.get(sid))
            if row is not None:
                shards[bucket][sid] = row
        if previous != shards[bucket]:
            changed.add(bucket)
    # Unclaimed workspaces can disappear without a lifecycle event. Recheck
    # only metadata-less entries, preserving genuine legacy directories.
    sessions = paths.get_agent_sessions_dir()
    for number, shard in enumerate(shards):
        for sid, raw in shard.items():
            if raw["_stamp"][0] is not None or sid in pending:
                continue
            if (sessions / sid).is_dir() and not (sessions / ".prewarm" / f"{sid}.json").is_file():
                continue
            if shards[number] is shard:
                shards[number] = shard.copy()
                changed.add(number)
            del shards[number][sid]
    for sid in pending.keys() | set(refresh_ids):
        with lc.resource_lock("session", sid, blocking=False):
            if sid in pending:
                tokens[sid] = pending[sid].read_bytes()
            row = _source(sid)
        number = _bucket(sid)
        if number not in changed:
            shards[number] = shards[number].copy()
            changed.add(number)
        if row is None:
            shards[number].pop(sid, None)
        else:
            shards[number][sid] = row
    if changed:
        _publish(root, shards, meta, changed)
    if now - last >= 10:
        with _guard:
            _checked[root] = now, (bucket + 1) % _SHARDS
    for sid, token in tokens.items():
        with lc.resource_lock("session", sid, blocking=False):
            if pending[sid].read_bytes() == token:
                pending[sid].unlink()


def _snapshot(
    root: Path, *, schedule: bool = True, refresh_ids: tuple[str, ...] = (),
) -> _Snapshot | None:
    with _guard:
        check = _checked.get(root)
    if check is None:
        if schedule:
            _schedule(root)
        return None
    # A writer may still own the session after publishing its dirty token.
    # Retry only that race, never sleep under the manifest lock or wait to acquire it.
    for delay in (0, 0.005, 0.010):
        if delay:
            time.sleep(delay)
        with file_lock(root / "meta.json", blocking=False):
            try:
                shards, meta = _read(root)
                if not paths.get_agent_sessions_dir().is_dir() and any(shards):
                    raise ValueError("Missing sessions directory")
            except BlockingIOError:
                raise
            except (OSError, ValueError, KeyError, TypeError):
                # Only an unusable on-disk snapshot needs a new startup check.
                with _guard:
                    _checked.pop(root, None)
                raise
            try:
                _refresh(root, shards, meta, check, refresh_ids)
            except BlockingIOError:
                continue
            return _Snapshot(shards, meta)
    return None


def snapshot_shards() -> list[dict] | None:
    """Return session-index shards without waiting on the manifest lock.

    A missing in-process snapshot is rebuilt on this thread. If the lock is
    busy, the last published shards are read from disk.
    """
    root = paths.get_agent_sessions_index_dir()
    try:
        snapshot = _snapshot(root, schedule=False)
        if snapshot is not None:
            return snapshot.shards
        disk = _disk_shards(root)
        if disk is not None:
            with _guard:
                _checked.setdefault(root, (time.monotonic(), 0))
            refreshed = _snapshot(root, schedule=False)
            return refreshed.shards if refreshed is not None else disk
        for _attempt in range(3):
            _schedule(root, inline=True)
            snapshot = _snapshot(root, schedule=False)
            if snapshot is not None:
                return snapshot.shards
            disk = _disk_shards(root)
            if disk is not None:
                return disk
            time.sleep(0.01)
        return None
    except Exception:
        return _disk_shards(root)


def _disk_shards(root: Path) -> list[dict] | None:
    """Read published shards from disk without taking the manifest lock."""
    try:
        shards, _meta = _read(root)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return shards


def pin_candidates(sessions: Path) -> list[str] | None:
    """Return IDs to verify under the pin lock, or None for the full scan."""
    try:
        if sessions != paths.get_agent_sessions_dir():
            return None
        snapshot = _snapshot(paths.get_agent_sessions_index_dir(), schedule=False)
        if snapshot is None:
            return None
        orders = {}
        for shard in snapshot.shards:
            for sid, raw in shard.items():
                if raw.get("pinned") or raw.get("_retry_read"):
                    orders[lc.validate_id(sid)] = int(raw.get("pin_order") or 0)
        if len(set(orders.values())) != len(orders):
            # The original stable sort breaks ties in directory order.
            return [path.name for path in sessions.iterdir() if path.name in orders]
        return list(orders)
    except BlockingIOError:
        return None
    except Exception:
        logger.warning("Project index unavailable for pin ordering, scanning", exc_info=True)
        return None


def _still_current(root: Path, snapshot: _Snapshot) -> bool:
    # Check tokens first. A concurrent consumer removes them only after it
    # publishes the new manifest, so a consumed write is visible in the second check.
    dirty = root / "dirty"
    if dirty.exists() and any(not path.name.startswith(".") for path in dirty.iterdir()):
        return False
    return json.loads((root / "meta.json").read_bytes()) == snapshot.manifest


def _shared_snapshot(root: Path) -> _Snapshot | None:
    """Coalesce overlapping display reads only. Pin writes and retries need fresh data."""
    with _guard:
        pending = _reads.get(root)
        owner = pending is None
        if owner:
            pending = Future()
            _reads[root] = pending
    if not owner:
        try:
            snapshot = pending.result(timeout=_JOIN_TIMEOUT_SECONDS)
        except TimeoutError:
            return None
        if snapshot is not None and not _still_current(root, snapshot):
            return _snapshot(root)
        return snapshot
    try:
        snapshot = _snapshot(root)
        pending.set_result(snapshot)
        return snapshot
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _guard:
            _reads.pop(root, None)


def _rows(root: Path, refresh_ids: tuple[str, ...] = ()) -> list[dict] | None:
    snapshot = _snapshot(root, refresh_ids=refresh_ids) if refresh_ids else _shared_snapshot(root)
    if snapshot is None:
        return None
    lookup, modes = sm.build_project_lookup()
    sessions = paths.get_agent_sessions_dir()
    rows = []
    for shard in snapshot.shards:
        for sid, raw in shard.items():
            row = raw.copy()
            row.pop("_stamp", None)
            row.pop("_retry_read", None)
            if "session_id" in row:
                row["_source_id"] = sid
            else:
                row["session_id"] = sid
            if (
                str(row.get("project_id") or "").strip()
                and sm.has_valid_work_mode(row.get("work_mode"))
                and "last_user_message_at" in row
            ):
                row["work_mode"] = row["work_mode"].strip().lower()
                row.setdefault("project_dir", "")
                row.setdefault("pinned", False)
                row.setdefault("pin_order", 0)
                row.setdefault("cron_id", "")
            else:
                sm.apply_metadata_defaults_with_inference(
                    sid, row, session_dir=sessions / sid, dir_to_projects=lookup,
                    id_to_work_mode=modes, enable_writeback=False, projection_only=True,
                )
            rows.append(row)
    return rows


class _StalePage(Exception):
    """A page raced source changes while the underlying index remains usable."""

    def __init__(self, ids: tuple[str, ...]) -> None:
        super().__init__("Stale project page")
        self.ids = ids


def hydrate(rows: list[dict], *, pinned: bool = False) -> list[dict]:
    """Reject the entire indexed answer if page membership or sorting changed."""
    if not rows:
        return []
    ids = [lc.validate_id(row.get("_source_id", row["session_id"])) for row in rows]
    details = sm.collect_sessions_metadata_by_ids(ids, enable_writeback=False)
    if len(details) != len(rows):
        raise _StalePage(tuple(ids))
    stale = tuple(
        sid for sid, row, detail in zip(ids, rows, details)
        if any(row.get(key) != detail.get(key) for key in (*_FIELDS, "session_id"))
    )
    if stale:
        raise _StalePage(stale)
    if pinned:
        # Stable pin_order ties used to follow filesystem enumeration order.
        orders = [session_pin_order(row) for row in details]
        if len(set(orders)) != len(orders):
            order = {path.name: i for i, path in enumerate(paths.get_agent_sessions_dir().iterdir())}
            pairs = sorted(zip(ids, details), key=lambda pair: (session_pin_order(pair[1]), order[pair[0]]))
            details = [detail for _, detail in pairs]
    return details


def query(scan: Callable[[], list[dict]], render: Callable[[list[dict], bool], _T]) -> _T:
    """Serve indexed results whenever available, otherwise use the original scan."""
    try:
        root = paths.get_agent_sessions_index_dir()
        rows = _rows(root)
        if rows is not None:
            try:
                return render(rows, True)
            except _StalePage as stale:
                rows = _rows(root, stale.ids)
                if rows is not None:
                    return render(rows, True)
    except (BlockingIOError, _StalePage):
        pass
    except Exception:
        logger.warning("Project index unavailable, scanning", exc_info=True)
    return render(scan(), False)
