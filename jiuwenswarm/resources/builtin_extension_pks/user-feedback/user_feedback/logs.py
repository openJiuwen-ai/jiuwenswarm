"""Collect recent WorkSwarm application logs for bug reports.

Only service, runtime and task execution logs are collected. Conversation
records, ``openjiuwen_runtime.log`` and ``llm.log`` are deliberately excluded:
the first carries the conversation itself, the second the contents of files the
agent read, and ``llm.log`` the whole request of a failed model call, which
holds the conversation sent to the model (system prompt, user text, earlier
replies and tool results).

Each log is looked up where the host writes it today, in the directory
``common.paths`` reports for its service (one directory per service, movable
through ``config.yaml``), and then where earlier versions wrote it, in case an
old copy is the newest one.

A report carries the lines of the conversation it is about and the lines of no
conversation. The service logs mark their lines with ``session_id=<id>``, and
conversation content, for example the arguments of tool calls, is logged
together with the id of its conversation. A report of a failed turn names its
conversation and keeps the lines marked with it. A report started from the
sidebar names none and keeps the unmarked lines only.
"""

from __future__ import annotations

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
)
# The worker's stderr logs: in the directory the host resolves for them
# (``get_worker_output_logs_dir``, which also honours ``JIUWEN_WORKER_LOG_DIR``).
# Earlier versions kept them under the runtime directory and under ``logs``.
WORKER_LOG_ENV = "JIUWEN_WORKER_LOG_DIR"
LEGACY_WORKER_LOG_DIRECTORIES = ("run/worker-logs", "logs/worker-logs")
WORKER_LOG_GLOB = "runtime-worker-*.stderr.log*"

# Timestamp shapes: ``2026-12-17 10:40:23.123`` at the start of a line (service,
# gateway and core logs) and ``"timestamp":"2026-12-17T10:40:23..."`` inside a
# JSON event line (the runner log).
_LINE_STAMP = re.compile(rb"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")
_JSON_STAMP = re.compile(rb'"timestamp":\s*"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}')
_STAMP_WIDTH = 19
# The conversation a line belongs to: ``session_id=<id>`` in the text logs, or
# ``"session_id": "<id>"`` in a JSON line. ``session_id=None`` names none.
_SESSION_ID = re.compile(rb"""session_id["']?\s*[:=]\s*["']?([A-Za-z0-9_-]+)""")
_NO_SESSION_ID = b"None"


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
    """Return the directories the worker's stderr logs may be in, current layout first."""

    current = _host_directory("get_worker_output_logs_dir")
    run_directory = _host_directory("get_run_dir")
    earlier = (run_directory / "worker-logs",) if run_directory is not None else ()
    return tuple(dict.fromkeys(
        ((current,) if current is not None else ())
        + earlier
        + tuple(root / relative for relative in LEGACY_WORKER_LOG_DIRECTORIES)
    ))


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
    """Read at most the trailing ``limit`` bytes; empty when ``limit`` is not positive.

    A first line cut by the read is dropped: its start is not in the data, so
    neither its time nor its conversation can be told.
    """

    if limit <= 0:
        return b""
    with path.open("rb") as handle:
        size = path.stat().st_size
        skipped = max(0, size - limit)
        handle.seek(skipped)
        data = handle.read(limit)
    cut = data.find(b"\n") if skipped else -1
    if 0 <= cut < len(data) - 1:
        return data[cut + 1:]
    return data


def _line_stamp(line: bytes) -> bytes | None:
    """Return the ``YYYY-MM-DD HH:MM:SS`` stamp that starts a record, if any."""

    match = _LINE_STAMP.match(line[:32])
    if match is None:
        match = _JSON_STAMP.search(line[:256])
        if match is None:
            return None
    return match.group(0)[-_STAMP_WIDTH:].replace(b"T", b" ")


def split_records(data: bytes) -> list[bytes]:
    """Split log data into its records.

    A record is one timestamped line plus the untimestamped lines after it
    (tracebacks, continuations). Whatever comes before the first timestamp is
    a record of its own.
    """

    records: list[list[bytes]] = []
    for line in data.split(b"\n"):
        if not records or _line_stamp(line) is not None:
            records.append([line])
        else:
            records[-1].append(line)
    return [b"\n".join(record) for record in records]


def filter_recent_lines(data: bytes, cutoff_text: str) -> bytes:
    """Drop records older than ``cutoff_text`` (``YYYY-MM-DD HH:MM:SS``)."""

    cutoff = cutoff_text.encode("ascii")
    kept: list[bytes] = []
    keeping = True
    for record in split_records(data):
        stamp = _line_stamp(record)
        if stamp is not None:
            keeping = stamp >= cutoff
        if keeping:
            kept.append(record)
    return b"\n".join(kept)


def filter_session_lines(data: bytes, session_id: str | None) -> bytes:
    """Keep the records of the conversation ``session_id`` names, and of no conversation.

    ``None`` names no conversation, so every attributed record is left out. A
    record belongs to the conversations it names; one that names another
    conversation besides the reported one is left out as well.
    """

    own = session_id.encode("utf-8") if session_id else None
    kept: list[bytes] = []
    for record in split_records(data):
        sessions = set(_SESSION_ID.findall(record))
        sessions.discard(_NO_SESSION_ID)
        if sessions and sessions != {own}:
            continue
        kept.append(record)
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


def collect_logs(
    workspace_dir: Path, *, now: datetime | None = None, session_id: str | None = None,
) -> list[tuple[str, bytes]]:
    """Collect the last 12 hours of application logs within the size budget.

    Only the lines of the conversation ``session_id`` names and the lines of no
    conversation are collected; see ``filter_session_lines``.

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
        data = filter_recent_lines(filter_session_lines(data, session_id), cutoff_text)
        if data.strip():
            collected.append((name, data))
            total += len(data)
    return collected
