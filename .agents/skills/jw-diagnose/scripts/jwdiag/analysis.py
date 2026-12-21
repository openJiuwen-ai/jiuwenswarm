# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Measure differences and surface leads. Never infer causality from proximity alone."""

import re
from collections import Counter, defaultdict

from jwdiag.application import OWNER, execution
from jwdiag.causality import reconstruct
from jwdiag.comparison import compare_stages
from jwdiag.runtime import inspect_runtime
from jwdiag.transport import communication, delivery_signal


def finding(code: str, refs: list[str], subject: str = "") -> dict:
    return {"code": code, "refs": refs[:4], "subject": subject}


def process_trends(samples: list[dict], leads: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for sample in samples:
        for row in sample["processes"]:
            groups[row["identity"]].append((sample, row))
    result = []
    for identity, points in groups.items():
        first, last = points[0], points[-1]
        elapsed = last[0]["monotonic"] - first[0]["monotonic"]
        role = first[1]["role"]
        refs = [first[0]["ref"], last[0]["ref"]]
        item = {"identity": identity, "role": role, "pid": last[1].get("pid"), "ppid": last[1].get("ppid"),
                "first_seen": first[0].get("timestamp"), "last_seen": last[0].get("timestamp"),
                "samples": len(points), "seconds": round(elapsed, 3),
                "rss_peak": max(p["rss"] for _, p in points), "refs": refs}
        detailed = [p for _, p in points if "listeners" in p]
        if detailed:
            item["listeners"] = detailed[-1]["listeners"]
        if elapsed > 0:
            item["cpu_pct_one_core"] = round((last[1]["cpu_seconds"] - first[1]["cpu_seconds"]) * 100 / elapsed, 2)
        for key in ("rss", "uss", "pss", "threads", "handles", "switches", "read_bytes", "write_bytes", "connections"):
            values = [p[key] for _, p in points if p.get(key) is not None]
            if values:
                item[key] = values[-1]
            if len(values) >= 2:
                item[key + "_delta"] = values[-1] - values[0]
            if key in {"rss", "handles", "threads", "connections"} and len(values) >= 4:
                increases = sum(a < b for a, b in zip(values, values[1:]))
                if increases >= 0.75 * (len(values) - 1) and values[-1] > values[0]:
                    leads.append(finding("rss_growth" if key == "rss" else "resource_growth", refs,
                                         f"{role} {identity} {key} +{item[key + '_delta']}"))
        if item.get("cpu_pct_one_core", 0) >= 85:
            leads.append(finding("cpu", refs, f"{role} {identity}"))
        result.append(item)
    workers = [p for p in result if p["role"] == "worker"]
    if len(workers) > 1:
        leads.append(finding("worker_change", [p["refs"][0] for p in workers]))
    return result


def system_trends(samples: list[dict], leads: list[dict]) -> dict:
    if not samples:
        return {}
    peak = max(samples, key=lambda s: s["system"]["memory_pct"])
    cpu = max(samples, key=lambda s: s["system"]["cpu_pct"])
    system = {"peak_memory_pct": peak["system"]["memory_pct"], "peak_cpu_pct": cpu["system"]["cpu_pct"],
              "peak_memory_ref": peak["ref"], "peak_cpu_ref": cpu["ref"]}
    if system["peak_memory_pct"] >= 90:
        leads.append(finding("memory_pressure", [peak["ref"]]))
    if system["peak_cpu_pct"] >= 90:
        leads.append(finding("host_cpu", [cpu["ref"]]))
    for folder in ("data", "temp", "program", "logs"):
        free = [(s["system"]["free_bytes"][folder], s["ref"]) for s in samples
                if s["system"]["free_bytes"].get(folder) is not None]
        if free:
            size, ref = min(free)
            system[folder + "_min_free_bytes"] = size
            if size < 512 * 1024**2:
                leads.append(finding("disk", [ref], folder))
    if len(samples) > 1:
        elapsed = samples[-1]["monotonic"] - samples[0]["monotonic"]
        for key in ("disk", "network", "swap"):
            start = samples[0]["system"].get(key) or {}
            end = samples[-1]["system"].get(key) or {}
            system[key + "_delta"] = {k: end[k] - start[k] for k in start.keys() & end.keys()
                                      if k not in {"percent", "free", "total"} and end[k] >= start[k]}
        if elapsed > 0:
            system["io_bytes_per_second"] = {
                key: round(value / elapsed) for key, value in system["disk_delta"].items()
                if key in {"read_bytes", "write_bytes"}
            }
            disk = system["disk_delta"]
            for operation in ("read", "write"):
                count = disk.get(operation + "_count")
                if count and operation + "_time" in disk:
                    system[operation + "_ms"] = round(disk[operation + "_time"] / count, 3)
            if "busy_time" in disk:
                system["disk_busy_ms_per_s"] = round(disk["busy_time"] / elapsed, 2)
    return system


def analyze(data: dict) -> dict:
    leads = []
    caps = data.get("capabilities", {})
    if caps.get("core_config") == "missing":
        leads.append(finding("core_missing", ["config/logging.yaml"]))
    elif caps.get("core_config") != "present":
        leads.append(finding("core_unknown", ["config/logging.yaml"]))
    if caps.get("core_custom_path") and not (caps.get("core_dir_override") or caps.get("core_path_resolved")):
        leads.append(finding("custom_dir", ["config/logging.yaml"]))
    if not caps.get("runtime_trace_configured") or not caps.get("session_trace_configured"):
        leads.append(finding("trace", ["config/config.yaml"]))
    events = data["events"]
    counts = Counter()
    pending = {}
    tools = []
    paths = defaultdict(list)
    signals = defaultdict(list)
    stalled = {}
    for event in events:
        kind = event["type"]
        counts[kind] += 1
        ref = event["ref"]
        if event.get("source") == "history" and event.get("tool_call_id"):
            key = tuple(event.get(k) for k in (*OWNER, "round_id", "attempt", "tool_call_id"))
            if kind == "chat.tool_call":
                if key in pending:
                    signals["ambiguous_tool"].append(ref)
                pending.setdefault(key, []).append(event)
            elif kind == "chat.tool_result":
                candidates = pending.get(key, [])
                if len(candidates) == 1:
                    call = pending.pop(key)[0]
                    tools.append({"name": call.get("tool_name"), "refs": [call["ref"], ref],
                                  "rendered": event.get("rendered"), "elapsed_ms": delta_ms(call, event),
                                  "ok": event.get("ok"), "request_id": call.get("request_id")})
                elif candidates:
                    signals["ambiguous_tool"].append(ref)
                else:
                    signals["orphan_result"].append(ref)
        if event.get("source") in ("core", "core_run"):
            if kind in ("team.task_publish_failed", "team.message_publish_failed"):
                signals["team_publish"].append(ref)
            if kind == "team.message_deferred":
                signals["team_deferred"].append(ref)
        if event.get("lock_wait_seconds", 0) >= 1:
            signals["gateway_lock"].append(ref)
        if event.get("ws_send_seconds", 0) >= 1:
            signals["gateway_send"].append(ref)
        if event.get("write_lock_seconds", 0) >= 1:
            signals["ipc_lock"].append(ref)
        if event.get("worker_loop_beat_age", 0) >= 5:
            signals["loop"].append(ref)
            if event.get("stack") and event.get("worker_instance") and event.get("timestamp") is not None:
                worker = (event["worker_instance"], event.get("generation"), event.get("dispatch_id"))
                prior = stalled.get(worker)
                if prior and prior[0] == event["stack"] and prior[1] < event["timestamp"]:
                    prior[1] = event["timestamp"]
                    prior[2].append(ref)
                    if len(prior[2]) == 3:
                        leads.append(finding("worker_stack", prior[2], event["stack"][0]))
                elif not prior or prior[1] != event["timestamp"]:
                    stalled[worker] = [event["stack"], event["timestamp"], [ref]]
            if (event.get("last_rx_age") is not None and event["last_rx_age"] < 2
                    and max(event.get("lock_wait_seconds", 0), event.get("ws_send_seconds", 0)) < 1):
                signals["ipc_alive"].append(ref)
        if event.get("event_loop_lag_seconds", 0) >= 1:
            signals["front_lag"].append(ref)
        if any(event.get(k, 0) > 0 for k in ("forward_queued", "send_pending", "receive_pending", "pending_messages")):
            signals["queued"].append(ref)
        delivery = delivery_signal(event)
        if delivery:
            signals[delivery].append(ref)
        if kind in {"chat.error", "worker.failed", "worker.unresponsive", "worker.ipc_lost", "dump.fault"} or (
            event.get("ok") is False or event.get("severity") in {"ERROR", "CRITICAL", "WORKER_CLOSED", "MemoryError"}
        ):
            signals["error"].append(ref)
        if kind == "dump.waiters" and any(event.get(k) for k in ("pending", "waiters", "putters")):
            signals["wait"].append(ref)
        if kind.startswith(("front.", "worker.", "supervisor.", "gateway.", "web.")) and event.get("request_id"):
            key = (event["request_id"], event.get("dispatch_id"), event.get("generation"))
            paths[key].append(event)
    open_calls = [call for group in pending.values() for call in group]
    if pending:
        signals["unmatched_tool"] = [event["ref"] for event in open_calls]
    for code, refs in signals.items():
        leads.append(finding(code, refs, str(len(refs))))
    hops = []
    for (request, dispatch, generation), records in paths.items():
        for previous, current in zip(records, records[1:]):
            if previous["type"] == current["type"]:
                continue
            if any(previous.get(k) and current.get(k) and previous[k] != current[k]
                   for k in ("session_id", "worker_instance", "round_id")):
                continue
            elapsed = delta_ms(previous, current)
            if elapsed is not None:
                hops.append({"request_id": request, "dispatch_id": dispatch, "generation": generation,
                             "from": previous["type"], "to": current["type"], "gap_ms": elapsed,
                             "refs": [previous["ref"], current["ref"]]})
    system = system_trends(data["samples"], leads)
    processes = process_trends(data["samples"], leads)
    details = inspect_runtime(data, leads)
    details["transport"] = communication(events, data["samples"], leads)
    details["causality"] = reconstruct(data, tools)
    if data.get("session"):
        details["execution"] = execution(events, data["session"])
        skill = data["session"].get("skill_profile", {})
        if skill.get("omitted_branch_count"):
            leads.append(finding("skill_omitted", [skill["ref"]], str(skill["omitted_branch_count"])))
        if skill.get("index_state") == "stale":
            leads.append(finding("skill_stale", [skill["ref"]]))
    for bucket, bounds in caps.get("log_bounds", {}).items():
        if data.get("since") and (bounds[0] > data["since"] or bounds[1] < data["until"]):
            details.setdefault("partial_log_bounds", []).append(bucket)
    if data.get("manifest") and not processes:
        leads.append(finding("no_process", ["samples.jsonl"]))
    if data["gaps"]:
        leads.append(finding("gaps", list(data["gaps"])[:4]))
    if not events and not processes:
        leads.append(finding("no_data", []))
    if data.get("incident"):
        details["incident"] = data["incident"]
    if data.get("observer"):
        details["observer"] = data["observer"]
    if data.get("coverage"):
        details["coverage"] = data["coverage"]
    return {**details, "diagnosis_id": data.get("manifest", {}).get("diagnosis_id"),
            "session_id": data.get("session_id"), "request_id": data.get("request_id"),
            "window": [data["since"], data["until"]], "counts": dict(counts), "gaps": dict(data["gaps"]),
            "system": system, "processes": processes, "session": data.get("session", {}),
            "tool_pairs": len(tools), "unmatched": len(open_calls),
            "tools": tools[-40:], "open_tools": open_calls[-20:],
            "longest_intervals": sorted(hops, key=lambda h: -h["gap_ms"])[:20],
            "observations": leads[:100], "samples": len(data["samples"]),
            "latest": data["samples"][-1] if data["samples"] else None}


def delta_ms(first: dict, last: dict) -> float | None:
    if first.get("timestamp") is None or last.get("timestamp") is None:
        return None
    elapsed = last["timestamp"] - first["timestamp"]
    return round(elapsed * 1000, 3) if elapsed >= 0 else None


def compare(before: dict, after: dict) -> dict:
    """Compare matching workload shapes. Do not pair individual PIDs across launches."""
    lhs = analyze(before)
    rhs = analyze(after)
    result = {"baseline": lhs, "target": rhs, "first_difference": None,
              "stages": compare_stages(before, after, lhs, rhs)}
    for i in range(max(len(before["events"]), len(after["events"]))):
        pair = [data["events"][i] if i < len(data["events"]) else {} for data in (before, after)]
        shapes = [(row.get("type"), row.get("tool_name"), row.get("ok")) for row in pair]
        if shapes[0] != shapes[1]:
            result["first_difference"] = {"index": i, "baseline": pair[0], "target": pair[1]}
            break
    result["event_count_delta"] = {
        key: rhs["counts"].get(key, 0) - lhs["counts"].get(key, 0)
        for key in sorted(set(lhs["counts"]) | set(rhs["counts"]))
        if rhs["counts"].get(key, 0) != lhs["counts"].get(key, 0)
    }
    return result


def heap_value(snapshot: dict, key: str) -> int | None:
    value = snapshot.get(key)
    return value if type(value) is int and value >= 0 else None


def compare_heaps(before: dict, after: dict) -> dict:
    if before.get("format") != "jw-heap-1" or after.get("format") != "jw-heap-1":
        raise ValueError("heap")
    if not before.get("identity") or before["identity"] != after["identity"] or before["time"] >= after["time"]:
        raise ValueError("identity")
    differences = {}
    appeared = {}
    disappeared = {}
    for group in ("allocations", "objects", "tasks", "traces"):
        first, last = before.get(group, {}), after.get(group, {})
        for key in first.keys() | last.keys():
            if len(key) > 2048 or not all(re.fullmatch(r"[\w.:@+-]{1,240}", f) for f in key.split(" > ")):
                raise ValueError("heap")
        delta = {k: last[k] - first[k] for k in first.keys() & last.keys() if last[k] != first[k]}
        differences[group] = sorted(delta.items(), key=lambda kv: -abs(kv[1]))[:30]
        appeared[group] = sorted(((k, last[k]) for k in last.keys() - first.keys()), key=lambda p: -p[1])[:20]
        disappeared[group] = sorted(((k, first[k]) for k in first.keys() - last.keys()), key=lambda p: -p[1])[:20]
    deltas = {}
    for key in (
        "rss", "traced_bytes", "handles", "threads", "connections", "children", "pending_tasks", "coroutines", "futures",
    ):
        first_value = heap_value(before, key)
        last_value = heap_value(after, key)
        if first_value is not None and last_value is not None:
            deltas[key] = last_value - first_value
    return {"seconds": after["time"] - before["time"], "rss_delta": deltas.pop("rss", None),
            "traced_bytes_delta": deltas.pop("traced_bytes", None), "matched_delta": differences,
            "entered_top": appeared, "left_top": disappeared, "holders": after.get("holders", []),
            "resource_delta": deltas}
