# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Track subprocesses this process spawned so shutdown can reap them.

A thread blocked in ``wait()`` keeps its pool slot until the process
exits. Closing the client therefore kills the owned process tree instead
of waiting for that thread to finish. Only processes registered here are
signalled, and only after their start identity still matches.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
from collections.abc import Callable
from dataclasses import dataclass

import psutil

from jiuwenswarm.common.process_identity import ProcessIdentity, process_identity_matches, read_process_identity

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_OWNED: dict[int, "_Owned"] = {}
_TREE_WAIT_SECONDS = 2.0


@dataclass
class _Owned:
    pid: int
    identity: ProcessIdentity | None
    process_group: bool
    label: str
    killer: Callable[[], None] | None


def is_tracked_popen(process: object) -> bool:
    """Return whether *process* is a real ``Popen`` from this interpreter.

    Tests replace ``subprocess.Popen`` with a plain function. ``isinstance``
    cannot take that function, and those stand-ins are not processes we spawned.
    """
    import subprocess

    popen_type = subprocess.Popen
    if not isinstance(popen_type, type):
        return False
    return isinstance(process, popen_type)


def register_popen(process: object, *, process_group: bool, label: str) -> None:
    """Register a ``Popen`` this process just created. Other objects are ignored."""
    if not is_tracked_popen(process):
        return
    register_spawned_pid(process.pid, process_group=process_group, label=label)


def register_spawned_pid(pid: int, *, process_group: bool, label: str) -> None:
    """Register a pid this process just spawned, after its start identity is known."""
    checked = _positive_pid(pid)
    if checked is None or checked == os.getpid():
        return
    try:
        identity = read_process_identity(pid)
    except (psutil.Error, OSError):
        logger.debug("owned subprocess %s pid=%s was not registered", label, pid)
        return
    _store(_Owned(pid=pid, identity=identity, process_group=process_group, label=label, killer=None))


def register_owned_killer(pid: int, killer: Callable[[], None], *, label: str) -> None:
    """Register a process that must be stopped by *killer*, not by host pid signals.

    Sandbox logins are not children of this process. Their pid must not be
    passed to the host process table.
    """
    checked = _positive_pid(pid)
    if checked is None:
        return
    _store(_Owned(pid=checked, identity=None, process_group=False, label=label, killer=killer))


def forget_owned_process(pid: int) -> None:
    """Drop a registration after the owner has already stopped the process."""
    if not isinstance(pid, int) or isinstance(pid, bool):
        return
    with _LOCK:
        _OWNED.pop(pid, None)


def stop_owned_process(pid: int) -> bool:
    """Stop one registered process. Return whether this call signalled it."""
    if not isinstance(pid, int) or isinstance(pid, bool):
        return False
    with _LOCK:
        owned = _OWNED.pop(pid, None)
    if owned is None:
        return False
    try:
        return _stop_one(owned)
    except Exception:  # noqa: BLE001 - caller can fall back to its own kill
        logger.warning("owned subprocess %s pid=%s did not stop", owned.label, owned.pid, exc_info=True)
        return False


def stop_owned_subprocesses() -> None:
    """Stop every process still registered. Missing processes are skipped."""
    with _LOCK:
        owned = list(_OWNED.values())
        _OWNED.clear()
    for item in owned:
        try:
            _stop_one(item)
        except Exception:  # noqa: BLE001 - one leftover must not keep the others
            logger.warning("owned subprocess %s pid=%s did not stop", item.label, item.pid, exc_info=True)


def terminate_children(process: object) -> None:
    """Kill verified descendants before their parent. Non-process objects are ignored."""
    children = getattr(process, "children", None)
    if not callable(children):
        return
    try:
        descendants = children(recursive=True)
    except (psutil.Error, OSError, TypeError):
        return
    if not isinstance(descendants, list):
        return
    for child in reversed(descendants):
        kill = getattr(child, "kill", None)
        if not callable(kill):
            continue
        try:
            kill()
        except (psutil.Error, OSError):
            continue


def _positive_pid(pid: object) -> int | None:
    if isinstance(pid, bool) or not isinstance(pid, int):
        return None
    if pid <= 0:
        return None
    return pid


def _store(owned: _Owned) -> None:
    with _LOCK:
        _OWNED[owned.pid] = owned


def _stop_one(owned: _Owned) -> bool:
    if owned.killer is not None:
        owned.killer()
        return True
    if owned.identity is None or not _same_process(owned.pid, owned.identity):
        return False
    if owned.process_group and os.name != "nt":
        _signal_group(owned.pid, owned.identity, signal.SIGTERM)
        if _same_process(owned.pid, owned.identity):
            _signal_group(owned.pid, owned.identity, _force_signal())
        return True
    try:
        parent = psutil.Process(owned.pid)
        descendants = parent.children(recursive=True)
    except (psutil.Error, OSError):
        descendants = []
    for child in reversed(descendants):
        try:
            child.terminate()
        except (psutil.Error, OSError):
            continue
    _signal_pid(owned.pid, owned.identity, signal.SIGTERM)
    _wait_briefly(owned.pid, owned.identity)
    for child in reversed(descendants):
        try:
            if child.is_running():
                child.kill()
        except (psutil.Error, OSError):
            continue
    if _same_process(owned.pid, owned.identity):
        _signal_pid(owned.pid, owned.identity, _force_signal())
    return True


def _force_signal() -> int:
    """Return the strongest termination signal this platform provides."""
    return getattr(signal, "SIGKILL", signal.SIGTERM)


def _signal_group(pid: int, identity: ProcessIdentity, sig: int) -> None:
    if not _same_process(pid, identity):
        return
    try:
        os.killpg(pid, sig)
    except OSError:
        _signal_pid(pid, identity, sig)


def _signal_pid(pid: int, identity: ProcessIdentity, sig: int) -> None:
    if not _same_process(pid, identity):
        return
    try:
        os.kill(pid, sig)
    except OSError:
        return


def _wait_briefly(pid: int, identity: ProcessIdentity) -> None:
    try:
        psutil.Process(pid).wait(timeout=_TREE_WAIT_SECONDS)
    except (psutil.Error, OSError):
        return
    _same_process(pid, identity)


def _same_process(pid: int, identity: ProcessIdentity) -> bool:
    try:
        return process_identity_matches(pid, identity)
    except (psutil.Error, OSError):
        return False
