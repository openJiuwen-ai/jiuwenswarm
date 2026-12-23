# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Explicit in-process probe for controlled reproductions. Importing it starts nothing."""

import asyncio
import gc
import itertools
import json
import os
import re
import tempfile
import threading
import time
import tracemalloc
import weakref
from collections import Counter
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from types import FrameType, FunctionType
from typing import Callable, Iterator

import psutil


_CACHE_TYPE = type(lru_cache()(len))
_TOKENS = weakref.WeakKeyDictionary()
_SERIAL = itertools.count(1)


def _token(obj: object) -> int:
    # Only called on exact built-in Task and LRU wrapper types. Never retain their payloads.
    if obj not in _TOKENS:
        _TOKENS[obj] = next(_SERIAL)
    return _TOKENS[obj]


def _cache(obj: object) -> dict | None:
    wrapped = getattr(obj, "__wrapped__", None)
    if type(wrapped) is not FunctionType:
        return None
    code = wrapped.__code__
    info = _CACHE_TYPE.cache_info(obj)
    return {
        "site": f"{_label(Path(code.co_filename).name)}:{code.co_firstlineno}:{_label(code.co_name)}",
        "entries": info.currsize, "limit": info.maxsize, "hits": info.hits, "misses": info.misses,
    }


def _label(text: str) -> str:
    return re.sub(r"[^\w.-]", "_", text)[:100]


def _holders(obj: object, evidence: dict, depth: int = 4) -> list[list[str]]:
    """Follow one bounded owner path, retaining only types and module names."""
    chain = [_label(type(obj).__name__)]
    seen = {id(obj)}
    for _ in range(depth):
        candidates = []
        for parent in gc.get_referrers(obj):
            if id(parent) in seen or isinstance(parent, FrameType):
                continue
            if type(parent) is dict and type(parent.get("__name__")) is str and "__builtins__" in parent:
                return [chain + ["module." + _label(parent["__name__"])]]
            if type(parent) is dict and parent.get("chain") is chain:
                continue
            candidates.append(parent)
        if not candidates:
            break
        obj = candidates[0]
        seen.add(id(obj))
        chain.append(_label(type(obj).__name__))
        if type(obj) is _CACHE_TYPE:
            evidence["cache_token"] = str(_token(obj))
        del candidates, parent
    return [chain] if len(chain) > 1 else []


def _write(destination: str | Path, data: dict) -> None:
    """Publish a complete snapshot without replacing a previous capture."""
    path = Path(destination)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".jw-heap-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False)
        # Readers use the final name as a completion signal. POSIX rename would overwrite it.
        if os.name == "nt":
            os.rename(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def snapshot(destination: str | Path, retained_type: str | None = None) -> dict:
    """Capture a bounded structural heap summary without object values or local variables."""
    if not tracemalloc.is_tracing():
        raise RuntimeError("Enable tracemalloc before the measured workload.")
    proc = psutil.Process()
    now = time.time()
    rss = proc.memory_info().rss
    size, peak = tracemalloc.get_traced_memory()
    tracer_bytes = tracemalloc.get_tracemalloc_memory()
    allocations = Counter()
    traces = Counter()
    stats = tracemalloc.take_snapshot().statistics("traceback")
    for stat in stats:
        frame = stat.traceback[-1]
        allocations[f"{_label(Path(frame.filename).name)}:{frame.lineno}"] += stat.size
        if len(traces) < 150:
            stack = [f"{_label(Path(f.filename).name)}:{f.lineno}" for f in stat.traceback[-16:]]
            traces[" > ".join(stack)] += stat.size
    del stats
    objects = Counter()
    tasks = Counter()
    target = None
    task_ids = []
    task_tokens = {}
    caches = {}
    for obj in gc.get_objects():
        name = type(obj).__name__
        if name == retained_type and target is None:
            target = obj
        if re.fullmatch(r"[\w.]{1,100}", name) and name not in ("None", "null"):
            objects[name] += 1
        if type(obj) is _CACHE_TYPE:
            info = _cache(obj)
            if info:
                caches[str(_token(obj))] = info
        if type(obj) is asyncio.Task and not obj.done():
            code = getattr(obj.get_coro(), "cr_code", None)
            if code:
                site = f"{_label(Path(code.co_filename).name)}:{code.co_firstlineno}:{_label(code.co_name)}"
                tasks[site] += 1
                if len(task_ids) < 500:
                    task_ids.append(f"{id(obj)}@{site}")
                    task_tokens[str(_token(obj))] = site
    owner = {}
    data = {
        "format": "jw-heap-1", "time": now, "identity": f"{proc.pid}@{proc.create_time()}",
        "rss": rss, "traced_bytes": size, "traced_peak": peak, "threads": threading.active_count(),
        "handles": proc.num_handles() if os.name == "nt" else proc.num_fds(),
        "children": len(proc.children()), "pending_tasks": sum(tasks.values()), "task_ids": task_ids,
        "coroutines": objects["coroutine"], "futures": objects["Future"],
        "thread_ids": [t.ident for t in threading.enumerate()[:256] if t.ident is not None],
        "gc": gc.get_stats(), "objects": dict(objects.most_common(1000)), "traces": dict(traces),
        "allocations": dict(allocations.most_common(1000)), "tasks": dict(tasks.most_common(500)),
        "holders": _holders(target, owner) if target is not None else [],
        "task_tokens": task_tokens, "tracer_bytes": tracer_bytes,
        "caches": dict(sorted(caches.items(), key=lambda item: -item[1]["entries"])[:128]),
        "cache_count": len(caches),
    }
    if retained_type and re.fullmatch(r"[\w.]{1,100}", retained_type):
        data["retained"] = {"type": retained_type, "count": objects[retained_type], **owner}
    try:
        connections = proc.net_connections()
        data["connections"] = len(connections)
        data["socket_states"] = dict(Counter(sock.status for sock in connections))
    except (psutil.Error, OSError, NotImplementedError):
        pass
    _write(destination, data)
    return {key: value for key, value in data.items() if isinstance(value, (int, float))}


def experiment(
    directory: str | Path, work: Callable[[], object], *, units: int = 1,
    rounds: int = 3, idle: float = 1.0, retained_type: str | None = None, force_gc: bool = False,
) -> None:
    """Run a trusted, repeatable synchronous workload in this interpreter only."""
    if not 3 <= rounds <= 20 or not 1 <= units <= 10000 or not 0 <= idle <= 300:
        raise ValueError("bounds")
    if not tracemalloc.is_tracing():
        raise RuntimeError("Enable tracemalloc before the experiment.")
    root = Path(directory)
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    for index in range(rounds + 1):
        for _ in range(units):
            work()
        snapshot(root / f"{index}-busy.json")
        time.sleep(idle)
        if force_gc:
            gc.collect()
        snapshot(root / f"{index}-idle.json", retained_type)
    _write(root / "experiment.json", {"units": units, "rounds": rounds, "idle": idle, "force_gc": force_gc})


@contextmanager
def native(destination: str | Path) -> Iterator[None]:
    """Record an explicitly authorized workload with the optional Memray package."""
    import memray

    path = Path(destination)
    if path.exists() or path.is_symlink():
        raise FileExistsError("native")
    with memray.Tracker(str(path), native_traces=True):
        yield
