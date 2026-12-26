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
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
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


# ── Errors ──────────────────────────────────────────────────────────────────


class ScanLimitError(RuntimeError):
    """The archive exceeds the upload limits accepted by the scanner."""


class SymlinkRejectedError(ValueError):
    """A symlink was found in a scan target."""


# ── Small helpers ───────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_excluded_rel(parts: tuple[str, ...]) -> bool:
    if any(part in _EXCLUDED_DIR_NAMES for part in parts[:-1]):
        return True
    if parts[-1] in _EXCLUDED_DIR_NAMES or parts[-1] in _EXCLUDED_FILE_NAMES:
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
        for name in sorted(dirnames):
            full = base / name
            if full.is_symlink():
                raise SymlinkRejectedError(str(full))
            if name in _EXCLUDED_DIR_NAMES:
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
    if len(files) > max_members:
        raise ScanLimitError("too_many_members")
    total_uncompressed = sum(full.stat().st_size for _rel, full in files)
    if total_uncompressed > max_archive_bytes:
        raise ScanLimitError("archive_too_large")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel_parts, full in files:
            info = zipfile.ZipInfo("/".join(rel_parts))
            info.compress_type = zipfile.ZIP_DEFLATED
            with full.open("rb") as handle:
                zf.writestr(info, handle.read())
    data = buffer.getvalue()
    if not data or len(data) > max_archive_bytes:
        raise ScanLimitError("archive_too_large")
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
        self._thread_lock.acquire()
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = self._path.open("a+", encoding="utf-8")
            try:
                import portalocker  # type: ignore[import-not-found]

                self._portalocker = portalocker
                portalocker.lock(self._handle, portalocker.LOCK_EX)
            except ImportError:
                try:
                    import fcntl

                    fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX)
                    self._flock = fcntl
                except Exception:  # noqa: BLE001
                    pass
        except Exception:
            self._thread_lock.release()
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._handle is not None:
                try:
                    if self._portalocker is not None:
                        self._portalocker.unlock(self._handle)
                    elif self._flock is not None:
                        self._flock.flock(self._handle.fileno(), self._flock.LOCK_UN)
                except Exception:  # noqa: BLE001
                    pass
                self._handle.close()
        finally:
            self._thread_lock.release()
        return False


class ScanLedger:
    """Persistent JSON ledger guarded by a thread lock + portalocker file lock."""

    def __init__(self, directory: Path | None = None):
        self._explicit_dir = Path(directory) if directory is not None else None
        self._thread_lock = threading.RLock()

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

    def _load_raw(self) -> dict[str, Any]:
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

    def snapshot(self) -> dict[str, Any]:
        return self._load_raw()

    def _mutate(self, mutator: Callable[[dict[str, Any]], Any]) -> Any:
        with _FileLock(self.lock_path, self._thread_lock):
            data = self._load_raw()
            result = mutator(data)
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
            return result

    @staticmethod
    def _key(asset_kind: str, root_id: str, asset_id: str) -> str:
        return f"{asset_kind}|{root_id}|{asset_id}"

    def get_record(self, asset_kind: str, root_id: str, asset_id: str) -> dict[str, Any] | None:
        raw = self._load_raw().get("records", {}).get(self._key(asset_kind, root_id, asset_id))
        return dict(raw) if isinstance(raw, dict) else None

    def find_record(
        self, asset_kind: str, asset_id: str, root_ids: Iterable[str] | None = None
    ) -> dict[str, Any] | None:
        data = self._load_raw()
        records = data.get("records", {})
        roots = list(root_ids) if root_ids is not None else None
        if roots:
            for root_id in roots:
                rec = records.get(self._key(asset_kind, root_id, asset_id))
                if isinstance(rec, dict):
                    return dict(rec)
        matches: list[dict[str, Any]] = []
        for key, rec in records.items():
            if not isinstance(rec, dict):
                continue
            if rec.get("asset_kind") != asset_kind or rec.get("asset_id") != asset_id:
                continue
            if roots is not None and rec.get("root_id") not in roots:
                continue
            matches.append(dict(rec))
        if not matches:
            return None
        matches.sort(key=lambda rec: str(rec.get("updated_at") or ""), reverse=True)
        return matches[0]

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
            return dict(record)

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

    def root_initialized(self, root_id: str) -> bool:
        return root_id in self._load_raw().get("roots", {})

    def mark_root_initialized(self, root_id: str) -> None:
        def _apply(data: dict[str, Any]) -> None:
            data.setdefault("roots", {})[root_id] = {"initialized_at": _now_iso()}

        self._mutate(_apply)

    def append_event(self, event: Mapping[str, Any]) -> None:
        def _apply(data: dict[str, Any]) -> None:
            events = data.setdefault("events", [])
            events.append({"ts": _now_iso(), **dict(event)})
            del events[:-500]

        self._mutate(_apply)

    def list_records(self, *, asset_kind: str | None = None) -> list[dict[str, Any]]:
        records = self._load_raw().get("records", {})
        out = [dict(rec) for rec in records.values() if isinstance(rec, dict)]
        if asset_kind is not None:
            out = [rec for rec in out if rec.get("asset_kind") == asset_kind]
        return out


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
    ):
        self._http_transport = http_transport
        self._cli_probe_override = cli_probe
        self._cli_command_override = cli_command
        self._cli_probe_cache: tuple[list[str] | None, float] | None = None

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
            try:
                proc = await asyncio.wait_for(
                    asyncio.create_subprocess_exec(
                        *cmd,
                        "--version",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=_sanitized_env(),
                    ),
                    timeout=10.0,
                )
                await asyncio.wait_for(proc.wait(), timeout=10.0)
                if proc.returncode == 0:
                    result = cmd
                    break
            except Exception:  # noqa: BLE001
                continue
        self._cli_probe_cache = (result, now)
        return result

    async def _scan_cli(
        self, asset: DiscoveredAsset, archive_bytes: bytes, cfg: ScanConfig
    ) -> ScannerOutcome | None:
        cmd = await self.probe_cli()
        if not cmd:
            return None
        temp_dir = Path(tempfile.mkdtemp(prefix="jiuwenswarm-asset-scan-cli-"))
        try:
            root = temp_dir / "target"
            root.mkdir()
            _extract_zip_to_dir(archive_bytes, root)
            subcommand = "package" if asset.target_kind == "package" else "skill"
            proc = await asyncio.wait_for(
                asyncio.create_subprocess_exec(
                    *cmd,
                    subcommand,
                    str(root),
                    "--json",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=_sanitized_env(),
                ),
                timeout=cfg.timeout_seconds,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=cfg.timeout_seconds)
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


def has_no_llm_warning(payload: Mapping[str, Any]) -> bool:
    """Recognize skillscan's exact no-LLM degradation warnings in audit_log."""

    sources: list[Any] = []
    for key in ("audit_log", "stage_warnings", "warnings"):
        if key in payload:
            sources.append(payload[key])
    for text in _walk_strings(sources):
        if _NO_LLM_RE.search(text):
            return True
    return False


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
    """Map a raw scanner result to fail-closed ledger fields."""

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
    if raw_status in {"failed", "error", "cancelled", "canceled"} or raw_error:
        reason = str(raw_error or payload.get("reason") or f"scanner_status_{raw_status or 'error'}")
        return {
            **base,
            "status": "failed",
            "scan_reason": reason[:400],
            "risk_level": "unknown",
            "coverage_level": "partial",
            "audit_ref": str(payload.get("scan_id") or outcome.scan_id or ""),
        }

    risks_raw = payload.get("risks")
    risks = list(risks_raw) if isinstance(risks_raw, list) else []
    overall = _normalize_overall_risk(payload.get("overall_risk_level"))
    if risks:
        max_risk = _max_risk(risks)
        if _RISK_SEVERITY.get(overall, -1) < _RISK_SEVERITY.get(max_risk, 0):
            overall = max_risk
    no_llm = has_no_llm_warning(payload)
    summary = _summary_of_risks(risks)
    audit_ref = str(payload.get("scan_id") or outcome.scan_id or "")
    flow_used = str(payload.get("flow_used") or outcome.flow_used or "")

    finding_severities = {"low", "medium", "high", "critical"}
    if risks or overall in finding_severities:
        return {
            **base,
            "status": "finding_present",
            "scan_reason": "findings_present",
            "risk_level": overall if overall in _RISK_SEVERITY else _max_risk(risks),
            "findings_summary": summary,
            "coverage_level": "partial" if no_llm else "full_for_profile",
            "audit_ref": audit_ref,
            "flow_used": flow_used,
        }
    if no_llm:
        return {
            **base,
            "status": "degraded",
            "scan_reason": "llm_degraded_no_llm_warning",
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
        # Fail-closed: a clean/empty scanner response is an observation, not an
        # assurance that the asset passed.  This is deliberate Phase 1 behavior.
        if raw_status == "passed" and overall == "none" and not no_llm:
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
        self._inflight: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._running = False

    def config(self) -> ScanConfig:
        return self._config_resolver()

    async def _run_scan_for(
        self,
        snapshot: Path,
        asset: DiscoveredAsset,
        content_hash: str,
        cfg: ScanConfig,
    ) -> None:
        key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
        try:
            try:
                archive_bytes = await asyncio.to_thread(
                    build_scan_zip_from_dir,
                    snapshot,
                    max_archive_bytes=cfg.max_archive_bytes,
                    max_members=cfg.max_members,
                )
            except ScanLimitError as exc:
                fields = {
                    "status": "failed",
                    "scan_reason": str(exc),
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "scan_profile": asset.scan_profile,
                }
                self.ledger.update_if_hash_matches(asset.asset_kind, asset.root_id, asset.asset_id, content_hash, fields)
                return
            except SymlinkRejectedError as exc:
                fields = {
                    "status": "failed",
                    "scan_reason": f"symlink_rejected: {exc}",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "scan_profile": asset.scan_profile,
                }
                self.ledger.update_if_hash_matches(asset.asset_kind, asset.root_id, asset.asset_id, content_hash, fields)
                return
            if self._scanner is not None:
                raw = self._scanner(asset, archive_bytes, cfg)
                if asyncio.iscoroutine(raw):
                    raw = await raw
                if isinstance(raw, ScannerOutcome):
                    outcome = raw
                elif isinstance(raw, Mapping) and {"source", "payload", "error", "unavailable"} & set(raw.keys()):
                    outcome = ScannerOutcome(
                        source=str(raw.get("source") or "none"),
                        payload=raw.get("payload") if isinstance(raw.get("payload"), dict) else None,
                        error=raw.get("error"),
                        unavailable=bool(raw.get("unavailable", False)),
                        scan_id=raw.get("scan_id"),
                    )
                elif isinstance(raw, Mapping):
                    outcome = ScannerOutcome(source="rest", payload=dict(raw))
                else:
                    outcome = ScannerOutcome(source="none", error="invalid_scanner_result", unavailable=False)
            else:
                outcome = await self.channel.scan(asset, archive_bytes, cfg)
            fields = classify_scan_outcome(asset, outcome, cfg)
            fields.update(
                {
                    "content_hash": content_hash,
                    "hash_version": HASH_VERSION,
                    "name": asset.name,
                    "source_path": str(asset.path),
                    "parent_asset_id": asset.parent_asset_id,
                    "parent_asset_kind": asset.parent_asset_kind,
                }
            )
            self.ledger.update_if_hash_matches(asset.asset_kind, asset.root_id, asset.asset_id, content_hash, fields)
        except Exception as exc:  # noqa: BLE001 - scan failures must not crash the reconciler
            logger.warning("[asset-scan] scan failed for %s: %s", asset.asset_id, exc, exc_info=True)
            self.ledger.update_if_hash_matches(
                asset.asset_kind,
                asset.root_id,
                asset.asset_id,
                content_hash,
                {
                    "status": "failed",
                    "scan_reason": f"scan_exception: {type(exc).__name__}",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                },
            )
        finally:
            try:
                shutil.rmtree(snapshot, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
            self._inflight.discard(key)

    def _spawn_scan(self, snapshot: Path, asset: DiscoveredAsset, content_hash: str, cfg: ScanConfig) -> None:
        key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
        if key in self._inflight:
            shutil.rmtree(snapshot, ignore_errors=True)
            return
        self._inflight.add(key)
        task = asyncio.create_task(
            self._run_scan_for(snapshot, asset, content_hash, cfg),
            name=f"asset-scan-{asset.asset_kind}-{asset.asset_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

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
        root_specs = roots if roots is not None else self._roots_provider()
        counts = {
            "requested": cfg.requested,
            "enabled": True,
            "effective": cfg.effective,
            "trigger": trigger,
            "discovered": 0,
            "baseline": 0,
            "scheduled": 0,
            "unchanged": 0,
            "rejected": 0,
        }
        pending: list[tuple[Path, DiscoveredAsset, str]] = []
        for root in root_specs:
            initialized = self.ledger.root_initialized(root.root_id)
            try:
                assets = discover_assets(root)
            except Exception:  # noqa: BLE001
                logger.warning("[asset-scan] failed to enumerate root %s", root.root_id, exc_info=True)
                assets = []
            for asset in assets:
                counts["discovered"] += 1
                try:
                    content_hash = compute_normalized_hash(asset.path)
                except SymlinkRejectedError as exc:
                    counts["rejected"] += 1
                    self.ledger.upsert_record(
                        asset.asset_kind,
                        asset.root_id,
                        asset.asset_id,
                        {
                            "name": asset.name,
                            "status": "failed",
                            "scan_reason": f"symlink_rejected: {exc}",
                            "risk_level": "unknown",
                            "coverage_level": "partial",
                            "scan_profile": asset.scan_profile,
                            "scanner_source": "none",
                            "engine": "none",
                            "trigger": trigger,
                            "source_path": str(asset.path),
                            "content_hash": "",
                            "hash_version": HASH_VERSION,
                        },
                    )
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[asset-scan] hash failed for %s: %s", asset.asset_id, exc)
                    continue
                existing = self.ledger.get_record(asset.asset_kind, asset.root_id, asset.asset_id)
                if existing is not None and existing.get("content_hash") == content_hash:
                    if existing.get("status") != "pending":
                        counts["unchanged"] += 1
                        continue
                    key = self.ledger._key(asset.asset_kind, asset.root_id, asset.asset_id)
                    if key in self._inflight:
                        counts["unchanged"] += 1
                        continue
                if existing is None and not initialized:
                    counts["baseline"] += 1
                    self.ledger.upsert_record(
                        asset.asset_kind,
                        asset.root_id,
                        asset.asset_id,
                        {
                            "name": asset.name,
                            "status": "untracked",
                            "scan_reason": "stock_baseline",
                            "risk_level": "none",
                            "coverage_level": "partial",
                            "scan_profile": asset.scan_profile,
                            "scanner_source": "none",
                            "engine": "none",
                            "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                            "audit_ref": "",
                            "content_hash": content_hash,
                            "hash_version": HASH_VERSION,
                            "trigger": trigger,
                            "source_path": str(asset.path),
                            "parent_asset_id": asset.parent_asset_id,
                            "parent_asset_kind": asset.parent_asset_kind,
                        },
                    )
                    continue
                if not scan:
                    continue
                trigger_reason = "new_asset" if existing is None else "content_hash_changed"
                try:
                    snapshot = await asyncio.to_thread(create_snapshot, asset.path, self.ledger.snapshot_root)
                except SymlinkRejectedError as exc:
                    counts["rejected"] += 1
                    self.ledger.upsert_record(
                        asset.asset_kind,
                        asset.root_id,
                        asset.asset_id,
                        {
                            "name": asset.name,
                            "status": "failed",
                            "scan_reason": f"symlink_rejected: {exc}",
                            "risk_level": "unknown",
                            "coverage_level": "partial",
                            "scan_profile": asset.scan_profile,
                            "scanner_source": "none",
                            "engine": "none",
                            "trigger": trigger,
                            "source_path": str(asset.path),
                            "content_hash": content_hash,
                            "hash_version": HASH_VERSION,
                        },
                    )
                    continue
                except Exception:  # noqa: BLE001
                    logger.warning("[asset-scan] snapshot failed for %s", asset.asset_id, exc_info=True)
                    continue
                self.ledger.upsert_record(
                    asset.asset_kind,
                    asset.root_id,
                    asset.asset_id,
                    {
                        "name": asset.name,
                        "status": "pending",
                        "scan_reason": trigger_reason,
                        "risk_level": "unknown",
                        "coverage_level": "partial",
                        "scan_profile": asset.scan_profile,
                        "scanner_source": "none",
                        "engine": "none",
                        "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
                        "audit_ref": "",
                        "content_hash": content_hash,
                        "hash_version": HASH_VERSION,
                        "trigger": trigger,
                        "source_path": str(asset.path),
                        "parent_asset_id": asset.parent_asset_id,
                        "parent_asset_kind": asset.parent_asset_kind,
                    },
                )
                pending.append((snapshot, asset, content_hash))
            self.ledger.mark_root_initialized(root.root_id)
        for snapshot, asset, content_hash in pending:
            counts["scheduled"] += 1
            self._spawn_scan(snapshot, asset, content_hash, cfg)
        if wait and pending:
            tasks = [task for task in list(self._tasks)]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        return counts

    async def reconcile(
        self,
        trigger: str = "manual",
        *,
        roots: list[RootSpec] | None = None,
        wait: bool = False,
        scan: bool = True,
    ) -> dict[str, Any]:
        async with self._reconcile_lock:
            return await self._reconcile_locked(trigger, roots=roots, wait=wait, scan=scan)

    async def wait_idle(self, timeout: float | None = None) -> None:
        async def _drain() -> None:
            while True:
                tasks = [task for task in list(self._tasks) if not task.done()]
                if not tasks:
                    return
                await asyncio.gather(*tasks, return_exceptions=True)

        if timeout is None:
            await _drain()
        else:
            await asyncio.wait_for(_drain(), timeout=timeout)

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
        root_id: str = "publish",
    ) -> dict[str, Any]:
        """Scan an actual publish artifact (ZIP bytes), never an installed root.

        This is used by AssetPublishService for skill/mcp publish drafts and by
        teamskills skill publishing.  It is monitor-only and never raises on
        scan failure; it returns the API scan summary.
        """

        cfg = self.config()
        if not cfg.enabled:
            return self.get_summary(asset_kind, asset_id, root_ids=[root_id])
        if asset_kind not in SUPPORTED_ASSET_KINDS:
            return self.get_summary(asset_kind, asset_id, root_ids=[root_id])
        profile = PROFILE_SKILL_V1 if asset_kind in {ASSET_KIND_SKILL, ASSET_KIND_SWARMSKILL} else PROFILE_PACKAGE_GENERIC_V1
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
        fields: dict[str, Any] = {
            "name": name,
            "version": version,
            "source_artifact_sha256": source_artifact_sha256,
            "scan_profile": profile,
            "trigger": trigger,
            "hash_version": HASH_VERSION,
        }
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
            if self._scanner is not None:
                raw = self._scanner(pseudo, artifact_bytes, cfg)
                if asyncio.iscoroutine(raw):
                    raw = await raw
                if isinstance(raw, ScannerOutcome):
                    outcome = raw
                elif isinstance(raw, Mapping) and {"source", "payload", "error", "unavailable"} & set(raw.keys()):
                    outcome = ScannerOutcome(
                        source=str(raw.get("source") or "none"),
                        payload=raw.get("payload") if isinstance(raw.get("payload"), dict) else None,
                        error=raw.get("error"),
                        unavailable=bool(raw.get("unavailable", False)),
                        scan_id=raw.get("scan_id"),
                    )
                elif isinstance(raw, Mapping):
                    outcome = ScannerOutcome(source="rest", payload=dict(raw))
                else:
                    outcome = ScannerOutcome(source="none", error="invalid_scanner_result")
            else:
                outcome = await self.channel.scan(pseudo, artifact_bytes, cfg)
            classified = classify_scan_outcome(pseudo, outcome, cfg)
            self.ledger.upsert_record(
                asset_kind,
                root_id,
                asset_id,
                {
                    **fields,
                    **classified,
                    "content_hash": content_hash,
                    "source_path": "",
                },
            )
        except ScanLimitError as exc:
            self.ledger.upsert_record(
                asset_kind,
                root_id,
                asset_id,
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": str(exc),
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                },
            )
        except SymlinkRejectedError as exc:
            self.ledger.upsert_record(
                asset_kind,
                root_id,
                asset_id,
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": f"symlink_rejected: {exc}",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[asset-scan] publish artifact scan failed for %s: %s", asset_id, exc, exc_info=True)
            self.ledger.upsert_record(
                asset_kind,
                root_id,
                asset_id,
                {
                    **fields,
                    "status": "failed",
                    "scan_reason": f"scan_exception: {type(exc).__name__}",
                    "risk_level": "unknown",
                    "coverage_level": "partial",
                    "scanner_source": "none",
                    "engine": "none",
                    "content_hash": "",
                },
            )
        return self.get_summary(asset_kind, asset_id, root_ids=[root_id])

    async def run_loop(self, stop_event: asyncio.Event, *, interval: float | None = None) -> None:
        self._running = True
        cfg = self.config()
        period = interval if interval is not None else cfg.interval_seconds
        try:
            while not stop_event.is_set():
                try:
                    await self.reconcile("startup" if not self.ledger.root_initialized("agent_skills") else "periodic")
                except Exception:  # noqa: BLE001
                    logger.warning("[asset-scan] reconciler iteration failed", exc_info=True)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=period)
                except asyncio.TimeoutError:
                    continue
        finally:
            self._running = False

    def get_summary(
        self,
        asset_kind: str,
        asset_id: str,
        *,
        root_ids: Iterable[str] | None = None,
        cfg: ScanConfig | None = None,
    ) -> dict[str, Any]:
        cfg = cfg or self.config()
        if asset_kind not in SUPPORTED_ASSET_KINDS:
            record = None
            status = "untracked"
            reason = "unsupported_asset_kind"
        else:
            record = self.ledger.find_record(asset_kind, asset_id, root_ids=root_ids)
            status = str((record or {}).get("status") or "untracked")
            reason = str((record or {}).get("scan_reason") or ("scan_monitor_disabled" if not cfg.enabled else "baseline_not_recorded"))
            if record is not None and (record.get("asset_kind") or "") not in SUPPORTED_ASSET_KINDS:
                status = "untracked"
                reason = "unsupported_asset_kind"
        summary = {
            "requested": cfg.requested,
            "enabled": cfg.enabled,
            "effective": cfg.effective,
            "scan_status": status,
            "scan_reason": reason,
            "risk_level": str((record or {}).get("risk_level") or "unknown"),
            "coverage_level": str((record or {}).get("coverage_level") or "partial"),
            "scanner_source": str((record or {}).get("scanner_source") or "none"),
            "scan_profile": str((record or {}).get("scan_profile") or ""),
            "findings_summary": (record or {}).get("findings_summary") or {"count": 0, "by_severity": {}, "risks": []},
            "audit_ref": str((record or {}).get("audit_ref") or ""),
            "updated_at": str((record or {}).get("updated_at") or ""),
        }
        return summary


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
) -> dict[str, Any]:
    """Inject scan fields into an API list/detail item (in place + returned)."""

    if not isinstance(payload, dict):
        return payload
    svc = service or get_scan_service()
    summary = svc.get_summary(asset_kind, asset_id, root_ids=root_ids)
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
    """Schedule a background reconcile after an asset write operation."""

    try:
        cfg = get_scan_service().config()
        if not cfg.enabled:
            return
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    except Exception:  # noqa: BLE001
        return
    loop.create_task(get_scan_service().reconcile(trigger), name=f"asset-scan-reconcile-{trigger}")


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
    "classify_scan_outcome",
    "compute_normalized_hash",
    "compute_zip_normalized_hash",
    "create_snapshot",
    "discover_assets",
    "discover_roots",
    "flatten_scan_summary",
    "get_scan_service",
    "has_no_llm_warning",
    "resolve_scan_config",
    "scan_publish_artifact",
    "schedule_asset_scan_reconcile",
    "set_scan_service",
]
