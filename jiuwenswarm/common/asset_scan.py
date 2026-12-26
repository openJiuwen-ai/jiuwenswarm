# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Monitor-mode asset scan ledger and reconciler.

Phase 1 intentionally covers only the asset kinds that the SkillHub machine
scanner knows how to scan today: ``skill`` / ``swarmskill`` (REST ``/scans``)
and ``agent-mcp`` packages (REST ``/package-scans``).  The ledger stores one
record per ``(asset_kind, root_id, asset_id)`` and is independent from the
user's enabled/installed state.  It never blocks installation, loading,
connection or publishing.

Important invariants:

* The first reconciliation of a root records existing content as
  ``untracked`` baseline only; it does not scan stock assets.
* A scan is scheduled only for a new asset or changed normalized content hash.
* ``normalized_content_hash`` is independent of the skillscan service's
  ``dir_hash`` (the service may pick a nested declaration root).
* ``passed`` is fail-closed: no-LLM warnings, unknown/missing risk, a clean
  ``overall_risk_level == "none"`` response, limits, failures and unavailable
  scanners are never recorded as passed.
* Scans receive an immutable ZIP snapshot so cleanup of the source directory
  cannot race with the upload/scan.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import io
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HASH_VERSION = "sha256-tree-v1"
SCHEMA_VERSION = 1
DEFAULT_MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_MEMBERS = 20_000
DEFAULT_SCAN_INTERVAL_SECONDS = 300.0
DEFAULT_POLL_INTERVAL_SECONDS = 0.5
DEFAULT_SCAN_TIMEOUT_SECONDS = 300.0
DEFAULT_RETRY_BASE_SECONDS = 5.0
DEFAULT_RETRY_MAX_SECONDS = 300.0
DEFAULT_RETRY_MAX_ATTEMPTS = 5
DEFAULT_MAX_INFLIGHT_SCANS = 16
DEFAULT_UNAVAILABLE_RETRY_BASE_SECONDS = 60.0
DEFAULT_PUBLISH_PENDING_TIMEOUT_SECONDS = 60.0
DEFAULT_PUBLISH_ARTIFACT_TTL_SECONDS = 86400.0
DEFAULT_PUBLISH_ARTIFACT_MAX_BYTES = 512 * 1024 * 1024
DEFAULT_PUBLISH_PLACEHOLDER_TIMEOUT_SECONDS = 30.0
DEFAULT_HASH_PROBE_SECONDS = 300.0
PUBLISH_BEGIN_OK = "ok"
PUBLISH_BEGIN_TIMEOUT = "timeout"
PUBLISH_BEGIN_IO_ERROR = "io_error"
PUBLISH_BEGIN_SUPERSEDED = "superseded"
PUBLISH_BEGIN_STALE = "stale"
# Bounded in-memory deferred publish retries while the ledger lock is busy.
DEFAULT_PUBLISH_DEFERRED_MAX_ATTEMPTS = 60
DEFAULT_PUBLISH_DEFERRED_MAX_ENTRIES = 128
DEFAULT_PUBLISH_DEFERRED_MAX_BYTES = 256 * 1024 * 1024
DEFAULT_PUBLISH_DEFERRED_BACKOFF_MAX_SECONDS = 2.0
DEFAULT_PUBLISH_ABANDONED_OVERLAY_TTL_SECONDS = 3600.0
PUBLISH_ROOT_ID = "publish"

ASSET_KIND_SKILL = "skill"
ASSET_KIND_SWARMSKILL = "swarmskill"
ASSET_KIND_AGENT_MCP = "agent-mcp"
SUPPORTED_ASSET_KINDS = frozenset({ASSET_KIND_SKILL, ASSET_KIND_SWARMSKILL, ASSET_KIND_AGENT_MCP})

SCAN_STATUSES = frozenset(
    {
        "pending",
        "passed",
        "generic_observed",
        "finding_present",
        "degraded",
        "failed",
        "unavailable",
        "untracked",
        "needs_review",
    }
)

PROFILE_SKILL_V1 = "skill_v1"
PROFILE_PACKAGE_GENERIC_V1 = "package_generic_v1"
PROFILE_TYPED = "typed"

_EXCLUDED_DIR_NAMES = frozenset(
    {
        ".archive",
        "__pycache__",
        ".git",
        ".skills.tmp",
        ".skills.bak",
        "staging",
        ".staging",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "node_modules",
    }
)
_EXCLUDED_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})
_EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo"})

_RISK_ORDER = ("none", "info", "low", "medium", "high", "critical", "unknown")
_RISK_SEVERITY = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 1, "none": 0}
_NO_LLM_RE = re.compile(r"no\s+llm\s+client(?:\s+configured)?", re.IGNORECASE)
_NESTED_DEP_DIR_NAMES = frozenset({"node_modules", ".venv", ".git", "staging", ".staging"})
_RETRYABLE_STATUSES = frozenset({"failed", "unavailable", "degraded"})
_FINDING_SEVERITIES = frozenset({"low", "medium", "high", "critical"})


# ── Errors ──────────────────────────────────────────────────────────────────


class ScanLimitError(RuntimeError):
    """The archive exceeds the upload limits accepted by the scanner."""


class SymlinkRejectedError(ValueError):
    """A symlink was found in a scan target."""


# ── Small helpers ───────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


_PUBLISH_SEQ_LOCK = threading.Lock()
_PUBLISH_SEQ_LAST = 0


def _next_publish_seq() -> int:
    """Strictly increasing publish request sequence (wall ns + local tie-break)."""

    global _PUBLISH_SEQ_LAST
    with _PUBLISH_SEQ_LOCK:
        candidate = time.time_ns()
        if candidate <= _PUBLISH_SEQ_LAST:
            candidate = _PUBLISH_SEQ_LAST + 1
        _PUBLISH_SEQ_LAST = candidate
        return candidate


def _is_excluded_rel(parts: tuple[str, ...]) -> bool:
    # Only asset-root metadata directories are pruned.  Nested directories such
    # as scripts/node_modules, scripts/.venv or nested staging trees are part
    # of the asset content: they are hashed, snapshotted and uploaded.
    if len(parts) == 1 and parts[0] in _EXCLUDED_DIR_NAMES:
        return True
    if len(parts) > 1 and parts[0] in _EXCLUDED_DIR_NAMES:
        return True
    if parts[-1] in _EXCLUDED_FILE_NAMES:
        return True
    return os.path.splitext(parts[-1])[1].lower() in _EXCLUDED_SUFFIXES


def _iter_tree_files(root: Path) -> list[tuple[tuple[str, ...], Path]]:
    """Return regular files in sorted relative-path order, rejecting symlinks."""

    root = Path(root)
    if root.is_symlink():
        raise SymlinkRejectedError(str(root))
    if not root.is_dir():
        raise FileNotFoundError(str(root))
    files: list[tuple[tuple[str, ...], Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        base = Path(dirpath)
        kept_dirs: list[str] = []
        at_root = base == root
        for name in sorted(dirnames):
            full = base / name
            if full.is_symlink():
                raise SymlinkRejectedError(str(full))
            if at_root and name in _EXCLUDED_DIR_NAMES:
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            full = base / name
            if full.is_symlink():
                raise SymlinkRejectedError(str(full))
            rel = full.relative_to(root).parts
            if _is_excluded_rel(rel):
                continue
            if not full.is_file():
                continue
            files.append((rel, full))
    files.sort(key=lambda item: "/".join(item[0]))
    return files


# ── Hashing / snapshots / archive building ──────────────────────────────────


def compute_normalized_hash(root: Path) -> str:
    """SHA-256 over relative POSIX path + type + bytes (``sha256-tree-v1``)."""

    digest = hashlib.sha256()
    for rel_parts, full in _iter_tree_files(root):
        rel = "/".join(rel_parts)
        digest.update(b"F\0")
        digest.update(rel.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
        with full.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def compute_zip_normalized_hash(
    archive_bytes: bytes,
    *,
    max_members: int = DEFAULT_MAX_MEMBERS,
    max_total_bytes: int | None = None,
) -> str:
    """Normalized content hash over a ZIP artifact (actual uploaded bytes)."""

    entries: list[tuple[str, bytes]] = []
    members = 0
    total = 0
    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_members:
            raise ScanLimitError("too_many_members")
        for info in infos:
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise SymlinkRejectedError(info.filename)
            raw = info.filename.replace("\\", "/")
            while raw.startswith("./"):
                raw = raw[2:]
            parts = tuple(part for part in raw.split("/") if part not in {"", "."})
            if not parts or any(part == ".." for part in parts):
                raise ValueError(f"unsafe archive member: {info.filename!r}")
            if _is_excluded_rel(parts):
                continue
            members += 1
            if members > max_members:
                raise ScanLimitError("too_many_members")
            data = zf.read(info)
            total += len(data)
            if max_total_bytes is not None and total > max_total_bytes:
                raise ScanLimitError("archive_too_large")
            entries.append(("/".join(parts), data))
    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for rel, data in entries:
        digest.update(b"F\0")
        digest.update(rel.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest()


def create_snapshot(source_dir: Path, snapshot_root: Path) -> Path:
    """Copy a scan target into a private snapshot directory safely."""

    snapshot_root.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="snap-", dir=snapshot_root))
    try:
        for rel_parts, full in _iter_tree_files(source_dir):
            target = dest.joinpath(*rel_parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(full, target)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest


def build_scan_zip_from_dir(
    root_dir: Path,
    *,
    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
    max_members: int = DEFAULT_MAX_MEMBERS,
) -> bytes:
    """Build the ZIP uploaded for a snapshot, enforcing scanner upload limits."""

    files = _iter_tree_files(root_dir)
    has_nested_deps = any(
        any(part in _NESTED_DEP_DIR_NAMES for part in rel[:-1]) for rel, _full in files
    )
    if len(files) > max_members:
        raise ScanLimitError(
            "nested_dependency_too_many_members" if has_nested_deps else "too_many_members"
        )
    total_uncompressed = sum(full.stat().st_size for _rel, full in files)
    if total_uncompressed > max_archive_bytes:
        raise ScanLimitError(
            "nested_dependency_archive_too_large" if has_nested_deps else "archive_too_large"
        )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel_parts, full in files:
            info = zipfile.ZipInfo("/".join(rel_parts))
            info.compress_type = zipfile.ZIP_DEFLATED
            with full.open("rb") as handle:
                zf.writestr(info, handle.read())
    data = buffer.getvalue()
    if not data or len(data) > max_archive_bytes:
        raise ScanLimitError(
            "nested_dependency_archive_too_large" if has_nested_deps else "archive_too_large"
        )
    return data


# ── Ledger ──────────────────────────────────────────────────────────────────


_LOCK_FALLBACK = threading.RLock()


class _FileLock:
    def __init__(self, path: Path, thread_lock: threading.RLock, timeout: float = 30.0):
        self._path = path
        self._thread_lock = thread_lock
        self._timeout = timeout
        self._handle = None
        self._portalocker = None
        self._flock = None

    def __enter__(self):
        timeout = max(0.001, float(self._timeout))
        if not self._thread_lock.acquire(timeout=timeout):
            raise TimeoutError("asset scan ledger lock timeout")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = self._path.open("a+", encoding="utf-8")
            try:
                import fcntl

                deadline = time.monotonic() + timeout
                while True:
                    try:
                        fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self._flock = fcntl
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("asset scan ledger file lock timeout")
                        time.sleep(0.02)
            except ImportError:
                try:
                    import portalocker  # type: ignore[import-not-found]

                    lock_deadline = time.monotonic() + timeout
                    while True:
                        try:
                            portalocker.lock(
                                self._handle,
                                portalocker.LOCK_EX | portalocker.LOCK_NB,
                            )
                            self._portalocker = portalocker
                            break
                        except portalocker.exceptions.LockException:
                            if time.monotonic() >= lock_deadline:
                                raise TimeoutError("asset scan ledger file lock timeout")
                            time.sleep(0.02)
                except ImportError:
                    logger.warning(
                        "[asset-scan] cross-process file lock unavailable; "
                        "degrading to in-process lock only"
                    )
        except BaseException:
            if self._handle is not None:
                try:
                    self._handle.close()
                except Exception:  # noqa: BLE001
                    pass
                self._handle = None
            self._thread_lock.release()
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._handle is not None:
                try:
                    if self._portalocker is not None:
                        try:
                            self._portalocker.unlock(self._handle)
                        except Exception:  # noqa: BLE001
                            pass
                    elif self._flock is not None:
                        self._flock.flock(self._handle.fileno(), self._flock.LOCK_UN)
                except Exception:  # noqa: BLE001
                    pass
                self._handle.close()
        finally:
            self._thread_lock.release()
        return False


class ScanLedger:
    """Persistent JSON ledger guarded by a thread lock + portalocker file lock.

    Reads are served from an in-process cache validated by the ledger file's
    ``(mtime_ns, size)`` signature.  Reconcile batches all record/root updates
    into one locked read-modify-write transaction (``update_batch``) so a
    reconcile over N assets performs a single JSON write instead of O(N)
    whole-file rewrites.
    """

    def __init__(self, directory: Path | None = None):
        self._explicit_dir = Path(directory) if directory is not None else None
        # Writers are serialized by _write_lock (held across file lock + JSON
        # write); readers only take the short _cache_lock and read immutable
        # cached snapshots, so API reads on the event loop don't block on a
        # worker-thread ledger write.
        self._write_lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._cache_data: dict[str, Any] | None = None
        self._cache_sig: tuple[int, int, int] | None = None
        self._cache_exists = False

    @property
    def directory(self) -> Path:
        if self._explicit_dir is not None:
            return self._explicit_dir
        raw = os.getenv("JIUWENSWARM_ASSET_SCAN_DIR", "").strip()
        if raw:
            return Path(raw).expanduser()
        from jiuwenswarm.common.paths import get_user_workspace_dir

        return get_user_workspace_dir() / "asset_scan"

    @property
    def path(self) -> Path:
        return self.directory / "ledger.json"

    @property
    def lock_path(self) -> Path:
        return self.directory / "ledger.lock"

    @property
    def snapshot_root(self) -> Path:
        return self.directory / "snapshots"

    def _empty(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "roots": {}, "records": {}, "events": []}

    def _file_signature(self) -> tuple[bool, tuple[int, int, int] | None]:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return False, None
        except OSError:
            return False, None
        return True, (st.st_ino, st.st_mtime_ns, st.st_size)

    def _read_disk(self) -> dict[str, Any]:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                data.setdefault("roots", {})
                data.setdefault("records", {})
                data.setdefault("events", [])
                return data
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            logger.warning("[asset-scan] ledger unreadable; starting from empty view", exc_info=True)
        return self._empty()

    def _load_raw_locked(self) -> dict[str, Any]:
        with self._cache_lock:
            exists, sig = self._file_signature()
            if self._cache_data is not None and self._cache_exists == exists and self._cache_sig == sig:
                return self._cache_data
        data = self._read_disk()
        with self._cache_lock:
            self._cache_data = data
            self._cache_sig = sig
            self._cache_exists = exists
        return data

    def _load_raw(self) -> dict[str, Any]:
        return self._load_raw_locked()

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self._load_raw_locked())

    def _write_locked(self, data: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".ledger-", suffix=".json", dir=self.directory)
        try:
            os.fchmod(tmp_fd, 0o600)
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, sort_keys=True, indent=2)
            os.replace(tmp_name, self.path)
        finally:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass

    def _mutate(self, mutator: Callable[[dict[str, Any]], Any], *, timeout: float = 30.0) -> Any:
        with _FileLock(self.lock_path, self._write_lock, timeout=timeout):
            with self._cache_lock:
                self._cache_data = None
                self._cache_sig = None
                self._cache_exists = False
            data = copy.deepcopy(self._load_raw_locked())
            result = mutator(data)
            self._write_locked(data)
            # Invalidate rather than re-stat: a concurrent writer could produce
            # the same (mtime_ns, size) signature right after our replace.
            with self._cache_lock:
                self._cache_data = None
                self._cache_sig = None
                self._cache_exists = False
            return result

    @staticmethod
    def _key(asset_kind: str, root_id: str, asset_id: str) -> str:
        return f"{asset_kind}|{root_id}|{asset_id}"

    def get_record(self, asset_kind: str, root_id: str, asset_id: str) -> dict[str, Any] | None:
        raw = self._load_raw().get("records", {}).get(self._key(asset_kind, root_id, asset_id))
        return copy.deepcopy(raw) if isinstance(raw, dict) else None

    @staticmethod
    def _publish_name_matches(raw_name: str, rec: Mapping[str, Any]) -> bool:
        asset_id = str(rec.get("asset_id") or "")
        return asset_id == raw_name or asset_id.startswith(raw_name + "@")

    @staticmethod
    def _publish_order_key(rec: Mapping[str, Any]) -> tuple[float, int]:
        try:
            requested_ts = float(rec.get("publish_requested_at_ts") or 0.0)
        except (TypeError, ValueError):
            requested_ts = 0.0
        try:
            request_seq = int(rec.get("publish_request_seq") or 0)
        except (TypeError, ValueError):
            request_seq = 0
        return (requested_ts, request_seq)

    @classmethod
    def _publish_sort_key(cls, rec: Mapping[str, Any]) -> tuple[float, int, str]:
        requested_ts, request_seq = cls._publish_order_key(rec)
        return (requested_ts, request_seq, str(rec.get("updated_at") or ""))

    def find_publish_record(self, asset_kind: str, name: str) -> dict[str, Any] | None:
        """Find the newest non-superseded publish-root record for an asset name.

        Ordering is by the immutable ``publish_requested_at_ts`` plus the
        monotonic ``publish_request_seq`` tie-breaker (falling back to
        ``updated_at``) so self-heal/retry updates to an old version never
        outrank a newer publish.  Publish ids are ``name@version`` or
        ``name@version:sha12``; matching requires the exact name or ``name@``
        boundary so ``foo`` never matches ``foobar@1``.
        """

        raw_name = str(name or "")
        if not raw_name:
            return None
        data = self._load_raw()
        records = data.get("records", {})
        matches: list[dict[str, Any]] = []
        for rec in records.values():
            if not isinstance(rec, dict):
                continue
            if rec.get("asset_kind") != asset_kind or rec.get("root_id") != PUBLISH_ROOT_ID:
                continue
            if rec.get("superseded"):
                continue
            if not self._publish_name_matches(raw_name, rec):
                continue
            matches.append(rec)
        if not matches:
            return None
        matches.sort(key=self._publish_sort_key, reverse=True)
        return copy.deepcopy(matches[0])

    def begin_publish_record(
        self,
        asset_kind: str,
        root_id: str,
        asset_id: str,
        name: str,
        token: str,
        requested_ts: float,
        fields: Mapping[str, Any],
        *,
        request_id: str = "",
        request_seq: int = 0,
        timeout: float = 30.0,
    ) -> str:
        """Atomically write a publish record and supersede older same-name versions.

        Returns one of ``ok`` / ``timeout`` / ``superseded`` / ``stale``:

        * ``timeout``: ledger lock was busy within ``timeout`` (caller must keep
          overlay visible and retry instead of dropping the publish scan).
        * ``superseded``: same record key was already superseded by another
          request and this task is a stale retry of the old request.
        * ``stale``: a newer same-name publish already exists (out-of-order old
          task) and must not resurrect or overwrite it.
        * ``ok``: record written (and older same-name records marked
          superseded by this request id).
        """

        request_id = str(request_id or "").strip() or uuid.uuid4().hex
        try:
            request_seq_int = int(request_seq or 0)
        except (TypeError, ValueError):
            request_seq_int = 0
        new_order = (float(requested_ts or 0.0), request_seq_int)
        key = self._key(asset_kind, root_id, asset_id)

        def _apply(data: dict[str, Any]) -> str:
            records = data.setdefault("records", {})
            existing = records.get(key) if isinstance(records.get(key), dict) else None
            if existing is not None:
                existing_order = self._publish_order_key(existing)
                existing_request = str(existing.get("publish_request_id") or "")
                if existing.get("superseded") and str(existing.get("superseded_by") or "") != request_id:
                    # Same/older retry of a superseded record cannot resurrect it;
                    # a newer request for this same asset_id (rollback re-publish)
                    # is still allowed and is checked against newer siblings below.
                    if new_order <= existing_order:
                        return PUBLISH_BEGIN_SUPERSEDED
                elif existing_request != request_id and existing_order > new_order:
                    return PUBLISH_BEGIN_STALE
            now = _now_iso()
            raw_name = str(name or "")
            siblings: list[tuple[str, dict[str, Any]]] = []
            newer: dict[str, Any] | None = None
            newer_order: tuple[float, int] | None = None
            for other_key, other in list(records.items()):
                if other_key == key or not isinstance(other, dict):
                    continue
                if other.get("asset_kind") != asset_kind or other.get("root_id") != PUBLISH_ROOT_ID:
                    continue
                if not raw_name or not self._publish_name_matches(raw_name, other):
                    continue
                other_order = self._publish_order_key(other)
                if other_order > new_order:
                    if newer_order is None or other_order > newer_order:
                        newer = other
                        newer_order = other_order
                    continue
                siblings.append((other_key, other))
            if newer is not None:
                # Out-of-order stale request: never resurrect/overwrite the
                # newer record, but leave a superseded tombstone when this key
                # has no record yet so the old request is not invisible.
                if existing is None:
                    records[key] = {
                        **dict(fields),
                        "asset_kind": asset_kind,
                        "root_id": root_id,
                        "asset_id": asset_id,
                        "source_artifact_sha256": token,
                        "publish_requested_at_ts": float(requested_ts or 0.0),
                        "publish_request_seq": request_seq_int,
                        "publish_request_id": request_id,
                        "status": "failed",
                        "scan_reason": "publish_superseded_by_newer_request",
                        "superseded": True,
                        "superseded_by": str(newer.get("publish_request_id") or ""),
                        "superseded_at": _now_iso(),
                        "updated_at": _now_iso(),
                    }
                    records[key].setdefault("created_at", _now_iso())
                return PUBLISH_BEGIN_STALE
            for other_key, other in siblings:
                if other.get("superseded") and other.get("superseded_by") == request_id:
                    continue
                records[other_key] = {
                    **other,
                    "superseded": True,
                    "superseded_by": request_id,
                    "superseded_at": now,
                }
            record = {
                **(existing or {}),
                **dict(fields),
                "asset_kind": asset_kind,
                "root_id": root_id,
                "asset_id": asset_id,
                "source_artifact_sha256": token,
                "publish_requested_at_ts": float(requested_ts or 0.0),
                "publish_request_seq": request_seq_int,
                "publish_request_id": request_id,
                "superseded": False,
                "updated_at": now,
            }
            record.pop("superseded_by", None)
            record.pop("superseded_at", None)
            record.setdefault("created_at", now)
            records[key] = record
            return PUBLISH_BEGIN_OK

        try:
            return str(self._mutate(_apply, timeout=timeout))
        except TimeoutError:
            return PUBLISH_BEGIN_TIMEOUT
        except OSError as exc:
            logger.warning("[asset-scan] publish placeholder ledger IO error: %s", exc)
            return PUBLISH_BEGIN_IO_ERROR

    def find_record(
        self,
        asset_kind: str,
        asset_id: str,
        root_ids: Iterable[str] | None = None,
        *,
        root_id: str | None = None,
    ) -> dict[str, Any] | None:
        if root_id:
            return self.get_record(asset_kind, root_id, asset_id)
        data = self._load_raw()
        records = data.get("records", {})
        roots = list(root_ids) if root_ids is not None else None
        if roots:
            for root_id in roots:
                rec = records.get(self._key(asset_kind, root_id, asset_id))
                if isinstance(rec, dict):
                    return copy.deepcopy(rec)
        matches: list[dict[str, Any]] = []
        for key, rec in records.items():
            if not isinstance(rec, dict):
                continue
            if rec.get("asset_kind") != asset_kind or rec.get("asset_id") != asset_id:
                continue
            if roots is not None and rec.get("root_id") not in roots:
                continue
            matches.append(rec)
        if not matches:
            return None
        matches.sort(key=lambda rec: str(rec.get("updated_at") or ""), reverse=True)
        return copy.deepcopy(matches[0])

    def upsert_record(
        self, asset_kind: str, root_id: str, asset_id: str, fields: Mapping[str, Any]
    ) -> dict[str, Any]:
        key = self._key(asset_kind, root_id, asset_id)

        def _apply(data: dict[str, Any]) -> dict[str, Any]:
            records = data.setdefault("records", {})
            existing = records.get(key) if isinstance(records.get(key), dict) else {}
            now = _now_iso()
            record = {
                **existing,
                **dict(fields),
                "asset_kind": asset_kind,
                "root_id": root_id,
                "asset_id": asset_id,
                "updated_at": now,
            }
            record.setdefault("created_at", now)
            records[key] = record
            return copy.deepcopy(record)

        return self._mutate(_apply)

    def update_if_hash_matches(
        self,
        asset_kind: str,
        root_id: str,
        asset_id: str,
        expected_hash: str,
        fields: Mapping[str, Any],
    ) -> bool:
        key = self._key(asset_kind, root_id, asset_id)

        def _apply(data: dict[str, Any]) -> bool:
            records = data.setdefault("records", {})
            existing = records.get(key)
            if not isinstance(existing, dict) or existing.get("content_hash") != expected_hash:
                return False
            record = {
                **existing,
                **dict(fields),
                "asset_kind": asset_kind,
                "root_id": root_id,
                "asset_id": asset_id,
                "updated_at": _now_iso(),
            }
            records[key] = record
            return True

        return bool(self._mutate(_apply))

    def update_batch(self, mutator: Callable[[dict[str, Any]], Any]) -> Any:
        """Run one atomic read-modify-write transaction over the whole ledger."""

        return self._mutate(mutator)

    def try_upsert_record(
        self,
        asset_kind: str,
        root_id: str,
        asset_id: str,
        fields: Mapping[str, Any],
        *,
        timeout: float = 0.02,
    ) -> dict[str, Any] | None:
        """Bounded best-effort placeholder write (never blocks an API publish path)."""

        key = self._key(asset_kind, root_id, asset_id)

        def _apply(data: dict[str, Any]) -> dict[str, Any]:
            records = data.setdefault("records", {})
            existing = records.get(key) if isinstance(records.get(key), dict) else {}
            now = _now_iso()
            record = {
                **existing,
                **dict(fields),
                "asset_kind": asset_kind,
                "root_id": root_id,
                "asset_id": asset_id,
                "updated_at": now,
            }
            record.setdefault("created_at", now)
            records[key] = record
            return copy.deepcopy(record)

        try:
            return self._mutate(_apply, timeout=timeout)
        except TimeoutError:
            return None

    def update_publish_if_token(
        self,
        asset_kind: str,
        root_id: str,
        asset_id: str,
        expected_token: str,
        fields: Mapping[str, Any],
    ) -> bool:
        key = self._key(asset_kind, root_id, asset_id)

        def _apply(data: dict[str, Any]) -> bool:
            records = data.setdefault("records", {})
            existing = records.get(key)
            if not isinstance(existing, dict):
                return False
            if str(existing.get("source_artifact_sha256") or "") != expected_token:
                return False
            records[key] = {
                **existing,
                **dict(fields),
                "asset_kind": asset_kind,
                "root_id": root_id,
                "asset_id": asset_id,
                "updated_at": _now_iso(),
            }
            return True

        return bool(self._mutate(_apply))

    def root_initialized(self, root_id: str) -> bool:
        return root_id in self._load_raw().get("roots", {})

    def mark_root_initialized(self, root_id: str) -> None:
        def _apply(data: dict[str, Any]) -> None:
            data.setdefault("roots", {})[root_id] = {"initialized_at": _now_iso()}

        self._mutate(_apply)


# ── Configuration ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ScanConfig:
    requested: bool
    enabled: bool
    effective: str
    skillscan_url: str = ""
    skillscan_token: str = ""
    interval_seconds: float = DEFAULT_SCAN_INTERVAL_SECONDS
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS
    timeout_seconds: float = DEFAULT_SCAN_TIMEOUT_SECONDS
    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES
    max_members: int = DEFAULT_MAX_MEMBERS
    retry_base_seconds: float = DEFAULT_RETRY_BASE_SECONDS
    retry_max_seconds: float = DEFAULT_RETRY_MAX_SECONDS
    retry_max_attempts: int = DEFAULT_RETRY_MAX_ATTEMPTS
    max_inflight_scans: int = DEFAULT_MAX_INFLIGHT_SCANS
    retry_unavailable_base_seconds: float = DEFAULT_UNAVAILABLE_RETRY_BASE_SECONDS
    publish_pending_timeout_seconds: float = DEFAULT_PUBLISH_PENDING_TIMEOUT_SECONDS
    publish_artifact_ttl_seconds: float = DEFAULT_PUBLISH_ARTIFACT_TTL_SECONDS
    publish_artifact_max_bytes: int = DEFAULT_PUBLISH_ARTIFACT_MAX_BYTES
    publish_placeholder_timeout_seconds: float = DEFAULT_PUBLISH_PLACEHOLDER_TIMEOUT_SECONDS
    hash_probe_seconds: float = DEFAULT_HASH_PROBE_SECONDS


def _read_asset_scan_section() -> dict[str, Any]:
    try:
        from jiuwenswarm.common.config import get_config_raw

        raw = get_config_raw()
    except Exception:  # noqa: BLE001 - config is optional for standalone callers/tests
        return {}
    if not isinstance(raw, dict):
        return {}
    section = raw.get("asset_scan")
    if isinstance(section, dict):
        return section
    # config.yaml may nest feature switches under ``features``.
    features = raw.get("features")
    if isinstance(features, dict) and isinstance(features.get("asset_scan"), dict):
        return features["asset_scan"]
    return {}


def _env_float(name: str, default: float, minimum: float = 0.01) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _section_or_env_float(section: Mapping[str, Any], key: str, env: str, default: float) -> float:
    raw = section.get(key)
    if raw is not None and not os.getenv(env, "").strip():
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = default
        if value >= 0.01:
            return value
    return _env_float(env, default)


def _section_or_env_int(
    section: Mapping[str, Any], key: str, env: str, default: int, minimum: int = 1
) -> int:
    raw = section.get(key)
    if raw is not None and not os.getenv(env, "").strip():
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
        if value >= minimum:
            return value
    return _env_int(env, default, minimum)


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def resolve_scan_config() -> ScanConfig:
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    section = _read_asset_scan_section()
    mode = str(os.getenv("JIUWENSWARM_ASSET_SCAN_MODE", "") or section.get("mode") or "").strip().lower()
    agentos = bool(is_agentos_runtime())
    if mode in {"off", "disabled", "0", "false", "none"}:
        requested = False
    elif mode in {"monitor", "on", "true", "1", "enabled"}:
        requested = True
    else:
        requested = agentos
    enabled = bool(requested and agentos)
    effective = "monitor" if enabled else "off"
    url = str(
        os.getenv("JIUWENSWARM_SKILLSCAN_URL", "")
        or os.getenv("SKILLSCAN_URL", "")
        or section.get("skillscan_url", "")
    ).strip()
    token = str(
        os.getenv("JIUWENSWARM_SKILLSCAN_TOKEN", "")
        or os.getenv("SKILLSCAN_TOKEN", "")
        or section.get("skillscan_token", "")
    ).strip()
    max_bytes = section.get("max_archive_bytes")
    try:
        max_bytes_int = int(max_bytes) if max_bytes else DEFAULT_MAX_ARCHIVE_BYTES
    except (TypeError, ValueError):
        max_bytes_int = DEFAULT_MAX_ARCHIVE_BYTES
    max_members = section.get("max_members")
    try:
        max_members_int = int(max_members) if max_members else DEFAULT_MAX_MEMBERS
    except (TypeError, ValueError):
        max_members_int = DEFAULT_MAX_MEMBERS
    return ScanConfig(
        requested=requested,
        enabled=enabled,
        effective=effective,
        skillscan_url=url,
        skillscan_token=token,
        interval_seconds=_env_float("JIUWENSWARM_ASSET_SCAN_INTERVAL_SECONDS", DEFAULT_SCAN_INTERVAL_SECONDS, 0.05),
        poll_interval_seconds=_env_float("JIUWENSWARM_ASSET_SCAN_POLL_INTERVAL", DEFAULT_POLL_INTERVAL_SECONDS),
        timeout_seconds=_env_float("JIUWENSWARM_ASSET_SCAN_TIMEOUT", DEFAULT_SCAN_TIMEOUT_SECONDS, 0.1),
        max_archive_bytes=max(1, max_bytes_int),
        max_members=max(1, max_members_int),
        retry_base_seconds=_env_float("JIUWENSWARM_ASSET_SCAN_RETRY_BASE", DEFAULT_RETRY_BASE_SECONDS),
        retry_max_seconds=max(
            _env_float("JIUWENSWARM_ASSET_SCAN_RETRY_BASE", DEFAULT_RETRY_BASE_SECONDS),
            _env_float("JIUWENSWARM_ASSET_SCAN_RETRY_MAX", DEFAULT_RETRY_MAX_SECONDS),
        ),
        retry_max_attempts=_env_int("JIUWENSWARM_ASSET_SCAN_RETRY_MAX_ATTEMPTS", DEFAULT_RETRY_MAX_ATTEMPTS),
        max_inflight_scans=_section_or_env_int(
            section, "max_inflight_scans", "JIUWENSWARM_ASSET_SCAN_MAX_INFLIGHT", DEFAULT_MAX_INFLIGHT_SCANS
        ),
        retry_unavailable_base_seconds=_section_or_env_float(
            section, "retry_unavailable_base_seconds", "JIUWENSWARM_ASSET_SCAN_UNAVAILABLE_RETRY_BASE", DEFAULT_UNAVAILABLE_RETRY_BASE_SECONDS
        ),
        publish_pending_timeout_seconds=_section_or_env_float(
            section,
            "publish_pending_timeout_seconds",
            "JIUWENSWARM_ASSET_SCAN_PUBLISH_PENDING_TIMEOUT",
            DEFAULT_PUBLISH_PENDING_TIMEOUT_SECONDS,
        ),
        publish_artifact_ttl_seconds=_section_or_env_float(
            section,
            "publish_artifact_ttl_seconds",
            "JIUWENSWARM_ASSET_SCAN_PUBLISH_ARTIFACT_TTL",
            DEFAULT_PUBLISH_ARTIFACT_TTL_SECONDS,
        ),
        publish_artifact_max_bytes=_section_or_env_int(
            section,
            "publish_artifact_max_bytes",
            "JIUWENSWARM_ASSET_SCAN_PUBLISH_ARTIFACT_MAX_BYTES",
            DEFAULT_PUBLISH_ARTIFACT_MAX_BYTES,
            0,
        ),
        publish_placeholder_timeout_seconds=_section_or_env_float(
            section,
            "publish_placeholder_timeout_seconds",
            "JIUWENSWARM_ASSET_SCAN_PUBLISH_PLACEHOLDER_TIMEOUT",
            DEFAULT_PUBLISH_PLACEHOLDER_TIMEOUT_SECONDS,
        ),
        hash_probe_seconds=_section_or_env_float(
            section,
            "hash_probe_seconds",
            "JIUWENSWARM_ASSET_SCAN_HASH_PROBE_SECONDS",
            DEFAULT_HASH_PROBE_SECONDS,
        ),
    )


# ── Discovery ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RootSpec:
    root_id: str
    path: Path
    mode: str  # skill_dirs | mcp_skill_dirs | mcp_package_dirs
    default_asset_kind: str = ASSET_KIND_SKILL


@dataclass(frozen=True)
class DiscoveredAsset:
    asset_kind: str
    root_id: str
    asset_id: str
    name: str
    path: Path
    scan_profile: str
    target_kind: str  # skill | package
    parent_asset_id: str = ""
    parent_asset_kind: str = ""


def _skill_kind(skill_dir: Path) -> str:
    try:
        from jiuwenswarm.server.runtime.skill.skill_type import SKILL_TYPE_SWARM, detect_skill_type

        if detect_skill_type(skill_dir) == SKILL_TYPE_SWARM:
            return ASSET_KIND_SWARMSKILL
    except Exception:  # noqa: BLE001
        pass
    return ASSET_KIND_SKILL


def _has_skill_doc(directory: Path) -> bool:
    return (directory / "SKILL.md").is_file() or (directory / "skill.md").is_file()


def resolve_publish_asset_kind(
    *,
    skill_dir: Path | None = None,
    artifact_bytes: bytes | None = None,
    default: str = ASSET_KIND_SKILL,
) -> str:
    """Resolve the publish ledger kind (skill vs swarmskill) from the artifact.

    Swarm skills are declared by ``SKILL.md`` frontmatter
    ``kind: swarm-skill`` / ``kind: team-skill`` (aliases handled by
    ``skill_type``); prefer the local source directory when available and fall
    back to parsing the published ZIP's shallowest ``SKILL.md``.
    """

    if default not in {ASSET_KIND_SKILL, ASSET_KIND_SWARMSKILL}:
        return default
    if skill_dir is not None:
        try:
            from jiuwenswarm.server.runtime.skill.skill_type import (
                SKILL_TYPE_SWARM,
                detect_skill_type,
            )

            if detect_skill_type(Path(skill_dir)) == SKILL_TYPE_SWARM:
                return ASSET_KIND_SWARMSKILL
            return default
        except Exception:  # noqa: BLE001 - fall through to artifact inspection
            pass
    if artifact_bytes:
        try:
            with zipfile.ZipFile(io.BytesIO(artifact_bytes)) as archive:
                names = [
                    n
                    for n in archive.namelist()
                    if n.rsplit("/", 1)[-1] in {"SKILL.md", "skill.md"}
                    and not n.endswith("/")
                    and ".." not in n.split("/")
                ]
                if names:
                    names.sort(key=lambda n: (n.count("/"), len(n)))
                    text = archive.read(names[0]).decode("utf-8", "ignore")
                    match = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.DOTALL)
                    if match:
                        kind_match = re.search(
                            r"(?mi)^\s*kind\s*:\s*['\"]?([^'\"\s#]+)",
                            match.group(1),
                        )
                        kind = (kind_match.group(1) if kind_match else "").strip().lower()
                        if kind in {"swarm-skill", "team-skill"}:
                            return ASSET_KIND_SWARMSKILL
        except Exception:  # noqa: BLE001 - unreadable zip falls back to default
            pass
    return default


def _project_roots() -> list[RootSpec]:
    try:
        from jiuwenswarm.common.paths import (
            PROJECT_SKILL_DIR_NAMES,
            get_default_project_workspace_dir,
        )
    except Exception:  # noqa: BLE001
        return []
    candidates: list[tuple[str, Path]] = []
    try:
        project_root = get_default_project_workspace_dir()
        candidates.append(("default", Path(project_root)))
    except Exception:  # noqa: BLE001
        pass
    for index, raw in enumerate(
        part.strip() for part in os.getenv("JIUWENSWARM_ASSET_SCAN_PROJECT_DIRS", "").split(os.pathsep)
    ):
        if raw:
            candidates.append((f"env{index}", Path(raw).expanduser()))
    # Registered projects may live outside the default projects root; their
    # ``<project>/.agents/skills`` / ``<project>/.claude/skills`` directories are
    # real skill roots loaded by interface_deep.py.  Include every visible
    # project directory (and additional dirs) so those roots are tracked too.
    try:
        from jiuwenswarm.server.runtime.session.project_store import list_projects

        for project in list_projects():
            project_id = str(getattr(project, "project_id", "") or "project")
            project_dirs = [getattr(project, "project_dir", "")]
            project_dirs.extend(getattr(project, "additional_dirs", []) or [])
            for dir_index, raw_dir in enumerate(project_dirs):
                text = str(raw_dir or "").strip()
                if text:
                    candidates.append((f"project:{project_id}:{dir_index}", Path(text)))
    except Exception:  # noqa: BLE001 - optional project index
        logger.debug("[asset-scan] project registry not available", exc_info=True)
    roots: list[RootSpec] = []
    seen: set[tuple[str, str]] = set()
    for label, project_dir in candidates:
        for rel_parts in PROJECT_SKILL_DIR_NAMES:
            rel = "/".join(rel_parts)
            key = (str(project_dir.resolve(strict=False)), rel)
            if key in seen:
                continue
            seen.add(key)
            roots.append(
                RootSpec(
                    root_id=f"project_skills:{label}:{rel}",
                    path=project_dir.joinpath(*rel_parts),
                    mode="skill_dirs",
                )
            )
    return roots


def skill_scan_root_ids() -> tuple[str, ...]:
    """All root ids that may hold skill-family records for API lookup."""

    ids: list[str] = ["agent_skills", "mcp_bundled_skills"]
    try:
        for root in _project_roots():
            if root.mode == "skill_dirs" and root.root_id not in ids:
                ids.append(root.root_id)
    except Exception:  # noqa: BLE001 - optional project roots
        logger.debug("[asset-scan] project skill root ids unavailable", exc_info=True)
    return tuple(ids)


def discover_roots() -> list[RootSpec]:
    """Return the canonical asset roots covered by monitor Phase 1."""

    roots: list[RootSpec] = []
    try:
        from jiuwenswarm.common.paths import get_agent_skills_dir, get_workspace_dir

        workspace = Path(get_workspace_dir())
        roots.append(RootSpec("agent_skills", Path(get_agent_skills_dir()), "skill_dirs"))
        roots.append(RootSpec("mcp_bundled_skills", workspace / "mcp" / "skills", "mcp_skill_dirs"))
        mcp_root = workspace / "mcp"
        roots.extend(
            [
                RootSpec("mcp.builtin", mcp_root / "mcp_builtins", "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
                RootSpec("mcp.hub", mcp_root / "mcp_hub", "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
                RootSpec("mcp.local", mcp_root / "mcp_local", "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
            ]
        )
    except Exception:  # noqa: BLE001
        logger.warning("[asset-scan] default root discovery failed", exc_info=True)
    roots.extend(_project_roots())
    return roots


def _mcp_package_dir(directory: Path) -> bool:
    return directory.is_dir() and (
        (directory / "manifest.json").is_file() or (directory / "mcp.json").is_file()
    )


def discover_assets(root: RootSpec) -> list[DiscoveredAsset]:
    """Enumerate assets under one root without following symlinks."""

    path = Path(root.path)
    if not path.is_dir() or path.is_symlink():
        return []
    assets: list[DiscoveredAsset] = []
    if root.mode == "skill_dirs":
        for child in sorted(path.iterdir(), key=lambda p: p.name):
            if child.name.startswith(".") or child.name.startswith("_"):
                continue
            if child.is_symlink() or not child.is_dir():
                continue
            # Narrowed Phase 1: do not add special skillpack member/thin-pack
            # scanning. A pack directory that already carries SKILL.md is covered
            # naturally by the regular skill list/scan channel; container packs
            # without a root skill document are left alone for now.
            if not _has_skill_doc(child):
                continue
            kind = _skill_kind(child)
            assets.append(
                DiscoveredAsset(
                    asset_kind=kind,
                    root_id=root.root_id,
                    asset_id=child.name,
                    name=child.name,
                    path=child,
                    scan_profile=PROFILE_SKILL_V1,
                    target_kind="skill",
                )
            )
        return assets
    if root.mode == "mcp_skill_dirs":
        for child in sorted(path.iterdir(), key=lambda p: p.name):
            if child.name.startswith(".") or child.name.startswith("_") or child.is_symlink() or not child.is_dir():
                continue
            if _has_skill_doc(child):
                assets.append(
                    DiscoveredAsset(
                        asset_kind=_skill_kind(child),
                        root_id=root.root_id,
                        asset_id=child.name,
                        name=child.name,
                        path=child,
                        scan_profile=PROFILE_SKILL_V1,
                        target_kind="skill",
                    )
                )
                continue
            # Bundled skills live under <workspace>/mcp/skills/<mcp>/<skill>/.
            for member in sorted(child.iterdir(), key=lambda p: p.name):
                if member.name.startswith(".") or member.name.startswith("_") or member.is_symlink():
                    continue
                if not member.is_dir() or not _has_skill_doc(member):
                    continue
                assets.append(
                    DiscoveredAsset(
                        asset_kind=_skill_kind(member),
                        root_id=root.root_id,
                        asset_id=f"{child.name}:{member.name}",
                        name=member.name,
                        path=member,
                        scan_profile=PROFILE_SKILL_V1,
                        target_kind="skill",
                        parent_asset_id=child.name,
                        parent_asset_kind=ASSET_KIND_AGENT_MCP,
                    )
                )
        return assets
    if root.mode == "mcp_package_dirs":
        for child in sorted(path.iterdir(), key=lambda p: p.name):
            if child.name.startswith(".") or child.name.startswith("_") or child.is_symlink():
                continue
            if not _mcp_package_dir(child):
                continue
            assets.append(
                DiscoveredAsset(
                    asset_kind=ASSET_KIND_AGENT_MCP,
                    root_id=root.root_id,
                    asset_id=child.name,
                    name=child.name,
                    path=child,
                    scan_profile=PROFILE_PACKAGE_GENERIC_V1,
                    target_kind="package",
                )
            )
        return assets
    return assets


# ── Scan channel (REST primary, sanitized CLI fallback) ─────────────────────


@dataclass
class ScannerOutcome:
    source: str = "none"  # rest | cli | none
    payload: dict[str, Any] | None = None
    error: str | None = None
    unavailable: bool = False
    scan_id: str | None = None
    flow_used: str | None = None


class RestScanError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, fatal: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.fatal = fatal


def _sanitized_env() -> dict[str, str]:
    keep = {
        "PATH",
        "HOME",
        "USERPROFILE",
        "LANG",
        "LC_ALL",
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "SYSTEMROOT",
        "TMPDIR",
        "TEMP",
        "TMP",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in keep}


def _extract_zip_to_dir(archive_bytes: bytes, dest: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        infos = zf.infolist()
        if len(infos) > DEFAULT_MAX_MEMBERS:
            raise ScanLimitError("too_many_members")
        for info in infos:
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise SymlinkRejectedError(info.filename)
            raw = info.filename.replace("\\", "/")
            parts = [part for part in raw.split("/") if part not in {"", "."}]
            if not parts or any(part == ".." for part in parts):
                raise ValueError(f"unsafe archive member: {info.filename!r}")
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))


class SkillScanChannel:
    """REST-first scanner with a capability-probed, sanitized CLI fallback."""

    def __init__(
        self,
        *,
        http_transport: Any | None = None,
        cli_probe: Callable[[], bool] | None = None,
        cli_command: list[str] | None = None,
        cli_probe_timeout: float = 10.0,
    ):
        self._http_transport = http_transport
        self._cli_probe_override = cli_probe
        self._cli_command_override = cli_command
        self._cli_probe_timeout = max(0.05, float(cli_probe_timeout))
        self._cli_probe_cache: tuple[list[str] | None, float] | None = None

    @staticmethod
    def _spawn_group_kwargs() -> dict[str, Any]:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            return {"creationflags": flags} if flags else {}
        return {"start_new_session": True}

    @staticmethod
    async def _terminate_process(proc: Any) -> None:
        """Terminate the child's process group, escalate to kill, and reap it.

        The group SIGKILL/taskkill escalation always runs — even if the leader
        already exited (returncode set) — so SIGTERM-ignoring grandchildren that
        keep the inherited pipes open cannot survive a CLI timeout.
        """

        if proc is None:
            return
        pid = getattr(proc, "pid", None)
        is_posix = os.name != "nt"
        if proc.returncode is None:
            signalled = False
            if is_posix and pid:
                try:
                    os.killpg(int(pid), signal.SIGTERM)
                    signalled = True
                except (ProcessLookupError, PermissionError, OSError):
                    signalled = False
            if not signalled:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
                except Exception:  # noqa: BLE001
                    pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.5)
            except Exception:  # noqa: BLE001
                pass
        killed = False
        if is_posix and pid:
            try:
                os.killpg(int(pid), signal.SIGKILL)
                killed = True
            except (ProcessLookupError, PermissionError, OSError):
                killed = False
        elif os.name == "nt" and pid:
            try:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    check=False,
                )
                killed = True
            except Exception:  # noqa: BLE001
                killed = False
        if proc.returncode is None and not killed:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            except Exception:  # noqa: BLE001
                pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        # Close pipe transports so no child keeps running on a deleted temp dir.
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _endpoint(asset: DiscoveredAsset) -> str:
        return "/package-scans" if asset.target_kind == "package" else "/scans"

    async def _scan_rest(
        self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig
    ) -> ScannerOutcome:
        import httpx

        base = cfg.skillscan_url.rstrip("/")
        headers = {"Authorization": f"Bearer {cfg.skillscan_token}"} if cfg.skillscan_token else {}
        endpoint = self._endpoint(asset)
        filename = f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', asset.name) or 'asset'}.zip"
        timeout = httpx.Timeout(cfg.timeout_seconds, connect=min(10.0, cfg.timeout_seconds))
        client_kwargs: dict[str, Any] = {"timeout": timeout, "headers": headers}
        if self._http_transport is not None:
            client_kwargs["transport"] = self._http_transport
        async with httpx.AsyncClient(**client_kwargs) as client:
            upload_timeout = httpx.Timeout(max(30.0, min(cfg.timeout_seconds, 120.0)), connect=min(10.0, cfg.timeout_seconds))
            try:
                response = await client.post(
                    f"{base}{endpoint}",
                    files={"file": (filename, archive_bytes, "application/zip")},
                    timeout=upload_timeout,
                )
            except httpx.RequestError as exc:
                raise RestScanError(f"upload_failed: {exc}", fatal=False) from exc
            if response.status_code >= 400:
                fatal = response.status_code in {400, 401, 403, 404, 413, 415, 422}
                detail = ""
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        detail = str(body.get("detail") or body.get("error") or "")
                except Exception:  # noqa: BLE001
                    detail = response.text[:200]
                raise RestScanError(
                    f"http_{response.status_code}: {detail}".strip(),
                    status_code=response.status_code,
                    fatal=fatal,
                )
            try:
                created = response.json()
            except Exception as exc:  # noqa: BLE001
                raise RestScanError("invalid_create_response", fatal=True) from exc
            if not isinstance(created, dict):
                raise RestScanError("invalid_create_response", fatal=True)
            if created.get("risks") is not None or created.get("overall_risk_level") is not None:
                return ScannerOutcome(
                    source="rest",
                    payload=created,
                    scan_id=str(created.get("scan_id") or ""),
                    flow_used=str(created.get("flow_used") or ""),
                )
            scan_id = str(created.get("scan_id") or "").strip()
            if not scan_id:
                raise RestScanError("missing_scan_id", fatal=True)
            deadline = time.monotonic() + cfg.timeout_seconds
            while True:
                if time.monotonic() >= deadline:
                    raise RestScanError("poll_timeout", fatal=False)
                await asyncio.sleep(cfg.poll_interval_seconds)
                try:
                    poll = await client.get(f"{base}/scans/{scan_id}")
                except httpx.RequestError as exc:
                    raise RestScanError(f"poll_failed: {exc}", fatal=False) from exc
                if poll.status_code >= 400:
                    raise RestScanError(f"poll_http_{poll.status_code}", status_code=poll.status_code, fatal=False)
                try:
                    payload = poll.json()
                except Exception as exc:  # noqa: BLE001
                    raise RestScanError("invalid_poll_response", fatal=False) from exc
                if not isinstance(payload, dict):
                    raise RestScanError("invalid_poll_response", fatal=False)
                if str(payload.get("status") or "").lower() == "running" and payload.get("risks") is None:
                    continue
                return ScannerOutcome(
                    source="rest",
                    payload=payload,
                    scan_id=scan_id,
                    flow_used=str(payload.get("flow_used") or created.get("flow_used") or ""),
                )

    async def probe_cli(self) -> list[str] | None:
        if self._cli_probe_override is not None:
            ok = bool(self._cli_probe_override())
            if not ok:
                return None
            if self._cli_command_override is not None:
                return list(self._cli_command_override)
            found = shutil.which("security-skill-scan")
            return [found] if found else None
        now = time.monotonic()
        if self._cli_probe_cache is not None and now - self._cli_probe_cache[1] < 60.0:
            return self._cli_probe_cache[0]
        candidates: list[list[str]] = []
        if self._cli_command_override is not None:
            candidates.append(list(self._cli_command_override))
        found = shutil.which("security-skill-scan")
        if found:
            candidates.append([found])
        candidates.append([sys.executable, "-m", "security_skill_scan"])
        result: list[str] | None = None
        for cmd in candidates:
            proc = None
            deadline = time.monotonic() + self._cli_probe_timeout
            try:
                proc = await asyncio.wait_for(
                    asyncio.create_subprocess_exec(
                        *cmd,
                        "--version",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=_sanitized_env(),
                        **SkillScanChannel._spawn_group_kwargs(),
                    ),
                    timeout=max(0.01, deadline - time.monotonic()),
                )
                await asyncio.wait_for(proc.wait(), timeout=max(0.01, deadline - time.monotonic()))
                if proc.returncode == 0:
                    result = cmd
                    break
            except Exception:  # noqa: BLE001
                await self._terminate_process(proc)
                continue
            finally:
                if proc is not None and proc.returncode is None:
                    await self._terminate_process(proc)
        self._cli_probe_cache = (result, now)
        return result

    async def _scan_cli(
        self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig
    ) -> ScannerOutcome | None:
        cmd = await self.probe_cli()
        if not cmd:
            return None
        temp_dir = Path(tempfile.mkdtemp(prefix="jiuwenswarm-asset-scan-cli-"))
        proc = None
        deadline = time.monotonic() + cfg.timeout_seconds
        try:
            root = temp_dir / "target"
            root.mkdir()
            _extract_zip_to_dir(archive_bytes, root)
            subcommand = "package" if asset.target_kind == "package" else "skill"
            try:
                proc = await asyncio.wait_for(
                    asyncio.create_subprocess_exec(
                        *cmd,
                        subcommand,
                        str(root),
                        "--json",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=_sanitized_env(),
                        **SkillScanChannel._spawn_group_kwargs(),
                    ),
                    timeout=max(0.01, deadline - time.monotonic()),
                )
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=max(0.01, deadline - time.monotonic()),
                )
            except asyncio.TimeoutError as exc:
                await self._terminate_process(proc)
                proc = None
                raise RuntimeError("cli_timeout") from exc
            if proc.returncode not in (0, 1):
                raise RuntimeError(
                    f"cli_exit_{proc.returncode}: {stderr.decode('utf-8', 'replace')[:200]}"
                )
            try:
                payload = json.loads(stdout.decode("utf-8", "replace"))
            except ValueError as exc:
                raise RuntimeError("cli_invalid_json") from exc
            if not isinstance(payload, dict):
                raise RuntimeError("cli_invalid_result")
            return ScannerOutcome(source="cli", payload=payload)
        finally:
            if proc is not None and proc.returncode is None:
                await self._terminate_process(proc)
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def scan(
        self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig
    ) -> ScannerOutcome:
        rest_error: RestScanError | None = None
        if cfg.skillscan_url:
            try:
                return await self._scan_rest(asset, archive_bytes, cfg)
            except RestScanError as exc:
                rest_error = exc
                logger.warning("[asset-scan] REST scan failed for %s: %s", asset.asset_id, exc)
                if exc.fatal:
                    return ScannerOutcome(source="none", error=str(exc), unavailable=False)
            except Exception as exc:  # noqa: BLE001
                rest_error = RestScanError(f"rest_error: {exc}", fatal=False)
                logger.warning("[asset-scan] REST scan error for %s: %s", asset.asset_id, exc)
        try:
            cli_outcome = await self._scan_cli(asset, archive_bytes, cfg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[asset-scan] CLI fallback failed for %s: %s", asset.asset_id, exc)
            return ScannerOutcome(source="none", error=f"cli_failed: {exc}", unavailable=False)
        if cli_outcome is not None:
            return cli_outcome
        if rest_error is not None:
            return ScannerOutcome(
                source="none",
                error=str(rest_error),
                unavailable=not rest_error.fatal,
            )
        return ScannerOutcome(source="none", error="skillscan_not_configured", unavailable=True)


# ── Result classification ───────────────────────────────────────────────────


def _walk_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


def _payload_warnings(payload: Mapping[str, Any]) -> list[str]:
    """Collect structured stage warnings emitted by real skillscan results.

    Real ``audit_log`` entries are :class:`AuditEvent` dicts with
    ``event_type == "stage_warning"`` and their text in ``payload.warning``
    (older flattened shapes use ``warning`` / ``message``).  Top-level
    ``stage_warnings`` / ``warnings`` are also honored.
    """

    warnings: list[str] = []
    audit = payload.get("audit_log")
    if isinstance(audit, list):
        for event in audit:
            if not isinstance(event, Mapping):
                continue
            event_type = str(event.get("event_type") or event.get("type") or "").strip().lower()
            if event_type != "stage_warning" and "warning" not in event_type:
                continue
            text = event.get("warning") or event.get("message") or event.get("detail") or ""
            if not text and isinstance(event.get("payload"), Mapping):
                inner = event["payload"]
                text = inner.get("warning") or inner.get("message") or ""
            warnings.append(str(text or event))
    for key in ("stage_warnings", "warnings"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            warnings.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str) and item.strip():
                    warnings.append(item)
                elif isinstance(item, Mapping):
                    text = item.get("warning") or item.get("message") or item.get("detail")
                    if text:
                        warnings.append(str(text))
    return warnings


def has_no_llm_warning(payload: Mapping[str, Any]) -> bool:
    """Recognize skillscan's no-LLM degradation warning."""

    sources: list[Any] = [_payload_warnings(payload)]
    for key in ("audit_log", "stage_warnings", "warnings"):
        if key in payload:
            sources.append(payload[key])
    for text in _walk_strings(sources):
        if _NO_LLM_RE.search(text):
            return True
    return False


def has_stage_warning(payload: Mapping[str, Any]) -> bool:
    """Any structured stage warning means coverage is incomplete (fail-closed)."""

    return bool(_payload_warnings(payload)) or has_no_llm_warning(payload)


def _max_risk(risks: list[dict[str, Any]]) -> str:
    best = "none"
    for risk in risks:
        sev = str(risk.get("severity") or "").strip().lower()
        if _RISK_SEVERITY.get(sev, 0) > _RISK_SEVERITY.get(best, 0):
            best = sev
    return best if best in _RISK_SEVERITY else "none"


def _normalize_overall_risk(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text in _RISK_SEVERITY:
        return text
    return "unknown"


def _summary_of_risks(risks: list[Any]) -> dict[str, Any]:
    by_severity: dict[str, int] = {}
    compact: list[dict[str, Any]] = []
    for item in risks:
        if not isinstance(item, Mapping):
            continue
        sev = str(item.get("severity") or "unknown").strip().lower() or "unknown"
        by_severity[sev] = by_severity.get(sev, 0) + 1
        if len(compact) < 20:
            compact.append(
                {
                    "rule_id": str(item.get("rule_id") or "")[:160],
                    "severity": sev,
                    "risk_point": str(item.get("risk_point") or "")[:240],
                    "file_path": str(item.get("file_path") or "")[:260],
                    "line_number": item.get("line_number"),
                }
            )
    return {"count": len(risks), "by_severity": by_severity, "risks": compact}


def classify_scan_outcome(
    asset: DiscoveredAsset,
    outcome: ScannerOutcome,
    cfg: ScanConfig,
) -> dict[str, Any]:
    """Map a raw skillscan result to fail-closed ledger fields.

    The real skillscan contract (``ScanResult.status``) only emits
    ``completed`` / ``failed`` — there is no ``passed`` status.  A clean
    ``skill_v1`` result is only promoted to ``passed`` when the scanner
    completed normally, reported ``overall_risk_level == "none"``, returned no
    risks and emitted no no-LLM/degradation warning.  ``package_generic_v1``
    clean results remain ``generic_observed`` / ``partial`` (the package flow
    prompts are not yet typed for agent-mcp assurance).
    """

    base: dict[str, Any] = {
        "scan_profile": asset.scan_profile,
        "scanner_source": outcome.source,
        "engine": outcome.source,
        "scan_reason": "",
        "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
        "risk_level": "unknown",
        "coverage_level": "partial",
        "audit_ref": outcome.scan_id or "",
    }
    if outcome.payload is None:
        status = "unavailable" if outcome.unavailable else "failed"
        reason = outcome.error or ("scanner_unavailable" if outcome.unavailable else "scan_failed")
        return {**base, "status": status, "scan_reason": reason[:400], "coverage_level": "partial"}

    payload = outcome.payload
    raw_status = str(payload.get("status") or "").strip().lower()
    raw_error = payload.get("error")
    audit_ref = str(payload.get("scan_id") or outcome.scan_id or "")
    flow_used = str(payload.get("flow_used") or outcome.flow_used or "")
    if raw_status in {"failed", "error", "cancelled", "canceled"} or raw_error:
        reason = str(raw_error or payload.get("reason") or f"scanner_status_{raw_status or 'error'}")
        return {
            **base,
            "status": "failed",
            "scan_reason": reason[:400],
            "risk_level": "unknown",
            "coverage_level": "partial",
            "audit_ref": audit_ref,
            "flow_used": flow_used,
        }
    if raw_status != "completed":
        return {
            **base,
            "status": "degraded",
            "scan_reason": f"scanner_status_unrecognized:{raw_status or 'missing'}",
            "risk_level": "unknown",
            "coverage_level": "partial",
            "audit_ref": audit_ref,
            "flow_used": flow_used,
        }

    risks_raw = payload.get("risks")
    risks = [item for item in risks_raw if isinstance(item, Mapping)] if isinstance(risks_raw, list) else []
    overall = _normalize_overall_risk(payload.get("overall_risk_level"))
    if risks:
        max_risk = _max_risk(risks)
        if _RISK_SEVERITY.get(overall, -1) < _RISK_SEVERITY.get(max_risk, 0):
            overall = max_risk
    no_llm = has_no_llm_warning(payload)
    any_warning = has_stage_warning(payload)
    cli_missing_audit = outcome.source == "cli" and not isinstance(payload.get("audit_log"), list)
    degraded_reason = "llm_degraded_no_llm_warning" if no_llm else "scanner_stage_warning"
    summary = _summary_of_risks(risks)

    if risks or overall in _FINDING_SEVERITIES:
        return {
            **base,
            "status": "finding_present",
            "scan_reason": "findings_present",
            "risk_level": overall if overall in _RISK_SEVERITY else _max_risk(risks),
            "findings_summary": summary,
            "coverage_level": "partial" if (any_warning or cli_missing_audit) else "full_for_profile",
            "audit_ref": audit_ref,
            "flow_used": flow_used,
        }
    if any_warning:
        return {
            **base,
            "status": "degraded",
            "scan_reason": degraded_reason,
            "risk_level": "unknown",
            "findings_summary": summary,
            "coverage_level": "partial",
            "audit_ref": audit_ref,
            "flow_used": flow_used,
        }
    if overall == "unknown":
        return {
            **base,
            "status": "degraded",
            "scan_reason": "overall_risk_unknown",
            "risk_level": "unknown",
            "findings_summary": summary,
            "coverage_level": "partial",
            "audit_ref": audit_ref,
            "flow_used": flow_used,
        }
    if overall in {"none", "info"}:
        if overall == "none" and asset.scan_profile == PROFILE_SKILL_V1 and not cli_missing_audit:
            return {
                **base,
                "status": "passed",
                "scan_reason": "scanner_explicit_passed",
                "risk_level": "none",
                "findings_summary": summary,
                "coverage_level": "full_for_profile",
                "audit_ref": audit_ref,
                "flow_used": flow_used,
            }
        if overall == "none" and cli_missing_audit:
            return {
                **base,
                "status": "generic_observed",
                "scan_reason": "cli_missing_audit_log",
                "risk_level": "none",
                "findings_summary": summary,
                "coverage_level": "partial",
                "audit_ref": audit_ref,
                "flow_used": flow_used,
            }
        return {
            **base,
            "status": "generic_observed",
            "scan_reason": "overall_risk_none_not_passed" if overall == "none" else "risk_info_observed",
            "risk_level": overall,
            "findings_summary": summary,
            "coverage_level": "partial",
            "audit_ref": audit_ref,
            "flow_used": flow_used,
        }
    return {
        **base,
        "status": "degraded",
        "scan_reason": f"unrecognized_overall_risk:{overall}",
        "risk_level": "unknown",
        "findings_summary": summary,
        "coverage_level": "partial",
        "audit_ref": audit_ref,
        "flow_used": flow_used,
    }


async def scan_publish_artifact(
    *,
    asset_kind: str,
    asset_id: str,
    name: str,
    artifact_bytes: bytes,
    source_artifact_sha256: str,
    version: str = "",
    trigger: str = "publish",
    root_id: str = "publish",
    service: AssetScanService | None = None,
) -> dict[str, Any]:
    """Module-level helper used by publish paths (monitor, never blocks)."""

    svc = service or get_scan_service()
    return await svc.scan_artifact(
        asset_kind=asset_kind,
        asset_id=asset_id,
        name=name,
        artifact_bytes=artifact_bytes,
        source_artifact_sha256=source_artifact_sha256,
        version=version,
        trigger=trigger,
        root_id=root_id,
    )


# ── Service (reconciler + async scan queue) ─────────────────────────────────


def _iso_from_ts(ts: float) -> str:
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _scanner_config_key(cfg: ScanConfig) -> str:
    raw = f"{cfg.skillscan_url}\0{cfg.skillscan_token}".encode("utf-8", "surrogateescape")
    return hashlib.sha256(raw).hexdigest()[:16]


def _retry_delay(cfg: ScanConfig, attempt: int, status: str = "failed") -> float:
    base = float(cfg.retry_base_seconds)
    if status == "unavailable":
        base = max(base, float(cfg.retry_unavailable_base_seconds))
    cap = max(base, float(cfg.retry_max_seconds))
    if base <= 0:
        return 0.0
    exponent = max(0, int(attempt) - 1)
    return min(cap, base * (2 ** exponent))


def _retry_due(record: Mapping[str, Any], now: float, cfg: ScanConfig) -> bool:
    if str(record.get("status") or "") not in _RETRYABLE_STATUSES:
        return False
    if record.get("retry_exhausted"):
        return False
    attempts = int(record.get("retry_count") or 0)
    if attempts >= max(1, int(cfg.retry_max_attempts)):
        return False
    try:
        next_ts = float(record.get("next_retry_at_ts") or 0.0)
    except (TypeError, ValueError):
        next_ts = 0.0
    return next_ts <= now


def _retry_reset_allowed(record: Mapping[str, Any], cfg: ScanConfig, cfg_key: str, boot_id: str) -> bool:
    """Allow an exhausted retry to restart after scanner config change or restart."""

    if not record.get("retry_exhausted"):
        return False
    stored_cfg_key = record.get("scanner_config_key")
    if stored_cfg_key is not None and str(stored_cfg_key) != cfg_key:
        return True
    stored_boot = record.get("retry_boot_id")
    if stored_boot is not None and str(stored_boot) != boot_id:
        return True
    return False


def _non_retryable_fields(retry_count: int = 0) -> dict[str, Any]:
    return {
        "retry_count": max(0, int(retry_count)),
        "retry_exhausted": True,
        "next_retry_at": "",
        "next_retry_at_ts": 0.0,
    }


def _completion_retry_fields(
    status: str,
    retry_count_before: int,
    cfg: ScanConfig,
    *,
    now: float | None = None,
    boot_id: str = "",
    retryable: bool = True,
) -> dict[str, Any]:
    if status in _RETRYABLE_STATUSES:
        if not retryable:
            return _non_retryable_fields(retry_count_before)
        count = max(0, int(retry_count_before)) + 1
        if count >= max(1, int(cfg.retry_max_attempts)):
            return {
                "retry_count": count,
                "retry_exhausted": True,
                "next_retry_at": "",
                "next_retry_at_ts": 0.0,
                **({"retry_boot_id": boot_id} if boot_id else {}),
            }
        now_ts = time.time() if now is None else float(now)
        next_ts = now_ts + _retry_delay(cfg, count, status)
        return {
            "retry_count": count,
            "retry_exhausted": False,
            "next_retry_at": _iso_from_ts(next_ts),
            "next_retry_at_ts": next_ts,
            **({"retry_boot_id": boot_id} if boot_id else {}),
        }
    return {
        "retry_count": 0,
        "retry_exhausted": False,
        "next_retry_at": "",
        "next_retry_at_ts": 0.0,
        **({"retry_boot_id": boot_id} if boot_id else {}),
    }


@dataclass
class _PreparedItem:
    asset: DiscoveredAsset
    action: str  # pending | baseline | failed
    content_hash: str = ""
    snapshot: Path | None = None
    retry_count_before: int = 0
    scan_reason: str = ""
    failure_kind: str = ""
    retryable: bool = False


class AssetScanService:
    def __init__(
        self,
        *,
        ledger: ScanLedger | None = None,
        channel: SkillScanChannel | None = None,
        roots_provider: Callable[[], list[RootSpec]] | None = None,
        config_resolver: Callable[[], ScanConfig] | None = None,
        scanner: Callable[[DiscoveredAsset, bytes, ScanConfig], Any] | None = None,
    ):
        self.ledger = ledger or ScanLedger()
        self.channel = channel or SkillScanChannel()
        self._roots_provider = roots_provider or discover_roots
        self._config_resolver = config_resolver or resolve_scan_config
        self._scanner = scanner
        self._reconcile_lock = asyncio.Lock()
        self._inflight: dict[str, asyncio.Task] = {}
        self._publish_tasks: dict[str, asyncio.Task] = {}
        self._scan_queue: list[tuple[Path, DiscoveredAsset, str, ScanConfig, int]] = []
        self._publish_queue: list[tuple[DiscoveredAsset, Any, dict[str, Any], ScanConfig, str, int]] = []
        self._queued_scan_keys: set[str] = set()
        self._queued_publish_keys: set[str] = set()
        self._publish_pending_overlay: dict[str, dict[str, Any]] = {}
        self._deferred_publish: dict[str, dict[str, Any]] = {}
        self._deferred_publish_worker: asyncio.Task | None = None
        self._publish_overlay_keep: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._running = False
        self._pending_trigger: str | None = None
        self._scheduled_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending_updates: list[tuple[str, str, str, str, dict[str, Any]]] = []
        self._flush_task: asyncio.Task | None = None
        self._boot_id = uuid.uuid4().hex
        self._cleanup_done = False

    def config(self) -> ScanConfig:
        return self._config_resolver()

    # ── coalesced ledger updates for scan results ──────────────────────────

    def _queue_update(
        self,
        asset_kind: str,
        root_id: str,
        asset_id: str,
        expected_hash: str,
        fields: Mapping[str, Any],
    ) -> None:
        self._pending_updates.append((asset_kind, root_id, asset_id, expected_hash, dict(fields)))
        task = self._flush_task
        if task is None or task.done():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._flush_task = loop.create_task(
                self._debounced_flush(), name="asset-scan-ledger-flush"
            )

    async def _debounced_flush(self) -> None:
        try:
            await asyncio.sleep(0.02)
            failures = 0
            while self._pending_updates and failures < 3:
                try:
                    await self._flush_pending_updates_once()
                    failures = 0
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - keep the batch queued for retry
                    failures += 1
                    logger.warning(
                        "[asset-scan] ledger flush failed; batch kept for retry",
                        exc_info=True,
                    )
                    await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            raise
        finally:
            self._flush_task = None

    async def _flush_pending_updates_once(self) -> None:
        if not self._pending_updates:
            return
        batch = self._pending_updates
        self._pending_updates = []
        try:
            await asyncio.to_thread(self._apply_updates_batch, batch)
        except BaseException:
            # Put the batch back in front so a busy ledger lock does not drop
            # scan results; the next flush/reconcile persists them.
            self._pending_updates = batch + self._pending_updates
            raise

    def _apply_updates_batch(
        self, batch: list[tuple[str, str, str, str, dict[str, Any]]]
    ) -> None:
        def _mutate(data: dict[str, Any]) -> None:
            records = data.setdefault("records", {})
            now_iso = _now_iso()
            for asset_kind, root_id, asset_id, expected_hash, fields in batch:
                key = self.ledger._key(asset_kind, root_id, asset_id)
                existing = records.get(key)
                if not isinstance(existing, dict) or existing.get("content_hash") != expected_hash:
                    continue
                records[key] = {
                    **existing,
                    **dict(fields),
                    "asset_kind": asset_kind,
                    "root_id": root_id,
                    "asset_id": asset_id,
                    "updated_at": now_iso,
                }

        self.ledger.update_batch(_mutate)

    # ── scanner invocation ─────────────────────────────────────────────────

    async def _invoke_scanner(
        self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig
    ) -> ScannerOutcome:
        if self._scanner is not None:
            raw = self._scanner(asset, archive_bytes, cfg)
            if asyncio.iscoroutine(raw):
                raw = await raw
            if isinstance(raw, ScannerOutcome):
                return raw
            if isinstance(raw, Mapping) and {"source", "payload", "error", "unavailable"} & set(raw.keys()):
                return ScannerOutcome(
                    source=str(raw.get("source") or "none"),
                    payload=raw.get("payload") if isinstance(raw.get("payload"), dict) else None,
                    error=raw.get("error"),
                    unavailable=bool(raw.get("unavailable", False)),
                    scan_id=raw.get("scan_id"),
                )
            if isinstance(raw, Mapping):
                return ScannerOutcome(source="rest", payload=dict(raw))
            return ScannerOutcome(source="none", error="invalid_scanner_result", unavailable=False)
        return await self.channel.scan(asset, archive_bytes, cfg)

    async def _scanner_available(self, cfg: ScanConfig) -> bool:
        if self._scanner is not None:
            return True
        if cfg.skillscan_url:
            return True
        try:
            return bool(await self.channel.probe_cli())
        except Exception:  # noqa: BLE001
            return False

    # ── scan task management ───────────────────────────────────────────────

    def _active_slots(self) -> int:
        return len(self._inflight) + len(self._publish_tasks)

    def _retry_fields(
        self,
        status: str,
        retry_before: int,
        cfg: ScanConfig,
        *,
        retryable: bool = True,
    ) -> dict[str, Any]:
        return _completion_retry_fields(
            status,
            retry_before,
            cfg,
            boot_id=self._boot_id,
            retryable=retryable,
        )

    async def _run_scan_for(
        self,
        snapshot: Path,
        asset: DiscoveredAsset,
        content_hash: str,
        cfg: ScanConfig,
        retry_count_before: int = 0,
    ) -> None:
        meta: dict[str, Any] = {
            "content_hash": content_hash,
            "hash_version": HASH_VERSION,
            "name": asset.name,
            "source_path": str(asset.path),
            "parent_asset_id": asset.parent_asset_id,
            "parent_asset_kind": asset.parent_asset_kind,
            "scanner_config_key": _scanner_config_key(cfg),
            "failure_kind": "",
            "hash_failed": False,
        }

        def _final(fields: dict[str, Any], *, retryable: bool = True) -> dict[str, Any]:
            fields = dict(fields)
            fields.update(
                self._retry_fields(
                    str(fields.get("status") or "failed"),
                    retry_count_before,
                    cfg,
                    retryable=retryable,
                )
            )
            return fields

        def _fail(reason: str, *, retryable: bool = True) -> None:
            self._queue_update(
                asset.asset_kind,
                asset.root_id,
                asset.asset_id,
                content_hash,
                _final(
                    {
                        **meta,
                        "status": "failed",
                        "scan_reason": reason,
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scanner_source": "none",
                        "engine": "none",
                        "scan_profile": asset.scan_profile,
                    },
                    retryable=retryable,
                ),
            )

        try:
            if not await self._scanner_available(cfg):
                outcome = ScannerOutcome(
                    source="none", error="skillscan_not_configured", unavailable=True
                )
                fields = classify_scan_outcome(asset, outcome, cfg)
                fields.update(meta)
                self._queue_update(
                    asset.asset_kind, asset.root_id, asset.asset_id, content_hash, _final(fields)
                )
                return
            try:
                archive_bytes = await asyncio.to_thread(
                    build_scan_zip_from_dir,
                    snapshot,
                    max_archive_bytes=cfg.max_archive_bytes,
                    max_members=cfg.max_members,
                )
            except ScanLimitError as exc:
                _fail(str(exc), retryable=False)
                return
            except SymlinkRejectedError as exc:
                _fail(f"symlink_rejected: {exc}", retryable=False)
                return
            outcome = await self._invoke_scanner(asset, archive_bytes, cfg)
            fields = classify_scan_outcome(asset, outcome, cfg)
            fields.update(meta)
            self._queue_update(
                asset.asset_kind, asset.root_id, asset.asset_id, content_hash, _final(fields)
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - scan failures must not crash the reconciler
            logger.warning("[asset-scan] scan failed for %s: %s", asset.asset_id, exc, exc_info=True)
            _fail(f"scan_exception: {type(exc).__name__}")
        finally:
            try:
                shutil.rmtree(snapshot, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass

    def _start_scan_task(
        self,
        snapshot: Path,
        asset: DiscoveredAsset,
        content_hash: str,
        cfg: ScanConfig,
        retry_count_before: int,
    ) -> None:
        key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
        task = asyncio.create_task(
            self._run_scan_for(snapshot, asset, content_hash, cfg, retry_count_before),
            name=f"asset-scan-{asset.asset_kind}-{asset.asset_id}",
        )
        self._inflight[key] = task
        self._tasks.add(task)

        def _done(t: asyncio.Task, _key: str = key) -> None:
            self._on_scan_done(_key, t)

        task.add_done_callback(_done)

    def _on_scan_done(self, key: str, task: asyncio.Task) -> None:
        if self._inflight.get(key) is task:
            self._inflight.pop(key, None)
        self._tasks.discard(task)
        self._drain_queues()

    def _spawn_scan(
        self,
        snapshot: Path,
        asset: DiscoveredAsset,
        content_hash: str,
        cfg: ScanConfig,
        retry_count_before: int = 0,
    ) -> bool:
        key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
        max_inflight = max(1, int(cfg.max_inflight_scans))
        if key in self._inflight:
            old = self._inflight.pop(key, None)
            if old is not None and not old.done():
                old.cancel()
        if key in self._queued_scan_keys:
            kept: list[tuple[Path, DiscoveredAsset, str, ScanConfig, int]] = []
            for queued in self._scan_queue:
                qkey = self.ledger._key(queued[1].asset_kind, queued[1].root_id, queued[1].asset_id)
                if qkey == key:
                    shutil.rmtree(queued[0], ignore_errors=True)
                else:
                    kept.append(queued)
            self._scan_queue = kept
            self._queued_scan_keys.discard(key)
        if self._active_slots() >= max_inflight:
            self._scan_queue.append((snapshot, asset, content_hash, cfg, retry_count_before))
            self._queued_scan_keys.add(key)
            return False
        self._start_scan_task(snapshot, asset, content_hash, cfg, retry_count_before)
        return True

    def _drain_queues(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        if not self._scan_queue and not self._publish_queue:
            return
        try:
            cfg = self.config()
        except Exception:  # noqa: BLE001
            cfg = None
        max_inflight = max(1, int(cfg.max_inflight_scans)) if cfg else DEFAULT_MAX_INFLIGHT_SCANS
        while self._scan_queue and self._active_slots() < max_inflight:
            snapshot, asset, content_hash, qcfg, retry_before = self._scan_queue.pop(0)
            key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
            self._queued_scan_keys.discard(key)
            if key in self._inflight:
                shutil.rmtree(snapshot, ignore_errors=True)
                continue
            self._start_scan_task(snapshot, asset, content_hash, qcfg, retry_before)
        while self._publish_queue and self._active_slots() < max_inflight:
            pseudo, source, fields, qcfg, key, retry_before = self._publish_queue.pop(0)
            self._queued_publish_keys.discard(key)
            if key in self._publish_tasks:
                continue
            self._start_publish_task(pseudo, source, fields, qcfg, key, retry_before)

    def cleanup_stale_snapshots(self, *, max_age_seconds: float = 3600.0) -> int:
        root = self.ledger.snapshot_root
        if not root.is_dir():
            return 0
        cutoff = time.time() - max(0.0, float(max_age_seconds))
        removed = 0
        try:
            children = list(root.iterdir())
        except OSError:
            return 0
        for child in children:
            if not child.name.startswith("snap-") or not child.is_dir() or child.is_symlink():
                continue
            try:
                if child.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
        return removed

    def cleanup_publish_artifacts(
        self,
        *,
        ttl_seconds: float | None = None,
        max_total_bytes: int | None = None,
    ) -> int:
        """Prune publish artifact bytes by superseded state, TTL and total budget.

        Files referenced by pending or still-retryable (non-exhausted) records
        are protected so self-heal/retry can still read them.  Superseded
        records (older versions replaced by a newer publish) and unreferenced
        files older than TTL are removed; if the remaining total exceeds the
        configured budget, the oldest unprotected files are evicted first.
        Ledger metadata (sha, size, result) is kept.
        """

        try:
            cfg = self.config()
        except Exception:  # noqa: BLE001
            cfg = None
        ttl = float(ttl_seconds if ttl_seconds is not None else getattr(cfg, "publish_artifact_ttl_seconds", DEFAULT_PUBLISH_ARTIFACT_TTL_SECONDS))
        budget = int(max_total_bytes if max_total_bytes is not None else getattr(cfg, "publish_artifact_max_bytes", DEFAULT_PUBLISH_ARTIFACT_MAX_BYTES))
        root = self.ledger.directory / "publish_artifacts"
        if not root.is_dir():
            return 0
        data = self.ledger.snapshot()
        records = data.get("records", {}) if isinstance(data.get("records"), dict) else {}
        protected: set[Path] = set()
        superseded_paths: set[Path] = set()
        terminal_paths: set[Path] = set()
        for rec in records.values():
            if not isinstance(rec, dict) or rec.get("root_id") != PUBLISH_ROOT_ID:
                continue
            token = str(rec.get("source_artifact_sha256") or "")
            if not token:
                continue
            artifact_path = self._publish_artifact_path(token)
            if rec.get("superseded"):
                superseded_paths.add(artifact_path)
                continue
            status = str(rec.get("status") or "")
            if status == "pending" or (status in _RETRYABLE_STATUSES and not rec.get("retry_exhausted")):
                protected.add(artifact_path)
            else:
                terminal_paths.add(artifact_path)
        try:
            entries = [child for child in root.iterdir() if child.is_file() and not child.is_symlink()]
        except OSError:
            return 0
        now = time.time()
        removed = 0
        total = 0
        unprotected: list[tuple[float, Path]] = []
        for path in entries:
            try:
                st = path.stat()
            except OSError:
                continue
            if path in protected:
                total += st.st_size
                continue
            age = now - st.st_mtime
            if path in superseded_paths or path in terminal_paths or (ttl > 0 and age >= ttl):
                try:
                    path.unlink()
                    removed += 1
                    continue
                except OSError:
                    pass
            total += st.st_size
            unprotected.append((st.st_mtime, path))
        if budget > 0 and total > budget:
            for _mtime, path in sorted(unprotected):
                if total <= budget:
                    break
                try:
                    size = path.stat().st_size
                    path.unlink()
                    total -= size
                    removed += 1
                except OSError:
                    continue
        return removed

    # ── reconcile prepare/apply (worker thread) ────────────────────────────

    def _prepare_reconcile(
        self,
        root_specs: list[RootSpec],
        trigger: str,
        scan: bool,
        cfg: ScanConfig,
        inflight_keys: set[str],
    ) -> dict[str, Any]:
        now = time.time()
        data = self.ledger.snapshot()
        records = data.get("records", {}) if isinstance(data.get("records"), dict) else {}
        roots = data.get("roots", {}) if isinstance(data.get("roots"), dict) else {}
        cfg_key = _scanner_config_key(cfg)
        counts = {
            "discovered": 0,
            "baseline": 0,
            "scheduled": 0,
            "unchanged": 0,
            "rejected": 0,
        }
        items: list[_PreparedItem] = []
        roots_processed: list[tuple[str, bool, bool]] = []
        for root in root_specs:
            initialized = root.root_id in roots
            root_path = Path(root.path)
            if root_path.is_symlink() or not root_path.is_dir():
                # Missing / symlinked roots were not enumerated at all; keep them
                # uninitialized so stock assets appearing later still baseline.
                roots_processed.append((root.root_id, False, initialized))
                continue
            try:
                assets = discover_assets(root)
            except Exception:  # noqa: BLE001
                logger.warning("[asset-scan] failed to enumerate root %s", root.root_id, exc_info=True)
                roots_processed.append((root.root_id, False, initialized))
                continue
            # Enumeration succeeded: the root is initialized now even if one
            # poison asset fails hashing/snapshotting.  Per-asset failures get
            # their own failed record with backoff retry.
            for asset in assets:
                counts["discovered"] += 1
                key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
                raw_existing = records.get(key)
                existing = raw_existing if isinstance(raw_existing, dict) else None
                retry_reset = existing is not None and _retry_reset_allowed(
                    existing, cfg, cfg_key, self._boot_id
                )
                if existing is not None and existing.get("hash_failed"):
                    if existing.get("retry_exhausted"):
                        probe_after = 0.0
                        try:
                            probe_after = float(existing.get("hash_probe_after_ts") or 0.0)
                        except (TypeError, ValueError):
                            probe_after = 0.0
                        if probe_after > 0 and probe_after <= now:
                            # Exhausted retries still periodically re-probe the
                            # hash in-process so a permission fix recovers.
                            retry_reset = True
                        elif not retry_reset:
                            counts["unchanged"] += 1
                            continue
                    elif not retry_reset and not _retry_due(existing, now, cfg):
                        counts["unchanged"] += 1
                        continue
                try:
                    active_hash = compute_normalized_hash(asset.path)
                except SymlinkRejectedError as exc:
                    counts["rejected"] += 1
                    items.append(
                        _PreparedItem(
                            asset=asset,
                            action="failed",
                            content_hash="",
                            scan_reason=f"symlink_rejected: {exc}",
                            failure_kind="symlink_rejected",
                            retryable=False,
                        )
                    )
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[asset-scan] hash failed for %s: %s", asset.asset_id, exc)
                    counts["rejected"] += 1
                    retry_before = (
                        int(existing.get("retry_count") or 0)
                        if existing is not None and existing.get("hash_failed")
                        else 0
                    )
                    if retry_reset:
                        retry_before = 0
                    items.append(
                        _PreparedItem(
                            asset=asset,
                            action="failed",
                            content_hash="",
                            retry_count_before=retry_before,
                            scan_reason=f"asset_read_failed: {type(exc).__name__}",
                            failure_kind="asset_read_failed",
                            retryable=True,
                        )
                    )
                    continue
                if (
                    existing is not None
                    and existing.get("content_hash") == active_hash
                    and not existing.get("hash_failed")
                ):
                    status = str(existing.get("status") or "")
                    if status == "pending":
                        if key in inflight_keys:
                            counts["unchanged"] += 1
                            continue
                        reason = str(existing.get("scan_reason") or "pending_resume")
                        retry_before = int(existing.get("retry_count") or 0)
                    elif status in _RETRYABLE_STATUSES:
                        if retry_reset:
                            reason = "retry_reset"
                            retry_before = 0
                        elif _retry_due(existing, now, cfg):
                            if key in inflight_keys:
                                counts["unchanged"] += 1
                                continue
                            reason = "retry_scheduled"
                            retry_before = int(existing.get("retry_count") or 0)
                        else:
                            counts["unchanged"] += 1
                            continue
                    else:
                        counts["unchanged"] += 1
                        continue
                elif existing is None and not initialized:
                    counts["baseline"] += 1
                    items.append(
                        _PreparedItem(asset=asset, action="baseline", content_hash=active_hash)
                    )
                    continue
                else:
                    if not scan:
                        continue
                    if existing is not None and existing.get("hash_failed"):
                        reason = "retry_scheduled"
                        retry_before = (
                            0 if retry_reset else int(existing.get("retry_count") or 0)
                        )
                    elif existing is None:
                        reason = "new_asset"
                        retry_before = 0
                    else:
                        reason = "content_hash_changed"
                        retry_before = 0
                if not scan:
                    continue
                try:
                    snapshot = create_snapshot(asset.path, self.ledger.snapshot_root)
                    snapshot_hash = compute_normalized_hash(snapshot)
                except SymlinkRejectedError as exc:
                    counts["rejected"] += 1
                    items.append(
                        _PreparedItem(
                            asset=asset,
                            action="failed",
                            content_hash=active_hash,
                            scan_reason=f"symlink_rejected: {exc}",
                            failure_kind="symlink_rejected",
                            retryable=False,
                        )
                    )
                    continue
                except Exception:  # noqa: BLE001
                    logger.warning("[asset-scan] snapshot failed for %s", asset.asset_id, exc_info=True)
                    counts["rejected"] += 1
                    snap_retry_before = (
                        int(existing.get("retry_count") or 0)
                        if existing is not None and existing.get("content_hash") == active_hash
                        else 0
                    )
                    if retry_reset:
                        snap_retry_before = 0
                    items.append(
                        _PreparedItem(
                            asset=asset,
                            action="failed",
                            content_hash=active_hash,
                            retry_count_before=snap_retry_before,
                            scan_reason="snapshot_failed",
                            failure_kind="snapshot_failed",
                            retryable=True,
                        )
                    )
                    continue
                items.append(
                    _PreparedItem(
                        asset=asset,
                        action="pending",
                        content_hash=snapshot_hash,
                        snapshot=snapshot,
                        retry_count_before=retry_before,
                        scan_reason=reason,
                    )
                )
            roots_processed.append((root.root_id, True, initialized))
        return {
            "items": items,
            "roots": roots_processed,
            "counts": counts,
            "trigger": trigger,
        }

    def _apply_reconcile(self, prepared: Mapping[str, Any], cfg: ScanConfig) -> list[_PreparedItem]:
        items = prepared.get("items") or []
        roots_processed: list[tuple[str, bool, bool]] = prepared.get("roots") or []
        trigger = str(prepared.get("trigger") or "operation")
        cfg_key = _scanner_config_key(cfg)
        pending_out: list[_PreparedItem] = []
        roots_to_mark = [root_id for root_id, ok, initialized in roots_processed if ok and not initialized]
        if not items and not roots_to_mark:
            return pending_out

        def _mutate(data: dict[str, Any]) -> None:
            records = data.setdefault("records", {})
            roots = data.setdefault("roots", {})
            now_iso = _now_iso()
            for item in items:
                asset = item.asset
                key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
                existing = records.get(key) if isinstance(records.get(key), dict) else None
                base_record = {**existing} if existing else {}
                if item.action == "failed":
                    retry_fields = _completion_retry_fields(
                        "failed",
                        item.retry_count_before,
                        cfg,
                        boot_id=self._boot_id,
                        retryable=item.retryable,
                    )
                    is_hash_failure = item.failure_kind == "asset_read_failed"
                    if is_hash_failure and retry_fields.get("retry_exhausted"):
                        retry_fields["hash_probe_after_ts"] = time.time() + max(
                            0.01, float(cfg.hash_probe_seconds)
                        )
                    else:
                        retry_fields["hash_probe_after_ts"] = 0.0
                    fields = {
                        "name": asset.name,
                        "status": "failed",
                        "scan_reason": item.scan_reason,
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scan_profile": asset.scan_profile,
                        "scanner_source": "none",
                        "engine": "none",
                        "trigger": trigger,
                        "source_path": str(asset.path),
                        "content_hash": item.content_hash,
                        "hash_version": HASH_VERSION,
                        "failure_kind": item.failure_kind,
                        "hash_failed": is_hash_failure,
                        "scanner_config_key": cfg_key,
                        "retry_boot_id": self._boot_id,
                        **retry_fields,
                    }
                    record = {
                        **base_record,
                        **fields,
                        "asset_kind": asset.asset_kind,
                        "root_id": asset.root_id,
                        "asset_id": asset.asset_id,
                        "updated_at": now_iso,
                    }
                    record.setdefault("created_at", now_iso)
                    records[key] = record
                    continue
                if item.action == "baseline":
                    if existing is not None:
                        continue
                    fields = {
                        "name": asset.name,
                        "status": "untracked",
                        "scan_reason": "stock_baseline",
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scan_profile": asset.scan_profile,
                        "scanner_source": "none",
                        "engine": "none",
                        "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                        "audit_ref": "",
                        "content_hash": item.content_hash,
                        "hash_version": HASH_VERSION,
                        "trigger": trigger,
                        "source_path": str(asset.path),
                        "parent_asset_id": asset.parent_asset_id,
                        "parent_asset_kind": asset.parent_asset_kind,
                        "failure_kind": "",
                        "hash_failed": False,
                        "retry_count": 0,
                        "retry_exhausted": False,
                        "next_retry_at": "",
                        "next_retry_at_ts": 0.0,
                    }
                    record = {
                        **fields,
                        "asset_kind": asset.asset_kind,
                        "root_id": asset.root_id,
                        "asset_id": asset.asset_id,
                        "updated_at": now_iso,
                        "created_at": now_iso,
                    }
                    records[key] = record
                    continue
                if item.action == "pending":
                    if (
                        existing is not None
                        and existing.get("content_hash") == item.content_hash
                        and existing.get("status") in {"passed", "generic_observed", "finding_present", "untracked"}
                    ):
                        continue
                    fields = {
                        "name": asset.name,
                        "status": "pending",
                        "scan_reason": item.scan_reason or "pending_resume",
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scan_profile": asset.scan_profile,
                        "scanner_source": "none",
                        "engine": "none",
                        "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                        "audit_ref": "",
                        "content_hash": item.content_hash,
                        "hash_version": HASH_VERSION,
                        "trigger": trigger,
                        "source_path": str(asset.path),
                        "parent_asset_id": asset.parent_asset_id,
                        "parent_asset_kind": asset.parent_asset_kind,
                        "failure_kind": "",
                        "hash_failed": False,
                        "scanner_config_key": cfg_key,
                        "retry_boot_id": self._boot_id,
                        "retry_count": int(item.retry_count_before),
                        "retry_exhausted": False,
                        "next_retry_at": "",
                        "next_retry_at_ts": 0.0,
                    }
                    record = {
                        **base_record,
                        **fields,
                        "asset_kind": asset.asset_kind,
                        "root_id": asset.root_id,
                        "asset_id": asset.asset_id,
                        "updated_at": now_iso,
                    }
                    record.setdefault("created_at", now_iso)
                    records[key] = record
                    pending_out.append(item)
            for root_id in roots_to_mark:
                roots[root_id] = {"initialized_at": now_iso}

        self.ledger.update_batch(_mutate)
        return pending_out

    # ── publish artifact persistence and background scanning ───────────────

    def _publish_artifact_path(self, source_sha256: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(source_sha256 or ""))[:48] or "artifact"
        return self.ledger.directory / "publish_artifacts" / f"{safe}.zip"

    @staticmethod
    def _write_publish_artifact(path: Path, data: bytes, *, max_bytes: int | None = None) -> None:
        if max_bytes is not None and len(data) > int(max_bytes):
            raise ScanLimitError("archive_too_large")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(prefix=".pub-", suffix=".zip", dir=path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_name, path)
        finally:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass

    @staticmethod
    def _cleanup_publish_artifact(path: Path) -> None:
        try:
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError:
            pass

    def _cleanup_publish_artifact_if_unused(
        self,
        asset_kind: str,
        asset_id: str,
        token: str,
        path: Path,
    ) -> None:
        """Delete terminal artifact bytes unless another live record shares the path.

        Multiple versions of the same content share the sha-derived path; a
        terminal record must not unlink bytes a still-pending/retryable record
        of another version needs for retry/heal.
        """

        try:
            data = self.ledger.snapshot()
            records = data.get("records", {}) if isinstance(data.get("records"), dict) else {}
            for rec in records.values():
                if not isinstance(rec, dict) or rec.get("root_id") != PUBLISH_ROOT_ID:
                    continue
                if rec.get("asset_kind") == asset_kind and rec.get("asset_id") == asset_id:
                    continue
                other_token = str(rec.get("source_artifact_sha256") or "")
                if not other_token or self._publish_artifact_path(other_token) != path:
                    continue
                if rec.get("superseded"):
                    continue
                status = str(rec.get("status") or "")
                if status == "pending" or (status in _RETRYABLE_STATUSES and not rec.get("retry_exhausted")):
                    return
        except Exception:  # noqa: BLE001 - cannot verify; keep bytes rather than risk breaking retry
            logger.debug("[asset-scan] publish artifact cleanup protection check failed", exc_info=True)
            return
        self._cleanup_publish_artifact(path)

    @staticmethod
    def _publish_terminal(status: str, retry_fields: Mapping[str, Any]) -> bool:
        if status == "pending":
            return False
        if status in _RETRYABLE_STATUSES:
            return bool(retry_fields.get("retry_exhausted"))
        return True

    def _publish_fields(
        self,
        pseudo: DiscoveredAsset,
        source_sha: str,
        *,
        version: str = "",
        trigger: str = "publish",
    ) -> dict[str, Any]:
        return {
            "name": pseudo.name,
            "version": version,
            "source_artifact_sha256": source_sha,
            "scan_profile": pseudo.scan_profile,
            "trigger": trigger,
            "hash_version": HASH_VERSION,
            "publish_artifact_path": str(self._publish_artifact_path(source_sha)),
        }

    def _ensure_publish_placeholder(
        self,
        pseudo: DiscoveredAsset,
        fields: Mapping[str, Any],
        pending_fields: Mapping[str, Any],
        *,
        timeout: float = DEFAULT_PUBLISH_PLACEHOLDER_TIMEOUT_SECONDS,
    ) -> str:
        """Write the pending placeholder; returns ok/timeout/superseded/stale."""

        token = str(fields.get("source_artifact_sha256") or "")
        try:
            req_ts = float(fields.get("publish_requested_at_ts") or 0.0)
        except (TypeError, ValueError):
            req_ts = 0.0
        request_id = str(fields.get("publish_request_id") or "")
        if not request_id:
            request_id = uuid.uuid4().hex
            if isinstance(fields, dict):
                fields["publish_request_id"] = request_id
        try:
            request_seq = int(fields.get("publish_request_seq") or 0)
        except (TypeError, ValueError):
            request_seq = 0
        if request_seq <= 0:
            request_seq = _next_publish_seq()
            if isinstance(fields, dict):
                fields["publish_request_seq"] = request_seq
        merged = {**dict(fields), **dict(pending_fields)}
        return self.ledger.begin_publish_record(
            pseudo.asset_kind,
            pseudo.root_id,
            pseudo.asset_id,
            pseudo.name,
            token,
            req_ts,
            merged,
            request_id=request_id,
            request_seq=request_seq,
            timeout=timeout,
        )

    def _ensure_publish_overlay_pending(
        self,
        pseudo: DiscoveredAsset,
        fields: Mapping[str, Any],
        cfg: ScanConfig,
        *,
        reason: str = "publish_artifact_pending",
    ) -> dict[str, Any]:
        """Keep the pending overlay visible while the ledger writer lock is busy."""

        key = self.ledger._key(pseudo.asset_kind, pseudo.root_id, pseudo.asset_id)
        existing = self._publish_pending_overlay.get(key)
        if isinstance(existing, dict) and isinstance(existing.get("summary"), dict):
            return existing["summary"]
        try:
            req_ts = float(fields.get("publish_requested_at_ts") or 0.0)
        except (TypeError, ValueError):
            req_ts = 0.0
        try:
            req_seq = int(fields.get("publish_request_seq") or 0)
        except (TypeError, ValueError):
            req_seq = 0
        now_iso = _iso_from_ts(req_ts) if req_ts > 0 else _now_iso()
        summary = {
            "requested": cfg.requested,
            "enabled": cfg.enabled,
            "effective": cfg.effective,
            "scan_status": "pending",
            "scan_reason": reason,
            "risk_level": "unknown",
            "coverage_level": "partial",
            "scanner_source": "none",
            "scan_profile": pseudo.scan_profile,
            "flow_used": "",
            "retry_count": int(fields.get("retry_count") or 0),
            "next_retry_at": "",
            "retry_exhausted": False,
            "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
            "audit_ref": "",
            "updated_at": now_iso,
        }
        self._publish_pending_overlay[key] = {
            "summary": summary,
            "asset_kind": pseudo.asset_kind,
            "name": pseudo.name,
            "asset_id": pseudo.asset_id,
            "root_id": pseudo.root_id,
            "request_id": str(fields.get("publish_request_id") or ""),
            "requested_at_ts": req_ts,
            "requested_seq": req_seq,
        }
        return summary

    def _mark_publish_overlay_failed(
        self,
        pseudo: DiscoveredAsset,
        fields: Mapping[str, Any],
        cfg: ScanConfig,
        *,
        reason: str,
    ) -> None:
        """Mark the in-memory publish overlay failed when deferred retry gives up."""

        summary = dict(self._ensure_publish_overlay_pending(pseudo, fields, cfg))
        summary.update(
            {
                "scan_status": "failed",
                "scan_reason": reason,
                "risk_level": "unknown",
                "coverage_level": "partial",
                "retry_exhausted": True,
                "updated_at": _now_iso(),
            }
        )
        key = self.ledger._key(pseudo.asset_kind, pseudo.root_id, pseudo.asset_id)
        entry = self._publish_pending_overlay.get(key)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry["summary"] = summary
        entry["asset_kind"] = pseudo.asset_kind
        entry["name"] = pseudo.name
        entry["asset_id"] = pseudo.asset_id
        entry["root_id"] = pseudo.root_id
        entry["request_id"] = str(fields.get("publish_request_id") or "")
        entry["fields"] = dict(fields)
        entry["failed_at_ts"] = time.time()
        self._publish_pending_overlay[key] = entry
        self._publish_overlay_keep.add(key)

    def _clear_publish_overlay_if_matches(self, key: str, request_id: str) -> None:
        entry = self._publish_pending_overlay.get(key)
        if not isinstance(entry, dict):
            return
        entry_request = str(entry.get("request_id") or "")
        if request_id and entry_request and entry_request != request_id:
            return
        self._publish_pending_overlay.pop(key, None)
        self._publish_overlay_keep.discard(key)

    async def _maintain_publish_overlays(self, cfg: ScanConfig) -> None:
        """Best-effort persist abandoned failed overlays, then TTL-prune them."""

        now = time.time()
        for key in list(self._publish_overlay_keep):
            entry = self._publish_pending_overlay.get(key)
            if not isinstance(entry, dict):
                self._publish_overlay_keep.discard(key)
                continue
            fields = entry.get("fields")
            asset_kind = str(entry.get("asset_kind") or "")
            asset_id = str(entry.get("asset_id") or "")
            if isinstance(fields, dict) and asset_kind and asset_id:
                req_ts = float(fields.get("publish_requested_at_ts") or 0.0)
                req_seq = int(fields.get("publish_request_seq") or 0)
                req_id = str(fields.get("publish_request_id") or "")
                record_fields = {
                    **fields,
                    "status": "failed",
                    "scan_reason": "publish_artifact_lock_timeout",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "failure_kind": "publish_artifact_lock_timeout",
                    "retry_count": int(fields.get("retry_count") or 0),
                    "retry_exhausted": True,
                    "next_retry_at": "",
                    "next_retry_at_ts": 0.0,
                }
                try:
                    status = await asyncio.to_thread(
                        self.ledger.begin_publish_record,
                        asset_kind,
                        str(entry.get("root_id") or PUBLISH_ROOT_ID),
                        asset_id,
                        str(entry.get("name") or ""),
                        str(fields.get("source_artifact_sha256") or ""),
                        req_ts,
                        record_fields,
                        request_id=req_id,
                        request_seq=req_seq,
                        timeout=0.05,
                    )
                except Exception:  # noqa: BLE001
                    status = PUBLISH_BEGIN_IO_ERROR
                if status in {PUBLISH_BEGIN_OK, PUBLISH_BEGIN_SUPERSEDED, PUBLISH_BEGIN_STALE}:
                    self._publish_overlay_keep.discard(key)
                    self._publish_pending_overlay.pop(key, None)
                    continue
            failed_at = float(entry.get("failed_at_ts") or entry.get("requested_at_ts") or 0.0)
            if failed_at and now - failed_at >= DEFAULT_PUBLISH_ABANDONED_OVERLAY_TTL_SECONDS:
                self._publish_overlay_keep.discard(key)
                self._publish_pending_overlay.pop(key, None)

    @staticmethod
    def _publish_placeholder_attempt_timeout(cfg: ScanConfig) -> float:
        # One short lock attempt in the task; a busy lock defers to the worker
        # instead of holding an in-flight slot / worker thread for 30s x retries.
        return min(0.5, max(0.01, float(cfg.publish_placeholder_timeout_seconds)))

    async def _establish_publish_placeholder(
        self,
        pseudo: DiscoveredAsset,
        fields: dict[str, Any],
        pending_fields: dict[str, Any],
        cfg: ScanConfig,
        key: str,
        artifact_bytes: bytes,
        retry_count_before: int,
    ) -> str:
        """Write the pending placeholder once; on busy lock defer to the worker.

        Returns ``ok``, ``superseded``, ``stale``, ``deferred`` or ``overflow``.
        On lock timeout/IO error the overlay stays visible and the job is handed
        to the bounded deferred retry worker so the publish scan is never
        silently dropped.
        """

        timeout = self._publish_placeholder_attempt_timeout(cfg)
        status = await asyncio.to_thread(
            self._ensure_publish_placeholder,
            pseudo,
            fields,
            pending_fields,
            timeout=timeout,
        )
        if status not in {PUBLISH_BEGIN_TIMEOUT, PUBLISH_BEGIN_IO_ERROR}:
            return status
        self._ensure_publish_overlay_pending(pseudo, fields, cfg)
        total_bytes = sum(
            len(entry.get("artifact_bytes") or b"")
            for entry in self._deferred_publish.values()
            if isinstance(entry, dict)
        )
        if (
            len(self._deferred_publish) >= DEFAULT_PUBLISH_DEFERRED_MAX_ENTRIES
            or total_bytes + len(artifact_bytes) > DEFAULT_PUBLISH_DEFERRED_MAX_BYTES
        ):
            logger.warning(
                "[asset-scan] deferred publish queue full; marking %s failed",
                pseudo.asset_id,
            )
            self._mark_publish_overlay_failed(
                pseudo,
                fields,
                cfg,
                reason="publish_artifact_lock_timeout",
            )
            return "overflow"
        now_mono = time.monotonic()
        self._deferred_publish[key] = {
            "pseudo": pseudo,
            "artifact_bytes": artifact_bytes,
            "fields": dict(fields),
            "pending_fields": dict(pending_fields),
            "cfg": cfg,
            "key": key,
            "retry_count_before": retry_count_before,
            "attempts": 0,
            "backoff": 0.2,
            "next_try_mono": now_mono + 0.2,
            "expire_mono": now_mono + 600.0,
        }
        self._ensure_deferred_publish_worker()
        return "deferred"

    def _ensure_deferred_publish_worker(self) -> None:
        task = self._deferred_publish_worker
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(
            self._run_deferred_publish_worker(), name="asset-scan-publish-deferred"
        )
        self._deferred_publish_worker = task
        self._tasks.add(task)

    async def _publish_request_still_latest(
        self,
        pseudo: DiscoveredAsset,
        fields: Mapping[str, Any],
    ) -> bool:
        """Confirm this request id/seq/ts is still the newest for the asset name."""

        req_id = str(fields.get("publish_request_id") or "")
        try:
            req_seq = int(fields.get("publish_request_seq") or 0)
        except (TypeError, ValueError):
            req_seq = 0
        try:
            req_ts = float(fields.get("publish_requested_at_ts") or 0.0)
        except (TypeError, ValueError):
            req_ts = 0.0
        order = (req_ts, req_seq)
        if not req_id:
            return False
        for entry in list(self._publish_pending_overlay.values()):
            if not isinstance(entry, dict) or entry.get("asset_kind") != pseudo.asset_kind:
                continue
            if not self.ledger._publish_name_matches(
                pseudo.name, {"asset_id": f"{entry.get('name') or ''}@"}
            ):
                continue
            if str(entry.get("request_id") or "") == req_id:
                continue
            try:
                entry_order = (
                    float(entry.get("requested_at_ts") or 0.0),
                    int(entry.get("requested_seq") or 0),
                )
            except (TypeError, ValueError):
                entry_order = (0.0, 0)
            if entry_order > order:
                return False

        def _check_ledger() -> bool:
            own = self.ledger.get_record(pseudo.asset_kind, pseudo.root_id, pseudo.asset_id)
            if not isinstance(own, dict) or own.get("superseded"):
                return False
            if str(own.get("publish_request_id") or "") != req_id:
                return False
            if self.ledger._publish_order_key(own) != order:
                return False
            newest = self.ledger.find_publish_record(pseudo.asset_kind, pseudo.name)
            if newest is None:
                return False
            if self.ledger._publish_order_key(newest) != order:
                return False
            return str(newest.get("publish_request_id") or "") in ("", req_id)

        return bool(await asyncio.to_thread(_check_ledger))

    async def _run_deferred_publish_worker(self) -> None:
        try:
            while self._deferred_publish:
                now_mono = time.monotonic()
                due = [
                    float(entry.get("next_try_mono") or 0.0)
                    for entry in self._deferred_publish.values()
                    if isinstance(entry, dict)
                ]
                sleep_for = min(due) - now_mono if due else 0.2
                await asyncio.sleep(min(0.5, max(0.01, sleep_for)))
                now_mono = time.monotonic()
                for key, entry in list(self._deferred_publish.items()):
                    if not isinstance(entry, dict) or self._deferred_publish.get(key) is not entry:
                        continue
                    if now_mono < float(entry.get("next_try_mono") or 0.0):
                        continue
                    cfg = entry["cfg"]
                    pseudo = entry["pseudo"]
                    fields = entry["fields"]
                    try:
                        status = await asyncio.to_thread(
                            self._ensure_publish_placeholder,
                            pseudo,
                            fields,
                            entry["pending_fields"],
                            timeout=self._publish_placeholder_attempt_timeout(cfg),
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - keep bounded retry; never kill worker loop
                        logger.warning(
                            "[asset-scan] deferred publish placeholder error for %s",
                            pseudo.asset_id,
                            exc_info=True,
                        )
                        status = PUBLISH_BEGIN_IO_ERROR
                    # A slow write may have finished after a newer enqueue for the
                    # same key replaced this deferred entry.  Re-check identity
                    # after every await before touching deferred/overlay/tasks.
                    if self._deferred_publish.get(key) is not entry:
                        continue
                    request_id = str(fields.get("publish_request_id") or "")
                    if status == PUBLISH_BEGIN_OK:
                        still_latest = await self._publish_request_still_latest(pseudo, fields)
                        if self._deferred_publish.get(key) is not entry:
                            continue
                        if not still_latest:
                            self._deferred_publish.pop(key, None)
                            self._clear_publish_overlay_if_matches(key, request_id)
                            continue
                        self._deferred_publish.pop(key, None)
                        if key in self._publish_tasks or key in self._queued_publish_keys:
                            continue
                        if self._active_slots() >= max(1, int(cfg.max_inflight_scans)):
                            self._publish_queue.append(
                                (
                                    pseudo,
                                    entry["artifact_bytes"],
                                    fields,
                                    cfg,
                                    key,
                                    int(entry.get("retry_count_before") or 0),
                                )
                            )
                            self._queued_publish_keys.add(key)
                        else:
                            self._start_publish_task(
                                pseudo,
                                entry["artifact_bytes"],
                                fields,
                                cfg,
                                key,
                                int(entry.get("retry_count_before") or 0),
                            )
                    elif status in {PUBLISH_BEGIN_SUPERSEDED, PUBLISH_BEGIN_STALE}:
                        self._deferred_publish.pop(key, None)
                        self._clear_publish_overlay_if_matches(key, request_id)
                    else:
                        entry["attempts"] = int(entry.get("attempts") or 0) + 1
                        if (
                            entry["attempts"] >= DEFAULT_PUBLISH_DEFERRED_MAX_ATTEMPTS
                            or now_mono >= float(entry.get("expire_mono") or 0.0)
                        ):
                            self._deferred_publish.pop(key, None)
                            logger.warning(
                                "[asset-scan] deferred publish placeholder gave up for %s (%s)",
                                pseudo.asset_id,
                                status,
                            )
                            self._mark_publish_overlay_failed(
                                pseudo,
                                fields,
                                cfg,
                                reason="publish_artifact_lock_timeout",
                            )
                        else:
                            backoff = min(
                                DEFAULT_PUBLISH_DEFERRED_BACKOFF_MAX_SECONDS,
                                max(0.2, float(entry.get("backoff") or 0.2) * 2),
                            )
                            entry["backoff"] = backoff
                            entry["next_try_mono"] = time.monotonic() + backoff
        except asyncio.CancelledError:
            raise
        finally:
            current_task = asyncio.current_task()
            if current_task is not None:
                self._tasks.discard(current_task)
            self._deferred_publish_worker = None
            if self._deferred_publish:
                try:
                    self._ensure_deferred_publish_worker()
                except RuntimeError:
                    pass

    async def _run_publish_scan(
        self,
        pseudo: DiscoveredAsset,
        artifact_bytes: bytes,
        fields: dict[str, Any],
        cfg: ScanConfig,
        key: str,
        retry_count_before: int = 0,
    ) -> None:
        asset_kind = pseudo.asset_kind
        root_id = pseudo.root_id
        asset_id = pseudo.asset_id
        token = str(fields.get("source_artifact_sha256") or "")
        artifact_path = self._publish_artifact_path(token)
        cfg_key = _scanner_config_key(cfg)

        async def _cas(extra: dict[str, Any]) -> bool:
            payload = {
                **fields,
                "scanner_config_key": cfg_key,
                "retry_boot_id": self._boot_id,
                **extra,
            }
            return bool(
                await asyncio.to_thread(
                    self.ledger.update_publish_if_token,
                    asset_kind,
                    root_id,
                    asset_id,
                    token,
                    payload,
                )
            )

        def _pending_fields(*, reason: str, content_hash: str = "") -> dict[str, Any]:
            now_ts = time.time()
            return {
                "status": "pending",
                "scan_reason": reason,
                "risk_level": "unknown",
                "coverage_level": "partial",
                "scanner_source": "none",
                "engine": "none",
                "content_hash": content_hash,
                "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                "audit_ref": "",
                "failure_kind": "",
                "pending_since_ts": now_ts,
                "pending_since": _iso_from_ts(now_ts),
                "retry_count": int(retry_count_before),
                "retry_exhausted": False,
                "next_retry_at": "",
                "next_retry_at_ts": 0.0,
            }

        try:
            # Placeholder first (so prune sees the active token) and size check
            # before touching disk: oversize artifacts are never written.
            placeholder_status = await self._establish_publish_placeholder(
                pseudo,
                fields,
                _pending_fields(reason="publish_artifact_pending"),
                cfg,
                key,
                artifact_bytes,
                retry_count_before,
            )
            if placeholder_status != PUBLISH_BEGIN_OK:
                # superseded/stale -> drop; deferred -> overlay kept and worker
                # will persist pending + start the scan once the lock is free.
                return
            if len(artifact_bytes) > cfg.max_archive_bytes:
                raise ScanLimitError("archive_too_large")
            await asyncio.to_thread(
                self._write_publish_artifact,
                artifact_path,
                artifact_bytes,
                max_bytes=cfg.max_archive_bytes,
            )
            content_hash = await asyncio.to_thread(
                compute_zip_normalized_hash,
                artifact_bytes,
                max_members=cfg.max_members,
                max_total_bytes=cfg.max_archive_bytes,
            )
            if not await _cas(_pending_fields(reason="publish_artifact_pending", content_hash=content_hash)):
                return
            outcome = await self._invoke_scanner(pseudo, artifact_bytes, cfg)
            classified = classify_scan_outcome(pseudo, outcome, cfg)
            status = str(classified.get("status") or "failed")
            retry_fields = self._retry_fields(status, retry_count_before, cfg)
            applied = await _cas(
                {
                    **classified,
                    "content_hash": content_hash,
                    "source_path": "",
                    "pending_since_ts": 0.0,
                    "pending_since": "",
                    "failure_kind": "",
                    **retry_fields,
                }
            )
            if applied and self._publish_terminal(status, retry_fields):
                await asyncio.to_thread(
                    self._cleanup_publish_artifact_if_unused,
                    asset_kind,
                    asset_id,
                    token,
                    artifact_path,
                )
        except asyncio.CancelledError:
            raise
        except (ScanLimitError, SymlinkRejectedError) as exc:
            reason = str(exc) if isinstance(exc, ScanLimitError) else f"symlink_rejected: {exc}"
            applied = await _cas(
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": reason,
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                    "pending_since_ts": 0.0,
                    "pending_since": "",
                    "failure_kind": reason,
                    **_non_retryable_fields(retry_count_before),
                }
            )
            if applied:
                await asyncio.to_thread(
                    self._cleanup_publish_artifact_if_unused,
                    asset_kind,
                    asset_id,
                    token,
                    artifact_path,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[asset-scan] publish artifact scan failed for %s: %s", asset_id, exc, exc_info=True)
            retry_fields = self._retry_fields("failed", retry_count_before, cfg)
            applied = await _cas(
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": f"scan_exception: {type(exc).__name__}",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                    "pending_since_ts": 0.0,
                    "pending_since": "",
                    "failure_kind": "publish_scan_exception",
                    **retry_fields,
                }
            )
            if applied and self._publish_terminal("failed", retry_fields):
                await asyncio.to_thread(
                    self._cleanup_publish_artifact_if_unused,
                    asset_kind,
                    asset_id,
                    token,
                    artifact_path,
                )

    async def _run_publish_job(
        self,
        pseudo: DiscoveredAsset,
        source: Any,
        fields: dict[str, Any],
        cfg: ScanConfig,
        key: str,
        retry_count_before: int,
    ) -> None:
        if isinstance(source, Path):
            try:
                data = await asyncio.to_thread(source.read_bytes)
            except Exception:  # noqa: BLE001
                token = str(fields.get("source_artifact_sha256") or "")
                await asyncio.to_thread(
                    self.ledger.update_publish_if_token,
                    pseudo.asset_kind,
                    pseudo.root_id,
                    pseudo.asset_id,
                    token,
                    {
                        **fields,
                        "status": "failed",
                        "scan_reason": "publish_artifact_unavailable",
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scanner_source": "none",
                        "engine": "none",
                        "content_hash": "",
                        "pending_since_ts": 0.0,
                        "pending_since": "",
                        **_non_retryable_fields(retry_count_before),
                    },
                )
                return
            await self._run_publish_scan(
                pseudo, data, fields, cfg, key, retry_count_before
            )
            return
        await self._run_publish_scan(pseudo, source, fields, cfg, key, retry_count_before)

    def _start_publish_task(
        self,
        pseudo: DiscoveredAsset,
        source: Any,
        fields: dict[str, Any],
        cfg: ScanConfig,
        key: str,
        retry_count_before: int,
    ) -> None:
        task = asyncio.create_task(
            self._run_publish_job(pseudo, source, fields, cfg, key, retry_count_before),
            name=f"asset-scan-publish-{pseudo.asset_id}",
        )
        self._publish_tasks[key] = task
        self._tasks.add(task)

        def _done(t: asyncio.Task, _key: str = key) -> None:
            self._on_publish_done(_key, t)

        task.add_done_callback(_done)

    def _on_publish_done(self, key: str, task: asyncio.Task) -> None:
        if self._publish_tasks.get(key) is task:
            self._publish_tasks.pop(key, None)
            if key not in self._deferred_publish and key not in self._publish_overlay_keep:
                self._publish_pending_overlay.pop(key, None)
        self._tasks.discard(task)
        self._drain_queues()

    def _prepare_publish_heal(
        self, cfg: ScanConfig, active_keys: set[str]
    ) -> list[dict[str, Any]]:
        now = time.time()
        cfg_key = _scanner_config_key(cfg)
        data = self.ledger.snapshot()
        records = data.get("records", {}) if isinstance(data.get("records"), dict) else {}
        actions: list[dict[str, Any]] = []
        for rec in records.values():
            if not isinstance(rec, dict):
                continue
            if rec.get("root_id") != PUBLISH_ROOT_ID:
                continue
            if rec.get("superseded"):
                continue
            asset_kind = str(rec.get("asset_kind") or "")
            if asset_kind not in SUPPORTED_ASSET_KINDS:
                continue
            key = self.ledger._key(asset_kind, PUBLISH_ROOT_ID, str(rec.get("asset_id") or ""))
            if key in active_keys:
                continue
            token = str(rec.get("source_artifact_sha256") or "")
            if not token:
                continue
            artifact_path = self._publish_artifact_path(token)
            exists = artifact_path.is_file()
            status = str(rec.get("status") or "")
            retry_before = int(rec.get("retry_count") or 0)
            if status == "pending":
                try:
                    pending_ts = float(rec.get("pending_since_ts") or 0.0)
                except (TypeError, ValueError):
                    pending_ts = 0.0
                if pending_ts <= 0:
                    pending_ts = now
                if now - pending_ts < max(0.01, float(cfg.publish_pending_timeout_seconds)):
                    continue
                if exists:
                    fields = {
                        "status": "failed",
                        "scan_reason": "publish_artifact_timeout",
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scanner_source": "none",
                        "engine": "none",
                        "pending_since_ts": 0.0,
                        "pending_since": "",
                        "failure_kind": "publish_artifact_timeout",
                        "scanner_config_key": cfg_key,
                        **_completion_retry_fields(
                            "failed", retry_before, cfg, boot_id=self._boot_id
                        ),
                    }
                else:
                    fields = {
                        "status": "failed",
                        "scan_reason": "publish_artifact_unavailable",
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scanner_source": "none",
                        "engine": "none",
                        "pending_since_ts": 0.0,
                        "pending_since": "",
                        "failure_kind": "publish_artifact_unavailable",
                        "scanner_config_key": cfg_key,
                        **_non_retryable_fields(retry_before),
                    }
                actions.append(
                    {"action": "update", "rec": rec, "token": token, "fields": fields}
                )
                continue
            if status in _RETRYABLE_STATUSES:
                if rec.get("retry_exhausted") and not exists:
                    # Terminal failure whose artifact bytes were already
                    # pruned: keep the original reason instead of rewriting
                    # it to publish_artifact_unavailable on restart.
                    continue
                reset = _retry_reset_allowed(rec, cfg, cfg_key, self._boot_id)
                if not reset and not _retry_due(rec, now, cfg):
                    continue
                if not exists:
                    actions.append(
                        {
                            "action": "update",
                            "rec": rec,
                            "token": token,
                            "fields": {
                                "status": "failed",
                                "scan_reason": "publish_artifact_unavailable",
                                "pending_since_ts": 0.0,
                                "pending_since": "",
                                "failure_kind": "publish_artifact_unavailable",
                                "scanner_config_key": cfg_key,
                                **_non_retryable_fields(retry_before),
                            },
                        }
                    )
                    continue
                next_retry = 0 if reset else retry_before
                now_ts = now
                fields = {
                    "status": "pending",
                    "scan_reason": "publish_artifact_pending",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": str(rec.get("content_hash") or ""),
                    "pending_since_ts": now_ts,
                    "pending_since": _iso_from_ts(now_ts),
                    "retry_count": next_retry,
                    "retry_exhausted": False,
                    "next_retry_at": "",
                    "next_retry_at_ts": 0.0,
                    "scanner_config_key": cfg_key,
                    "retry_boot_id": self._boot_id,
                }
                actions.append(
                    {
                        "action": "retry",
                        "rec": rec,
                        "token": token,
                        "fields": fields,
                        "artifact_path": self._publish_artifact_path(token),
                        "retry_before": next_retry,
                    }
                )
        return actions

    async def _apply_publish_heal(
        self, actions: list[dict[str, Any]], cfg: ScanConfig
    ) -> None:
        pending_retries: list[tuple[DiscoveredAsset, Path, dict[str, Any], str, int]] = []
        for action in actions:
            rec = action["rec"]
            token = str(action["token"])
            artifact_path = self._publish_artifact_path(token)
            update_fields = dict(action["fields"])
            if action.get("action") == "update" and rec.get("publish_artifact_size") is not None:
                update_fields.setdefault("publish_artifact_size", rec.get("publish_artifact_size"))
            ok = await asyncio.to_thread(
                self.ledger.update_publish_if_token,
                rec["asset_kind"],
                PUBLISH_ROOT_ID,
                rec["asset_id"],
                token,
                update_fields,
            )
            if not ok:
                continue
            if action.get("action") == "update":
                status = str(update_fields.get("status") or "")
                if self._publish_terminal(status, update_fields):
                    await asyncio.to_thread(
                        self._cleanup_publish_artifact_if_unused,
                        str(rec.get("asset_kind") or ""),
                        str(rec.get("asset_id") or ""),
                        token,
                        artifact_path,
                    )
                continue
            fields = {
                "name": rec.get("name") or rec.get("asset_id"),
                "version": rec.get("version") or "",
                "source_artifact_sha256": token,
                "scan_profile": rec.get("scan_profile") or "",
                "trigger": rec.get("trigger") or PUBLISH_ROOT_ID,
                "hash_version": HASH_VERSION,
                "publish_artifact_path": str(artifact_path),
                "publish_artifact_size": rec.get("publish_artifact_size") or 0,
                "publish_requested_at_ts": rec.get("publish_requested_at_ts") or time.time(),
                "publish_request_seq": rec.get("publish_request_seq") or 0,
                "publish_request_id": rec.get("publish_request_id") or "",
            }
            pseudo = DiscoveredAsset(
                asset_kind=str(rec["asset_kind"]),
                root_id=PUBLISH_ROOT_ID,
                asset_id=str(rec["asset_id"]),
                name=str(fields["name"]),
                path=Path(str(fields["name"])),
                scan_profile=str(fields["scan_profile"]) or mod_profile_for(str(rec["asset_kind"])),
                target_kind="package" if rec["asset_kind"] == ASSET_KIND_AGENT_MCP else "skill",
            )
            pending_retries.append(
                (pseudo, Path(action["artifact_path"]), fields, str(rec["asset_kind"]), int(action.get("retry_before") or 0))
            )
        for pseudo, path, fields, _kind, retry_before in pending_retries:
            key = self.ledger._key(pseudo.asset_kind, pseudo.root_id, pseudo.asset_id)
            if (
                key in self._publish_tasks
                or key in self._queued_publish_keys
                or key in self._deferred_publish
            ):
                continue
            if self._active_slots() >= max(1, int(cfg.max_inflight_scans)):
                self._publish_queue.append((pseudo, path, fields, cfg, key, retry_before))
                self._queued_publish_keys.add(key)
            else:
                self._start_publish_task(pseudo, path, fields, cfg, key, retry_before)
        self._drain_queues()

    # ── reconcile entry points ─────────────────────────────────────────────

    async def _reconcile_locked(
        self,
        trigger: str,
        *,
        roots: list[RootSpec] | None = None,
        wait: bool = False,
        scan: bool = True,
    ) -> dict[str, Any]:
        cfg = self.config()
        if not cfg.enabled:
            return {
                "requested": cfg.requested,
                "enabled": False,
                "effective": "off",
                "trigger": trigger,
                "discovered": 0,
                "baseline": 0,
                "scheduled": 0,
                "unchanged": 0,
                "rejected": 0,
            }
        if not self._cleanup_done:
            self._cleanup_done = True
            try:
                await asyncio.to_thread(self.cleanup_stale_snapshots)
            except Exception:  # noqa: BLE001
                logger.debug("[asset-scan] stale snapshot cleanup failed", exc_info=True)
        root_specs = roots if roots is not None else await asyncio.to_thread(self._roots_provider)
        inflight_keys = (
            set(self._inflight) | set(self._publish_tasks) | set(self._deferred_publish)
        )
        prepared = await asyncio.to_thread(
            self._prepare_reconcile, root_specs, trigger, scan, cfg, inflight_keys
        )
        try:
            pending = await asyncio.to_thread(self._apply_reconcile, prepared, cfg)
        except BaseException:
            for item in prepared.get("items") or []:
                snapshot = getattr(item, "snapshot", None)
                if snapshot is not None:
                    shutil.rmtree(snapshot, ignore_errors=True)
            raise
        counts = {
            "requested": cfg.requested,
            "enabled": True,
            "effective": cfg.effective,
            "trigger": trigger,
            **prepared["counts"],
        }
        for item in pending:
            if item.snapshot is not None and self._spawn_scan(
                item.snapshot, item.asset, item.content_hash, cfg, item.retry_count_before
            ):
                counts["scheduled"] += 1
        self._drain_queues()
        try:
            heal_actions = await asyncio.to_thread(
                self._prepare_publish_heal,
                cfg,
                set(self._inflight)
                | set(self._publish_tasks)
                | set(self._queued_publish_keys)
                | set(self._deferred_publish),
            )
            if heal_actions:
                await self._apply_publish_heal(heal_actions, cfg)
        except Exception:  # noqa: BLE001
            logger.warning("[asset-scan] publish self-heal failed", exc_info=True)
        if trigger in {"startup", "periodic"}:
            try:
                await asyncio.to_thread(
                    self.cleanup_publish_artifacts,
                    ttl_seconds=cfg.publish_artifact_ttl_seconds,
                    max_total_bytes=cfg.publish_artifact_max_bytes,
                )
            except Exception:  # noqa: BLE001
                logger.debug("[asset-scan] publish artifact cleanup failed", exc_info=True)
            try:
                await self._maintain_publish_overlays(cfg)
            except Exception:  # noqa: BLE001
                logger.debug("[asset-scan] publish overlay maintenance failed", exc_info=True)
        if wait:
            current = asyncio.current_task()
            while True:
                await self._flush_pending_updates_once()
                self._drain_queues()
                tasks = [
                    task
                    for task in list(self._tasks)
                    if task is not current
                    and not task.done()
                    and task is not self._deferred_publish_worker
                ]
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                    continue
                flusher = self._flush_task
                if flusher is not None and flusher is not current and not flusher.done():
                    await asyncio.gather(flusher, return_exceptions=True)
                    continue
                if self._pending_updates:
                    continue
                if self._scan_queue or self._publish_queue:
                    self._drain_queues()
                    continue
                break
        return counts

    async def reconcile(
        self,
        trigger: str = "manual",
        *,
        roots: list[RootSpec] | None = None,
        wait: bool = False,
        scan: bool = True,
    ) -> dict[str, Any]:
        self._loop = asyncio.get_running_loop()
        async with self._reconcile_lock:
            return await self._reconcile_locked(trigger, roots=roots, wait=wait, scan=scan)

    def _schedule_on_loop(self, trigger: str) -> None:
        self._loop = asyncio.get_running_loop()
        if self._pending_trigger is None:
            self._pending_trigger = trigger
        task = self._scheduled_task
        if task is None or task.done():
            self._scheduled_task = asyncio.create_task(
                self._drain_scheduled(), name="asset-scan-reconcile-scheduled"
            )

    def schedule_reconcile(self, trigger: str = "operation") -> None:
        """Coalesce trigger bursts into at most one queued follow-up reconcile."""

        try:
            cfg = self.config()
            if not cfg.enabled:
                return
        except Exception:  # noqa: BLE001
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            try:
                loop.call_soon_threadsafe(self._schedule_on_loop, trigger)
            except RuntimeError:
                pass
            return
        self._schedule_on_loop(trigger)

    async def _drain_scheduled(self) -> None:
        try:
            while self._pending_trigger is not None:
                trigger = self._pending_trigger
                self._pending_trigger = None
                try:
                    await self.reconcile(trigger)
                except Exception:  # noqa: BLE001
                    logger.warning("[asset-scan] scheduled reconcile failed", exc_info=True)
        finally:
            self._scheduled_task = None

    async def wait_idle(self, timeout: float | None = None) -> None:
        async def _drain() -> None:
            while True:
                current = asyncio.current_task()
                await self._flush_pending_updates_once()
                self._drain_queues()
                tasks = [
                    task
                    for task in list(self._tasks)
                    if task is not current
                    and not task.done()
                    and task is not self._deferred_publish_worker
                ]
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                    continue
                flusher = self._flush_task
                if flusher is not None and flusher is not current and not flusher.done():
                    await asyncio.gather(flusher, return_exceptions=True)
                    continue
                scheduled = self._scheduled_task
                if scheduled is not None and scheduled is not current and not scheduled.done():
                    await asyncio.gather(scheduled, return_exceptions=True)
                    continue
                if self._pending_updates:
                    continue
                if self._scan_queue or self._publish_queue:
                    self._drain_queues()
                    continue
                return

        if timeout is None:
            await _drain()
        else:
            await asyncio.wait_for(_drain(), timeout=timeout)

    # ── publish enqueue / sync helper ──────────────────────────────────────

    async def enqueue_publish_artifact_scan(
        self,
        *,
        asset_kind: str,
        asset_id: str,
        name: str,
        artifact_bytes: bytes,
        source_artifact_sha256: str,
        version: str = "",
        trigger: str = "publish",
        root_id: str = PUBLISH_ROOT_ID,
    ) -> dict[str, Any]:
        """Queue an artifact scan and immediately return a pending summary.

        The pending placeholder is written best-effort with a bounded lock
        timeout; if the ledger writer lock is busy, the in-memory overlay makes
        the pending state visible without blocking the publish response.
        """

        cfg = self.config()
        if not cfg.enabled or asset_kind not in SUPPORTED_ASSET_KINDS:
            return self.get_summary(asset_kind, asset_id, root_ids=[root_id])
        profile = mod_profile_for(asset_kind)
        target_kind = "package" if asset_kind == ASSET_KIND_AGENT_MCP else "skill"
        pseudo = DiscoveredAsset(
            asset_kind=asset_kind,
            root_id=root_id,
            asset_id=asset_id,
            name=name,
            path=Path(name),
            scan_profile=profile,
            target_kind=target_kind,
        )
        fields = self._publish_fields(pseudo, source_artifact_sha256, version=version, trigger=trigger)
        now_ts = time.time()
        request_id = uuid.uuid4().hex
        request_seq = _next_publish_seq()
        fields["publish_requested_at_ts"] = now_ts
        fields["publish_request_seq"] = request_seq
        fields["publish_request_id"] = request_id
        fields["publish_artifact_size"] = len(artifact_bytes)
        now_iso = _iso_from_ts(now_ts)
        key = self.ledger._key(asset_kind, root_id, asset_id)
        replaced = False
        if key in self._publish_tasks:
            old = self._publish_tasks.pop(key, None)
            if old is not None and not old.done():
                old.cancel()
            replaced = True
        self._publish_overlay_keep.discard(key)
        if key in self._deferred_publish:
            self._deferred_publish.pop(key, None)
            replaced = True
        if key in self._queued_publish_keys:
            self._publish_queue = [
                item
                for item in self._publish_queue
                if self.ledger._key(item[0].asset_kind, item[0].root_id, item[0].asset_id) != key
            ]
            self._queued_publish_keys.discard(key)
            replaced = True
        queued = self._active_slots() >= max(1, int(cfg.max_inflight_scans))
        pending_reason = (
            "publish_artifact_queued"
            if queued
            else ("publish_artifact_replaced" if replaced else "publish_artifact_pending")
        )
        placeholder_fields = {
            **fields,
            "status": "pending",
            "scan_reason": pending_reason,
            "risk_level": "unknown",
            "coverage_level": "partial",
            "scanner_source": "none",
            "engine": "none",
            "content_hash": "",
            "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
            "audit_ref": "",
            "failure_kind": "",
            "pending_since_ts": now_ts,
            "pending_since": now_iso,
            "retry_count": 0,
            "retry_exhausted": False,
            "next_retry_at": "",
            "next_retry_at_ts": 0.0,
            "scanner_config_key": _scanner_config_key(cfg),
            "retry_boot_id": self._boot_id,
        }
        pending_summary = {
            "requested": cfg.requested,
            "enabled": cfg.enabled,
            "effective": cfg.effective,
            "scan_status": "pending",
            "scan_reason": pending_reason,
            "risk_level": "unknown",
            "coverage_level": "partial",
            "scanner_source": "none",
            "scan_profile": profile,
            "flow_used": "",
            "retry_count": 0,
            "next_retry_at": "",
            "retry_exhausted": False,
            "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
            "audit_ref": "",
            "updated_at": now_iso,
        }
        try:
            await asyncio.to_thread(
                self.ledger.begin_publish_record,
                asset_kind,
                root_id,
                asset_id,
                name,
                source_artifact_sha256,
                now_ts,
                placeholder_fields,
                request_id=request_id,
                request_seq=request_seq,
                timeout=0.02,
            )
        except Exception:  # noqa: BLE001
            pass
        self._publish_pending_overlay[key] = {
            "summary": dict(pending_summary),
            "asset_kind": asset_kind,
            "name": name,
            "asset_id": asset_id,
            "root_id": root_id,
            "request_id": request_id,
            "requested_at_ts": now_ts,
            "requested_seq": request_seq,
        }
        if queued:
            self._publish_queue.append(
                (pseudo, artifact_bytes, fields, cfg, key, 0)
            )
            self._queued_publish_keys.add(key)
        else:
            self._start_publish_task(pseudo, artifact_bytes, fields, cfg, key, 0)
        return pending_summary

    async def scan_artifact(
        self,
        *,
        asset_kind: str,
        asset_id: str,
        name: str,
        artifact_bytes: bytes,
        source_artifact_sha256: str,
        version: str = "",
        trigger: str = "publish",
        root_id: str = PUBLISH_ROOT_ID,
    ) -> dict[str, Any]:
        """Synchronously scan an actual publish artifact (kept for callers/tests)."""

        cfg = self.config()
        if not cfg.enabled:
            return self.get_summary(asset_kind, asset_id, root_ids=[root_id])
        if asset_kind not in SUPPORTED_ASSET_KINDS:
            return self.get_summary(asset_kind, asset_id, root_ids=[root_id])
        profile = mod_profile_for(asset_kind)
        target_kind = "package" if asset_kind == ASSET_KIND_AGENT_MCP else "skill"
        pseudo = DiscoveredAsset(
            asset_kind=asset_kind,
            root_id=root_id,
            asset_id=asset_id,
            name=name,
            path=Path(name),
            scan_profile=profile,
            target_kind=target_kind,
        )
        fields = self._publish_fields(pseudo, source_artifact_sha256, version=version, trigger=trigger)
        try:
            if len(artifact_bytes) > cfg.max_archive_bytes:
                raise ScanLimitError("archive_too_large")
            content_hash = compute_zip_normalized_hash(
                artifact_bytes,
                max_members=cfg.max_members,
                max_total_bytes=cfg.max_archive_bytes,
            )
            self.ledger.upsert_record(
                asset_kind,
                root_id,
                asset_id,
                {
                    **fields,
                    "status": "pending",
                    "scan_reason": "publish_artifact_pending",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": content_hash,
                    "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                    "audit_ref": "",
                },
            )
            outcome = await self._invoke_scanner(pseudo, artifact_bytes, cfg)
            classified = classify_scan_outcome(pseudo, outcome, cfg)
            status = str(classified.get("status") or "failed")
            self.ledger.upsert_record(
                asset_kind,
                root_id,
                asset_id,
                {
                    **fields,
                    **classified,
                    "content_hash": content_hash,
                    "source_path": "",
                    **self._retry_fields(status, 0, cfg),
                },
            )
        except ScanLimitError as exc:
            self.ledger.upsert_record(
                asset_kind, root_id, asset_id,
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": str(exc),
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                    **_non_retryable_fields(0),
                },
            )
        except SymlinkRejectedError as exc:
            self.ledger.upsert_record(
                asset_kind, root_id, asset_id,
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": f"symlink_rejected: {exc}",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                    **_non_retryable_fields(0),
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[asset-scan] publish artifact scan failed for %s: %s", asset_id, exc, exc_info=True)
            self.ledger.upsert_record(
                asset_kind, root_id, asset_id,
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": f"scan_exception: {type(exc).__name__}",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                    **self._retry_fields("failed", 0, cfg),
                },
            )
        return self.get_summary(asset_kind, asset_id, root_ids=[root_id])

    # ── background loop and summaries ──────────────────────────────────────

    async def run_loop(self, stop_event: asyncio.Event, *, interval: float | None = None) -> None:
        self._running = True
        self._loop = asyncio.get_running_loop()
        cfg = self.config()
        period = interval if interval is not None else cfg.interval_seconds
        try:
            while not stop_event.is_set():
                try:
                    first = not self._cleanup_done
                    await self.reconcile("startup" if first else "periodic")
                except Exception:  # noqa: BLE001
                    logger.warning("[asset-scan] reconciler iteration failed", exc_info=True)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=period)
                except asyncio.TimeoutError:
                    continue
        finally:
            self._running = False

    @staticmethod
    def _summary_from_record(
        cfg: ScanConfig,
        record: Mapping[str, Any] | None,
        *,
        status: str | None = None,
        reason: str | None = None,
        include_risks: bool = True,
    ) -> dict[str, Any]:
        resolved_status = status if status is not None else str((record or {}).get("status") or "untracked")
        resolved_reason = reason if reason is not None else str(
            (record or {}).get("scan_reason")
            or ("scan_monitor_disabled" if not cfg.enabled else "baseline_not_recorded")
        )
        return {
            "requested": cfg.requested,
            "enabled": cfg.enabled,
            "effective": cfg.effective,
            "scan_status": resolved_status,
            "scan_reason": resolved_reason,
            "risk_level": str((record or {}).get("risk_level") or "unknown"),
            "coverage_level": str((record or {}).get("coverage_level") or "partial"),
            "scanner_source": str((record or {}).get("scanner_source") or "none"),
            "scan_profile": str((record or {}).get("scan_profile") or ""),
            "flow_used": str((record or {}).get("flow_used") or ""),
            "retry_count": int((record or {}).get("retry_count") or 0),
            "next_retry_at": str((record or {}).get("next_retry_at") or ""),
            "retry_exhausted": bool((record or {}).get("retry_exhausted")),
            "findings_summary": AssetScanService._findings_summary_for_output(
                (record or {}).get("findings_summary"), include_risks=include_risks
            ),
            "audit_ref": str((record or {}).get("audit_ref") or ""),
            "updated_at": str((record or {}).get("updated_at") or ""),
        }

    @staticmethod
    def _findings_summary_for_output(raw: Any, *, include_risks: bool = True) -> dict[str, Any]:
        fallback = {"count": 0, "by_severity": {}, "risks": []}
        data = dict(raw) if isinstance(raw, Mapping) else fallback
        data.setdefault("count", 0)
        data.setdefault("by_severity", {})
        if include_risks:
            data.setdefault("risks", [])
        else:
            data.pop("risks", None)
        return data

    def get_summary(
        self,
        asset_kind: str,
        asset_id: str,
        *,
        root_ids: Iterable[str] | None = None,
        cfg: ScanConfig | None = None,
        root_id: str | None = None,
        include_risks: bool = True,
    ) -> dict[str, Any]:
        cfg = cfg or self.config()
        if asset_kind not in SUPPORTED_ASSET_KINDS:
            return self._summary_from_record(
                cfg, None, status="untracked", reason="unsupported_asset_kind"
            )
        roots = list(root_ids) if root_ids is not None else None
        overlay = None
        if roots is not None and PUBLISH_ROOT_ID in roots:
            entry = self._publish_pending_overlay.get(
                self.ledger._key(asset_kind, PUBLISH_ROOT_ID, asset_id)
            )
            if isinstance(entry, dict) and isinstance(entry.get("summary"), dict):
                overlay = entry["summary"]
        if overlay is not None:
            return dict(overlay)
        record = self.ledger.find_record(asset_kind, asset_id, root_ids=roots, root_id=root_id)
        if record is not None and (record.get("asset_kind") or "") not in SUPPORTED_ASSET_KINDS:
            return self._summary_from_record(
                cfg, record, status="untracked", reason="unsupported_asset_kind"
            )
        return self._summary_from_record(cfg, record, include_risks=include_risks)

    def get_publish_summary(
        self,
        asset_kind: str,
        name: str,
        *,
        cfg: ScanConfig | None = None,
        include_risks: bool = True,
    ) -> dict[str, Any] | None:
        if asset_kind not in SUPPORTED_ASSET_KINDS:
            return None
        resolved_cfg = cfg or self.config()
        raw_name = str(name or "")
        if not raw_name:
            return None
        record = self.ledger.find_publish_record(asset_kind, raw_name)
        overlay_entry: dict[str, Any] | None = None
        overlay_key: tuple[float, int] = (0.0, 0)
        for entry in list(self._publish_pending_overlay.values()):
            if not isinstance(entry, dict):
                continue
            if entry.get("asset_kind") != asset_kind:
                continue
            if not self.ledger._publish_name_matches(raw_name, {"asset_id": f"{entry.get('name') or ''}@"}):
                continue
            try:
                entry_key = (
                    float(entry.get("requested_at_ts") or 0.0),
                    int(entry.get("requested_seq") or 0),
                )
            except (TypeError, ValueError):
                entry_key = (0.0, 0)
            if overlay_entry is None or entry_key > overlay_key:
                overlay_entry = entry
                overlay_key = entry_key
        record_key = self.ledger._publish_order_key(record or {})
        record_is_pending = str((record or {}).get("status") or "") == "pending"
        if overlay_entry is not None and (
            record is None or overlay_key > record_key or (overlay_key == record_key and record_is_pending)
        ):
            return dict(overlay_entry.get("summary") or {})
        if record is None:
            return None
        return self._summary_from_record(resolved_cfg, record, include_risks=include_risks)


def mod_profile_for(asset_kind: str) -> str:
    if asset_kind in {ASSET_KIND_SKILL, ASSET_KIND_SWARMSKILL}:
        return PROFILE_SKILL_V1
    return PROFILE_PACKAGE_GENERIC_V1


async def enqueue_publish_artifact_scan(
    *,
    asset_kind: str,
    asset_id: str,
    name: str,
    artifact_bytes: bytes,
    source_artifact_sha256: str,
    version: str = "",
    trigger: str = "publish",
    root_id: str = "publish",
    service: AssetScanService | None = None,
) -> dict[str, Any]:
    """Module-level non-blocking publish artifact scan helper."""

    svc = service or get_scan_service()
    return await svc.enqueue_publish_artifact_scan(
        asset_kind=asset_kind,
        asset_id=asset_id,
        name=name,
        artifact_bytes=artifact_bytes,
        source_artifact_sha256=source_artifact_sha256,
        version=version,
        trigger=trigger,
        root_id=root_id,
    )


def flatten_scan_summary(summary: Mapping[str, Any]) -> dict[str, Any]:
    """Return API fields: nested ``scan`` plus flat scan_* aliases for clients."""

    return {
        "scan": dict(summary),
        "scan_status": summary.get("scan_status"),
        "scan_reason": summary.get("scan_reason"),
        "scan_risk_level": summary.get("risk_level"),
        "scan_coverage": summary.get("coverage_level"),
        "scan_source": summary.get("scanner_source"),
        "scan_profile": summary.get("scan_profile"),
    }


def attach_asset_scan_fields(
    payload: dict[str, Any],
    asset_kind: str,
    asset_id: str,
    *,
    root_ids: Iterable[str] | None = None,
    service: AssetScanService | None = None,
    cfg: ScanConfig | None = None,
    root_id: str | None = None,
    include_risks: bool = True,
) -> dict[str, Any]:
    """Inject scan fields into an API list/detail item (in place + returned)."""

    if not isinstance(payload, dict):
        return payload
    svc = service or get_scan_service()
    summary = svc.get_summary(
        asset_kind,
        asset_id,
        root_ids=root_ids,
        cfg=cfg,
        root_id=root_id,
        include_risks=include_risks,
    )
    payload.update(flatten_scan_summary(summary))
    return payload


def attach_publish_scan_fields(
    payload: dict[str, Any],
    asset_kind: str,
    asset_id: str,
    *,
    service: AssetScanService | None = None,
    cfg: ScanConfig | None = None,
    include_risks: bool = True,
) -> dict[str, Any]:
    """Attach the newest publish-root scan summary (if any) to an asset payload."""

    if not isinstance(payload, dict):
        return payload
    svc = service or get_scan_service()
    summary = svc.get_publish_summary(
        asset_kind, asset_id, cfg=cfg, include_risks=include_risks
    )
    if summary is not None:
        payload["publish_scan"] = summary
    return payload


_SERVICE: AssetScanService | None = None
_SERVICE_LOCK = threading.Lock()


def get_scan_service() -> AssetScanService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = AssetScanService()
        return _SERVICE


def set_scan_service(service: AssetScanService | None) -> None:
    """Test hook: replace/reset the process-wide service instance."""

    global _SERVICE
    with _SERVICE_LOCK:
        _SERVICE = service


def schedule_asset_scan_reconcile(trigger: str = "operation") -> None:
    """Schedule a coalesced background reconcile after an asset write operation."""

    try:
        get_scan_service().schedule_reconcile(trigger)
    except Exception:  # noqa: BLE001
        pass


async def asset_scan_loop(stop_event: asyncio.Event, *, service: AssetScanService | None = None) -> None:
    svc = service or get_scan_service()
    if not svc.config().enabled:
        return
    await svc.run_loop(stop_event)


__all__ = [
    "ASSET_KIND_AGENT_MCP",
    "ASSET_KIND_SKILL",
    "ASSET_KIND_SWARMSKILL",
    "AssetScanService",
    "DiscoveredAsset",
    "HASH_VERSION",
    "RestScanError",
    "RootSpec",
    "ScanConfig",
    "ScanLimitError",
    "ScanLedger",
    "ScannerOutcome",
    "SkillScanChannel",
    "SymlinkRejectedError",
    "asset_scan_loop",
    "attach_asset_scan_fields",
    "attach_publish_scan_fields",
    "resolve_publish_asset_kind",
    "classify_scan_outcome",
    "compute_normalized_hash",
    "compute_zip_normalized_hash",
    "create_snapshot",
    "discover_assets",
    "discover_roots",
    "enqueue_publish_artifact_scan",
    "flatten_scan_summary",
    "get_scan_service",
    "has_no_llm_warning",
    "has_stage_warning",
    "resolve_scan_config",
    "scan_publish_artifact",
    "schedule_asset_scan_reconcile",
    "skill_scan_root_ids",
    "set_scan_service",
]
