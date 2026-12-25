# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Rank repeatable heap evidence while keeping top-list omissions and lifetime uncertainty explicit."""

import re
from collections import Counter

from jwdiag.analysis import finding, heap_value

METRICS = (
    "rss", "traced_bytes", "tracer_bytes", "handles", "connections", "threads", "pending_tasks", "children",
    "coroutines", "futures",
)
MINIMUM = {"rss": 1024**2, "traced_bytes": 64 * 1024, "tracer_bytes": 64 * 1024}


def _grows(values: list, minimum: int = 1) -> bool:
    return len(values) >= 3 and None not in values and all(b - a >= minimum for a, b in zip(values, values[1:]))


def _label(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[\w.:@+-]{1,240}", value))


def _hotspots(points: list[dict], units: int | None) -> dict:
    result = {}
    for key in ("allocations", "traces", "objects", "tasks"):
        common = set(points[0].get(key, {}))
        for point in points[1:]:
            common.intersection_update(point.get(key, {}))
        sites = []
        for site in common:
            values = [heap_value(p[key], site) for p in points]
            if not _grows(values):
                continue
            if key in ("allocations", "traces") and any(
                frame.startswith(("heap_probe.py:", "probe.py:")) for frame in site.split(" > ")
            ):
                continue
            delta = values[-1] - values[0]
            item = {"site": site, "delta": delta, "values": values}
            if units:
                item["per_unit"] = delta / (units * (len(points) - 1))
            sites.append(item)
        result[key] = sorted(sites, key=lambda r: (-r["delta"], r["site"]))[:10]
    return result


def _caches(points: list[dict]) -> list[dict]:
    result = []
    for token, first in points[0].get("caches", {}).items():
        if not token.isdecimal() or not _label(first.get("site")) or "limit" not in first:
            continue
        limit = first["limit"]
        if limit is not None and (type(limit) is not int or limit < 0):
            continue
        rows = [p.get("caches", {}).get(token, {}) for p in points]
        if any(r.get("site") != first["site"] or "limit" not in r or r["limit"] != limit for r in rows):
            continue
        sizes = [heap_value(r, "entries") for r in rows]
        if None in sizes or sizes[-1] <= sizes[0] or (limit is not None and max(sizes) > limit):
            continue
        if _grows(sizes):
            pattern = "unbounded_growth" if limit is None else "bounded_growth"
        elif limit and sizes[-2:] == [limit, limit]:
            pattern = "at_capacity"
        else:
            continue
        result.append({
            "token": token, "site": first["site"], "limit": limit, "entries": sizes, "pattern": pattern,
            "delta": sizes[-1] - sizes[0],
        })
    return sorted(result, key=lambda r: (r["limit"] is not None, -r["delta"], r["site"]))[:12]


def _survivors(points: list[dict]) -> list[dict]:
    """Only follow weak tokens from complete inventories, never a recycled Python address."""
    inventories = []
    for point in points:
        tokens = point.get("task_tokens")
        if not isinstance(tokens, dict) or len(tokens) != heap_value(point, "pending_tasks"):
            return []
        inventories.append(tokens)
    sites = Counter()
    for token, site in inventories[-1].items():
        if not token.isdecimal() or not _label(site) or token in inventories[0]:
            continue
        start = next(i for i, group in enumerate(inventories) if token in group)
        if start < len(points) - 1 and all(group.get(token) == site for group in inventories[start:]):
            sites[site, start] += 1
    return [{"site": key[0], "first_index": key[1], "count": n} for key, n in sites.most_common(12)]


def _owner(points: list[dict], caches: list[dict]) -> dict:
    selected = [p.get("retained", {}) for p in points]
    name = selected[0].get("type")
    if not _label(name) or any(row.get("type") != name for row in selected):
        return {}
    counts = [heap_value(row, "count") for row in selected]
    if not _grows(counts):
        return {}
    paths = Counter()
    for point in points:
        for path in point.get("holders", [])[:1]:
            if isinstance(path, list) and 2 <= len(path) <= 5 and path[0] == name and all(_label(v) for v in path):
                paths[tuple(path)] += 1
    result = {"type": name, "counts": counts, "paths": [
        {"chain": list(path), "samples": count} for path, count in paths.most_common(3) if count >= 2
    ]}
    for cache in caches:
        if all(row.get("cache_token") == cache["token"] for row in selected):
            result["cache_site"] = cache["site"]
            break
    return result


def retention(points: list[dict], refs: list[str], units: int | None = None) -> dict:
    """Use only same-birth, ordered snapshots already validated by the heap reader."""
    values = {key: [heap_value(point, key) for point in points] for key in METRICS}
    sites = _hotspots(points, units)
    caches = _caches(points)
    tasks = _survivors(points)
    owner = _owner(points, caches)
    counters = {key: series for key, series in values.items() if any(v is not None for v in series)}
    growing = [key for key, seq in counters.items() if _grows(seq, MINIMUM.get(key, 1))]
    result = {
        "basis": "equal_idle" if units else "periodic", "refs": refs, "identity": points[0]["identity"],
        "counters": counters, "growing": growing, "sites": sites, "caches": caches, "surviving_tasks": tasks,
        "owner": owner,
    }
    leads = []
    endpoints = [refs[0], refs[-1]]
    if owner.get("paths"):
        leads.append(finding("retaining_path", endpoints, owner.get("cache_site", owner["type"])))
    if tasks:
        leads.append(finding("surviving_task", [refs[tasks[0]["first_index"]], refs[-1]], tasks[0]["site"]))
    if caches:
        for pattern in ("unbounded_growth", "bounded_growth", "at_capacity"):
            matched = [cache for cache in caches if cache["pattern"] == pattern]
            if matched:
                leads.append(finding(pattern, endpoints, matched[0]["site"]))
    if "traced_bytes" in growing and (sites["traces"] or sites["allocations"]):
        leads.append(finding("growing_stack", endpoints, (sites["traces"] or sites["allocations"])[0]["site"]))
    if "rss" in growing and None not in values["traced_bytes"]:
        rss = values["rss"][-1] - values["rss"][0]
        traced = values["traced_bytes"][-1] - values["traced_bytes"][0]
        result.update(rss_growth=rss, traced_growth=traced)
        if "tracer_bytes" in growing:
            leads.append(finding("tracer_growth", endpoints))
        if traced < rss / 4:
            leads.append(finding("untraced", endpoints))
    if units is None and growing:
        leads.append(finding("periodic_growth", endpoints, ", ".join(growing)))
    result["observations"] = leads
    return result
