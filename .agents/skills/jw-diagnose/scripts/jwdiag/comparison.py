# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compare execution stages within requests, preserving retries and measurement limits."""

from collections import defaultdict, deque
from statistics import median


def _lanes(events: list[dict]) -> dict:
    groups = defaultdict(list)
    for row in events:
        if row.get("source") == "history":
            keys = ("session_id", "request_id", "member_name", "subagent_id", "context_owner_id",
                    "execution_session_id", "round_id", "attempt")
            category = "history"
        elif row.get("request_id") and row["type"].split(".")[0] in {
            "front", "worker", "gateway", "supervisor", "web", "client", "http", "sse", "websocket", "socket",
        }:
            keys = ("session_id", "request_id", "dispatch_id", "generation", "round_id", "attempt")
            category = "transport"
        else:
            continue
        groups[category, tuple(row.get(key) for key in keys)].append(row)

    lanes = defaultdict(list)
    for (category, _), rows in groups.items():
        method = next((row["method"] for row in rows if row.get("method")), None)
        actor = rows[0].get("member_name") or ("subagent" if rows[0].get("subagent_id") else "main")
        stage = actor if category == "history" else method or "request"
        calls = {}
        steps = []
        for row in rows:
            name = row.get("tool_name")
            call = row.get("tool_call_id")
            if row["type"] == "chat.tool_call" and call:
                calls[call] = name
            elif row["type"] == "chat.tool_result" and call:
                name = name or calls.get(call)
            steps.append((row["type"], name, row.get("ok"), row.get("delivered_to_gateway"), row.get("rendered"),
                          row.get("delivered"), row.get("status_code"), row.get("error_type")))
        lanes[category, stage].append((tuple(steps), rows))
    return lanes


def _summary(rows: list[dict], index: int) -> dict:
    if not rows:
        return {}
    item = {"first_ref": rows[0]["ref"], "last_ref": rows[-1]["ref"]}
    if index < len(rows):
        item.update({k: rows[index][k] for k in (
            "ref", "type", "tool_name", "ok", "delivered_to_gateway", "rendered", "delivered", "status_code",
            "error_type", "tool_call_id", "attempt",
        ) if k in rows[index]})
    return item


def _call_counts(before: list[dict], after: list[dict]) -> list[dict]:
    """Expose repeated calls without assuming they are retries or assigning a new execution order."""
    calls = defaultdict(lambda: [[], []])
    for side, rows in enumerate((before, after)):
        for event in rows:
            if event["type"] == "chat.tool_call" and event.get("tool_name"):
                calls[event["tool_name"]][side].append(event["ref"])
    return [
        {"tool": name, "counts": [len(a), len(b)], "baseline_refs": a[:4], "target_refs": b[:4]}
        for name, (a, b) in calls.items() if len(a) != len(b)
    ][:20]


def _match(left: list, right: list) -> tuple[int, list]:
    """Cancel exact executions first so concurrent completion order cannot shift later comparisons."""
    matches = defaultdict(deque)
    for index, (shape, _) in enumerate(right):
        matches[shape].append(index)
    paired = set()
    different = []
    for shape, rows in left:
        if matches[shape]:
            paired.add(matches[shape].popleft())
        else:
            different.append((shape, rows))
    remaining = [item for index, item in enumerate(right) if index not in paired]
    changes = []
    for index in range(max(len(different), len(remaining))):
        a, before = different[index] if index < len(different) else ((), [])
        b, after = remaining[index] if index < len(remaining) else ((), [])
        step = next((i for i, pair in enumerate(zip(a, b)) if pair[0] != pair[1]), min(len(a), len(b)))
        changes.append({
            "step": step + 1, "baseline": _summary(before, step), "target": _summary(after, step),
            "call_count_changes": _call_counts(before, after),
            "kind": "added" if not a else "missing" if not b else "changed",
        })
    return len(paired), changes


def _timings(events: list[dict]) -> dict:
    starts = {}
    timings = defaultdict(list)
    for row in events:
        kind = row["type"]
        if kind == "session.span" and row.get("duration_ms", -1) >= 0:
            timings["session.span"].append(row["duration_ms"])
            continue
        if not row.get("request_id") or row.get("timestamp") is None:
            continue
        if kind in ("chat.tool_call", "chat.tool_result") and row.get("tool_call_id"):
            keys = ("session_id", "request_id", "member_name", "subagent_id", "context_owner_id",
                    "execution_session_id", "round_id", "attempt", "tool_call_id")
        elif kind in ("worker.request_received", "worker.request_finished") and row.get("dispatch_id"):
            keys = ("session_id", "request_id", "dispatch_id", "worker_instance", "generation", "attempt")
        else:
            continue
        key = tuple(row.get(k) for k in keys)
        if kind in ("chat.tool_call", "worker.request_received"):
            starts[key] = row if key not in starts else None
            continue
        first = starts.pop(key, None)
        if first and row["timestamp"] >= first["timestamp"]:
            name = ("tool." + (first.get("tool_name") or "?") if kind == "chat.tool_result"
                    else "worker." + (first.get("method") or "request"))
            timings[name].append((row["timestamp"] - first["timestamp"]) * 1000)
    return timings


def _resources(report: dict) -> dict:
    roles = defaultdict(list)
    for proc in report["processes"]:
        roles[proc["role"]].append(proc)
    result = {}
    for role, processes in roles.items():
        # Do not merge resident workers or treat PID replacements as one continuous baseline.
        if len(processes) != 1:
            result[role] = {"identities": len(processes)}
            continue
        proc = processes[0]
        metrics = {k: proc[k] for k in ("rss_peak", "rss_delta", "cpu_pct_one_core") if k in proc}
        if proc["seconds"] > 0:
            for field in ("read_bytes", "write_bytes"):
                value = proc.get(field + "_delta")
                if value is not None and value >= 0:
                    metrics[field + "_per_sec"] = round(value / proc["seconds"], 2)
        result[role] = {"identities": 1, "metrics": metrics, "seconds": proc["seconds"], "refs": proc["refs"]}
    return result


def compare_stages(before: dict, after: dict, lhs: dict, rhs: dict) -> dict:
    left, right = _lanes(before["events"]), _lanes(after["events"])
    changes = []
    matched = 0
    for lane in dict.fromkeys([*left, *right]):
        pairs, diffs = _match(left.get(lane, []), right.get(lane, []))
        matched += pairs
        for change in diffs:
            changes.append({"source": lane[0], "stage": lane[1], **change})
    times_a, times_b = _timings(before["events"]), _timings(after["events"])
    durations = {}
    for name in sorted(times_a.keys() & times_b.keys())[:100]:
        a, b = median(times_a[name]), median(times_b[name])
        durations[name] = {"baseline_ms": round(a, 3), "target_ms": round(b, 3), "delta_ms": round(b - a, 3),
                           "counts": [len(times_a[name]), len(times_b[name])]}
    roles_a, roles_b = _resources(lhs), _resources(rhs)
    roles = {}
    for role in sorted(roles_a.keys() | roles_b.keys()):
        a, b = roles_a.get(role, {}), roles_b.get(role, {})
        first, last = a.get("metrics", {}), b.get("metrics", {})
        roles[role] = {"baseline": a, "target": b,
                       "delta": {k: round(last[k] - first[k], 2) for k in sorted(first.keys() & last.keys())}}
    return {"matched": matched, "difference_count": len(changes), "differences": changes[:40],
            "median_durations": durations, "resources": roles}
