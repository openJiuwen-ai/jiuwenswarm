# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Offline allocation and repeated-work analysis with explicit measurement boundaries."""

import math
import re
from collections import Counter, defaultdict
from pathlib import Path

from jwdiag.analysis import compare_heaps, finding, heap_value
from jwdiag.capture import read_object
from jwdiag.evidence import frame_name
from jwdiag.retention import METRICS, MINIMUM, retention


def series(root: Path) -> dict:
    if root.is_symlink():
        raise ValueError("experiment")
    plan = read_object(root / "experiment.json")
    units, rounds = plan["units"], plan["rounds"]
    if not 3 <= rounds <= 20 or not 1 <= units <= 10000:
        raise ValueError("bounds")
    baseline = None
    previous = None
    trends = {key: {"idle": [], "recovered": []} for key in METRICS}
    idle_points = []
    pending = set()
    new_pending = set()
    new_threads = set()
    for index in range(rounds + 1):
        busy = read_object(root / f"{index}-busy.json")
        idle = read_object(root / f"{index}-idle.json")
        compare_heaps(busy, idle)
        idle_points.append(idle)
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
        for key, item in trends.items():
            peak, resting = heap_value(busy, key), heap_value(idle, key)
            item["idle"].append(resting)
            item["recovered"].append(peak - resting if peak is not None and resting is not None else None)
    result = compare_heaps(baseline, idle)
    refs = ["0-idle.json", f"{rounds}-idle.json"]
    leads = []
    for key in METRICS:
        item = trends[key]
        values = item["idle"]
        if key not in {"rss", "traced_bytes"} and all(value is None for value in values):
            del trends[key]
            continue
        if None in values or None in item["recovered"]:
            item["incomplete"] = True
            missing = [f"{i}-idle.json" for i, value in enumerate(values) if value is None]
            missing.extend(f"{i}-busy.json" for i, value in enumerate(item["recovered"])
                           if value is None and values[i] is not None)
            leads.append(finding("heap_gap", missing, key))
            if None in values:
                continue
        item["per_unit"] = (values[-1] - values[0]) / (units * rounds)
        deltas = [b - a for a, b in zip(values, values[1:])]
        minimum = MINIMUM.get(key, 1)
        item["persistent_growth"] = all(delta >= minimum for delta in deltas)
        if item["persistent_growth"]:
            leads.append(finding("post_idle", refs, key))
        elif max(values) > values[0] and values[-1] <= values[0] + minimum and key == "traced_bytes":
            leads.append(finding("plateau", refs, key))
    details = retention(idle_points, [f"{i}-idle.json" for i in range(rounds + 1)], units)
    leads.extend(details.pop("observations"))
    result["retention"] = details
    result.update(experiment=plan, trends=trends, persistent_tasks=sorted(pending)[:30],
                  new_persistent_tasks=sorted(new_pending)[:30], new_persistent_threads=sorted(new_threads)[:30],
                  socket_states=idle.get("socket_states", {}), observations=leads)
    return result


def periodic(root: Path) -> dict:
    """Group the probe's numbered files by birth. Incomplete series cannot establish a trend."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("directory")
    groups = defaultdict(list)
    leads = []
    bad_pids = set()
    files = []
    for path in root.glob("heap-*.json"):
        match = re.fullmatch(r"heap-([0-9]{1,12})-([0-9]{1,2})\.json", path.name)
        if match:
            files.append((match[1], int(match[2]), path))
        if len(files) > 48:
            raise ValueError("snapshot limit")
    if not files:
        raise ValueError("snapshots")
    for pid, index, path in sorted(files):
        try:
            point = read_object(path)
            identity = point.get("identity")
            if not isinstance(identity, str) or not re.fullmatch(pid + r"@[0-9]{1,14}(?:\.[0-9]{1,12})?", identity):
                raise ValueError("identity")
            if point.get("format") != "jw-heap-1" or not math.isfinite(point["time"]) or index >= 12:
                raise ValueError("snapshot")
            groups[identity].append((index, path.name, point))
        except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
            leads.append(finding("heap_incomplete", [path.name], pid))
            bad_pids.add(pid)
    runs = []
    for identity, records in groups.items():
        refs = [name for _, name, _ in records]
        try:
            indexes = [index for index, _, _ in records]
            if (len(records) < 3 or identity.partition("@")[0] in bad_pids
                    or indexes != list(range(indexes[0], indexes[0] + len(records)))):
                raise ValueError("incomplete")
            points = [item for _, _, item in records]
            for previous, current in zip(points, points[1:]):
                compare_heaps(previous, current)
            details = retention(points, refs)
            leads.extend(details.pop("observations"))
            runs.append(details)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            leads.append(finding("heap_incomplete", refs, identity))
    return {"heap_runs": runs, "observations": leads}


def _native_stacks(path: Path) -> tuple[dict, Counter]:
    """Aggregate before ranking, so a stack absent from a top list stays comparable."""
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
    return {"native_traces": native, "peak_bytes": peak, "live_bytes": total}, live


def native_summary(path: Path, baseline: Path | None = None) -> dict:
    """Compare end-of-capture live bytes for two user-selected equivalent workloads."""
    result, live = _native_stacks(path)
    result["live_stacks"] = live.most_common(30)
    if baseline:
        if baseline.samefile(path):
            raise ValueError("baseline")
        first, prior = _native_stacks(baseline)
        if first["native_traces"] != result["native_traces"]:
            raise ValueError("frame mode")
        delta = live.copy()
        delta.subtract(prior)
        ranked = sorted(delta, key=lambda site: (-abs(delta[site]), site))
        result["native_comparison"] = {
            "baseline_live": first["live_bytes"], "baseline_peak": first["peak_bytes"],
            "live_delta": result["live_bytes"] - first["live_bytes"],
            "peak_delta": result["peak_bytes"] - first["peak_bytes"],
            "changes": [
                {"stack": site, "before": prior[site], "after": live[site], "delta": delta[site]}
                for site in ranked[:30] if delta[site]
            ],
        }
    return result
