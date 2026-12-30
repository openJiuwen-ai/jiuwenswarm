# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configuration resolution for the local trajectory read store."""

from __future__ import annotations

import hashlib
import logging
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.paths import get_user_workspace_dir

logger = logging.getLogger(__name__)

DEFAULT_QUEUE_SIZE = 4096
DEFAULT_BATCH_SIZE = 64
# Debounce window for coalescing a running span's snapshots. Each snapshot that
# survives it rewrites that span's whole payload, so a wider window is close to
# a linear cut in write volume. Final records preempt the wait, so this only
# sets how often a live span's progress is refreshed, never how fast a finished
# one lands.
DEFAULT_FLUSH_INTERVAL_MS = 500
DEFAULT_RETENTION_DAYS = 7
DEFAULT_DETAIL_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_SESSION_DATABASE_DIRECTORY = "sessions"
# Stream frames stand in for a span's output only while that span is still
# writing it. Once its record lands the record is authoritative and the frames
# are read by nothing, so they are dropped as the record is committed. Turning
# this off keeps every frame for the lifetime of its turn page, which is what a
# reader replaying a finished answer frame by frame would need.
DEFAULT_DISCARD_FINAL_SPAN_FRAMES = True


@dataclass(frozen=True, slots=True)
class TrajectoryStoreSettings:
    """Resolved writer/reader settings; zero retention days keeps data forever.

    ``enabled`` is always True since the trajectory data plane became
    unconditional: the SQLite session records are written regardless of the
    ``trajectory_ui`` switches, which only drive UI presentation. The field is
    kept so the runtime keeps a defensive stop path for directly constructed
    settings, and so settings-equality restarts keep working.
    """

    enabled: bool
    database_path: Path
    retention_days: int
    queue_size: int
    batch_size: int
    flush_interval_ms: int
    detail_max_bytes: int = DEFAULT_DETAIL_MAX_BYTES
    discard_final_span_frames: bool = DEFAULT_DISCARD_FINAL_SPAN_FRAMES


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _diagnosis_switch(section: Mapping[str, Any]) -> bool:
    """Return the raw ``trajectory_ui.diagnosis_enabled`` switch.

    The switch only drives the diagnosis UI entry and the diagnosis service;
    it no longer influences whether the trajectory data plane records.
    """
    return _as_bool(section.get("diagnosis_enabled"), False)


def _positive_int(value: Any, default: int, *, minimum: int = 1) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def _resolve_database_path(value: Any, workspace: Path) -> Path:
    raw_path = str(value or "").strip()
    if not raw_path:
        return workspace / ".trace" / DEFAULT_SESSION_DATABASE_DIRECTORY
    configured = Path(raw_path).expanduser()
    if configured.is_absolute():
        return configured
    return workspace / configured


def session_database_path(database_root: Path, session_id: str) -> Path:
    """Return the traversal-safe SQLite path owned by one session.

    Args:
        database_root: Root directory containing all session databases.
        session_id: Stable session identifier used only as hash input.

    Returns:
        A platform-independent path containing no user-controlled component.

    Raises:
        ValueError: If the session identifier is empty or padded.
    """
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id or normalized_session_id != session_id:
        raise ValueError("session_id must be a non-empty normalized string")
    digest = hashlib.sha256(normalized_session_id.encode("utf-8")).hexdigest()
    return Path(database_root) / digest[:2] / f"{digest}.sqlite3"


def database_files(database_path: Path) -> tuple[Path, Path, Path]:
    """Return a SQLite database file and the WAL sidecars that belong to it.

    Deleting a database means deleting all three: a WAL left behind would be
    replayed into whatever database is later created at the same path.
    """
    path = Path(database_path)
    return path, path.with_name(f"{path.name}-wal"), path.with_name(f"{path.name}-shm")


def database_archives(database_path: Path) -> tuple[Path, ...]:
    """Return the schema-archive directories that belong to one session database.

    Archives are written as sibling directories of the database they were
    rebuilt from and share its lifecycle: deleting the session database
    deletes its archives.
    """
    path = Path(database_path)
    return tuple(sorted(path.parent.glob(f"{path.name}.schema-*.archive")))


def remove_database_archives(database_path: Path) -> None:
    """Remove the schema-archive directories that belong to one database.

    Best effort: unlike the database files themselves, an archive directory
    that cannot be removed is logged and left behind for the next sweep to
    retry instead of failing the deletion.
    """
    for archive_dir in database_archives(database_path):
        try:
            shutil.rmtree(archive_dir)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(
                "Trajectory schema archive %s could not be removed: %s",
                archive_dir,
                exc,
            )


def load_trajectory_store_settings(
    config: Mapping[str, Any] | None = None,
    *,
    workspace: Path | None = None,
) -> TrajectoryStoreSettings:
    """Resolve the ``trajectory_ui`` block without mutating user configuration.

    Args:
        config: Optional complete JiuwenSwarm configuration mapping.
        workspace: Optional data root override, primarily for isolated tests.

    Returns:
        Validated settings with conservative defaults from the data contract.
    """
    source = config if config is not None else get_config()
    raw_section = source.get("trajectory_ui", {}) if isinstance(source, Mapping) else {}
    section = raw_section if isinstance(raw_section, Mapping) else {}
    resolved_workspace = workspace if workspace is not None else get_user_workspace_dir()
    return TrajectoryStoreSettings(
        # Recording is unconditional: every session writes its SQLite records
        # so the data is available whenever the diagnosis entry is opened. The
        # legacy ``enabled`` / ``diagnosis_enabled`` keys no longer gate the
        # data plane — the diagnosis switch only controls UI presentation and
        # the diagnosis service. Retention days bound the disk footprint.
        enabled=True,
        database_path=_resolve_database_path(section.get("db_path"), resolved_workspace),
        retention_days=_positive_int(
            section.get("retention_days"),
            DEFAULT_RETENTION_DAYS,
            minimum=0,
        ),
        queue_size=_positive_int(section.get("queue_size"), DEFAULT_QUEUE_SIZE),
        batch_size=_positive_int(section.get("batch_size"), DEFAULT_BATCH_SIZE),
        flush_interval_ms=_positive_int(
            section.get("flush_interval_ms"),
            DEFAULT_FLUSH_INTERVAL_MS,
        ),
        detail_max_bytes=_positive_int(
            section.get("detail_max_bytes"),
            DEFAULT_DETAIL_MAX_BYTES,
            minimum=64 * 1024,
        ),
        discard_final_span_frames=_as_bool(
            section.get("discard_final_span_frames"),
            DEFAULT_DISCARD_FINAL_SPAN_FRAMES,
        ),
    )


def is_trajectory_diagnosis_enabled(config: Mapping[str, Any] | None = None) -> bool:
    """Return whether the trajectory diagnosis feature is switched on.

    This is the user-facing switch: it drives the diagnosis UI entry and the
    diagnosis service only. Recording is unconditional, so the switch no
    longer also turns the data plane on. ``load_trajectory_store_settings``
    ignores both ``trajectory_ui`` switches for recording.

    Args:
        config: Optional complete JiuwenSwarm configuration mapping.

    Returns:
        ``True`` when the diagnosis switch is on.
    """
    source = config if config is not None else get_config()
    raw_section = source.get("trajectory_ui", {}) if isinstance(source, Mapping) else {}
    section = raw_section if isinstance(raw_section, Mapping) else {}
    return _diagnosis_switch(section)


__all__ = [
    "DEFAULT_DETAIL_MAX_BYTES",
    "DEFAULT_DISCARD_FINAL_SPAN_FRAMES",
    "DEFAULT_SESSION_DATABASE_DIRECTORY",
    "TrajectoryStoreSettings",
    "database_archives",
    "database_files",
    "is_trajectory_diagnosis_enabled",
    "load_trajectory_store_settings",
    "remove_database_archives",
    "session_database_path",
]
