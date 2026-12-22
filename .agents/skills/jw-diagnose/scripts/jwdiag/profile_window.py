# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Process counters and completed dispatches observed during a verified CPU capture."""

import time
from collections import defaultdict
from statistics import median

from jwdiag.evidence import LogReader
from jwdiag.host import process_sample


def counters(process: dict) -> dict:
    """Keep process-level counters independent of Python thread stack sampling."""
    if "birth" not in process:
        return {}
    sample = process_sample(process, False)
    if not sample:
        return {}
    return {"identity": process["identity"], "monotonic": time.monotonic(), "rss": sample["rss"],
            "cpu_seconds": sample["cpu_seconds"], "threads": sample["threads"]}


def resources(before: dict, after: dict) -> dict:
    if not before or not after or before["identity"] != after["identity"]:
        return {}
    seconds = after["monotonic"] - before["monotonic"]
    cpu = after["cpu_seconds"] - before["cpu_seconds"]
    if seconds <= 0 or cpu < 0:
        return {}
    return {"cpu_pct_one_core": round(100 * cpu / seconds, 2), "seconds": round(seconds, 3),
            "rss": [before["rss"], after["rss"]], "threads": [before["threads"], after["threads"]]}


def worker_progress(pid: int, start: float, end: float) -> dict:
    """Only pair unique dispatches in one Worker log and one generation."""
    reader = LogReader()
    groups = defaultdict(list)
    for row in reader.poll(first=True, worker_since=start):
        if row.get("timestamp") is None or not start <= row["timestamp"] <= end:
            continue
        if row["type"] not in {"worker.request_received", "worker.request_finished"}:
            continue
        if not row.get("dispatch_id") or not row.get("request_id") or "generation" not in row:
            continue
        key = (row["ref"].rsplit("@", 1)[0], row["request_id"], row["dispatch_id"], row["generation"])
        groups[key].append(row)
    received = 0
    ok = 0
    delivered = 0
    pairs = []
    for rows in groups.values():
        starts = [r for r in rows if r["type"] == "worker.request_received"]
        if len(starts) != 1 or starts[0].get("pid") != pid:
            continue
        first = starts[0]
        received += 1
        ends = [r for r in rows if r["type"] == "worker.request_finished"]
        if len(ends) != 1:
            continue
        last = ends[0]
        if last["timestamp"] < first["timestamp"] or last.get("pid", pid) != pid:
            continue
        if any(first.get(k) and last.get(k) and first[k] != last[k] for k in ("session_id", "worker_instance")):
            continue
        ok += last.get("ok") is True
        delivered += last.get("delivered_to_gateway") is True
        pairs.append({"ms": round((last["timestamp"] - first["timestamp"]) * 1000, 3),
                      "refs": [first["ref"], last["ref"]]})
    result = {"received": received, "finished": len(pairs), "ok": ok, "delivered": delivered,
              "gaps": dict(reader.gaps)}
    if pairs:
        result.update(median_ms=median(p["ms"] for p in pairs), slowest=max(pairs, key=lambda p: p["ms"]))
    return result
