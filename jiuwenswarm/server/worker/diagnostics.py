# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persist Worker failures and fatal-error tracebacks before parent cleanup."""

from __future__ import annotations

import atexit
import faulthandler
import logging
import os
import time
import traceback
from contextlib import AbstractContextManager, ExitStack, nullcontext
from pathlib import Path
from typing import Any

from jiuwenswarm.server.ipc.protocol import KIND_HEARTBEAT
from jiuwenswarm.server.worker.stall_context import BusinessTracker

_enabled = False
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
    """Reserve faulthandler for fatal errors. Heartbeat replies report loop stalls."""
    global _enabled, _fault_resources
    from jiuwenswarm.common.paths import get_worker_logs_dir
    from jiuwenswarm.server.worker.output_logs import maintain_worker_fault_log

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
            resources.enter_context(maintain_worker_fault_log(output))
            faulthandler.enable(file=output, all_threads=True)
            _fault_resources = resources.pop_all()
        logging.getLogger(__name__).info("[Worker] native fault stacks=%s", path)
    except OSError:
        # Diagnostic storage failure must never prevent runtime startup.
        faulthandler.enable(all_threads=True)
    _enabled = True


def disable_worker_diagnostics() -> None:
    """Stop fatal handlers before closing their output file."""
    global _enabled
    if not _enabled:
        return
    _enabled = False
    try:
        faulthandler.disable()
    finally:
        _fault_resources.close()


atexit.register(disable_worker_diagnostics)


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
