# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded projections of the local Team, Session and Runtime stores."""

import hashlib
import shutil
import sqlite3
import tempfile
import time
import zlib
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from jiuwenswarm.common import paths

from jwdiag.evidence import fields, json_object, label, timestamp
from jwdiag.host import mapping, read_yaml
from jwdiag.model_input import InputReader, LIMIT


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
                if table.startswith("team_message_"):
                    keys = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                    if "meta" in keys:
                        columns += ", CASE WHEN length(meta)<=65536 THEN meta END AS meta, length(meta)>65536 AS oversized"
                try:
                    rows = db.execute(f"SELECT {columns} FROM {table} WHERE team_name=? {order} LIMIT 101",
                                      (team,)).fetchall()
                except sqlite3.Error:
                    gaps["team_table_unavailable"] += 1
                    continue
                if len(rows) > 100:
                    gaps["team_limit"] += 1
                state[table] = []
                for row in rows[:100]:
                    values = dict(row)
                    raw = values.pop("meta", None)
                    if values.pop("oversized", False):
                        gaps["team_limit"] += 1
                    item = {k: v if isinstance(v, int) else label(v) for k, v in values.items()}
                    if item.get("broadcast") == 1 and isinstance(raw, str):
                        meta = json_object(raw)
                        feedback = mapping(meta.get("delivery_feedback"))
                        if len(feedback) > 100:
                            gaps["team_limit"] += 1
                        item["handled"] = {
                            member: receipt["handled"] for member, receipt in list(feedback.items())[:100]
                            if label(member) and type(mapping(receipt).get("handled")) is bool
                        }
                    state[table].append(item)
    except (OSError, sqlite3.Error):
        gaps["team_unavailable"] += 1
    return state


def session_spans(sid: str, gaps: Counter, history: list[dict]) -> list[dict]:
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
            columns = {row[1] for row in db.execute("PRAGMA table_info(otlp_span_records)")}
            subject = "execution_subject_id" if "execution_subject_id" in columns else "NULL"
            payload = "NULL AS payload, 0 AS oversized"
            if "raw_json" in columns:
                payload = (f"CASE WHEN length(raw_json)<={LIMIT} THEN raw_json END AS payload, "
                           f"length(raw_json)>{LIMIT} AS oversized")
            rows = db.execute(
                "SELECT trace_id, span_id, parent_span_id, session_id, request_id, run_id, start_time_unix_nano, "
                f"end_time_unix_nano, has_error, {subject} AS subject, {payload} "
                "FROM otlp_span_records WHERE session_id=? ORDER BY start_time_unix_nano DESC LIMIT 501", (sid,),
            )
            inputs = InputReader(db, history, gaps)
            result = []
            for row in rows:
                if len(result) == 500:
                    gaps["trace_limit"] += 1
                    break
                event = fields(dict(row))
                start = int(row["start_time_unix_nano"])
                event.update(source="trajectory", type="session.span", session_id=sid, timestamp=start / 1e9,
                             duration_ms=(int(row["end_time_unix_nano"]) - start) / 1e6, ok=not row["has_error"],
                             ref=f"{path.name}#{event.get('span_id')}")
                if "raw_json" in columns:
                    inputs.attach(event, row)
                result.append(event)
        return result
    except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
        gaps["session_trace_unavailable"] += 1
        return []


def lifecycle_attributes(blob: bytes) -> dict:
    """Project only process lifecycle attributes from a bounded OTLP payload."""
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(blob, 65536)
        if not decoder.eof:
            return {}
        payload = json_object(raw.decode("utf-8"))
    except (zlib.error, UnicodeError, TypeError):
        return {}
    # Core serializes one OTLP ExportTraceServiceRequest per stored runtime span.
    for key in ("resourceSpans", "scopeSpans", "spans"):
        nested = payload.get(key)
        if not isinstance(nested, list) or len(nested) != 1:
            break
        payload = mapping(nested[0])
    attrs = payload.get("attributes", {})
    if isinstance(attrs, list):
        attrs = {str(item.get("key")): mapping(item.get("value")) for item in attrs if isinstance(item, dict)}
        attrs = {k: v.get("stringValue", v.get("intValue")) for k, v in attrs.items()}
    values = mapping(attrs)
    event = fields({"worker_exit_code": values.get("runtime.exit_code"), "worker_pid": values.get("runtime.worker_pid"),
                    "worker_instance": values.get("runtime.worker_instance"), "backoff_ms": values.get("runtime.backoff_ms"),
                    "attempt": values.get("runtime.attempt")})
    reason = label(values.get("runtime.reason_code"))
    if reason:
        event["reason_code"] = reason
    return event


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
                columns = {row[1] for row in db.execute("PRAGMA table_info(span_records)")}
                payload = "substr(raw_json,1,65536)" if "raw_json" in columns else "NULL"
                rows = db.execute(
                    f"SELECT trace_id, span_id, parent_span_id, name, outcome, start_ns, end_ns, {payload} AS payload "
                    "FROM span_records WHERE end_ns>=? ORDER BY ingest_seq DESC LIMIT 201", (int(since * 1e9),),
                ).fetchall()
            if len(rows) > 200:
                gaps["trace_limit"] += 1
            for row in rows[:200]:
                event = fields(meta)
                event.update(fields(dict(row)))
                if row["payload"] and row["name"] in ("worker.exited", "worker.restart", "worker.ipc_lost"):
                    event.update(lifecycle_attributes(row["payload"]))
                event.update(source="runtime", role=label(meta["role"]), type=label(row["name"]) or "runtime.span",
                             timestamp=timestamp(row["start_ns"] / 1e9),
                             duration_ms=(row["end_ns"] - row["start_ns"]) / 1e6,
                             ref=f"runtime/{path.parent.name}/{path.name}#{event.get('span_id')}")
                result.append(event)
        except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
            gaps["runtime_unavailable"] += 1
    return result
