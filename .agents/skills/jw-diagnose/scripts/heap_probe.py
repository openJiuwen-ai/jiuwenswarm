# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Explicit in-process L3 probe for controlled reproductions. Importing it starts nothing."""

import asyncio
import gc
import json
import os
import re
import threading
import time
import tracemalloc
from collections import Counter
from pathlib import Path

import psutil


def snapshot(destination: str | Path) -> None:
    """Export aggregate counts only, never arbitrary object representations or pickles."""
    if not tracemalloc.is_tracing():
        raise RuntimeError("Enable tracemalloc before the measured workload.")
    proc = psutil.Process()
    now = time.time()
    rss = proc.memory_info().rss
    size, peak = tracemalloc.get_traced_memory()
    allocations = Counter()
    for stat in tracemalloc.take_snapshot().statistics("lineno"):
        frame = stat.traceback[0]
        allocations[f"{Path(frame.filename).name}:{frame.lineno}"] += stat.size
    objects = Counter()
    tasks = Counter()
    for obj in gc.get_objects():
        name = type(obj).__name__
        if re.fullmatch(r"[\w.]{1,100}", name):
            objects[name] += 1
        if type(obj) is asyncio.Task and not obj.done():
            code = getattr(obj.get_coro(), "cr_code", None)
            if code:
                tasks[f"{Path(code.co_filename).name}:{code.co_firstlineno}:{code.co_name}"] += 1
    data = {
        "format": "jw-heap-1", "time": now, "identity": f"{proc.pid}@{proc.create_time()}",
        "rss": rss, "traced_bytes": size, "traced_peak": peak, "threads": threading.active_count(),
        "gc": gc.get_stats(), "objects": dict(objects.most_common(1000)),
        "allocations": dict(allocations.most_common(1000)), "tasks": dict(tasks.most_common(500)),
    }
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(data, output)
