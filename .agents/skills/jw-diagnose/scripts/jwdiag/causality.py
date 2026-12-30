# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reconstruct attempt boundaries from explicit identifiers and independent observations."""

from bisect import bisect_left
from collections import defaultdict

from jwdiag.transport import CONTEXT, FORWARD_FAILURE

PROGRESS = (
    "front.request_routed", "front.request_forwarding", "supervisor.request_sending", "supervisor.request_sent",
    "worker.request_received", "worker.request_queued", "worker.runtime_dispatch_started", "worker.wire_sent",
    "supervisor.wire_delivered", "front.response_sent", "web.response_received",
)
TERMINAL = (
    "worker.request_finished", "worker.completion_sent", "supervisor.completed", "supervisor.dispatch_future_settled",
    "front.request_returned", "chat.final", "chat.error", "chat.interrupt", "client.rendered", "client.render_failed",
)


def ambiguous_links(events: list[dict]) -> tuple[set, set]:
    """Preserve collisions across the entire collection before request or time filtering."""
    requests = defaultdict(set)
    attempts = defaultdict(set)
    for row in events:
        rid, dispatch = row.get("request_id"), row.get("dispatch_id")
        if rid:
            for key in ("session_id", "dispatch_id"):
                if row.get(key):
                    requests[rid, key].add(row[key])
        if not dispatch or row["type"] == "supervisor.diagnostics":
            continue
        for key in CONTEXT:
            if row.get(key) is not None:
                attempts[dispatch, key].add(row[key])
        if row["type"] == "worker.request_received" and row.get("pid"):
            attempts[dispatch, "pid"].add(row["pid"])
    return ({rid for (rid, _), values in requests.items() if len(values) > 1},
            {dispatch for (dispatch, _), values in attempts.items() if len(values) > 1})


def _point(row: dict) -> dict:
    return {key: row[key] for key in (
        "type", "timestamp", "ref", "ok", "delivered", "delivered_to_gateway", "wire_id", "sequence", "reason",
        "lock_wait_seconds", "ws_send_seconds", "outcome",
    ) if key in row}


def _boundary(row: dict) -> str | None:
    kind = row["type"]
    if kind == "supervisor.diagnostics" and row.get("worker_loop_beat_age", 0) >= 5:
        return "worker_stall"
    if kind == "front.slow":
        lock = row.get("lock_wait_seconds", 0)
        send = row.get("ws_send_seconds", 0)
        if lock + send >= 1:
            return "gateway_lock" if lock >= send else "gateway_write"
    if kind in ("worker.wire_retained", "worker.completion_retained", "supervisor.delivery_ack_not_sent"):
        return "ipc_retained"
    if kind == "supervisor.delivery_rejected" or kind == "worker.delivery_ack_received" and row.get("delivered") is False:
        return "negative_ack"
    if kind in FORWARD_FAILURE or kind == "front.response_not_sent" or (
        kind == "front.response_sent" and row.get("delivered") is False
    ):
        return "gateway_forward"
    if kind in ("worker.wire_send_failed", "worker.dispatch_failed", "worker.request_rejected") or (
        kind == "worker.request_finished" and row.get("ok") is False
    ):
        return "worker_failure"
    if kind == "client.render_failed" or kind == "client.rendered" and row.get("ok") is False:
        return "client_render"
    if kind == "chat.error":
        return "business_error"
    return None


def _wire(rows: list[dict], failure: dict) -> list[dict]:
    """Only name a rejection path if send, rejection and negative ACK refer to one exact wire."""
    if failure["type"] != "supervisor.delivery_rejected":
        if failure.get("sequence") is None:
            return []
        rejections = [r for r in rows if r["type"] == "supervisor.delivery_rejected"
                      and r.get("sequence") == failure["sequence"]]
        if len(rejections) != 1 or rejections[0]["timestamp"] < failure["timestamp"]:
            return []
        if failure.get("wire_id") and failure["wire_id"] != rejections[0].get("wire_id"):
            return []
        rejection = rejections[0]
    else:
        rejection = failure
    if not rejection.get("wire_id") or rejection.get("generation") is None:
        return []
    candidates = [row for row in rows if row.get("wire_id") == rejection["wire_id"]
                  and row.get("generation") == rejection["generation"]]
    if len({r["sequence"] for r in candidates if r.get("sequence") is not None}) > 1:
        return []
    path = []
    for kind in ("worker.wire_sent", "supervisor.delivery_rejected", "worker.delivery_ack_received"):
        matches = [row for row in candidates if row["type"] == kind]
        if len(matches) != 1 or path and matches[0]["timestamp"] < path[-1]["timestamp"]:
            return []
        path.append(matches[0])
    if (path[-1].get("delivered") is not False or path[0]["timestamp"] > failure["timestamp"]
            or any(row.get("inferred_generation") for row in path)):
        return []
    if failure is not rejection and path[0].get("sequence") != failure["sequence"]:
        return []
    return [_point(row) for row in path]


def _probe_frame(sample: dict, worker: dict, frame: str, started: float) -> tuple | None:
    probe = worker.get("probe") or {}
    stamp = probe.get("timestamp")
    if (probe.get("identity") != worker["identity"] or probe.get("role") != "worker"
            or stamp is None or stamp < started or not 0 <= sample["timestamp"] - stamp <= 3):
        return None
    delayed = {loop["thread"]: loop["loop"] for loop in probe["loops"] if loop["lag"] >= 1}
    matches = [thread for thread in probe["threads"] if thread["actor"] in delayed and frame in thread["stack"]]
    if len(matches) != 1:
        return None
    thread = matches[0]["actor"]
    loop = delayed[thread]
    tasks = {task["actor"] for task in probe.get("tasks", []) if task.get("loop") == loop and frame in task["stack"]}
    return thread, loop, stamp, tasks


def _resources(
    samples: list[dict], times: list[float], received: dict, started: float, ended: float, diag: dict,
) -> dict:
    """Bracket the observation with independent Worker samples inside this dispatch's lifetime."""
    when = diag["timestamp"]
    index = bisect_left(times, when)
    if index == 0 or index == len(times):
        return {}
    a, b = samples[index - 1], samples[index]
    if a["timestamp"] < started or b["timestamp"] > ended or max(when - a["timestamp"], b["timestamp"] - when) > 3:
        return {}
    elapsed = b["monotonic"] - a["monotonic"]
    if elapsed <= 0 or abs(b["timestamp"] - a["timestamp"] - elapsed) > 0.5:
        return {}
    pair = []
    for sample in (a, b):
        matches = [p for p in sample["processes"] if p["role"] == "worker" and p.get("pid") == received["pid"]]
        if len(matches) != 1:
            return {}
        pair.append(matches[0])
    first, last = pair
    birth = first.get("birth")
    if (first["identity"] != last["identity"] or first["identity"] != f"{received['pid']}@{birth}"
            or last.get("birth") != birth or not isinstance(birth, (int, float)) or birth > received["timestamp"]):
        return {}
    cpu = last["cpu_seconds"] - first["cpu_seconds"]
    if cpu < 0:
        return {}
    result = {
        "identity": first["identity"], "cpu_pct_one_core": round(cpu * 100 / elapsed, 2),
        "rss_delta": last["rss"] - first["rss"], "refs": [a["ref"], b["ref"]],
        "host_cpu_pct": max(s["system"]["cpu_pct"] for s in (a, b)),
        "host_memory_pct": max(s["system"]["memory_pct"] for s in (a, b)),
    }
    for name in ("read_bytes", "write_bytes"):
        if name in first and name in last and last[name] >= first[name]:
            result[name + "_per_second"] = round((last[name] - first[name]) / elapsed)
    if diag.get("stack"):
        frame = diag["stack"][0]
        x = _probe_frame(a, first, frame, started)
        y = _probe_frame(b, last, frame, started)
        if x and y and x[:2] == y[:2] and x[2] <= when <= y[2] and x[2] < y[2] and "?" not in frame:
            result.update(thread=x[0], loop=x[1], matched_frame=frame, probe_times=[x[2], y[2]],
                          task_candidates=sorted(x[3] & y[3])[:5])
    return result


def _activities(rows: list[dict], stamp: float) -> list[dict]:
    """Show intervals on the same request as context, without assigning a stall to a model or tool."""
    active = []
    for row in rows:
        if not row["timestamp"] <= stamp <= row.get("end", -1):
            continue
        active.append({k: row[k] for k in ("type", "ref", "end_ref", "timestamp", "end", "subject", "tool_name") if k in row})
    return active[:6]


def _business(events: list[dict], tools: list[dict]) -> dict:
    active = defaultdict(list)
    history = {}
    for row in events:
        if not row.get("request_id") or not row.get("session_id") or row.get("timestamp") is None:
            continue
        if row.get("source") == "history":
            history[row["ref"]] = row
        if row.get("source") == "trajectory" and row.get("model_input") and row.get("duration_ms", -1) >= 0:
            active[row["request_id"], row["session_id"]].append({
                "type": "model_input", "timestamp": row["timestamp"], "ref": row["ref"],
                "end": row["timestamp"] + row["duration_ms"] / 1000, "subject": row["model_input"].get("subject"),
            })
    for tool in tools:
        start, finish = (history.get(ref) for ref in tool["refs"])
        if start and finish and tool["elapsed_ms"] is not None:
            active[start["request_id"], start["session_id"]].append({
                "type": "tool", "tool_name": tool["name"], "ref": start["ref"], "end_ref": finish["ref"],
                "timestamp": start["timestamp"], "end": finish["timestamp"],
                "subject": start.get("subagent_id") or start.get("member_name"),
            })
    return active


def _stall_matches(row: dict, receipt: dict, start: float, stop: float) -> bool:
    stall = row.get("stall", {})
    return bool(
        start <= row["timestamp"] < stop and stall.get("operation") == "request"
        and receipt.get("worker_instance") and row.get("worker_instance") == receipt["worker_instance"]
        and receipt.get("pid") and row.get("pid") == receipt["pid"]
        and all(stall.get(key) and stall[key] == receipt.get(key) for key in ("request_id", "session_id", "dispatch_id"))
    )


def _diagnostic_group(entries: list[dict], rows: list[dict], skipped: dict) -> tuple[list[dict], dict, float, float]:
    receipts = [r for r in rows if r["type"] == "worker.request_received"]
    starts = [r for r in rows if r["type"] == "worker.runtime_dispatch_started"]
    stop = min((r["timestamp"] for r in rows if r["type"] in (
        "worker.request_finished", "worker.completion_sent", "supervisor.completed",
    )), default=float("inf"))
    valid = []
    receipt = receipts[0] if len(receipts) == 1 else {}
    start = starts[0]["timestamp"] if len(starts) == 1 else float("inf")
    for row in entries:
        if (receipt and receipt["timestamp"] <= start and receipt.get("generation") is not None
                and _stall_matches(row, receipt, start, stop)):
            valid.append(row)
        else:
            skipped["unbound_stall"].append(row["ref"])
    return valid, receipt, start, stop


def _summarize(
    rows: list[dict], diagnostics: list[dict], activities: list[dict], samples: list[dict], times: list[float],
    skipped: dict,
) -> dict | None:
    valid, receipt, start, stop = _diagnostic_group(diagnostics, rows, skipped)
    ordered = sorted(rows + valid, key=lambda row: row["timestamp"])
    first = next((r for r in ordered if _boundary(r)), None)
    if not first:
        return None
    stamp = first["timestamp"]
    before = [r for r in ordered if r["timestamp"] < stamp and r["type"] in PROGRESS and not _boundary(r)]
    after = [r for r in ordered if r["timestamp"] > stamp and r["type"] in TERMINAL]
    chain = {k: rows[0][k] for k in CONTEXT if k in rows[0]}
    chain.update(
        boundary=_boundary(first), support="observed", first_deviation=_point(first),
        last_progress=_point(before[-1]) if before else None, subsequent=[_point(r) for r in after[:8]],
        overlapping=_activities(activities, stamp),
    )
    if chain["boundary"] in ("negative_ack", "gateway_forward"):
        matched = _wire(rows, first) if first["type"] != "worker.delivery_ack_received" else []
        if matched:
            chain.update(support="wire", wire_path=matched)
        else:
            skipped["unconfirmed_wire"].append(first["ref"])
    if first["type"] == "supervisor.diagnostics":
        chain["stall"] = {k: first[k] for k in (
            "pid", "worker_loop_beat_age", "last_rx_age", "supervisor_generation", "send_pending",
            "receive_pending", "forward_queued", "stack",
        ) if k in first}
        chain["stall"]["receipt_ref"] = receipt["ref"]
        resources = _resources(samples, times, receipt, start, stop, first)
        if resources:
            chain["resources"] = resources
            if resources.get("matched_frame"):
                chain["support"] = "probe"
            else:
                skipped["unconfirmed_stack"].append(first["ref"])
        else:
            skipped["missing_birth"].append(first["ref"])
    return chain


def reconstruct(data: dict, tools: list[dict]) -> dict:
    """Return bounded incident chains. A later outcome is never by itself proof of propagation."""
    events, samples = data["events"], data["samples"]
    collisions = data.get("ambiguous_links")
    ambiguous, conflicts = collisions if collisions is not None else ambiguous_links(events)
    groups = defaultdict(list)
    diagnostics = defaultdict(list)
    business = defaultdict(list)
    skipped = defaultdict(list)
    for row in events:
        kind = row["type"]
        rid, dispatch = row.get("request_id"), row.get("dispatch_id")
        if row.get("timestamp") is None:
            if _boundary(row):
                skipped["untimed"].append(row["ref"])
            continue
        if kind == "supervisor.diagnostics":
            if _boundary(row):
                if dispatch and rid:
                    diagnostics[rid, dispatch].append(row)
                else:
                    skipped["unbound_stall"].append(row["ref"])
        elif row.get("source") == "history":
            if (rid and rid not in ambiguous and kind in TERMINAL
                    and not row.get("subagent_id") and not row.get("member_name")):
                business[rid, row.get("session_id")].append(row)
        elif kind.startswith(("worker.", "front.", "supervisor.", "gateway.", "web.", "client.")):
            if rid and dispatch:
                groups[rid, dispatch].append(row)
            elif _boundary(row):
                skipped["no_dispatch"].append(row["ref"])
    intervals = _business(events, tools)
    times = [row["timestamp"] for row in samples]
    if any(a >= b for a, b in zip(times, times[1:])):
        samples, times = [], []
    chains = []
    for key, rows in groups.items():
        rid, dispatch = key
        diagnostics_for_route = diagnostics.pop(key, [])
        if dispatch in conflicts:
            if diagnostics_for_route or any(_boundary(row) for row in rows):
                skipped["ambiguous_attempt"].append(rows[0]["ref"])
            continue
        session = next((row["session_id"] for row in rows if row.get("session_id")), None)
        context = (rid, session)
        activities = []
        if rid not in ambiguous and session:
            earliest = min(row["timestamp"] for row in rows)
            rows.extend(row for row in business[context] if row["timestamp"] >= earliest)
            activities = intervals[context]
        chain = _summarize(rows, diagnostics_for_route, activities, samples, times, skipped)
        if chain:
            chains.append(chain)
    for entries in diagnostics.values():
        skipped["unbound_stall"].extend(row["ref"] for row in entries)
    return {
        "chains": sorted(chains, key=lambda c: c["first_deviation"]["timestamp"])[-40:],
        "omitted": max(0, len(chains) - 40),
        "gaps": [{"code": key, "count": len(refs), "refs": refs[:3]} for key, refs in skipped.items()],
    }
