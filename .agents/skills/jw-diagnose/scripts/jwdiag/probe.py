# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded cooperative runtime evidence for an explicitly instrumented reproduction."""

import asyncio
import faulthandler
import json
import logging
import os
import platform
import re
import shutil
import sys
import threading
import time
import tracemalloc
import weakref
from importlib import metadata
from pathlib import Path
from types import FrameType

import psutil

from jwdiag import locks
from jwdiag.credits import CreditMonitor


def _frame(frame: FrameType) -> str:
    code = frame.f_code
    text = f"{Path(code.co_filename).name}:{frame.f_lineno}:{code.co_name}"
    return re.sub(r"[^\w.:<>-]", "_", text)[:160]


def _tasks(loop: asyncio.AbstractEventLoop) -> list[dict]:
    tasks = []
    for task in asyncio.all_tasks(loop):
        coro = task.get_coro()
        chain = []
        while coro and len(chain) < 16:
            frame = getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None)
            if not frame:
                break
            chain.append(_frame(frame))
            coro = getattr(coro, "cr_await", None) or getattr(coro, "gi_yieldfrom", None)
        waiter = getattr(task, "_fut_waiter", None)
        tasks.append({"actor": f"task-{id(task)}", "stack": chain, "loop": id(loop),
                      "awaiting": f"task-{id(waiter)}" if isinstance(waiter, asyncio.Task) else None})
        if len(tasks) >= 128:
            break
    return tasks


def _loggers() -> list[dict]:
    values = []
    names = list(logging.Logger.manager.loggerDict)
    names.sort(key=lambda name: not name.startswith(("common", "openjiuwen", "jiuwenswarm.server.worker")))
    for name in ["root", *names]:
        if name != "root" and not name.lower().startswith(("jiuwen", "openjiuwen", "agent_gateway", "common", "agent")):
            continue
        logger = logging.root if name == "root" else logging.Logger.manager.loggerDict.get(name)
        if not isinstance(logger, logging.Logger):
            continue
        if name != "root" and not logger.handlers and not logger.level and logger.propagate and not logger.disabled:
            continue
        sinks = []
        parent = logger
        while parent:
            for handler in parent.handlers[:8]:
                targets = handler.handlers if type(handler).__name__ == "_QueuedHandler" else (handler,)
                for sink in targets[:8]:
                    sinks.append({"kind": type(sink).__name__, "level": max(handler.level, sink.level),
                                  "file": getattr(sink, "baseFilename", None)})
            parent = parent.parent if parent.propagate and parent.parent is not logging.root else None
        values.append({"name": name[:100], "effective_level": logger.getEffectiveLevel(),
                       "disabled": logger.disabled, "propagate": logger.propagate, "handlers": sinks[:8]})
        if len(values) == 40:
            break
    return values


def _packages() -> dict:
    versions = {}
    for name, dist in (("jiuwenswarm", "workswarm"), ("openjiuwen", "openjiuwen"), ("agent_gateway", "agent-gateway")):
        module = sys.modules.get(name)
        if not module:
            continue
        try:
            version = metadata.version(dist)
        except metadata.PackageNotFoundError:
            version = None
        versions[name] = {"origin": vars(module).get("__file__"), "distribution_version": version,
                          "loaded_version": str(vars(module).get("__version__", ""))[:64]}
    return versions


class Sampler:
    """Inspect frames even while the loop cannot service a callback."""

    def __init__(self) -> None:
        self.pending = weakref.WeakKeyDictionary()
        self.delays = weakref.WeakKeyDictionary()

    def tick(self, loop: asyncio.AbstractEventLoop, start: float) -> None:
        self.delays[loop] = time.monotonic() - start
        self.pending.pop(loop, None)

    def inspect(self) -> dict:
        threads = []
        tasks = []
        loops = []
        active = {}
        for tid, frame in sys._current_frames().items():
            if tid == threading.get_ident():
                continue
            stack = []
            while frame and len(stack) < 64:
                if frame.f_code.co_name in ("_run_once", "run_forever", "run_until_complete"):
                    loop = frame.f_locals.get("self")
                    if isinstance(loop, asyncio.AbstractEventLoop):
                        active[loop] = tid
                stack.append(_frame(frame))
                frame = frame.f_back
            threads.append({"actor": f"thread-{tid}", "stack": list(reversed(stack[:16]))})
            if len(threads) >= 64:
                break
        for loop, tid in active.items():
            now = time.monotonic()
            info = {"thread": f"thread-{tid}", "loop": id(loop),
                    "lag": max(self.delays.get(loop, 0), now - self.pending.get(loop, now))}
            if loop not in self.pending and loop.is_running():
                self.pending[loop] = now
                loop.call_soon_threadsafe(self.tick, loop, now)
            executor = getattr(loop, "_default_executor", None)
            if executor and hasattr(executor, "_work_queue"):
                info.update(pool_limit=executor._max_workers, pool_threads=len(executor._threads),
                            pool_queued=executor._work_queue.qsize())
            loops.append(info)
            tasks.extend(_tasks(loop))
        return {"threads": threads, "tasks": tasks[:128], "loops": loops, "waits": locks.edges()}


def start(role: str, directory: Path) -> None:
    """Start a daemon only for an explicit, time-limited diagnostic launch."""
    seconds = int(os.environ["JW_DIAGNOSE_SECONDS"])
    heap_interval = int(os.environ["JW_DIAGNOSE_HEAP"]) if role == "worker" else 0
    guarded = os.environ["JW_DIAGNOSE_LOCKS"] == "1" and role in {"worker", "agentserver"}
    owner = heap_interval and not tracemalloc.is_tracing()
    if heap_interval:
        from heap_probe import snapshot

        if owner:
            tracemalloc.start(8)
    restore = locks.instrument_async() if guarded else None
    process = psutil.Process()
    pid = process.pid
    identity = f"{pid}@{process.create_time()}"

    def observe() -> None:
        sampler = Sampler()
        monitor = CreditMonitor() if os.environ.get("JW_DIAGNOSE_IPC") == "1" else None
        now = time.monotonic()
        deadline = now + seconds
        next_heap = now + heap_interval
        next_meta = now
        heap_count = 0
        errors = 0
        destination = directory / f"{pid}.json"
        temp = directory / f".{pid}.tmp"
        try:
            while time.monotonic() < deadline:
                try:
                    if not directory.is_dir() or shutil.disk_usage(directory).free < 32 * 1024**2:
                        break
                    now = time.monotonic()
                    if now >= next_meta:
                        runtime = {"packages": _packages(), "loggers": _loggers(), "python": platform.python_version(),
                                   "executable": sys.executable, "fault_handler": faulthandler.is_enabled(),
                                   "tracing": tracemalloc.is_tracing(), "locks": guarded}
                        next_meta = now + 5
                    data = sampler.inspect()
                    if monitor:
                        data["ipc"] = monitor.sample()
                    data.update(identity=identity, role=role, timestamp=time.time(), runtime=runtime, errors=errors)
                    raw = json.dumps(data)
                    if len(raw) > 512_000:
                        data.update(tasks=data["tasks"][:16], threads=data["threads"][:16], truncated=True)
                        raw = json.dumps(data)
                    with temp.open("x", encoding="utf-8") as stream:
                        stream.write(raw)
                    temp.replace(destination)
                    if heap_interval and now >= next_heap and heap_count < 12:
                        snapshot(
                            directory / f"heap-{pid}-{heap_count}.json",
                            retained_type=os.environ.get("JW_DIAGNOSE_RETAINED_TYPE") or None,
                        )
                        heap_count += 1
                        next_heap = time.monotonic() + heap_interval
                except (OSError, RuntimeError, ValueError, TypeError, AttributeError, NotImplementedError):
                    errors += 1
                    if errors >= 5:
                        break
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
        finally:
            if monitor:
                monitor.restore()
            if restore:
                restore()
            if owner:
                tracemalloc.stop()

    threading.Thread(target=observe, name="jw-diagnose", daemon=True).start()
