# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Reconcile one forcibly stopped, Worker-owned Local memory service.

The lifecycle helper has at most a second left to retire the whole tree.
Keep the Memory runtime and its model dependencies out of this process.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

import psutil

if TYPE_CHECKING:
    from jiuwen_memory_entry.local.swarm import SwarmLocalService

logger = logging.getLogger(__name__)
_RESULT = "swarm-result.json"
_TICKET = "worker-session.json"
_SERVICE = "service.json"
_LOCAL_MODULE = "jiuwen_memory_entry.local.service"


@contextmanager
def _lock(path: Path) -> Iterator[None]:
    # Match Local's existing lock files. Never truncate, unlink or recreate them.
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid Local service lock")
    with path.open("r+b") as stream:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # Closing the descriptor releases the lock on both platforms.


def _read(path: Path) -> dict:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Invalid Local service record path")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not data:
        raise ValueError("Invalid Local service record")
    return data


def _publish_failure(path: Path, result: dict, reason: str) -> None:
    if result.get("state") != "ready":
        return  # Respect Local's own closed/failed receipt, including its pending list.
    failed = dict(result, state="failed", pending=["shutdown_incomplete"], reason=reason)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(failed).encode("utf-8"))
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class LocalShutdown:
    """Identity captured before killing the process, never a source of kill targets."""

    run: Path
    worker_pid: int
    local_pid: int
    generation: str
    nonce: str
    reason: str

    def _matches(self, ticket: dict, service: dict, result: dict) -> bool:
        home = os.path.normcase(str(self.run.parent))
        if _read(self.run / "swarm-owner.json").get("home") != home:
            return False
        # Local may have already removed one or both records during its own shutdown.
        if ticket and (ticket.get("home"), ticket.get("pid"), ticket.get("generation")) != (
            home, self.worker_pid, self.generation,
        ):
            return False
        if service and (service.get("home"), service.get("pid"), service.get("instance_nonce")) != (
            home, self.local_pid, self.nonce,
        ):
            return False
        return (
            result.get("generation") == self.generation
            and result.get("instance_nonce") == self.nonce
            and result.get("state") in ("ready", "failed", "closed")
        )

    def reconcile(self, *, deadline: float) -> bool:
        """After confirmed exit, serialize receipt and record cleanup with Local."""
        while True:
            try:
                if self.run.resolve() != self.run:
                    raise ValueError("Redirected Local service directory or lock")
                with _lock(self.run / "local-server.lock"):
                    ticket = _read(self.run / _TICKET)
                    service = _read(self.run / _SERVICE)
                    result = _read(self.run / _RESULT)
                    if not self._matches(ticket, service, result):
                        logger.warning("Skipping changed Local memory identity pid=%s", self.local_pid)
                        return False
                    _publish_failure(self.run / _RESULT, result, self.reason)
                    (self.run / _SERVICE).unlink(missing_ok=True)
                    (self.run / _TICKET).unlink(missing_ok=True)
                return True
            except (OSError, ValueError, RuntimeError) as exc:
                remaining = deadline - time.monotonic()
                if isinstance(exc, (PermissionError, BlockingIOError)) and remaining > 0:
                    time.sleep(min(.01, remaining))
                    continue
                logger.warning("Local memory cleanup incomplete pid=%s: %s", self.local_pid, type(exc).__name__)
                return False


def _local_home(worker_pid: int, child: psutil.Process) -> Path | None:
    if child.ppid() != worker_pid:
        return None
    argv = child.cmdline()
    if len(argv) != 4 or argv[1:3] != ["-m", _LOCAL_MODULE]:
        return None
    root = Path(argv[3])
    return root.resolve() if root.is_absolute() else None


def prepare_child_shutdown(
    worker_pid: int, child: psutil.Process, reason: str = "worker_shutdown_timeout",
) -> LocalShutdown | None:
    """Capture identity only. Local can still publish its own terminal receipt."""
    try:
        home = _local_home(worker_pid, child)
        if home is None:
            return None
        run = home / "run"
        ticket = _read(run / _TICKET)
        service = _read(run / _SERVICE)
        if ticket.get("pid") != worker_pid or (service and service.get("pid") != child.pid):
            return None
        generation = ticket.get("generation")
        if not isinstance(generation, str) or not generation:
            return None
        if service:
            nonce = service.get("instance_nonce")
        else:
            # Local withdraws discovery before publishing its terminal receipt.
            receipt = _read(run / _RESULT)
            if receipt.get("generation") != generation:
                return None
            nonce = receipt.get("instance_nonce")
        if not isinstance(nonce, str) or not nonce:
            return None
        return LocalShutdown(run, worker_pid, child.pid, generation, nonce, reason)
    except (psutil.Error, OSError, ValueError, RuntimeError) as exc:
        logger.debug("Cannot inspect Local memory child pid=%s: %s", child.pid, type(exc).__name__)
        return None


def _owned_local(home: Path, pid: int | None) -> psutil.Process | None:
    # During startup the child may already be ready before start() returns.
    try:
        children = [psutil.Process(pid)] if pid is not None else psutil.Process().children()
    except (psutil.Error, OSError):
        return None
    for child in children:
        try:
            if _local_home(os.getpid(), child) == home:
                return child
        except (psutil.Error, OSError, ValueError, RuntimeError):
            continue
    return None


def _stop_helpers(local: psutil.Process, home: Path) -> list[psutil.Process]:
    # The owner kills only the service handle. Background scans and Portal jobs
    # may have their own session and would otherwise survive that kill.
    stopped = []
    try:
        children = local.children(recursive=True)
    except (psutil.Error, OSError):
        return stopped
    for child in reversed(children):
        try:
            args = child.cmdline()[1:]
            if args[:3] == ["-m", "jiuwen_memory_entry.local.portal_agents", str(home)] or args == [
                "-m", "jiuwen_memory_entry.local.cli", "scan", "run", "--background", "--home", str(home),
            ]:
                child.kill()
                stopped.append(child)
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError) as exc:
            logger.warning("Local memory helper exit unconfirmed pid=%s: %s", child.pid, type(exc).__name__)
    return stopped


@contextmanager
def _pause_launcher(local: psutil.Process | None) -> Iterator[None]:
    # Prevent the verified Local from launching another helper after enumeration.
    suspended = False
    try:
        if local is not None:
            try:
                local.suspend()
                suspended = True
            except (psutil.Error, OSError):
                logger.debug("Could not suspend Local memory pid=%s", local.pid)
        yield
    finally:
        if suspended:
            try:
                local.resume()
            except psutil.NoSuchProcess:
                pass
            except (psutil.Error, OSError) as exc:
                logger.warning("Could not resume Local memory pid=%s: %s", local.pid, type(exc).__name__)


def _wait_helpers(helpers: list[psutil.Process], deadline: float) -> None:
    if helpers:
        _, alive = psutil.wait_procs(helpers, timeout=max(0.0, deadline - time.monotonic()))
        for child in alive:
            logger.warning("Local memory helper exit unconfirmed pid=%s", child.pid)


def force_stop_orphan(local: psutil.Process, cleanup: LocalShutdown, *, deadline: float) -> None:
    """Stop only the verified Windows child that outlived its Worker and grace period."""
    try:
        if local.pid != cleanup.local_pid or _local_home(cleanup.worker_pid, local) != cleanup.run.parent:
            raise RuntimeError("Local memory process no longer matches the retired Worker")
        with _pause_launcher(local):
            helpers = _stop_helpers(local, cleanup.run.parent)
            local.kill()
    except psutil.NoSuchProcess:
        return
    _wait_helpers(helpers, deadline)


def force_stop_local(owner: SwarmLocalService, reason: str) -> dict:
    """After request_stop(), reap helpers independently of file and lock availability."""
    instance = owner.instance
    run = owner.home.run_dir
    local = _owned_local(run.parent, instance.pid if instance else None)
    cleanup = None
    if instance and owner.generation:
        cleanup = LocalShutdown(run, os.getpid(), instance.pid, owner.generation, instance.instance_nonce, reason)

    helpers = []
    with _pause_launcher(local):
        if local is not None:
            if cleanup is None:
                cleanup = prepare_child_shutdown(os.getpid(), local, reason)
            helpers = _stop_helpers(local, run.parent)
        result = owner.force_stop()

    deadline = time.monotonic() + .15
    # force_stop waits for the original handles. A missing psutil view alone
    # cannot prove exit if the owner reported an unconfirmed stop.
    if cleanup is not None and (result["state"] == "killed" or not psutil.pid_exists(cleanup.local_pid)):
        cleanup.reconcile(deadline=deadline)
    _wait_helpers(helpers, deadline)
    return result
