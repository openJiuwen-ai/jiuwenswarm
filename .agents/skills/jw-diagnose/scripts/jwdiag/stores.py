# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded projections of the local Team, Session and Runtime stores."""

import hashlib
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from jiuwenswarm.common import paths

from jwdiag.evidence import fields, label, timestamp
from jwdiag.host import mapping, read_yaml


@contextmanager
def reader(path: Path) -> Iterator[sqlite3.Connection]:
    """Read quiescent databases in place. Isolate live SQLite sidecars from the original."""
    with tempfile.TemporaryDirectory(prefix="jw-diag-") as name:
        wal = Path(f"{path}-wal")
        if path.is_symlink() or not path.is_file():
            raise OSError("database")
        if Path(f"{path}-journal").exists():
            raise OSError("rollback_journal")
        if wal.exists():
            files = (path, wal)
            before = [(f.stat().st_size, f.stat().st_mtime_ns) for f in files]
            size = sum(pair[0] for pair in before)
            if size > min(128 * 1024**2, shutil.disk_usage(name).free // 4) or wal.is_symlink():
                raise OSError("copy_budget")
            for source in files:
                shutil.copyfile(source, Path(name) / source.name)
            if before != [(f.stat().st_size, f.stat().st_mtime_ns) for f in files]:
                raise OSError("database_changed")
            uri = (Path(name) / path.name).as_uri() + "?mode=ro"
        else:
            uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        db = sqlite3.connect(uri, uri=True, timeout=0.1)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            deadline = time.monotonic() + 1
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            yield db
        finally:
            db.close()


def team_state(sid: str, team: str, gaps: Counter) -> dict:
    path = paths.get_profile_data_dir() / ".agent_teams" / "team.db"
    suffix = hashlib.blake2s(sid.encode(), digest_size=8).hexdigest()
    tables = {
        "team_member": "member_name, role, status, execution_status",
        f"team_task_{suffix}": "task_id, status, assignee, updated_at",
        f"team_task_dependency_{suffix}": "task_id, depends_on_task_id, resolved",
        f"team_message_{suffix}": "message_id, from_member_name, to_member_name, timestamp, broadcast, is_read",
        f"message_read_status_{suffix}": "member_name, read_at",
    }
    state = {}
    try:
        with reader(path) as db:
            for table, columns in tables.items():
                # Identifiers are compile-time constants or a fixed-size hex digest.
                order = "ORDER BY timestamp DESC" if table.startswith("team_message_") else ""
                try:
                    rows = db.execute(f"SELECT {columns} FROM {table} WHERE team_name=? {order} LIMIT 101",
                                      (team,)).fetchall()
                except sqlite3.Error:
                    gaps["team_table_unavailable"] += 1
                    continue
                if len(rows) > 100:
                    gaps["team_limit"] += 1
                state[table] = [
                    {key: value if isinstance(value, int) else label(value) for key, value in dict(row).items()}
                    for row in rows[:100]
                ]
    except (OSError, sqlite3.Error):
        gaps["team_unavailable"] += 1
    return state


def session_spans(sid: str, gaps: Counter) -> list[dict]:
    root = paths.get_user_workspace_dir()
    _, config = read_yaml(root / "config" / "config.yaml")
    custom = mapping(config.get("trajectory_ui")).get("db_path")
    base = root / ".trace" / "sessions"
    if isinstance(custom, str) and custom.strip():
        base = root / Path(custom.strip()).expanduser()
    digest = hashlib.sha256(sid.encode()).hexdigest()
    path = base / digest[:2] / f"{digest}.sqlite3"
    if not path.is_file():
        gaps["session_trace_absent"] += 1
        return []
    try:
        with reader(path) as db:
            rows = db.execute(
                "SELECT trace_id, span_id, parent_span_id, request_id, run_id, start_time_unix_nano, "
                "end_time_unix_nano, has_error FROM otlp_span_records WHERE session_id=? "
                "ORDER BY start_time_unix_nano DESC LIMIT 501", (sid,),
            ).fetchall()
        if len(rows) > 500:
            gaps["trace_limit"] += 1
        result = []
        for row in rows[:500]:
            event = fields(dict(row))
            start = int(row["start_time_unix_nano"])
            event.update(source="trajectory", type="session.span", session_id=sid, timestamp=start / 1e9,
                         duration_ms=(int(row["end_time_unix_nano"]) - start) / 1e6, ok=not row["has_error"],
                         ref=f"{path.name}#{event.get('span_id')}")
            result.append(event)
        return result
    except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
        gaps["session_trace_unavailable"] += 1
        return []


def runtime_spans(gaps: Counter, since: float) -> list[dict]:
    """Read lifecycle facts, keeping runtime run IDs separate from diagnosis and session IDs."""
    base = paths.get_user_workspace_dir() / ".trace" / "runtime"
    result = []
    try:
        files = sorted(base.glob("*/*.sqlite3"), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        gaps["runtime_unavailable"] += 1
        return []
    if len(files) > 8:
        gaps["runtime_file_limit"] += 1
    for path in files[:8]:
        try:
            if path.stat().st_mtime < since:
                continue
            with reader(path) as db:
                meta = dict(db.execute("SELECT run_id, role, pid, worker_instance, generation FROM meta").fetchone())
                rows = db.execute(
                    "SELECT trace_id, span_id, parent_span_id, name, outcome, start_ns, end_ns "
                    "FROM span_records WHERE end_ns>=? ORDER BY ingest_seq DESC LIMIT 201", (int(since * 1e9),),
                ).fetchall()
            if len(rows) > 200:
                gaps["trace_limit"] += 1
            for row in rows[:200]:
                event = fields(meta)
                event.update(fields(dict(row)))
                event.update(source="runtime", role=label(meta["role"]), type=label(row["name"]) or "runtime.span",
                             timestamp=timestamp(row["start_ns"] / 1e9),
                             duration_ms=(row["end_ns"] - row["start_ns"]) / 1e6,
                             ref=f"runtime/{path.parent.name}/{path.name}#{event.get('span_id')}")
                result.append(event)
        except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
            gaps["runtime_unavailable"] += 1
    return result
