"""Locate runtime worker logs for the verification scripts.

Logs moved from the legacy ``logs/swarm-*.log`` files to per-service files.
The Supervisor logs ``runtime worker agent_ready pid=<pid>`` through the
``jiuwenswarm.server.*`` logger, which is written to ``logs/server/agent_server.log``.
Both layouts are supported: prefer the current layout, fall back to the legacy one.
"""
from __future__ import annotations

import glob
import os
import re

AGENT_READY_RE = re.compile(r"agent_ready pid=(\d+)")

# Current layout: per-service logs; the legacy glob only matches pre-refactor trees.
_CURRENT_LOG_PATTERNS = (
    os.path.join("logs", "server", "agent_server.log*"),
    os.path.join("logs", "gateway", "agent_gateway", "agent_server.log*"),
    os.path.join("logs", "gateway", "gateway.log*"),
)
_LEGACY_LOG_PATTERNS = (
    os.path.join("logs", "swarm-*.log"),
)


def _newest_match(root: str, patterns: tuple[str, ...]) -> str | None:
    matches: list[str] = []
    for pattern in patterns:
        matches.extend(glob.glob(os.path.join(root, pattern)))
    if not matches:
        return None
    return max(matches, key=os.path.getmtime)


def worker_log_path(root: str = ".") -> str | None:
    """Return the newest log file that can contain worker ``agent_ready`` lines."""
    return _newest_match(root, _CURRENT_LOG_PATTERNS) or _newest_match(root, _LEGACY_LOG_PATTERNS)


def latest_worker_pid(root: str = ".") -> int | None:
    """Return the PID reported by the last ``agent_ready`` line, or ``None``."""
    path = worker_log_path(root)
    if not path:
        return None
    pid = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            match = AGENT_READY_RE.search(line)
            if match:
                pid = int(match.group(1))
    return pid


def count_agent_ready(path: str) -> int:
    """Count ``agent_ready pid=`` lines in one worker log file (0 when unreadable)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return sum(1 for line in fh if "agent_ready pid" in line)
    except OSError:
        return 0
