# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Monitor-mode asset scan ledger and reconciler for skill/swarmskill and agent-mcp.

Invariants: the first reconcile of a root records stocks as untracked baseline;
only new assets or changed normalized hashes are scanned; passed is fail-closed
(warnings/unknown/failures never pass); scans use immutable snapshots; legacy
publish leftovers are cleaned at startup without touching local records/snapshots.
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
from urllib.parse import quote

logger = logging.getLogger(__name__)

HASH_VERSION = "sha256-tree-v1"
SCHEMA_VERSION = 1
DEFAULT_MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_MEMBERS = 20_000
DEFAULT_SCAN_INTERVAL_SECONDS = 300.0
DEFAULT_POLL_INTERVAL_SECONDS = 1.0
DEFAULT_SCAN_TIMEOUT_SECONDS = 300.0
DEFAULT_SCAN_CONNECT_TIMEOUT_SECONDS = 5.0
DEFAULT_RETRY_BASE_SECONDS = 5.0
DEFAULT_RETRY_MAX_SECONDS = 300.0
DEFAULT_RETRY_MAX_ATTEMPTS = 5
DEFAULT_MAX_INFLIGHT_SCANS = 16
DEFAULT_UNAVAILABLE_RETRY_BASE_SECONDS = 60.0
DEFAULT_HASH_PROBE_SECONDS = 300.0
# Legacy publish-scan cleanup only (publish review belongs to SkillHub).
_LEGACY_PUBLISH_ROOT_ID = "publish"
_LEGACY_PUBLISH_ARTIFACT_DIR = "publish_artifacts"
_CLEANUP_MAX_ATTEMPTS = 3
_CLEANUP_RETRY_BACKOFF_SECONDS = (5.0, 15.0)
_CLEANUP_LOCK_TIMEOUT_SECONDS = 3.0
_CLEANUP_EXHAUSTED_RETRY_SECONDS = 3600.0

ASSET_KIND_SKILL = "skill"
ASSET_KIND_SWARMSKILL = "swarmskill"
ASSET_KIND_AGENT_MCP = "agent-mcp"
SUPPORTED_ASSET_KINDS = frozenset({ASSET_KIND_SKILL, ASSET_KIND_SWARMSKILL, ASSET_KIND_AGENT_MCP})
PROFILE_SKILL_V1 = "skill_v1"
PROFILE_PACKAGE_GENERIC_V1 = "package_generic_v1"
_EXCLUDED_DIR_NAMES = frozenset({
    ".archive", "__pycache__", ".git", ".skills.tmp", ".skills.bak", "staging", ".staging",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "node_modules",
})
_EXCLUDED_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})
_EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo"})
_RISK_SEVERITY = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 1, "none": 0}
_NO_LLM_RE = re.compile(r"no\s+llm\s+client(?:\s+configured)?", re.IGNORECASE)
_NESTED_DEP_DIR_NAMES = frozenset({"node_modules", ".venv", ".git", "staging", ".staging"})
_RETRYABLE_STATUSES = frozenset({"failed", "unavailable", "degraded"})
_PENDING_REUSABLE_STATUSES = frozenset(
    {"passed", "generic_observed", "finding_present", "untracked"}
)
_SCAN_PENDING_STATUSES = frozenset({"queued", "running", "pending", "in_progress"})
_PENDING_SCAN_DETAIL = "Scan has not completed yet"
_FINDING_SEVERITIES = frozenset({"low", "medium", "high", "critical"})


# ── Errors ──────────────────────────────────────────────────────────────────


class ScanLimitError(RuntimeError):
    """The archive exceeds the upload limits accepted by the scanner."""


class SymlinkRejectedError(ValueError):
    """A symlink was found in a scan target."""


# ── Small helpers ───────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_excluded_rel(parts: tuple[str, ...]) -> bool:
    # Only asset-root metadata directories are pruned; nested node_modules/.venv
    # trees are asset content and must be hashed, snapshotted and uploaded.
    if parts[0] in _EXCLUDED_DIR_NAMES or parts[-1] in _EXCLUDED_FILE_NAMES:
        return True
    return os.path.splitext(parts[-1])[1].lower() in _EXCLUDED_SUFFIXES


def _iter_tree_files(root: Path) -> list[tuple[tuple[str, ...], Path]]:
    root = Path(root)
    if root.is_symlink():
        raise SymlinkRejectedError(str(root))
    if not root.is_dir():
        raise FileNotFoundError(str(root))
    files: list[tuple[tuple[str, ...], Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        base = Path(dirpath)
        kept: list[str] = []
        for name in sorted(dirnames):
            full = base / name
            if full.is_symlink():
                raise SymlinkRejectedError(str(full))
            if base == root and name in _EXCLUDED_DIR_NAMES:
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            full = base / name
            if full.is_symlink():
                raise SymlinkRejectedError(str(full))
            rel = full.relative_to(root).parts
            if not _is_excluded_rel(rel) and full.is_file():
                files.append((rel, full))
    files.sort(key=lambda item: "/".join(item[0]))
    return files


# ── Hashing / snapshots / archive building ──────────────────────────────────


def compute_normalized_hash(root: Path) -> str:
    """SHA-256 over relative POSIX path + bytes (``sha256-tree-v1``)."""
    digest = hashlib.sha256()
    for rel_parts, full in _iter_tree_files(root):
        digest.update(b"F\0" + "/".join(rel_parts).encode("utf-8", "surrogateescape") + b"\0")
        with full.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def _zip_members(archive_bytes: bytes, max_members: int = DEFAULT_MAX_MEMBERS, *, skip_excluded: bool = False):
    """Yield (relative posix path, bytes) for safe archive members."""
    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_members:
            raise ScanLimitError("too_many_members")
        for info in infos:
            if info.is_dir():
                continue
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise SymlinkRejectedError(info.filename)
            raw = info.filename.replace("\\", "/")
            while raw.startswith("./"):
                raw = raw[2:]
            parts = tuple(part for part in raw.split("/") if part not in {"", "."})
            if not parts or ".." in parts:
                raise ValueError(f"unsafe archive member: {info.filename!r}")
            if skip_excluded and _is_excluded_rel(parts):
                continue
            yield "/".join(parts), zf.read(info)


def compute_zip_normalized_hash(
    archive_bytes: bytes,
    *,
    max_members: int = DEFAULT_MAX_MEMBERS,
    max_total_bytes: int | None = None,
) -> str:
    entries: list[tuple[str, bytes]] = []
    total = 0
    for rel, data in _zip_members(archive_bytes, max_members, skip_excluded=True):
        total += len(data)
        if max_total_bytes is not None and total > max_total_bytes:
            raise ScanLimitError("archive_too_large")
        entries.append((rel, data))
    if len(entries) > max_members:
        raise ScanLimitError("too_many_members")
    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for rel, data in entries:
        digest.update(b"F\0" + rel.encode("utf-8", "surrogateescape") + b"\0" + data + b"\0")
    return digest.hexdigest()


def create_snapshot(source_dir: Path, snapshot_root: Path) -> Path:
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
    files = _iter_tree_files(root_dir)
    nested = any(any(part in _NESTED_DEP_DIR_NAMES for part in rel[:-1]) for rel, _ in files)
    too_large = "nested_dependency_archive_too_large" if nested else "archive_too_large"
    too_many = "nested_dependency_too_many_members" if nested else "too_many_members"
    if len(files) > max_members:
        raise ScanLimitError(too_many)
    if sum(full.stat().st_size for _rel, full in files) > max_archive_bytes:
        raise ScanLimitError(too_large)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel_parts, full in files:
            info = zipfile.ZipInfo("/".join(rel_parts))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, full.read_bytes())
    data = buffer.getvalue()
    if not data or len(data) > max_archive_bytes:
        raise ScanLimitError(too_large)
    return data


# ── Ledger ──────────────────────────────────────────────────────────────────


class _FileLock:
    def __init__(self, path: Path, thread_lock: threading.RLock, timeout: float = 30.0):
        self._path, self._thread_lock, self._timeout = path, thread_lock, timeout
        self._handle = None
        self._unlock = None

    def __enter__(self):
        timeout = max(0.001, float(self._timeout))
        if not self._thread_lock.acquire(timeout=timeout):
            raise TimeoutError("asset scan ledger lock timeout")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = self._path.open("a+", encoding="utf-8")
            lock, unlock, busy = self._lock_functions()
            if lock is not None:
                deadline = time.monotonic() + timeout
                while True:
                    try:
                        lock()
                        self._unlock = unlock
                        break
                    except busy as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("asset scan ledger file lock timeout") from exc
                        time.sleep(0.02)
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

    def _lock_functions(self):
        try:
            import fcntl

            fd = self._handle.fileno()
            return (
                lambda: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB),
                lambda: fcntl.flock(fd, fcntl.LOCK_UN),
                BlockingIOError,
            )
        except ImportError:
            pass
        try:
            import portalocker  # type: ignore[import-not-found]

            return (
                lambda: portalocker.lock(self._handle, portalocker.LOCK_EX | portalocker.LOCK_NB),
                lambda: portalocker.unlock(self._handle),
                portalocker.exceptions.LockException,
            )
        except ImportError:
            logger.warning("[asset-scan] cross-process file lock unavailable; degrading to in-process lock only")
            return None, None, Exception

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._handle is not None:
                try:
                    if self._unlock is not None:
                        self._unlock()
                except Exception:  # noqa: BLE001
                    pass
                self._handle.close()
        finally:
            self._thread_lock.release()
        return False


class ScanLedger:
    """Persistent JSON ledger guarded by a thread lock + cross-process file lock.

    Readers use a cached snapshot validated by the file's (inode, mtime, size)
    signature; writers serialize and batch whole-ledger mutations.
    """

    def __init__(self, directory: Path | None = None):
        self._explicit_dir = Path(directory) if directory is not None else None
        self._write_lock, self._cache_lock = threading.RLock(), threading.Lock()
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
        from jiuwenswarm.common.utils import get_user_workspace_dir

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

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "roots": {}, "records": {}, "events": []}

    def _file_signature(self) -> tuple[bool, tuple[int, int, int] | None]:
        try:
            st = self.path.stat()
        except OSError:
            return False, None
        return True, (st.st_ino, st.st_mtime_ns, st.st_size)

    def _read_disk(self) -> dict[str, Any]:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return self._empty()
        if not isinstance(data, dict):
            raise ValueError("ledger root must be a JSON object")
        data.setdefault("roots", {})
        data.setdefault("records", {})
        data.setdefault("events", [])
        return data

    def _drop_cache(self) -> None:
        with self._cache_lock:
            self._cache_data, self._cache_sig, self._cache_exists = None, None, False

    def _cached_raw(
        self, exists: bool, sig: tuple[int, int, int] | None
    ) -> dict[str, Any] | None:
        if self._cache_data is None:
            return None
        if self._cache_exists != exists or self._cache_sig != sig:
            return None
        return self._cache_data

    def _load_raw(self, *, strict: bool = False) -> dict[str, Any]:
        with self._cache_lock:
            exists, sig = self._file_signature()
            if not strict:
                cached = self._cached_raw(exists, sig)
                if cached is not None:
                    return cached
        try:
            data = self._read_disk()
        except (OSError, ValueError):
            if strict:
                raise
            logger.warning("[asset-scan] ledger unreadable; starting from empty view", exc_info=True)
            data = self._empty()
        if strict:
            return data
        with self._cache_lock:
            self._cache_data, self._cache_sig, self._cache_exists = data, sig, exists
        return data

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self._load_raw())

    def _write_locked(self, data: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".ledger-", suffix=".json", dir=self.directory)
        has_fchmod = hasattr(os, "fchmod")
        try:
            if has_fchmod:
                os.fchmod(tmp_fd, 0o600)
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
                tmp_fd = -1
                json.dump(data, handle, ensure_ascii=False, sort_keys=True, indent=2)
            if not has_fchmod:
                os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
        finally:
            if tmp_fd >= 0:
                os.close(tmp_fd)
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass

    def _mutate(self, mutator: Callable[[dict[str, Any]], Any], *, timeout: float = 30.0) -> Any:
        with _FileLock(self.lock_path, self._write_lock, timeout=timeout):
            self._drop_cache()
            data = copy.deepcopy(self._load_raw(strict=True))
            result = mutator(data)
            self._write_locked(data)
            # Invalidate instead of re-stat: another writer may reuse the signature.
            self._drop_cache()
            return result

    @staticmethod
    def key_for(asset_kind: str, root_id: str, asset_id: str) -> str:
        return f"{asset_kind}|{root_id}|{asset_id}"

    def get_record(self, asset_kind: str, root_id: str, asset_id: str) -> dict[str, Any] | None:
        raw = self._load_raw().get("records", {}).get(self.key_for(asset_kind, root_id, asset_id))
        return copy.deepcopy(raw) if isinstance(raw, dict) else None

    def find_record(
        self, asset_kind: str, asset_id: str, root_ids: Iterable[str] | None = None, *, root_id: str | None = None
    ) -> dict[str, Any] | None:
        if root_id:
            if root_id == _LEGACY_PUBLISH_ROOT_ID:
                return None
            return self.get_record(asset_kind, root_id, asset_id)
        records = self._load_raw().get("records", {})
        roots = list(root_ids) if root_ids is not None else None
        for candidate in roots or ():
            if candidate == _LEGACY_PUBLISH_ROOT_ID:
                continue
            rec = records.get(self.key_for(asset_kind, candidate, asset_id))
            if isinstance(rec, dict):
                return copy.deepcopy(rec)
        matches = []
        for rec in records.values():
            if not isinstance(rec, dict):
                continue
            if rec.get("asset_kind") != asset_kind or rec.get("asset_id") != asset_id:
                continue
            if rec.get("root_id") == _LEGACY_PUBLISH_ROOT_ID:
                continue
            if roots is not None and rec.get("root_id") not in roots:
                continue
            matches.append(rec)
        if not matches:
            return None
        return copy.deepcopy(max(matches, key=lambda rec: str(rec.get("updated_at") or "")))

    @staticmethod
    def merge_fields(
        existing: Mapping[str, Any],
        fields: Mapping[str, Any],
        asset_kind: str,
        root_id: str,
        asset_id: str,
        *,
        now: str | None = None,
    ) -> dict[str, Any]:
        record = {
            **dict(existing),
            **dict(fields),
            "asset_kind": asset_kind,
            "root_id": root_id,
            "asset_id": asset_id,
            "updated_at": now or _now_iso(),
        }
        record.setdefault("created_at", record["updated_at"])
        return record

    def upsert_record(self, asset_kind: str, root_id: str, asset_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        key = self.key_for(asset_kind, root_id, asset_id)

        def _apply(data: dict[str, Any]) -> dict[str, Any]:
            records = data.setdefault("records", {})
            existing = records.get(key) if isinstance(records.get(key), dict) else {}
            records[key] = self.merge_fields(existing, fields, asset_kind, root_id, asset_id)
            return copy.deepcopy(records[key])

        return self._mutate(_apply)

    def update_batch(self, mutator: Callable[[dict[str, Any]], Any], *, timeout: float = 30.0) -> Any:
        """Run one atomic read-modify-write transaction over the whole ledger."""

        return self._mutate(mutator, timeout=timeout)

    def has_legacy_publish_records(self) -> bool:
        records = self._load_raw().get("records")
        return isinstance(records, dict) and any(
            isinstance(rec, dict) and rec.get("root_id") == _LEGACY_PUBLISH_ROOT_ID
            for rec in records.values()
        )

    def purge_legacy_publish_records(self, *, timeout: float = 30.0) -> int:
        if not self.has_legacy_publish_records():
            return 0

        def _apply(data: dict[str, Any]) -> int:
            records = data.get("records")
            if not isinstance(records, dict):
                return 0
            legacy = []
            for key, rec in records.items():
                if isinstance(rec, dict) and rec.get("root_id") == _LEGACY_PUBLISH_ROOT_ID:
                    legacy.append(key)
            for key in legacy:
                records.pop(key, None)
            return len(legacy)

        return int(self._mutate(_apply, timeout=timeout))

    def root_initialized(self, root_id: str) -> bool:
        return root_id in self._load_raw().get("roots", {})

    def mark_root_initialized(self, root_id: str) -> None:
        self._mutate(lambda data: data.setdefault("roots", {}).__setitem__(root_id, {"initialized_at": _now_iso()}))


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
    return section if isinstance(section, dict) else {}


def _env_num(name: str, default: float, cast: Callable[[str], Any], minimum: float) -> Any:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _section_or_env(
    section: Mapping[str, Any], key: str, env: str, default: Any, cast: Callable[[Any], Any], minimum: float
) -> Any:
    raw = section.get(key)
    if raw is not None and not os.getenv(env, "").strip():
        try:
            value = cast(raw)
            if value >= minimum:
                return value
        except (TypeError, ValueError):
            pass
    return _env_num(env, default, cast, minimum)


def _section_positive_int(section: Mapping[str, Any], key: str, default: int) -> int:
    raw = section.get(key)
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return default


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
    url = str(os.getenv("JIUWENSWARM_SKILLSCAN_URL", "") or section.get("skillscan_url", "")).strip()
    token = str(os.getenv("JIUWENSWARM_SKILLSCAN_TOKEN", "") or section.get("skillscan_token", "")).strip()
    retry_base = _env_num("JIUWENSWARM_ASSET_SCAN_RETRY_BASE", DEFAULT_RETRY_BASE_SECONDS, float, 0.01)
    return ScanConfig(
        requested=requested,
        enabled=enabled,
        effective="monitor" if enabled else "off",
        skillscan_url=url,
        skillscan_token=token,
        interval_seconds=_env_num(
            "JIUWENSWARM_ASSET_SCAN_INTERVAL_SECONDS", DEFAULT_SCAN_INTERVAL_SECONDS, float, 0.05
        ),
        poll_interval_seconds=_env_num(
            "JIUWENSWARM_ASSET_SCAN_POLL_INTERVAL", DEFAULT_POLL_INTERVAL_SECONDS, float, 0.01
        ),
        timeout_seconds=_env_num("JIUWENSWARM_ASSET_SCAN_TIMEOUT", DEFAULT_SCAN_TIMEOUT_SECONDS, float, 0.1),
        max_archive_bytes=_section_positive_int(section, "max_archive_bytes", DEFAULT_MAX_ARCHIVE_BYTES),
        max_members=_section_positive_int(section, "max_members", DEFAULT_MAX_MEMBERS),
        retry_base_seconds=retry_base,
        retry_max_seconds=max(
            retry_base,
            _env_num("JIUWENSWARM_ASSET_SCAN_RETRY_MAX", DEFAULT_RETRY_MAX_SECONDS, float, 0.01),
        ),
        retry_max_attempts=_env_num("JIUWENSWARM_ASSET_SCAN_RETRY_MAX_ATTEMPTS", DEFAULT_RETRY_MAX_ATTEMPTS, int, 1),
        max_inflight_scans=_section_or_env(
            section, "max_inflight_scans", "JIUWENSWARM_ASSET_SCAN_MAX_INFLIGHT", DEFAULT_MAX_INFLIGHT_SCANS, int, 1
        ),
        retry_unavailable_base_seconds=_section_or_env(
            section,
            "retry_unavailable_base_seconds",
            "JIUWENSWARM_ASSET_SCAN_UNAVAILABLE_RETRY_BASE",
            DEFAULT_UNAVAILABLE_RETRY_BASE_SECONDS,
            float,
            0.01,
        ),
        hash_probe_seconds=_section_or_env(
            section,
            "hash_probe_seconds",
            "JIUWENSWARM_ASSET_SCAN_HASH_PROBE_SECONDS",
            DEFAULT_HASH_PROBE_SECONDS,
            float,
            0.01,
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


def _frontmatter_kind(skill_dir: Path) -> str:
    for name in ("SKILL.md", "skill.md"):
        candidate = skill_dir / name
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            return ""
        match = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.DOTALL)
        if not match:
            return ""
        frontmatter = match.group(1)
        try:
            import yaml

            loaded = yaml.safe_load(frontmatter)
        except Exception:  # noqa: BLE001
            loaded = None
        if isinstance(loaded, dict):
            return str(loaded.get("kind") or "").strip()
        for line in frontmatter.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and ":" in stripped:
                key, _, value = stripped.partition(":")
                if key.strip() == "kind":
                    return value.strip().strip("\"'")
        return ""
    return ""


def _skill_kind(skill_dir: Path) -> str:
    return ASSET_KIND_SWARMSKILL if _frontmatter_kind(skill_dir) in {"swarm-skill", "team-skill"} else ASSET_KIND_SKILL


def _has_skill_doc(directory: Path) -> bool:
    return (directory / "SKILL.md").is_file() or (directory / "skill.md").is_file()


def _child_dirs(path: Path):
    for child in sorted(path.iterdir(), key=lambda p: p.name):
        if child.name.startswith((".", "_")) or child.is_symlink() or not child.is_dir():
            continue
        yield child


def _skill_asset(
    root: RootSpec, path: Path, asset_id: str, *, parent_id: str = "", parent_kind: str = ""
) -> DiscoveredAsset:
    return DiscoveredAsset(
        asset_kind=_skill_kind(path),
        root_id=root.root_id,
        asset_id=asset_id,
        name=path.name,
        path=path,
        scan_profile=PROFILE_SKILL_V1,
        target_kind="skill",
        parent_asset_id=parent_id,
        parent_asset_kind=parent_kind,
    )


def _registered_projects() -> list[dict[str, Any]]:
    try:
        from jiuwenswarm.common.utils import get_agent_root_dir

        raw = json.loads((get_agent_root_dir() / "projects.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    projects = raw.get("projects") if isinstance(raw, dict) else None
    if not isinstance(projects, list):
        return []
    return [p for p in projects if isinstance(p, dict) and not p.get("hidden")]


def _project_roots() -> list[RootSpec]:
    try:
        from jiuwenswarm.common.utils import PROJECT_SKILL_DIR_NAMES, get_default_project_workspace_dir
    except Exception:  # noqa: BLE001
        return []
    candidates: list[tuple[str, Path]] = []
    try:
        candidates.append(("default", Path(get_default_project_workspace_dir())))
    except Exception:  # noqa: BLE001
        pass
    for index, raw in enumerate(
        part.strip() for part in os.getenv("JIUWENSWARM_ASSET_SCAN_PROJECT_DIRS", "").split(os.pathsep)
    ):
        if raw:
            candidates.append((f"env{index}", Path(raw).expanduser()))
    # Registered projects may live outside the default projects root; include
    # their .agents/skills and .claude/skills roots loaded by interface_deep.py.
    for project in _registered_projects():
        project_id = str(project.get("project_id") or "project")
        additional = project.get("additional_dirs")
        dirs = [project.get("project_dir"), *(additional if isinstance(additional, list) else [])]
        for dir_index, raw_dir in enumerate(dirs):
            if str(raw_dir or "").strip():
                candidates.append((f"project:{project_id}:{dir_index}", Path(str(raw_dir).strip())))
    roots: list[RootSpec] = []
    seen: set[tuple[str, str]] = set()
    for label, project_dir in candidates:
        for rel_parts in PROJECT_SKILL_DIR_NAMES:
            rel = "/".join(rel_parts)
            key = (str(project_dir.resolve(strict=False)), rel)
            if key not in seen:
                seen.add(key)
                roots.append(
                    RootSpec(f"project_skills:{label}:{rel}", project_dir.joinpath(*rel_parts), "skill_dirs")
                )
    return roots


def skill_scan_root_ids() -> tuple[str, ...]:
    ids = ["agent_skills", "mcp_bundled_skills"]
    try:
        for root in _project_roots():
            if root.mode == "skill_dirs" and root.root_id not in ids:
                ids.append(root.root_id)
    except Exception:  # noqa: BLE001 - optional project roots
        logger.debug("[asset-scan] project skill root ids unavailable", exc_info=True)
    return tuple(ids)


def mcp_scan_root_ids() -> tuple[str, ...]:
    """Root ids holding installed/discoverable MCP packages."""
    return ("mcp.local", "mcp.hub", "mcp.builtin")


def _is_mcp_or_bundled_root(root_id: str) -> bool:
    lowered = root_id.lower()
    return lowered.startswith(("mcp.", "mcp_", "bundled.", "bundled_"))


def skill_rescan_root_ids() -> tuple[str, ...]:
    """Root ids eligible for ``skills.rescan`` (skills only, no MCP/bundled roots).

    Derived from the skill scan root registry so newly registered non-MCP
    ``skill_dirs`` roots are covered automatically.
    """
    registry_modes: dict[str, str] = {}
    try:
        for root in discover_roots():
            registry_modes[root.root_id] = root.mode
    except Exception:  # noqa: BLE001
        logger.debug("[asset-scan] skill rescan root registry unavailable", exc_info=True)
    ids: list[str] = []
    try:
        scan_ids = skill_scan_root_ids()
    except Exception:  # noqa: BLE001
        scan_ids = ()
    for root_id in scan_ids:
        if not isinstance(root_id, str) or root_id in ids:
            continue
        if _is_mcp_or_bundled_root(root_id):
            continue
        mode = registry_modes.get(root_id)
        if mode is not None and mode != "skill_dirs":
            continue
        ids.append(root_id)
    for root_id, mode in registry_modes.items():
        if mode != "skill_dirs" or root_id in ids or _is_mcp_or_bundled_root(root_id):
            continue
        ids.append(root_id)
    if "agent_skills" in ids:
        ids.remove("agent_skills")
        ids.insert(0, "agent_skills")
    return tuple(ids)


def discover_roots() -> list[RootSpec]:
    roots: list[RootSpec] = []
    try:
        from jiuwenswarm.common.utils import get_agent_skills_dir, get_workspace_dir

        workspace = Path(get_workspace_dir())
        mcp_root = workspace / "mcp"
        roots = [
            RootSpec("agent_skills", Path(get_agent_skills_dir()), "skill_dirs"),
            RootSpec("mcp_bundled_skills", mcp_root / "skills", "mcp_skill_dirs"),
            RootSpec("mcp.builtin", mcp_root / "mcp_builtins", "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
            RootSpec("mcp.hub", mcp_root / "mcp_hub", "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
            RootSpec("mcp.local", mcp_root / "mcp_local", "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
        ]
    except Exception:  # noqa: BLE001
        logger.warning("[asset-scan] default root discovery failed", exc_info=True)
    roots.extend(_project_roots())
    return roots


def _mcp_package_dir(directory: Path) -> bool:
    return directory.is_dir() and (
        (directory / "manifest.json").is_file() or (directory / "mcp.json").is_file()
    )


def discover_assets(root: RootSpec) -> list[DiscoveredAsset]:
    path = Path(root.path)
    if not path.is_dir() or path.is_symlink():
        return []
    assets: list[DiscoveredAsset] = []
    for child in _child_dirs(path):
        if root.mode == "skill_dirs":
            # Phase 1 only: container packs without a root skill document are ignored.
            if _has_skill_doc(child):
                assets.append(_skill_asset(root, child, child.name))
        elif root.mode == "mcp_skill_dirs":
            if _has_skill_doc(child):
                assets.append(_skill_asset(root, child, child.name))
                continue
            for member in _child_dirs(child):
                if _has_skill_doc(member):
                    assets.append(
                        _skill_asset(
                            root,
                            member,
                            f"{child.name}:{member.name}",
                            parent_id=child.name,
                            parent_kind=ASSET_KIND_AGENT_MCP,
                        )
                    )
        elif root.mode == "mcp_package_dirs" and _mcp_package_dir(child):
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


# ── Scan channel (REST) ────────────────────────────────────────────────────


@dataclass
class ScannerOutcome:
    source: str = "none"  # rest | none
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


class SkillScanChannel:
    """REST scanner client for the deployed skillscan service."""

    def __init__(self, *, http_transport: Any | None = None):
        self._http_transport = http_transport

    @staticmethod
    def _endpoint(asset: DiscoveredAsset) -> str:
        return "/package-scans" if asset.target_kind == "package" else "/scans"

    @staticmethod
    def _detail_payload(response: Any) -> Mapping[str, Any]:
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            return {}
        if not isinstance(body, Mapping):
            return {}
        detail = body.get("detail")
        return detail if isinstance(detail, Mapping) else body

    @classmethod
    def _is_pending_detail(cls, response: Any) -> bool:
        detail = cls._detail_payload(response)
        return detail.get("error") == "scan_not_found" and detail.get("details") == _PENDING_SCAN_DETAIL

    @staticmethod
    def _error_detail(response: Any) -> str:
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            return response.text[:200]
        if not isinstance(body, Mapping):
            return ""
        detail = body.get("detail")
        payload = detail if isinstance(detail, Mapping) else body
        error = payload.get("error") or (detail if isinstance(detail, str) else "")
        details = payload.get("details")
        text = str(error or "")
        if details and str(details) not in text:
            text = f"{text}: {details}" if text else str(details)
        return text

    async def _scan_rest(self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig) -> ScannerOutcome:
        import httpx

        base = cfg.skillscan_url.rstrip("/")
        headers = {"Authorization": f"Bearer {cfg.skillscan_token}"} if cfg.skillscan_token else {}
        filename = f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', asset.name) or 'asset'}.zip"
        total_timeout = max(float(cfg.timeout_seconds), 0.1)
        deadline = time.monotonic() + total_timeout
        connect_timeout = min(DEFAULT_SCAN_CONNECT_TIMEOUT_SECONDS, total_timeout)

        def _poll_timeout() -> httpx.Timeout:
            remaining = max(deadline - time.monotonic(), 0.1)
            return httpx.Timeout(remaining, connect=min(connect_timeout, remaining))

        kwargs: dict[str, Any] = {"headers": headers}
        if self._http_transport is not None:
            kwargs["transport"] = self._http_transport
        async with httpx.AsyncClient(**kwargs) as client:
            remaining = max(deadline - time.monotonic(), 0.1)
            upload_budget = max(30.0, min(total_timeout, 120.0))
            upload_total = min(remaining, upload_budget)
            upload_timeout = httpx.Timeout(upload_total, connect=min(connect_timeout, upload_total))
            scan_id: str | None = None
            terminal = False
            try:
                try:
                    response = await client.post(
                        f"{base}{self._endpoint(asset)}",
                        files={"file": (filename, archive_bytes, "application/zip")},
                        timeout=upload_timeout,
                    )
                except (OSError, httpx.HTTPError) as exc:
                    raise RestScanError(f"upload_failed: {type(exc).__name__}: {exc}", fatal=False) from exc
                if response.status_code >= 400:
                    raise RestScanError(
                        f"http_{response.status_code}: {self._error_detail(response)}".strip(),
                        status_code=response.status_code,
                        fatal=response.status_code in {400, 401, 403, 404, 413, 415, 422},
                    )
                try:
                    created = response.json()
                except Exception as exc:  # noqa: BLE001
                    raise RestScanError("invalid_create_response", fatal=True) from exc
                if not isinstance(created, dict):
                    raise RestScanError("invalid_create_response", fatal=True)
                created_scan_id = str(created.get("scan_id") or "").strip()
                if created.get("risks") is not None or created.get("overall_risk_level") is not None:
                    terminal = True
                    return ScannerOutcome(
                        source="rest",
                        payload=created,
                        scan_id=created_scan_id,
                        flow_used=str(created.get("flow_used") or ""),
                    )
                if not created_scan_id:
                    raise RestScanError("missing_scan_id", fatal=True)
                scan_id = created_scan_id
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RestScanError(f"poll_timeout: Scan timed out after {total_timeout}s", fatal=False)
                    await asyncio.sleep(min(max(cfg.poll_interval_seconds, 0.0), remaining))
                    try:
                        poll = await client.get(f"{base}/scans/{quote(scan_id, safe='')}", timeout=_poll_timeout())
                    except (OSError, httpx.HTTPError) as exc:
                        raise RestScanError(f"poll_failed: {type(exc).__name__}: {exc}", fatal=False) from exc
                    if poll.status_code == 404 and self._is_pending_detail(poll):
                        continue
                    if poll.status_code != 200:
                        terminal = True
                        raise RestScanError(
                            f"poll_http_{poll.status_code}: {self._error_detail(poll)}".strip(),
                            status_code=poll.status_code,
                            fatal=False,
                        )
                    try:
                        payload = poll.json()
                    except Exception as exc:  # noqa: BLE001
                        raise RestScanError("invalid_poll_response", fatal=False) from exc
                    if not isinstance(payload, dict):
                        raise RestScanError("invalid_poll_response", fatal=False)
                    if str(payload.get("status") or "").strip().lower() in _SCAN_PENDING_STATUSES:
                        continue
                    terminal = True
                    flow_used = str(payload.get("flow_used") or created.get("flow_used") or "")
                    return ScannerOutcome(source="rest", payload=payload, scan_id=scan_id, flow_used=flow_used)
            finally:
                if scan_id is not None and not terminal:
                    try:
                        await client.delete(
                            f"{base}/scans/{quote(scan_id, safe='')}",
                            timeout=httpx.Timeout(2.0, connect=1.0),
                        )
                    except Exception as exc:  # noqa: BLE001 - best-effort cleanup must not mask the scan failure
                        logger.debug("[asset-scan] best-effort DELETE failed for %s: %s", scan_id, exc)

    async def scan(self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig) -> ScannerOutcome:
        if not cfg.skillscan_url:
            return ScannerOutcome(source="none", error="skillscan_not_configured", unavailable=True)
        try:
            return await self._scan_rest(asset, archive_bytes, cfg)
        except RestScanError as exc:
            logger.warning("[asset-scan] REST scan failed for %s: %s", asset.asset_id, exc)
            return ScannerOutcome(source="none", error=str(exc), unavailable=not exc.fatal)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[asset-scan] REST scan error for %s: %s", asset.asset_id, exc)
            return ScannerOutcome(source="none", error=f"rest_error: {exc}", unavailable=True)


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
    """Collect structured stage warnings from real skillscan result payloads."""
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
                text = event["payload"].get("warning") or event["payload"].get("message") or ""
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
    sources.extend(payload[key] for key in ("audit_log", "stage_warnings", "warnings") if key in payload)
    return any(_NO_LLM_RE.search(text) for text in _walk_strings(sources))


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
    return text if text in _RISK_SEVERITY else "unknown"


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


def classify_scan_outcome(asset: DiscoveredAsset, outcome: ScannerOutcome, cfg: ScanConfig) -> dict[str, Any]:
    """Map a raw skillscan result to fail-closed ledger fields."""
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
        return {**base, "status": status, "scan_reason": reason[:400]}
    payload = outcome.payload
    raw_status = str(payload.get("status") or "").strip().lower()
    raw_error = payload.get("error")
    audit_ref = str(payload.get("scan_id") or outcome.scan_id or "")
    flow_used = str(payload.get("flow_used") or outcome.flow_used or "")
    out = {**base, "audit_ref": audit_ref, "flow_used": flow_used}
    if raw_status in {"failed", "error", "cancelled", "canceled"} or raw_error:
        reason = str(raw_error or payload.get("reason") or f"scanner_status_{raw_status or 'error'}")
        return {**out, "status": "failed", "scan_reason": reason[:400]}
    risks_raw = payload.get("risks")
    risks = [item for item in risks_raw if isinstance(item, Mapping)] if isinstance(risks_raw, list) else []
    overall = _normalize_overall_risk(payload.get("overall_risk_level"))
    if risks:
        max_risk = _max_risk(risks)
        if _RISK_SEVERITY.get(overall, -1) < _RISK_SEVERITY.get(max_risk, 0):
            overall = max_risk
    summary = _summary_of_risks(risks)
    has_findings = bool(risks) or overall in _FINDING_SEVERITIES
    in_progress = raw_status in {"running", "pending", "queued", "in_progress", "submitted"}
    if raw_status != "completed" and not (has_findings and not in_progress):
        return {
            **out,
            "status": "degraded",
            "scan_reason": f"scanner_status_unrecognized:{raw_status or 'missing'}",
            "findings_summary": summary,
        }
    no_llm = has_no_llm_warning(payload)
    any_warning = has_stage_warning(payload)
    degraded_reason = "llm_degraded_no_llm_warning" if no_llm else "scanner_stage_warning"
    if has_findings:
        return {
            **out,
            "status": "finding_present",
            "scan_reason": "findings_present",
            "risk_level": overall if overall in _RISK_SEVERITY else _max_risk(risks),
            "findings_summary": summary,
            "coverage_level": "partial" if any_warning else "full_for_profile",
        }
    if any_warning:
        return {**out, "status": "degraded", "scan_reason": degraded_reason, "findings_summary": summary}
    if overall == "unknown":
        return {**out, "status": "degraded", "scan_reason": "overall_risk_unknown", "findings_summary": summary}
    if overall in {"none", "info"}:
        if overall == "none" and asset.scan_profile == PROFILE_SKILL_V1:
            return {
                **out,
                "status": "passed",
                "scan_reason": "scanner_explicit_passed",
                "risk_level": "none",
                "findings_summary": summary,
                "coverage_level": "full_for_profile",
            }
        return {
            **out,
            "status": "generic_observed",
            "scan_reason": "overall_risk_none_not_passed" if overall == "none" else "risk_info_observed",
            "risk_level": overall,
            "findings_summary": summary,
            "coverage_level": "partial",
        }
    return {
        **out,
        "status": "degraded",
        "scan_reason": f"unrecognized_overall_risk:{overall}",
        "findings_summary": summary,
    }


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
    if base <= 0:
        return 0.0
    return min(max(base, float(cfg.retry_max_seconds)), base * (2 ** max(0, int(attempt) - 1)))


def _retry_due(record: Mapping[str, Any], now: float, cfg: ScanConfig) -> bool:
    if str(record.get("status") or "") not in _RETRYABLE_STATUSES or record.get("retry_exhausted"):
        return False
    if int(record.get("retry_count") or 0) >= max(1, int(cfg.retry_max_attempts)):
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
    cfg_changed = record.get("scanner_config_key") is not None and str(record["scanner_config_key"]) != cfg_key
    boot_changed = record.get("retry_boot_id") is not None and str(record["retry_boot_id"]) != boot_id
    return cfg_changed or boot_changed


def _no_retry_fields(retry_count: int = 0) -> dict[str, Any]:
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
    if status not in _RETRYABLE_STATUSES:
        return {
            "retry_count": 0,
            "retry_exhausted": False,
            "next_retry_at": "",
            "next_retry_at_ts": 0.0,
            **({"retry_boot_id": boot_id} if boot_id else {}),
        }
    if not retryable:
        return _no_retry_fields(retry_count_before)
    count = max(0, int(retry_count_before)) + 1
    if count >= max(1, int(cfg.retry_max_attempts)):
        return {
            "retry_count": count,
            "retry_exhausted": True,
            "next_retry_at": "",
            "next_retry_at_ts": 0.0,
            **({"retry_boot_id": boot_id} if boot_id else {}),
        }
    next_ts = (time.time() if now is None else float(now)) + _retry_delay(cfg, count, status)
    return {
        "retry_count": count,
        "retry_exhausted": False,
        "next_retry_at": _iso_from_ts(next_ts),
        "next_retry_at_ts": next_ts,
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
        self._scan_queue: list[tuple[Path, DiscoveredAsset, str, ScanConfig, int]] = []
        self._queued_scan_keys: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._running = False
        self._pending_trigger: str | None = None
        self._scheduled_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending_updates: list[tuple[str, str, str, str, dict[str, Any]]] = []
        self._flush_task: asyncio.Task | None = None
        self._boot_id = uuid.uuid4().hex
        self._cleanup_done = False
        self._cleanup_attempts = 0
        self._cleanup_retry_after = 0.0
        self._cleanup_exhausted = False
        self._cleanup_lock = asyncio.Lock()
        self._manual_rescan_keys: set[str] = set()

    def config(self) -> ScanConfig:
        return self._config_resolver()

    def _asset_key(self, asset: DiscoveredAsset) -> str:
        return self.ledger.key_for(asset.asset_kind, asset.root_id, asset.asset_id)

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
        if self._flush_task is not None and not self._flush_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._flush_task = loop.create_task(self._debounced_flush(), name="asset-scan-ledger-flush")

    async def _debounced_flush(self) -> None:
        try:
            await asyncio.sleep(0.02)
            failures = 0
            while self._pending_updates and failures < 3:
                try:
                    await self._flush_pending_updates_once()
                    failures = 0
                except Exception:  # noqa: BLE001 - keep the batch queued for retry
                    failures += 1
                    logger.warning("[asset-scan] ledger flush failed; batch kept for retry", exc_info=True)
                    await asyncio.sleep(0.2)
        finally:
            self._flush_task = None

    async def _flush_pending_updates_once(self) -> None:
        if not self._pending_updates:
            return
        batch, self._pending_updates = self._pending_updates, []
        try:
            await asyncio.to_thread(self._apply_updates_batch, batch)
        except BaseException:
            self._pending_updates = batch + self._pending_updates
            raise

    def _apply_updates_batch(self, batch: list[tuple[str, str, str, str, dict[str, Any]]]) -> None:
        def _mutate(data: dict[str, Any]) -> None:
            records = data.setdefault("records", {})
            now_iso = _now_iso()
            for asset_kind, root_id, asset_id, expected_hash, fields in batch:
                key = self.ledger.key_for(asset_kind, root_id, asset_id)
                existing = records.get(key)
                if isinstance(existing, dict) and existing.get("content_hash") == expected_hash:
                    records[key] = self.ledger.merge_fields(
                        existing, fields, asset_kind, root_id, asset_id, now=now_iso
                    )

        self.ledger.update_batch(_mutate)

    # ── scanner invocation ─────────────────────────────────────────────────

    async def _invoke_scanner(self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig) -> ScannerOutcome:
        if self._scanner is None:
            return await self.channel.scan(asset, archive_bytes, cfg)
        raw = self._scanner(asset, archive_bytes, cfg)
        if asyncio.iscoroutine(raw):
            raw = await raw
        if isinstance(raw, ScannerOutcome):
            return raw
        if isinstance(raw, Mapping):
            if {"source", "payload", "error", "unavailable"} & set(raw.keys()):
                return ScannerOutcome(
                    source=str(raw.get("source") or "none"),
                    payload=raw.get("payload") if isinstance(raw.get("payload"), dict) else None,
                    error=raw.get("error"),
                    unavailable=bool(raw.get("unavailable", False)),
                    scan_id=raw.get("scan_id"),
                )
            return ScannerOutcome(source="rest", payload=dict(raw))
        return ScannerOutcome(source="none", error="invalid_scanner_result", unavailable=False)

    async def _scanner_available(self, cfg: ScanConfig) -> bool:
        return self._scanner is not None or bool(cfg.skillscan_url)

    # ── scan task management ───────────────────────────────────────────────

    async def _run_scan_for(
        self,
        snapshot: Path,
        asset: DiscoveredAsset,
        content_hash: str,
        cfg: ScanConfig,
        retry_count_before: int = 0,
    ) -> None:
        meta = {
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

        def _queue(fields: dict[str, Any], *, retryable: bool = True) -> None:
            fields = dict(fields)
            fields.update(
                _completion_retry_fields(
                    str(fields.get("status") or "failed"),
                    retry_count_before,
                    cfg,
                    boot_id=self._boot_id,
                    retryable=retryable,
                )
            )
            self._queue_update(asset.asset_kind, asset.root_id, asset.asset_id, content_hash, fields)

        def _fail(reason: str, *, retryable: bool = True) -> None:
            _queue(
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
            )

        try:
            if not await self._scanner_available(cfg):
                fields = classify_scan_outcome(
                    asset,
                    ScannerOutcome(source="none", error="skillscan_not_configured", unavailable=True),
                    cfg,
                )
                fields.update(meta)
                _queue(fields)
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
            fields = classify_scan_outcome(asset, await self._invoke_scanner(asset, archive_bytes, cfg), cfg)
            fields.update(meta)
            _queue(fields)
        except Exception as exc:  # noqa: BLE001 - scan failures must not crash the reconciler
            logger.warning("[asset-scan] scan failed for %s: %s", asset.asset_id, exc, exc_info=True)
            _fail(f"scan_exception: {type(exc).__name__}")
        finally:
            shutil.rmtree(snapshot, ignore_errors=True)

    def _start_scan_task(
        self,
        snapshot: Path,
        asset: DiscoveredAsset,
        content_hash: str,
        cfg: ScanConfig,
        retry_count_before: int,
    ) -> None:
        key = self._asset_key(asset)
        task = asyncio.create_task(
            self._run_scan_for(snapshot, asset, content_hash, cfg, retry_count_before),
            name=f"asset-scan-{asset.asset_kind}-{asset.asset_id}",
        )
        self._inflight[key] = task
        self._tasks.add(task)
        task.add_done_callback(lambda t, k=key: self._on_scan_done(k, t))

    def _active_inflight_count(self) -> int:
        return sum(1 for task in self._inflight.values() if not task.done())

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
        key = self._asset_key(asset)
        if key in self._inflight:
            old = self._inflight.pop(key, None)
            if old is not None and not old.done():
                old.cancel()
        if key in self._queued_scan_keys:
            kept = []
            for queued in self._scan_queue:
                if self._asset_key(queued[1]) == key:
                    shutil.rmtree(queued[0], ignore_errors=True)
                else:
                    kept.append(queued)
            self._scan_queue = kept
            self._queued_scan_keys.discard(key)
        if self._active_inflight_count() >= max(1, int(cfg.max_inflight_scans)):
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
        if not self._scan_queue:
            return
        try:
            cfg = self.config()
        except Exception:  # noqa: BLE001
            cfg = None
        max_inflight = max(1, int(cfg.max_inflight_scans)) if cfg else DEFAULT_MAX_INFLIGHT_SCANS
        while self._scan_queue and self._active_inflight_count() < max_inflight:
            snapshot, asset, content_hash, qcfg, retry_before = self._scan_queue.pop(0)
            key = self._asset_key(asset)
            self._queued_scan_keys.discard(key)
            inflight = self._inflight.get(key)
            if inflight is not None and not inflight.done():
                shutil.rmtree(snapshot, ignore_errors=True)
                continue
            self._start_scan_task(snapshot, asset, content_hash, qcfg, retry_before)

    def cleanup_stale_snapshots(self, *, max_age_seconds: float = 3600.0) -> int:
        root = self.ledger.snapshot_root
        if not root.is_dir():
            return 0
        cutoff = time.time() - max(0.0, float(max_age_seconds))
        try:
            children = list(root.iterdir())
        except OSError:
            return 0
        removed = 0
        for child in children:
            if not child.name.startswith("snap-") or not child.is_dir() or child.is_symlink():
                continue
            try:
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
        return removed

    def cleanup_legacy_publish_data(self, *, lock_timeout: float = 30.0) -> dict[str, int]:
        """Remove legacy publish-scan leftovers from older builds."""
        artifact_root = self.ledger.directory / _LEGACY_PUBLISH_ARTIFACT_DIR
        removed_files = 0
        if artifact_root.is_symlink() or artifact_root.is_file():
            artifact_root.unlink()
            removed_files = 1
        elif artifact_root.is_dir():
            removed_files = sum(
                1 for child in artifact_root.iterdir() if child.is_file() or child.is_symlink()
            )
            shutil.rmtree(artifact_root)
        removed_records = (
            self.ledger.purge_legacy_publish_records(timeout=lock_timeout)
            if self.ledger.has_legacy_publish_records()
            else 0
        )
        return {"records": removed_records, "files": removed_files}

    async def _maybe_run_cleanup(self) -> bool:
        """Run startup cleanup independent of scan enablement, with bounded retry."""
        async with self._cleanup_lock:
            if self._cleanup_done:
                return True
            now = time.time()
            if self._cleanup_exhausted:
                if now < self._cleanup_retry_after:
                    return False
                self._cleanup_exhausted = False
                self._cleanup_attempts = _CLEANUP_MAX_ATTEMPTS - 1
                self._cleanup_retry_after = 0.0
            elif self._cleanup_attempts > 0 and now < self._cleanup_retry_after:
                return False
            ok = True
            steps = (
                self.cleanup_stale_snapshots,
                lambda: self.cleanup_legacy_publish_data(lock_timeout=_CLEANUP_LOCK_TIMEOUT_SECONDS),
            )
            for step in steps:
                try:
                    await asyncio.to_thread(step)
                except Exception:  # noqa: BLE001
                    ok = False
                    logger.warning("[asset-scan] startup cleanup step failed", exc_info=True)
            self._cleanup_attempts += 1
            if ok:
                self._cleanup_done, self._cleanup_retry_after, self._cleanup_exhausted = True, 0.0, False
                return True
            if self._cleanup_attempts >= _CLEANUP_MAX_ATTEMPTS:
                self._cleanup_exhausted = True
                self._cleanup_retry_after = time.time() + _CLEANUP_EXHAUSTED_RETRY_SECONDS
                logger.warning(
                    "[asset-scan] startup cleanup failed after %d attempts; will retry after %.0fs",
                    self._cleanup_attempts,
                    _CLEANUP_EXHAUSTED_RETRY_SECONDS,
                )
                return False
            idx = min(self._cleanup_attempts - 1, len(_CLEANUP_RETRY_BACKOFF_SECONDS) - 1)
            self._cleanup_retry_after = time.time() + _CLEANUP_RETRY_BACKOFF_SECONDS[idx]
            return False

    async def run_cleanup_with_retry(self, stop_event: asyncio.Event | None = None) -> bool:
        while True:
            if stop_event is not None and stop_event.is_set():
                return self._cleanup_done
            if self._cleanup_done:
                return True
            await self._maybe_run_cleanup()
            if self._cleanup_done:
                return True
            now = time.time()
            next_at = self._cleanup_retry_after if self._cleanup_retry_after > now else now + 0.05
            delay = max(0.05, next_at - now)
            if stop_event is None:
                await asyncio.sleep(delay)
                continue
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
                return self._cleanup_done
            except asyncio.TimeoutError:
                continue

    _run_cleanup_with_retry = run_cleanup_with_retry

    # ── reconcile prepare/apply (worker thread) ────────────────────────────

    def _prepare_reconcile(
        self,
        root_specs: list[RootSpec],
        trigger: str,
        scan: bool,
        cfg: ScanConfig,
        inflight_keys: set[str],
        force_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        force_keys = force_keys or set()
        manual_keys: list[str] = []
        now = time.time()
        data = self.ledger.snapshot()
        records = data.get("records") if isinstance(data.get("records"), dict) else {}
        roots = data.get("roots") if isinstance(data.get("roots"), dict) else {}
        cfg_key = _scanner_config_key(cfg)
        counts = {"discovered": 0, "baseline": 0, "scheduled": 0, "unchanged": 0, "rejected": 0}
        items: list[_PreparedItem] = []
        roots_processed: list[tuple[str, bool, bool]] = []
        for root in root_specs:
            initialized = root.root_id in roots
            root_path = Path(root.path)
            if root_path.is_symlink() or not root_path.is_dir():
                roots_processed.append((root.root_id, False, initialized))
                continue
            try:
                assets = discover_assets(root)
            except Exception:  # noqa: BLE001
                logger.warning("[asset-scan] failed to enumerate root %s", root.root_id, exc_info=True)
                roots_processed.append((root.root_id, False, initialized))
                continue
            # Enumeration succeeded: the root is initialized even if one poison
            # asset fails hashing/snapshotting; per-asset failures retry.
            for asset in assets:
                counts["discovered"] += 1
                key = self._asset_key(asset)
                raw_existing = records.get(key)
                existing = raw_existing if isinstance(raw_existing, dict) else None
                retry_reset = existing is not None and _retry_reset_allowed(existing, cfg, cfg_key, self._boot_id)
                forced = key in force_keys
                if forced and scan:
                    manual_keys.append(key)
                if existing is not None and existing.get("hash_failed") and not forced:
                    if existing.get("retry_exhausted"):
                        try:
                            probe_after = float(existing.get("hash_probe_after_ts") or 0.0)
                        except (TypeError, ValueError):
                            probe_after = 0.0
                        if probe_after > 0 and probe_after <= now:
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
                            scan_reason=f"symlink_rejected: {exc}",
                            failure_kind="symlink_rejected",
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
                    items.append(
                        _PreparedItem(
                            asset=asset,
                            action="failed",
                            retry_count_before=0 if retry_reset else retry_before,
                            scan_reason=f"asset_read_failed: {type(exc).__name__}",
                            failure_kind="asset_read_failed",
                            retryable=True,
                        )
                    )
                    continue
                same_hash = (
                    existing is not None
                    and existing.get("content_hash") == active_hash
                    and not existing.get("hash_failed")
                )
                if forced:
                    if not scan:
                        continue
                    reason, retry_before = "manual_rescan", 0
                elif same_hash:
                    status = str(existing.get("status") or "")
                    if status == "pending":
                        if key in inflight_keys:
                            counts["unchanged"] += 1
                            continue
                        reason = str(existing.get("scan_reason") or "pending_resume")
                        retry_before = int(existing.get("retry_count") or 0)
                    elif status in _RETRYABLE_STATUSES:
                        if retry_reset:
                            reason, retry_before = "retry_reset", 0
                        elif _retry_due(existing, now, cfg):
                            if key in inflight_keys:
                                counts["unchanged"] += 1
                                continue
                            reason, retry_before = "retry_scheduled", int(existing.get("retry_count") or 0)
                        else:
                            counts["unchanged"] += 1
                            continue
                    else:
                        counts["unchanged"] += 1
                        continue
                elif existing is None and not initialized and trigger != "operation":
                    counts["baseline"] += 1
                    items.append(_PreparedItem(asset=asset, action="baseline", content_hash=active_hash))
                    continue
                else:
                    if not scan:
                        continue
                    if existing is not None and existing.get("hash_failed"):
                        reason = "retry_scheduled"
                        retry_before = 0 if retry_reset else int(existing.get("retry_count") or 0)
                    elif existing is None:
                        reason, retry_before = "new_asset", 0
                    else:
                        reason, retry_before = "content_hash_changed", 0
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
                    items.append(
                        _PreparedItem(
                            asset=asset,
                            action="failed",
                            content_hash=active_hash,
                            retry_count_before=0 if retry_reset else snap_retry_before,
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
            "manual_keys": manual_keys,
        }

    @staticmethod
    def _is_current_pending_record(
        existing: dict[str, Any] | None, item: _PreparedItem
    ) -> bool:
        if existing is None or item.scan_reason == "manual_rescan":
            return False
        if existing.get("content_hash") != item.content_hash:
            return False
        return existing.get("status") in _PENDING_REUSABLE_STATUSES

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
                key = self._asset_key(asset)
                existing = records.get(key) if isinstance(records.get(key), dict) else None
                base_record = {**existing} if existing else {}
                ids = {"asset_kind": asset.asset_kind, "root_id": asset.root_id, "asset_id": asset.asset_id}
                common = {
                    "name": asset.name,
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scan_profile": asset.scan_profile,
                    "scanner_source": "none",
                    "engine": "none",
                    "trigger": trigger,
                    "source_path": str(asset.path),
                    "content_hash": item.content_hash,
                    "hash_version": HASH_VERSION,
                }
                if item.action == "failed":
                    retry_fields = _completion_retry_fields(
                        "failed", item.retry_count_before, cfg, boot_id=self._boot_id, retryable=item.retryable
                    )
                    is_hash_failure = item.failure_kind == "asset_read_failed"
                    retry_fields["hash_probe_after_ts"] = (
                        time.time() + max(0.01, float(cfg.hash_probe_seconds))
                        if is_hash_failure and retry_fields.get("retry_exhausted")
                        else 0.0
                    )
                    fields = {
                        **common,
                        "status": "failed",
                        "scan_reason": item.scan_reason,
                        "failure_kind": item.failure_kind,
                        "hash_failed": is_hash_failure,
                        "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                        "audit_ref": "",
                        "flow_used": "",
                        "scanner_config_key": cfg_key,
                        "retry_boot_id": self._boot_id,
                        **retry_fields,
                    }
                    record = {**base_record, **fields, **ids, "updated_at": now_iso}
                    record.setdefault("created_at", now_iso)
                    records[key] = record
                elif item.action == "baseline":
                    if existing is not None:
                        continue
                    fields = {
                        **common, "status": "untracked", "scan_reason": "stock_baseline",
                        "findings_summary": {"count": 0, "by_severity": {}, "risks": []}, "audit_ref": "",
                        "parent_asset_id": asset.parent_asset_id, "parent_asset_kind": asset.parent_asset_kind,
                        "failure_kind": "", "hash_failed": False, "retry_count": 0, "retry_exhausted": False,
                        "next_retry_at": "", "next_retry_at_ts": 0.0,
                    }
                    records[key] = {**fields, **ids, "updated_at": now_iso, "created_at": now_iso}
                elif item.action == "pending":
                    if self._is_current_pending_record(existing, item):
                        continue
                    fields = {
                        **common, "status": "pending", "scan_reason": item.scan_reason or "pending_resume",
                        "findings_summary": {"count": 0, "by_severity": {}, "risks": []}, "audit_ref": "",
                        "flow_used": "",
                        "parent_asset_id": asset.parent_asset_id, "parent_asset_kind": asset.parent_asset_kind,
                        "failure_kind": "", "hash_failed": False, "scanner_config_key": cfg_key,
                        "retry_boot_id": self._boot_id, "retry_count": int(item.retry_count_before),
                        "retry_exhausted": False, "next_retry_at": "", "next_retry_at_ts": 0.0,
                    }
                    record = {**base_record, **fields, **ids, "updated_at": now_iso}
                    record.setdefault("created_at", now_iso)
                    records[key] = record
                    pending_out.append(item)
            for root_id in roots_to_mark:
                roots[root_id] = {"initialized_at": now_iso}

        self.ledger.update_batch(_mutate)
        return pending_out

    async def _wait_for_background(self, *, include_scheduled: bool) -> None:
        current = asyncio.current_task()
        while True:
            await self._flush_pending_updates_once()
            self._drain_queues()
            pending = [task for task in list(self._tasks) if task is not current and not task.done()]
            candidates = [self._flush_task]
            if include_scheduled:
                candidates.append(self._scheduled_task)
            pending.extend(task for task in candidates if task is not None and task is not current and not task.done())
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
                continue
            if self._pending_updates:
                continue
            if self._scan_queue:
                await asyncio.sleep(0)
                self._drain_queues()
                continue
            return

    async def _reconcile_locked(
        self,
        trigger: str,
        *,
        roots: list[RootSpec] | None = None,
        wait: bool = False,
        scan: bool = True,
    ) -> dict[str, Any]:
        cfg = self.config()
        await self._maybe_run_cleanup()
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
        root_specs = roots if roots is not None else await asyncio.to_thread(self._roots_provider)
        prepared = await asyncio.to_thread(
            self._prepare_reconcile,
            root_specs,
            trigger,
            scan,
            cfg,
            set(self._inflight),
            set(self._manual_rescan_keys),
        )
        try:
            pending = await asyncio.to_thread(self._apply_reconcile, prepared, cfg)
        except BaseException:
            for item in prepared.get("items") or []:
                if item.snapshot is not None:
                    shutil.rmtree(item.snapshot, ignore_errors=True)
            raise
        for key in prepared.get("manual_keys") or ():
            self._manual_rescan_keys.discard(key)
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
        if wait:
            await self._wait_for_background(include_scheduled=False)
        return counts

    _RESCAN_LOCK_TIMEOUT_SECONDS = 2.0

    def _find_rescan_target(
        self,
        asset_id: str,
        root_ids: tuple[str, ...] | None,
        target_path: Path | None = None,
        asset_kind: str | None = None,
    ) -> DiscoveredAsset | None:
        allowed = set(root_ids) if root_ids is not None else None
        wanted_path = target_path.resolve(strict=False) if target_path is not None else None
        if asset_kind == ASSET_KIND_AGENT_MCP:
            allowed_modes = {"mcp_package_dirs"}
            allowed_kinds = {ASSET_KIND_AGENT_MCP}
        elif asset_kind is None:
            allowed_modes = {"skill_dirs", "mcp_skill_dirs", "mcp_package_dirs"}
            allowed_kinds = {ASSET_KIND_SKILL, ASSET_KIND_SWARMSKILL, ASSET_KIND_AGENT_MCP}
        else:
            allowed_modes = {"skill_dirs", "mcp_skill_dirs"}
            allowed_kinds = {asset_kind}
        try:
            roots = self._roots_provider()
        except Exception:  # noqa: BLE001
            logger.warning("[asset-scan] manual rescan root discovery failed", exc_info=True)
            return None
        if root_ids is not None:
            root_order = {rid: index for index, rid in enumerate(root_ids)}
            roots = sorted(
                roots, key=lambda root: root_order.get(root.root_id, len(root_order))
            )
        for root in roots:
            if root.mode not in allowed_modes:
                continue
            if allowed is not None and root.root_id not in allowed:
                continue
            try:
                assets = discover_assets(root)
            except Exception:  # noqa: BLE001
                logger.warning("[asset-scan] manual rescan enumerate failed for %s", root.root_id, exc_info=True)
                continue
            for asset in assets:
                if asset.asset_kind not in allowed_kinds:
                    continue
                path_match = wanted_path is not None and asset.path.resolve(strict=False) == wanted_path
                if asset.asset_id == asset_id or path_match:
                    return asset
        return None

    async def rescan_asset(
        self,
        asset_id: str,
        *,
        root_ids: Iterable[str] | None = None,
        target_path: Path | str | None = None,
        asset_kind: str | None = None,
    ) -> dict[str, Any]:
        """Force a manual rescan of one discovered skill/swarmskill/agent-mcp asset.

        The placeholder is written without taking the reconcile lock (short
        ledger lock timeout) and the caller path only schedules background work.
        """
        cfg = self.config()
        if not cfg.enabled:
            return {
                "success": False,
                "code": "scan_disabled",
                "error_code": "scan_disabled",
                "scan_status": "untracked",
                "scan_reason": "scan_monitor_disabled",
                "detail": "scan monitor is disabled",
            }
        if not await self._scanner_available(cfg):
            return {
                "success": False,
                "code": "scan_unavailable",
                "error_code": "scan_unavailable",
                "scan_status": "unavailable",
                "scan_reason": "skillscan_not_configured",
                "detail": "skillscan is unavailable",
            }
        root_filter = tuple(root_ids) if root_ids is not None else None
        wanted_path = Path(target_path) if target_path is not None else None
        target = await asyncio.to_thread(
            self._find_rescan_target, asset_id, root_filter, wanted_path, asset_kind
        )
        if target is None:
            return {
                "success": False,
                "code": "scan_target_not_found",
                "error_code": "scan_target_not_found",
                "detail": "rescan target not found",
            }
        key = self._asset_key(target)
        cfg_key = _scanner_config_key(cfg)

        def _mark_pending(data: dict[str, Any]) -> dict[str, Any]:
            records = data.setdefault("records", {})
            existing = records.get(key) if isinstance(records.get(key), dict) else {}
            fields = {
                "name": target.name,
                "content_hash": "",
                "status": "pending",
                "scan_reason": "manual_rescan",
                "risk_level": "unknown",
                "coverage_level": "partial",
                "scan_profile": target.scan_profile,
                "scanner_source": "none",
                "engine": "none",
                "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                "audit_ref": "",
                "parent_asset_id": target.parent_asset_id,
                "parent_asset_kind": target.parent_asset_kind,
                "failure_kind": "",
                "hash_failed": False,
                "scanner_config_key": cfg_key,
                "retry_boot_id": self._boot_id,
                "retry_count": 0,
                "retry_exhausted": False,
                "next_retry_at": "",
                "next_retry_at_ts": 0.0,
                "trigger": "manual_rescan",
                "source_path": str(target.path),
            }
            records[key] = self.ledger.merge_fields(
                existing, fields, target.asset_kind, target.root_id, target.asset_id
            )
            return copy.deepcopy(records[key])

        try:
            record = await asyncio.to_thread(
                self.ledger.update_batch,
                _mark_pending,
                timeout=self._RESCAN_LOCK_TIMEOUT_SECONDS,
            )
        except OSError:
            # TimeoutError is a subclass of OSError; ledger lock timeouts and
            # file I/O failures both map to the busy response.
            return {
                "success": False,
                "code": "scan_busy",
                "error_code": "scan_busy",
                "detail": "scan ledger is busy",
            }
        self._manual_rescan_keys.add(key)
        self.schedule_reconcile("manual_rescan")
        summary = self._summary_from_record(cfg, record, include_risks=False)
        return {
            "success": True,
            "accepted": True,
            "name": target.name,
            "asset_kind": target.asset_kind,
            "root_id": target.root_id,
            "scan": summary,
        }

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
            self._scheduled_task = asyncio.create_task(self._drain_scheduled(), name="asset-scan-reconcile-scheduled")

    def schedule_reconcile(self, trigger: str = "operation") -> None:
        """Coalesce trigger bursts into at most one queued follow-up reconcile."""
        try:
            if not self.config().enabled:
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
        coro = self._wait_for_background(include_scheduled=True)
        if timeout is None:
            await coro
        else:
            await asyncio.wait_for(coro, timeout=timeout)

    # ── background loop and summaries ──────────────────────────────────────

    async def run_loop(self, stop_event: asyncio.Event, *, interval: float | None = None) -> None:
        self._running = True
        self._loop = asyncio.get_running_loop()
        cfg = self.config()
        period = interval if interval is not None else cfg.interval_seconds
        cleanup_task = asyncio.create_task(self._run_cleanup_with_retry(stop_event), name="asset-scan-startup-cleanup")
        try:
            while not stop_event.is_set():
                try:
                    first = not self._cleanup_done and not self._cleanup_exhausted
                    await self.reconcile("startup" if first else "periodic")
                except Exception:  # noqa: BLE001
                    logger.warning("[asset-scan] reconciler iteration failed", exc_info=True)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=period)
                except asyncio.TimeoutError:
                    continue
        finally:
            self._running = False
            if not cleanup_task.done():
                cleanup_task.cancel()
            # return_exceptions captures cleanup_task's own CancelledError.
            await asyncio.gather(cleanup_task, return_exceptions=True)

    @staticmethod
    def _summary_from_record(
        cfg: ScanConfig,
        record: Mapping[str, Any] | None,
        *,
        status: str | None = None,
        reason: str | None = None,
        include_risks: bool = True,
    ) -> dict[str, Any]:
        r = record or {}
        if reason is None:
            reason = str(
                r.get("scan_reason")
                or ("scan_monitor_disabled" if not cfg.enabled else "baseline_not_recorded")
            )
        return {
            "requested": cfg.requested,
            "enabled": cfg.enabled,
            "effective": cfg.effective,
            "scan_status": status if status is not None else str(r.get("status") or "untracked"),
            "scan_reason": reason,
            "risk_level": str(r.get("risk_level") or "unknown"),
            "coverage_level": str(r.get("coverage_level") or "partial"),
            "scanner_source": str(r.get("scanner_source") or "none"),
            "scan_profile": str(r.get("scan_profile") or ""),
            "flow_used": str(r.get("flow_used") or ""),
            "retry_count": int(r.get("retry_count") or 0),
            "next_retry_at": str(r.get("next_retry_at") or ""),
            "retry_exhausted": bool(r.get("retry_exhausted")),
            "content_hash": str(r.get("content_hash") or ""),
            "findings_summary": AssetScanService._findings_summary_for_output(
                r.get("findings_summary"), include_risks=include_risks
            ),
            "audit_ref": str(r.get("audit_ref") or ""),
            "updated_at": str(r.get("updated_at") or ""),
        }

    @staticmethod
    def _findings_summary_for_output(raw: Any, *, include_risks: bool = True) -> dict[str, Any]:
        data = dict(raw) if isinstance(raw, Mapping) else {"count": 0, "by_severity": {}, "risks": []}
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
            return self._summary_from_record(cfg, None, status="untracked", reason="unsupported_asset_kind")
        roots = list(root_ids) if root_ids is not None else None
        record = self.ledger.find_record(asset_kind, asset_id, root_ids=roots, root_id=root_id)
        if record is not None and (record.get("asset_kind") or "") not in SUPPORTED_ASSET_KINDS:
            return self._summary_from_record(cfg, record, status="untracked", reason="unsupported_asset_kind")
        return self._summary_from_record(cfg, record, include_risks=include_risks)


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
    resolved_service = service if service is not None else _SERVICE
    if cfg is None:
        cfg = resolved_service.config() if resolved_service is not None else resolve_scan_config()
    # resolve_scan_config() only enables scanning in AgentOS deployments; when
    # disabled, keep non-AgentOS/disabled API responses byte-for-byte unchanged.
    if cfg is None or not cfg.enabled:
        return payload
    summary = (resolved_service or get_scan_service()).get_summary(
        asset_kind, asset_id, root_ids=root_ids, cfg=cfg, root_id=root_id, include_risks=include_risks
    )
    payload.update(flatten_scan_summary(summary))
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
        from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

        if not is_agentos_runtime():
            return
        get_scan_service().schedule_reconcile(trigger)
    except Exception:  # noqa: BLE001
        pass


async def asset_scan_loop(stop_event: asyncio.Event, *, service: AssetScanService | None = None) -> None:
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    if not is_agentos_runtime():
        return
    svc = service or get_scan_service()
    if not svc.config().enabled:
        # Disabled deployments still clean legacy publish leftovers at startup.
        await svc.run_cleanup_with_retry(stop_event)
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
    "classify_scan_outcome",
    "compute_normalized_hash",
    "compute_zip_normalized_hash",
    "create_snapshot",
    "discover_assets",
    "discover_roots",
    "flatten_scan_summary",
    "get_scan_service",
    "has_no_llm_warning",
    "has_stage_warning",
    "mcp_scan_root_ids",
    "resolve_scan_config",
    "schedule_asset_scan_reconcile",
    "skill_rescan_root_ids",
    "skill_scan_root_ids",
    "set_scan_service",
]
