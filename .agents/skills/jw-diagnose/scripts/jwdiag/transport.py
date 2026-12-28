# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Join protocol facts by attempt, never by proximity or a PID alone."""

from collections import Counter, defaultdict

BOUNDARIES = (
    ("web.request_sent", "gateway.request_received"),
    ("gateway.request_sent", "front.request_received"),
    ("front.request_forwarding", "supervisor.request_received"),
    ("supervisor.request_sending", "supervisor.request_sent"),
    ("supervisor.request_sent", "worker.request_received"),
    ("worker.request_received", "worker.runtime_dispatch_started"),
    ("worker.request_queued", "worker.runtime_dispatch_started"),
    ("worker.runtime_dispatch_started", "worker.request_finished"),
    ("worker.wire_sent", "supervisor.wire_delivered"),
    ("worker.wire_sent", "worker.delivery_ack_received"),
    ("worker.completion_sent", "supervisor.completed"),
    ("supervisor.completed", "supervisor.dispatch_future_settled"),
    ("supervisor.completed", "front.request_returned"),
    ("supervisor.wire_delivered", "gateway.response_received"),
    ("gateway.response_sent", "web.response_received"),
    ("web.response_received", "client.rendered"),
    ("socket.connect_started", "socket.connected"),
    ("socket.write", "socket.read"),
    ("http.request_started", "http.first_byte"),
    ("http.first_byte", "http.completed"),
    ("websocket.sent", "websocket.received"),
    ("sse.open", "sse.first_event"),
    ("sse.first_event", "sse.completed"),
)
CONTEXT = ("request_id", "session_id", "dispatch_id", "generation", "worker_instance", "round_id", "attempt")
LIFECYCLE = {"worker.restart", "worker.spawn", "worker.failed", "worker.exited", "worker.exit", "worker.unresponsive",
             "worker.attached", "worker.ipc_lost", "worker.ready", "worker.replay_started", "worker.replay_finished",
             "worker.replay_interrupted", "socket.connected", "socket.disconnected", "socket.reconnected",
             "websocket.open", "websocket.close", "websocket.reconnected"}


def correlate(events: list[dict]) -> None:
    """Copy only unambiguous context onto ACKs and sparse lifecycle records."""
    for keys in (("wire_id", "generation"), ("dispatch_id",), ("request_id",)):
        groups = defaultdict(list)
        for event in events:
            if event["type"] == "supervisor.diagnostics":
                # This sample records Supervisor's local epoch. Request logs use the peer generation.
                continue
            if all(event.get(k) is not None for k in keys):
                groups[tuple(event[k] for k in keys)].append(event)
        for rows in groups.values():
            values = {k: {r[k] for r in rows if k in r} for k in CONTEXT}
            if any(len(values[k]) > 1 for k in ("session_id", "request_id", "round_id")):
                continue
            if keys == ("request_id",) and any(len(values[k]) > 1 for k in CONTEXT):
                continue
            if keys == ("wire_id", "generation") and any(len(v) > 1 for v in values.values()):
                continue
            for key, candidates in values.items():
                if len(candidates) == 1:
                    for row in rows:
                        # Later transport attempts cannot identify an earlier unnumbered history turn.
                        if row.get("source") != "history":
                            if key == "generation" and key not in row and row.get("wire_id"):
                                row["inferred_generation"] = True
                            row.setdefault(key, next(iter(candidates)))


TERMINALS = {"worker.request_finished", "worker.completion_sent", "supervisor.completed",
             "supervisor.dispatch_future_settled"}
FORWARD_FAILURE = {"supervisor.wire_not_delivered", "supervisor.delivery_rejected",
                   "supervisor.gateway_timeout", "supervisor.gateway_failed"}


def delivery_signal(event: dict) -> str | None:
    kind = event["type"]
    if kind in FORWARD_FAILURE or (kind == "worker.delivery_ack_received" and event.get("delivered") is False):
        return "wire_rejected"
    if (event.get("delivered_to_gateway") is False
            or kind == "supervisor.dispatch_future_settled" and event.get("delivered") is False):
        return "delivery"
    return None


def _outcomes(rows: list[dict], leads: list[dict]) -> dict:
    """Separate terminal flags, observed frame forwarding and client evidence per attempt."""
    facts = defaultdict(dict)
    cancelled = None
    for row in rows:
        kind = row["type"]
        ref = row["ref"]
        if kind in TERMINALS:
            if type(row.get("ok")) is bool:
                facts["dispatch"].setdefault(row["ok"], ref)
            key = "delivered" if kind == "supervisor.dispatch_future_settled" else "delivered_to_gateway"
            if type(row.get(key)) is bool:
                facts["receipt"].setdefault(row[key], ref)
        elif kind == "worker.dispatch_cancelled":
            cancelled = ref
        elif kind == "worker.dispatch_failed":
            facts["dispatch"].setdefault(False, ref)
        elif kind == "supervisor.wire_delivered" and row.get("via") != "http_push":
            facts["forwarding"].setdefault(True, ref)
        elif kind in FORWARD_FAILURE:
            facts["forwarding"].setdefault(False, ref)
        elif kind == "worker.delivery_ack_received" and type(row.get("delivered")) is bool:
            facts["wire_ack"].setdefault(row["delivered"], ref)
        elif kind in ("client.rendered", "client.render_failed"):
            facts["client"].setdefault(kind == "client.rendered" and row.get("ok") is not False, ref)
    if not facts and not cancelled:
        return {}
    result = {}
    for name, yes, no in (
        ("dispatch", "ok", "failed"), ("receipt", "positive", "unconfirmed"),
        ("forwarding", "forwarded", "rejected"), ("wire_ack", "positive", "negative"),
        ("client", "rendered", "failed"),
    ):
        values = facts[name]
        state = "unknown"
        if len(values) == 2:
            state = "conflict" if name in ("dispatch", "receipt") else "mixed"
        elif values:
            state = yes if True in values else no
        result[name] = {"state": state, "refs": list(values.values())}
    if cancelled:
        dispatch = result["dispatch"]
        dispatch["state"] = "conflict" if False in facts["dispatch"] else "cancelled"
        dispatch["refs"].append(cancelled)
    conflicts = [ref for entry in result.values() if entry["state"] == "conflict" for ref in entry["refs"]]
    if conflicts:
        leads.append({"code": "terminal_conflict", "refs": conflicts, "subject": rows[0]["request_id"]})
    elif result["dispatch"]["state"] == "ok" and False in facts["forwarding"]:
        leads.append({"code": "forward_rejected", "refs": [facts["dispatch"][True], facts["forwarding"][False]],
                      "subject": rows[0]["request_id"]})
    if True in facts["forwarding"] and False in facts["client"]:
        leads.append({"code": "client_failure", "refs": [facts["forwarding"][True], facts["client"][False]],
                      "subject": rows[0]["request_id"]})
    return result


def _attempt(rows: list[dict], leads: list[dict]) -> dict:
    context = {k: rows[0][k] for k in CONTEXT if k in rows[0]}
    history = {}
    sent = {}
    acked = set()
    sequences = {}
    issues = []
    hops = []
    previous = {}
    progress = Counter()
    pairs = defaultdict(list)
    for start, end in BOUNDARIES:
        pairs[end].append(start)
    for row in rows:
        kind = row["type"]
        wire = row.get("wire_id")
        ref = row["ref"]
        seq = row.get("sequence")
        channel = row.get("connection_id")
        progress[kind] += 1
        if (kind in {"worker.wire_sent", "supervisor.wire_delivered"}
                and isinstance(seq, int) and row.get("timestamp") is not None):
            before = sequences.get((kind, channel))
            if before and seq != before[0] + 1:
                code = "duplicate" if seq == before[0] else "reordered" if seq < before[0] else "gap"
                issues.append({"kind": code, "stage": kind, "from": before[0], "to": seq, "refs": [before[1], ref]})
            sequences[kind, channel] = (seq, ref)
        if kind == "worker.wire_sent" and wire and row.get("requires_ack"):
            sent[wire] = ref
        if kind == "worker.delivery_ack_received" and wire:
            acked.add(wire)
        if ((kind not in TERMINALS and row.get("delivered") is False) or row.get("ok") is False
                or kind in FORWARD_FAILURE
                or kind.endswith(("_rejected", "_failed", "_not_delivered", "_not_sent", "_retained", "_ignored"))
                or row.get("status_code", 0) >= 400 or row.get("reason") == "duplicate_sequence"):
            issues.append({"kind": row.get("reason", kind), "stage": kind, "refs": [ref]})
        if row.get("timestamp") is None:
            continue
        if kind in pairs:
            for start in pairs[kind]:
                key = wire if kind == "worker.delivery_ack_received" else seq if kind == "supervisor.wire_delivered" else None
                if kind in {"worker.delivery_ack_received", "supervisor.wire_delivered"} and key is None:
                    continue
                prior = history.pop((start, key, channel), None)
                if not prior:
                    continue
                hops.append({"from": start, "to": kind, "ms": round((row["timestamp"] - prior["timestamp"]) * 1000, 3),
                             "refs": [prior["ref"], ref]})
        if kind == "worker.wire_sent":
            if seq is not None:
                history[kind, seq, channel] = row
            if wire:
                history[kind, wire, channel] = row
        else:
            history[kind, None, channel] = row
        if kind in ("sse.event", "websocket.received"):
            prior = previous.get((kind, channel))
            if prior:
                hops.append({"from": kind, "to": kind, "ms": round((row["timestamp"] - prior["timestamp"]) * 1000, 3),
                             "refs": [prior["ref"], ref]})
            previous[kind, channel] = row
    missing = [ref for wire, ref in sent.items() if wire not in acked]
    if missing:
        leads.append({"code": "ack_missing", "refs": missing[:3], "subject": context["request_id"]})
    if issues:
        leads.append({"code": "transport", "refs": issues[0]["refs"],
                      "subject": f"{context['request_id']} {issues[0]['stage']} {issues[0]['kind']}"})
    return {**context, "outcomes": _outcomes(rows, leads), "hops": hops[:80], "first_deviation": issues[0] if issues else None,
            "issues": issues[:20], "missing_ack": len(missing), "acked": len(acked),
            "progress": dict(progress), "last_observed": rows[-1]["type"], "ref": rows[-1]["ref"]}


def communication(events: list[dict], samples: list[dict], leads: list[dict]) -> dict:
    attempts = defaultdict(list)
    diagnostics = defaultdict(list)
    history = []
    flows = defaultdict(list)
    links = Counter()
    for event in events:
        kind = event["type"]
        if kind in LIFECYCLE or "worker_exit_code" in event or "reason_code" in event:
            history.append(event)
        if kind not in ("supervisor.diagnostics", "supervisor.forwarding") and event.get("request_id") and kind.startswith((
                "front.", "worker.", "supervisor.", "gateway.", "web.",
                "socket.", "client.", "http.", "websocket.", "sse.", "ipc.")):
            attempts[tuple(event.get(k) for k in CONTEXT)].append(event)
        if kind == "supervisor.diagnostics" and event.get("timestamp") is not None:
            worker = event.get("worker_instance") or event.get("worker_pid") or event.get("pid")
            if worker is not None and "generation" in event:
                diagnostics[worker, event["generation"]].append(event)
    queues = []
    for key, rows in diagnostics.items():
        for name in ("forward_queued", "send_pending", "receive_pending", "priority_send_pending"):
            points = [r for r in rows if name in r]
            if len(points) < 2:
                continue
            a, b = points[0], points[-1]
            seconds = b["timestamp"] - a["timestamp"]
            if seconds <= 0:
                continue
            refs = [a["ref"], b["ref"]]
            queues.append({"worker": key[0], "generation": key[1], "queue": name, "peak": max(r[name] for r in points),
                           "net_per_sec": round((b[name] - a[name]) / seconds, 3), "refs": refs,
                           "credit_control": b.get("receive_credit_control")})
            if len(points) >= 3 and all(p[name] < q[name] for p, q in zip(points[-3:], points[-2:])):
                leads.append({"code": "backlog", "subject": name, "refs": [p["ref"] for p in points[-3:]]})
    for sample in samples:
        for row in sample["processes"]:
            for state in row.get("probe", {}).get("ipc", []):
                flows[row["identity"], state["channel"]].append((sample, state))
    rates = []
    for (identity, channel), points in flows.items():
        for (s1, a), (s2, b) in zip(points, points[1:]):
            duration = s2["monotonic"] - s1["monotonic"]
            if duration <= 0 or a["state"] != b["state"]:
                continue
            delta = {k: round((b.get(k, 0) - a.get(k, 0)) / duration, 2)
                     for k in ("received", "consumed", "reserved", "denied")}
            if min(delta.values()) < 0:
                continue
            refs = [s1["ref"], s2["ref"]]
            if any(delta.values()) or b["state"] == "active" and min(b["rx"], b["tx"]) == 0:
                rates.append({"identity": identity, "channel": channel, "per_second": delta, "refs": refs,
                              "state": b["state"], "remaining": {k: b[k] for k in ("tx", "rx", "tx_bytes", "rx_bytes")}})
            if b["state"] == "active" and (delta["denied"] or delta["received"] > delta["consumed"] and b["rx"] == 0):
                leads.append({"code": "credits", "subject": identity, "refs": refs})
    routes = [_attempt(rows, leads) for rows in attempts.values()]
    for route in routes:
        for hop in route["hops"]:
            links[hop["from"].split(".")[0], hop["to"].split(".")[0]] += 1
    return {"routes": routes[-80:], "lifecycle": history[-60:], "queues": queues[-32:], "credit_rates": rates[-40:],
            "links": [{"from": a, "to": b, "count": count} for (a, b), count in links.items() if a != b]}
