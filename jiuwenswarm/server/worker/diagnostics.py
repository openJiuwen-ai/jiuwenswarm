# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persist Worker failures and native thread stacks before parent cleanup."""

from __future__ import annotations

import atexit
import faulthandler
import logging
import os
import sys
import threading
import time
import traceback
from contextlib import AbstractContextManager, ExitStack, nullcontext
from datetime import timedelta
from pathlib import Path
from typing import Any, TextIO

from jiuwenswarm.server.ipc.protocol import KIND_HEARTBEAT
from jiuwenswarm.server.worker.stall_context import BusinessTracker

_STALL_DUMP_TIMEOUT = 25.0  # Before the Supervisor's 30-second health deadline.
_enabled = False
_stall_changed = threading.Condition()
_stall_thread: threading.Thread | None = None
_last_arm: float | None = None
_fault_output: TextIO | None = None
_fault_resources = ExitStack()


def write_worker_failure(exc: BaseException, *, stage: str = "worker", path: Path | None = None) -> None:
    """Persist a failure once per target and stage before the parent can terminate us.

    Args:
        exc: Original exception whose traceback must remain observable.
        stage: Worker phase recorded alongside the PID.
        path: Explicit target, otherwise use the Supervisor-provided path.
    """
    target_value = path or os.environ.get("JIUWEN_WORKER_DIAGNOSTIC_PATH")
    if not target_value:
        return
    try:
        recorded = vars(exc).setdefault("_jiuwenswarm_written_diagnostics", set())
    except Exception:  # noqa: BLE001 - recording must work without exception metadata
        recorded = set()
    try:
        target = Path(target_value)
        record_key = (os.path.normcase(os.path.abspath(target)), stage)
        if record_key in recorded:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as stream:
            stream.write(f"[Worker] pid={os.getpid()} stage={stage} failure={type(exc).__name__}: {exc}\n")
            traceback.print_exception(type(exc), exc, exc.__traceback__, file=stream)
        # Failed writes remain retryable; different phases retain their own evidence.
        recorded.add(record_key)
    except Exception:  # noqa: BLE001 - diagnostics must not replace the original failure
        return


def enable_worker_diagnostics() -> None:
    global _enabled, _fault_output, _fault_resources
    from jiuwenswarm.common.paths import get_worker_logs_dir

    if _enabled:
        return
    try:
        directory = get_worker_logs_dir()
        directory.mkdir(parents=True, exist_ok=True)
        existing = sorted(directory.glob("worker-*.fault.log"), key=lambda path: path.stat().st_mtime)
        for old in existing[:-7]:
            old.unlink(missing_ok=True)
        path = directory / f"worker-{os.getpid()}-{time.time_ns()}.fault.log"
        with ExitStack() as resources:
            output = resources.enter_context(path.open("a", encoding="utf-8"))
            faulthandler.enable(file=output, all_threads=True)
            _fault_output = output
            _fault_resources = resources.pop_all()
        logging.getLogger(__name__).info("[Worker] native fault stacks=%s", path)
    except OSError:
        # Diagnostic storage failure must never prevent runtime startup.
        faulthandler.enable(all_threads=True)
    _enabled = True


def disable_worker_diagnostics() -> None:
    """Disarm the sampler and stop fatal handlers before closing their file."""
    global _enabled, _fault_output, _last_arm, _stall_thread
    with _stall_changed:
        if not _enabled:
            return
        _enabled = False
        _last_arm = None
        thread, _stall_thread = _stall_thread, None
        _stall_changed.notify_all()
    if thread is not None:
        thread.join(timeout=1.0)
    try:
        faulthandler.disable()
    finally:
        _fault_output = None
        _fault_resources.close()


atexit.register(disable_worker_diagnostics)


def _run_stall_sampler() -> None:
    """Release only this sampler's registration when its loop exits."""
    global _stall_thread
    try:
        _watch_stalls()
    finally:
        with _stall_changed:
            if _stall_thread is threading.current_thread():
                _stall_thread = None


def _watch_stalls() -> None:
    """Serialize file maintenance and one-shot dumps off the heartbeat path."""
    global _last_arm
    current = threading.current_thread()
    checked_arm = None
    while True:
        with _stall_changed:
            if _stall_thread is not current:
                return
            if _last_arm is None:
                _stall_changed.wait()
                continue
            check_size = _fault_output is not None and checked_arm != _last_arm
            if check_size:
                checked_arm = _last_arm
            else:
                remaining = _last_arm + _STALL_DUMP_TIMEOUT - time.monotonic()
                if remaining > 0:
                    _stall_changed.wait(remaining)
                    continue
                _last_arm = None
            output = _fault_output if _fault_output is not None else sys.stderr
            if output is None:
                continue
            try:
                # A slow write may outlive shutdown. Keep its descriptor valid.
                fd = os.dup(output.fileno())
            except (OSError, ValueError):
                continue
        try:
            _write_stall_diagnostics(fd, check_size=check_size)
        except Exception:  # noqa: BLE001 - a failed sample must not stop later dumps
            logging.getLogger(__name__).warning("[Worker] could not write fault diagnostics", exc_info=True)


def _write_stall_diagnostics(fd: int, *, check_size: bool) -> None:
    try:
        if check_size:
            if os.fstat(fd).st_size > 5 * 1024 * 1024:
                os.ftruncate(fd, 0)
            return
        # The native timer walks changing frames without the GIL. A synchronous
        # dump on this Python thread holds it while reading other threads' frames.
        os.write(fd, f"Timeout ({timedelta(seconds=_STALL_DUMP_TIMEOUT)})!\n".encode("ascii"))
        faulthandler.dump_traceback(file=fd, all_threads=True)
    finally:
        os.close(fd)


def arm_stall_dump(*, beat_age: float | None = None) -> None:
    global _last_arm, _stall_thread
    interval = min(5.0, _STALL_DUMP_TIMEOUT / 2)
    if beat_age is not None and beat_age >= interval:
        # Off-loop pongs must not postpone the dump of a stalled loop.
        return
    with _stall_changed:
        now = time.monotonic()
        if not _enabled:
            return
        if _stall_thread is None or not _stall_thread.is_alive():
            try:
                thread = threading.Thread(target=_run_stall_sampler, name="worker-stall-dump", daemon=True)
                thread.start()
            except (OSError, RuntimeError):
                logging.getLogger(__name__).warning("[Worker] could not start fault diagnostics", exc_info=True)
                return
            _stall_thread = thread
        elif _last_arm is not None and now - _last_arm < interval:
            return
        _last_arm = now
        _stall_changed.notify()


def cancel_stall_dump() -> None:
    global _last_arm
    with _stall_changed:
        _last_arm = None
        _stall_changed.notify()


class LoopBeat:
    """Event-loop liveness that the heartbeat fast path can read off-loop.

    The async beat task refreshes the timestamp; a blocked loop lets it age.
    The reader thread reports that age in every pong, so transport liveness
    and business-loop responsiveness stay distinguishable.
    """

    def __init__(self) -> None:
        self._last = time.monotonic()
        self._tracker: BusinessTracker | None = None

    def enable_tracking(self) -> None:
        self._tracker = BusinessTracker()

    def close_tracking(self) -> None:
        if self._tracker is not None:
            self._tracker.close()

    def activity(self, metadata: dict[str, str]) -> AbstractContextManager[None]:
        return self._tracker.activity(metadata) if self._tracker is not None else nullcontext()

    def stall_context(self) -> dict[str, Any] | None:
        if self._tracker is None:
            return None
        try:
            return self._tracker.snapshot()
        except Exception:  # noqa: BLE001 - attribution must never stop heartbeats
            return {"operation": "unavailable"}

    def beat(self) -> None:
        self._last = time.monotonic()

    @property
    def age(self) -> float:
        return max(0.0, time.monotonic() - self._last)


def heartbeat_reply(
    beat_age: float | None, *, stall_context: dict[str, Any] | None = None, probe_id: object = None,
) -> dict[str, Any]:
    """Build one heartbeat pong. ``loop_beat_age`` is omitted for legacy pongs."""
    reply: dict[str, Any] = {"kind": KIND_HEARTBEAT, "pid": os.getpid()}
    if isinstance(probe_id, str) and 0 < len(probe_id) <= 64:
        reply["probe_id"] = probe_id
    if beat_age is not None:
        reply["loop_beat_age"] = round(beat_age, 3)
    if stall_context is not None:
        reply["loop_stall"] = stall_context
    return reply
