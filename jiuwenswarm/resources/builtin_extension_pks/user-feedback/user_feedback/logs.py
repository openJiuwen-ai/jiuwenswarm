"""Collect recent WorkSwarm application logs for bug reports.

Only service, runtime and task execution logs are collected. Conversation
records and ``openjiuwen_runtime.log`` are deliberately excluded: they carry
conversation text or the contents of files the agent read.

Each log is looked up where the host writes it today, in the directory
``common.paths`` reports for its service (one directory per service, movable
through ``config.yaml``), and then where earlier versions wrote it, in case an
old copy is the newest one.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jiuwenswarm.common import paths

LOG_WINDOW_SECONDS = 12 * 60 * 60
# Mirrors the collection budget of the design: one file up to 10MB, all files
# together up to 60MB.
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 60 * 1024 * 1024
MAX_WORKER_FILES = 3

# One logical log: its name in the report, the ``common.paths`` function of
# the directory the host writes it to, its file name there, and the relative
# paths of earlier layouts. Groups are listed in collection priority order.
LOG_GROUPS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "agent_server.log",
        "get_server_logs_dir",
        "agent_server.log",
        ("logs/agent_server.log", "logs/agent/agent_server.log", "agent/.logs/agent_server.log"),
    ),
    (
        "gateway.log",
        "get_gateway_log_dir",
        "gateway.log",
        ("logs/gateway.log", "logs/agent/gateway.log", "agent/.logs/gateway.log"),
    ),
    (
        "jiuwen.log",
        "get_worker_logs_dir",
        "jiuwen.log",
        ("logs/run/jiuwen.log", "logs/core/jiuwen.log", "logs/agent/core/jiuwen.log"),
    ),
    ("runner.log", "get_worker_logs_dir", "runner.log", ("logs/runner.log",)),
    ("llm.log", "get_worker_logs_dir", "llm.log", ("logs/llm.log",)),
)
# The worker's stderr logs: under the runtime directory of the data root
# (``get_run_dir()``), or wherever ``JIUWEN_WORKER_LOG_DIR`` points; earlier
# versions kept them under ``logs``.
WORKER_LOG_ENV = "JIUWEN_WORKER_LOG_DIR"
LEGACY_WORKER_LOG_DIRECTORY = "logs/worker-logs"
WORKER_LOG_GLOB = "runtime-worker-*.stderr.log*"

# Timestamp shapes: ``2026-12-17 10:40:23.123`` at the start of a line (service,
# gateway and core logs) and ``"timestamp":"2026-12-17T10:40:23..."`` inside a
# JSON event line (runner and llm logs).
_LINE_STAMP = re.compile(rb"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")
_JSON_STAMP = re.compile(rb'"timestamp":\s*"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}')
_STAMP_WIDTH = 19


def _host_directory(function: str) -> Path | None:
    """Return the directory the host reports, or ``None`` when there is none.

    A host without the function, or one whose log settings cannot be read,
    still gets the logs of its earlier layouts.
    """

    resolver = getattr(paths, function, None)
    if resolver is None:
        return None
    try:
        return Path(resolver())
    except Exception:  # noqa: BLE001 - a host setting must not stop a report
        return None


def log_candidates(root: Path, function: str, file_name: str, legacy: tuple[str, ...]) -> tuple[Path, ...]:
    """Return where one logical log may be, the current location first."""

    directory = _host_directory(function)
    current = (directory / file_name,) if directory is not None else ()
    return tuple(dict.fromkeys(current + tuple(root / relative for relative in legacy)))


def worker_log_directories(root: Path) -> tuple[Path, ...]:
    """Return the directories the worker's stderr logs may be in, newest layout first."""

    configured = os.environ.get(WORKER_LOG_ENV, "").strip()
    if configured:
        return (Path(configured),)
    run_directory = _host_directory("get_run_dir")
    current = (run_directory / "worker-logs",) if run_directory is not None else ()
    return tuple(dict.fromkeys(current + (root / LEGACY_WORKER_LOG_DIRECTORY,)))


def newest_existing(candidates: tuple[Path, ...]) -> Path | None:
    """Return the most recently modified non-empty candidate, or ``None``.

    A freshly rotated active log is empty for a moment, so empty files lose to
    an older copy that still has content.
    """

    best: tuple[float, Path] | None = None
    for path in candidates:
        try:
            stat = path.stat()
        except OSError:
            continue
        if stat.st_size == 0:
            continue
        if best is None or stat.st_mtime > best[0]:
            best = (stat.st_mtime, path)
    return best[1] if best is not None else None


def read_tail(path: Path, limit: int) -> bytes:
    """Read at most the trailing ``limit`` bytes; empty when ``limit`` is not positive."""

    if limit <= 0:
        return b""
    with path.open("rb") as handle:
        size = path.stat().st_size
        handle.seek(max(0, size - limit))
        return handle.read(limit)


def _line_stamp(line: bytes) -> bytes | None:
    """Return the ``YYYY-MM-DD HH:MM:SS`` stamp that starts a record, if any."""

    match = _LINE_STAMP.match(line[:32])
    if match is None:
        match = _JSON_STAMP.search(line[:256])
        if match is None:
            return None
    return match.group(0)[-_STAMP_WIDTH:].replace(b"T", b" ")


def filter_recent_lines(data: bytes, cutoff_text: str) -> bytes:
    """Drop records older than ``cutoff_text`` (``YYYY-MM-DD HH:MM:SS``).

    A record is one timestamped line plus the untimestamped lines after it
    (tracebacks, continuations). Content before the first timestamp is kept.
    """

    cutoff = cutoff_text.encode("ascii")
    kept: list[bytes] = []
    keeping = True
    for line in data.split(b"\n"):
        stamp = _line_stamp(line)
        if stamp is not None:
            keeping = stamp >= cutoff
        if keeping:
            kept.append(line)
    return b"\n".join(kept)


def recent_worker_logs(root: Path, cutoff: datetime, limit: int) -> list[Path]:
    """Return the newest worker stderr logs modified after ``cutoff``.

    Every worker process writes its own file, so the run that failed is often
    not the newest one; keep the most recent few instead of a single file. A
    file name seen in several directories is sent once, from its newest copy.
    """

    found: dict[str, tuple[float, Path]] = {}
    for directory in worker_log_directories(root):
        if not directory.is_dir():
            continue
        for path in directory.glob(WORKER_LOG_GLOB):
            try:
                stat = path.stat()
            except OSError:
                continue
            if not (path.is_file() and stat.st_size > 0 and stat.st_mtime >= cutoff.timestamp()):
                continue
            known = found.get(path.name)
            if known is None or stat.st_mtime > known[0]:
                found[path.name] = (stat.st_mtime, path)
    ordered = sorted(found.items(), key=lambda item: (item[1][0], item[0]), reverse=True)
    return [path for _name, (_mtime, path) in ordered[:limit]]


def collect_logs(workspace_dir: Path, *, now: datetime | None = None) -> list[tuple[str, bytes]]:
    """Collect the last 12 hours of application logs within the size budget.

    Returns ``(name, data)`` pairs in priority order: service logs, runtime
    log, task execution logs, then worker stderr. Collection stops once the
    total budget is used up.
    """

    root = Path(workspace_dir)
    # Log lines carry local wall-clock time, so the cutoff is taken in local time.
    moment = now or datetime.now(timezone.utc).astimezone()
    cutoff = moment - timedelta(seconds=LOG_WINDOW_SECONDS)
    cutoff_text = cutoff.strftime("%Y-%m-%d %H:%M:%S")
    sources: list[tuple[str, Path | None]] = [
        (name, newest_existing(log_candidates(root, function, file_name, legacy)))
        for name, function, file_name, legacy in LOG_GROUPS
    ]
    sources.extend((path.name, path) for path in recent_worker_logs(root, cutoff, MAX_WORKER_FILES))

    collected: list[tuple[str, bytes]] = []
    total = 0
    for name, path in sources:
        if path is None or total >= MAX_TOTAL_BYTES:
            continue
        try:
            data = read_tail(path, min(MAX_FILE_BYTES, MAX_TOTAL_BYTES - total))
        except OSError:
            continue
        data = filter_recent_lines(data, cutoff_text)
        if data.strip():
            collected.append((name, data))
            total += len(data)
    return collected
