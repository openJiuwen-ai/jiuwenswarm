# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Offline allocation and repeated-work analysis with explicit measurement boundaries."""

from collections import Counter
from pathlib import Path

from jwdiag.analysis import compare_heaps, finding
from jwdiag.capture import read_object
from jwdiag.evidence import frame_name

METRICS = ("rss", "traced_bytes", "handles", "connections", "threads", "pending_tasks", "children", "coroutines", "futures")


def series(root: Path) -> dict:
    if root.is_symlink():
        raise ValueError("experiment")
    plan = read_object(root / "experiment.json")
    units, rounds = plan["units"], plan["rounds"]
    if not 3 <= rounds <= 20 or not 1 <= units <= 10000:
        raise ValueError("bounds")
    baseline = None
    previous = None
    trends = {}
    pending = set()
    new_pending = set()
    new_threads = set()
    for index in range(rounds + 1):
        busy = read_object(root / f"{index}-busy.json")
        idle = read_object(root / f"{index}-idle.json")
        compare_heaps(busy, idle)
        if previous:
            compare_heaps(previous, busy)
        if baseline is None:
            baseline = idle
            pending.update(idle.get("task_ids", []))
        pending.intersection_update(idle.get("task_ids", []))
        if index == 1:
            new_pending = set(idle.get("task_ids", [])) - set(baseline.get("task_ids", []))
            new_threads = set(idle.get("thread_ids", [])) - set(baseline.get("thread_ids", []))
        elif index > 1:
            new_pending.intersection_update(idle.get("task_ids", []))
            new_threads.intersection_update(idle.get("thread_ids", []))
        previous = idle
        for key in METRICS:
            if key not in busy or key not in idle:
                continue
            item = trends.setdefault(key, {"idle": [], "recovered": []})
            item["idle"].append(idle[key])
            item["recovered"].append(busy[key] - idle[key])
    result = compare_heaps(baseline, idle)
    refs = ["0-idle.json", f"{rounds}-idle.json"]
    leads = []
    for key, item in trends.items():
        values = item["idle"]
        if len(values) != rounds + 1:
            item["incomplete"] = True
            continue
        item["per_unit"] = (values[-1] - values[0]) / (units * rounds)
        deltas = [b - a for a, b in zip(values, values[1:])]
        minimum = {"rss": 1024**2, "traced_bytes": 64 * 1024}.get(key, 1)
        item["persistent_growth"] = all(delta >= minimum for delta in deltas)
        if item["persistent_growth"]:
            leads.append(finding("post_idle", refs, key))
        elif max(values) > values[0] and values[-1] <= values[0] + minimum and key == "traced_bytes":
            leads.append(finding("plateau", refs, key))
    if trends["rss"].get("persistent_growth") and not trends["traced_bytes"].get("persistent_growth"):
        leads.append(finding("untraced", refs))
    result.update(experiment=plan, trends=trends, persistent_tasks=sorted(pending)[:30],
                  new_persistent_tasks=sorted(new_pending)[:30], new_persistent_threads=sorted(new_threads)[:30],
                  socket_states=idle.get("socket_states", {}), observations=leads)
    return result


def native_summary(path: Path) -> dict:
    """Summarize allocations still live at the end of the measured interval."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024**2:
        raise ValueError("native")
    try:
        import memray
    except ImportError as exc:
        raise ValueError("memray") from exc
    live = Counter()
    total = 0
    try:
        with memray.FileReader(str(path)) as reader:
            native = reader.metadata.has_native_traces
            peak = reader.metadata.peak_memory
            for record in reader.get_leaked_allocation_records():
                total += record.size
                frames = record.hybrid_stack_trace(12) if native else record.stack_trace(12)
                stack = " > ".join(frame_name(file, line, function) for function, file, line in frames)
                live[stack or "?"] += record.size
                if len(live) > 100_000:
                    raise ValueError("native")
    except (RuntimeError, NotImplementedError) as exc:
        raise ValueError("native") from exc
    return {"native_traces": native, "peak_bytes": peak, "live_bytes": total, "live_stacks": live.most_common(30)}
