# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Private, per-instance discovery for the Memory Portal listener."""

import json
import logging
import os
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


def _endpoint_path() -> Path:
    # This is machine-local IPC state, not user memory or shared profile data.
    return paths.get_user_workspace_dir() / "run" / "memory-portal.json"


def _read_record(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _process_started(process: psutil.Process) -> str:
    if sys.platform == "linux":
        # psutil's epoch conversion uses cached boot time, which can differ between
        # processes after a clock adjustment (notably WSL resume). Kernel ticks do not.
        stat = Path(f"/proc/{process.pid}/stat").read_text(encoding="utf-8", errors="replace")
        ticks = stat.rsplit(")", 1)[1].split()[19]
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        return f"{boot}:{ticks}"
    return str(process.create_time())


def _record_owner_is_live(record: dict) -> bool:
    """Whether the process that published this record is still running.

    ``read_portal_port`` refuses a record whose owner is gone, while
    ``PortalEndpoint.is_current`` only compared port and generation: a
    registration left behind by a dead publisher still looked current, and the
    Portal kept being handed that dead port until the host restarted (#8400).
    """
    pid = record.get("pid")
    if type(pid) is not int or pid <= 0:
        return False
    try:
        owner = psutil.Process(pid)
        if _process_started(owner) != record.get("started"):
            return False
        return owner.status() != psutil.STATUS_ZOMBIE
    except (psutil.Error, OSError, IndexError) as exc:
        # A record exists but its owner cannot be verified. Without this log
        # the portal may be running while every proxy request reports "not
        # running" with no trace of why (observed as a long-lived web process
        # whose psutil probes kept failing until restart).
        errno_detail = f" (errno={exc.errno})" if isinstance(exc, OSError) and exc.errno is not None else ""
        logger.warning(
            "Memory Portal endpoint owner check failed (pid=%s, port=%s): %s%s",
            pid, record.get("port"), type(exc).__name__, errno_detail,
        )
        return False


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
            and _record_owner_is_live(record)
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


def read_portal_port() -> int | None:
    """Reject malformed records and stale/reused owner PIDs on every request."""
    record = _read_record(_endpoint_path())
    port = record.get("port")
    if type(port) is not int or not 0 < port < 65536:
        return None
    return port if _record_owner_is_live(record) else None
