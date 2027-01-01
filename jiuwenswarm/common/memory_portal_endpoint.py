# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Private, per-instance discovery for the Memory Portal listener."""

import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import psutil
from filelock import FileLock

from jiuwenswarm.common import paths

logger = logging.getLogger(__name__)

_PS_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


@dataclass(frozen=True)
class _OwnerFacts:
    """Owner state observed directly from the OS, without psutil."""

    dead: bool
    started: str | None
    zombie: bool


def _endpoint_path() -> Path:
    # This is machine-local IPC state, not user memory or shared profile data.
    return paths.get_user_workspace_dir() / "run" / "memory-portal.json"


def _read_record(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _linux_boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def _linux_process_identity(pid: int) -> tuple[str, str]:
    """Return the (start token, state char) pair procfs reports for ``pid``.

    psutil's epoch conversion uses cached boot time, which can differ between
    processes after a clock adjustment (notably WSL resume). Kernel ticks do not.
    Raises FileNotFoundError once the process is gone.
    """
    stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    fields = stat.rsplit(")", 1)[1].split()
    return f"{_linux_boot_id()}:{fields[19]}", fields[0]


def _process_started(process: psutil.Process) -> str:
    if sys.platform == "linux":
        return _linux_process_identity(process.pid)[0]
    return str(process.create_time())


_PS_BIN = "/bin/ps"


def _darwin_owner_facts(pid: int) -> _OwnerFacts | None:
    """Probe a macOS process via ``ps``, avoiding psutil entirely.

    Returns None when ``ps`` itself cannot run (spawn failure, timeout); a
    gone pid yields dead, an unparseable listing yields an unknown start.
    """
    try:
        probe = subprocess.run(
            [_PS_BIN, "-p", str(pid), "-o", "lstart=", "-o", "state="],
            capture_output=True, text=True, timeout=5, check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if probe.returncode != 0 or not probe.stdout.strip():
        # ps exits non-zero exactly when the pid does not exist.
        return _OwnerFacts(dead=True, started=None, zombie=False)
    # One line of columns: "Wed Dec 23 09:18:49 2026 Ss" (lstart then state).
    parts = probe.stdout.split()
    if len(parts) < 6:
        return _OwnerFacts(dead=False, started=None, zombie=False)
    try:
        epoch = time.mktime((int(parts[4]), _PS_MONTHS[parts[1]], int(parts[2]),
                             *map(int, parts[3].split(":")), 0, 0, -1))
    except (KeyError, IndexError, OverflowError, ValueError):
        return _OwnerFacts(dead=False, started=None, zombie=False)
    return _OwnerFacts(dead=False, started=f"{epoch:.6f}", zombie=parts[5].startswith("Z"))


def _os_owner_facts(pid: int) -> _OwnerFacts | None:
    """Verify a process without psutil; None when this platform has no probe."""
    try:
        if sys.platform == "linux":
            # Only the stat entry's absence proves the pid is gone. boot_id is
            # a publish-time prerequisite, but its absence here must degrade to
            # "cannot verify" instead of confirming a live owner dead.
            try:
                stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                return _OwnerFacts(dead=True, started=None, zombie=False)
            fields = stat.rsplit(")", 1)[1].split()
            return _OwnerFacts(
                dead=False, started=f"{_linux_boot_id()}:{fields[19]}", zombie=fields[0] == "Z",
            )
        if sys.platform == "darwin":
            return _darwin_owner_facts(pid)
    except OSError:
        return None
    except (ValueError, IndexError):
        return None
    return None


def _started_matches(record: dict, observed: str) -> bool:
    """Compare the published start token, tolerating ps's one-second rounding."""
    expected = record.get("started")
    if not isinstance(expected, str):
        return False
    if expected == observed:
        return True
    try:
        return abs(float(expected) - float(observed)) <= 2.0
    except ValueError:
        # Kernel-counter tokens must match exactly; never mix identity sources.
        return False


def _discard_stale_record(record: dict, pid: int, port: int) -> None:
    """Remove an endpoint record whose owner process is definitively gone.

    Guarded by generation so a concurrent publisher's fresh record survives.
    """
    path = _endpoint_path()
    try:
        with FileLock(str(path) + ".lock", timeout=1):
            current = _read_record(path)
            if current.get("generation") == record.get("generation") and current.get("pid") == pid:
                path.unlink(missing_ok=True)
                logger.warning(
                    "Removed stale Memory Portal endpoint record (pid=%s, port=%s); "
                    "the next Portal open republishes it",
                    pid, port,
                )
    except OSError as exc:
        logger.warning("Memory Portal stale record cleanup failed (%s)", type(exc).__name__)


@dataclass(frozen=True)
class PortalEndpoint:
    path: Path
    port: int
    generation: str

    def is_current(self) -> bool:
        """Return whether this publication still owns the recorded listener."""
        record = _read_record(self.path)
        return (
            record.get("port") == self.port
            and record.get("generation") == self.generation
        )

    def remove(self) -> None:
        """Only withdraw this listener's registration, never a replacement's."""
        with FileLock(str(self.path) + ".lock", timeout=1):
            if _read_record(self.path).get("generation") == self.generation:
                self.path.unlink(missing_ok=True)


def publish_portal_endpoint(port: int) -> PortalEndpoint:
    """Publish only a loopback port and owner lifetime; no service credentials."""
    if type(port) is not int or not 0 < port < 65536:
        raise ValueError("Invalid Memory Portal port")
    path = _endpoint_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    endpoint = PortalEndpoint(path, port, uuid4().hex)
    record = {"port": port, "pid": os.getpid(), "started": _process_started(psutil.Process()),
              "generation": endpoint.generation}
    with FileLock(str(path) + ".lock", timeout=1):
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(record, temporary)
        try:
            # NamedTemporaryFile creates a private file on POSIX; replace is atomic.
            for attempt in range(5):
                try:
                    os.replace(temporary_path, path)
                    break
                except OSError:
                    if attempt == 4:
                        raise
                    # Windows readers can briefly prevent replacement.
                    time.sleep(0.02 * (attempt + 1))
        finally:
            temporary_path.unlink(missing_ok=True)
    return endpoint


def _verify_via_os(record: dict, pid: int, port: int) -> int | None:
    """Verify the recorded owner without psutil after psutil failed on it.

    psutil's in-process state has been observed to corrupt and misreport live
    processes, so the OS is the tiebreaker: a provably live owner whose start
    matches the record is rescued, a confirmed death drops the stale record
    (guarded by generation), and anything unverifiable keeps the conservative
    rejection with the record intact.
    """
    facts = _os_owner_facts(pid)
    if facts is None:
        return None
    if facts.dead or facts.zombie:
        _discard_stale_record(record, pid, port)
        return None
    if facts.started is not None and _started_matches(record, facts.started):
        logger.info(
            "Memory Portal endpoint owner verified without psutil (pid=%s, port=%s)",
            pid, port,
        )
        return port
    return None


def read_portal_port() -> int | None:
    """Reject malformed records and stale/reused owner PIDs on every request.

    A record whose owner is definitively gone (exited or zombified) is removed
    so the next Portal open republishes instead of leaving every request to
    re-read junk. When psutil itself cannot probe (observed as a long-lived
    web process failing every probe until restart), the owner is verified
    directly against the OS before the record is served or rejected.
    """
    record = _read_record(_endpoint_path())
    port, pid = record.get("port"), record.get("pid")
    if type(port) is not int or not 0 < port < 65536:
        return None
    if type(pid) is not int or pid <= 0:
        return None
    try:
        owner = psutil.Process(pid)
        started_ok = _process_started(owner) == record.get("started")
        zombie = owner.status() == psutil.STATUS_ZOMBIE
        if started_ok and not zombie:
            return port
        if zombie:
            # psutil may misreport a live process as a zombie; the OS decides.
            return _verify_via_os(record, pid, port)
        return None
    except psutil.NoSuchProcess:
        # psutil may misreport a live process as gone (its in-process state has
        # been observed to corrupt); the OS is the tiebreaker before discarding.
        return _verify_via_os(record, pid, port)
    except (psutil.Error, OSError, IndexError) as exc:
        # A record exists but its owner cannot be verified via psutil. Without
        # this log the portal may be running while every proxy request reports
        # "not running" with no trace of why (observed as a long-lived web
        # process whose psutil probes kept failing until restart).
        errno_detail = (
            f" (errno={exc.errno})" if isinstance(exc, OSError) and exc.errno is not None else ""
        )
        logger.warning(
            "Memory Portal endpoint owner check failed (pid=%s, port=%s): %s%s",
            pid, port, type(exc).__name__, errno_detail,
        )
    return _verify_via_os(record, pid, port)
