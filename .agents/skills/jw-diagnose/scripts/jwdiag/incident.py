# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Freeze a bounded pre/post incident window independently of rolling history."""

import json
from collections import deque
from pathlib import Path

from jwdiag.transport import delivery_signal


def triggers(previous: dict, current: dict, events: list[dict]) -> list[str]:
    reasons = set()
    system = current["system"]
    if system["memory_pct"] >= 90:
        reasons.add("memory_pressure")
    if system["cpu_pct"] >= 90:
        reasons.add("host_cpu")
    if any(x is not None and x < 512 * 1024**2 for x in system["free_bytes"].values()):
        reasons.add("disk")
    for event in events:
        for metric, reason in (("lock_wait_seconds", "gateway_lock"), ("ws_send_seconds", "gateway_send"),
                               ("write_lock_seconds", "ipc_lock")):
            if event.get(metric, 0) >= 1:
                reasons.add(reason)
        if event.get("worker_loop_beat_age", 0) >= 5:
            reasons.add("loop")
        if event.get("event_loop_lag_seconds", 0) >= 1:
            reasons.add("front_lag")
        delivery = delivery_signal(event)
        if delivery:
            reasons.add(delivery)
        if event["type"] in {"worker.failed", "worker.unresponsive", "worker.ipc_lost", "dump.fault"}:
            reasons.add("error")
        if max(event.get(key, 0) for key in ("send_pending", "receive_pending", "forward_queued")) >= 8:
            reasons.add("queued")
    old = {p["identity"]: p for p in previous.get("processes", [])}
    elapsed = current["monotonic"] - previous.get("monotonic", current["monotonic"])
    for row in current["processes"]:
        probe = row.get("probe", {})
        if any(loop["lag"] >= 1 for loop in probe.get("loops", [])):
            reasons.add("schedule")
        if probe.get("waits"):
            reasons.add("wait")
        if row.get("fd_limit") and (row.get("handles") or 0) >= 0.9 * row["fd_limit"]:
            reasons.add("fd_pressure")
        prior = old.get(row["identity"])
        if not prior or elapsed <= 0:
            continue
        if row["cpu_seconds"] - prior["cpu_seconds"] >= 0.85 * elapsed:
            reasons.add("cpu")
        if row["rss"] - prior["rss"] >= 32 * 1024**2:
            reasons.add("rss_jump")
    if any(p["role"] == "worker" for p in old.values()) and not any(
        p["identity"] in old and p["role"] == "worker" for p in current["processes"]
    ):
        reasons.add("worker_change")
    return sorted(reasons)


class Incident:
    """Preserve the first trigger even if the journal rolls repeatedly."""

    def __init__(self, directory: Path, budget: int, window: float) -> None:
        self.path = directory / "incident.jsonl"
        self.budget = budget
        self.window = window
        self.ring = deque()
        self.used = 0
        self.meta = {}

    def record(self, current: dict, events: list[dict], reasons: list[str]) -> None:
        now = current["monotonic"]
        if self.meta and now > self.meta["deadline"]:
            return
        rows = [{"sample": current}] + [{"event": event} for event in events]
        raw = b"".join((json.dumps(row, separators=(",", ":")) + "\n").encode() for row in rows)
        if not self.meta:
            while self.ring and (now - self.ring[0][0] > self.window or self.used + len(raw) > self.budget // 2):
                self.used -= len(self.ring.popleft()[1])
            if not reasons:
                if len(raw) <= self.budget // 2:
                    self.ring.append((now, raw))
                    self.used += len(raw)
                return
            self.meta = {"timestamp": current["timestamp"], "reasons": reasons, "deadline": now + self.window,
                         "before": len(self.ring), "after": 0, "dropped": 0}
            with self.path.open("xb") as stream:
                for _, data in self.ring:
                    stream.write(data)
            self.ring.clear()
        if self.used + len(raw) > self.budget:
            self.meta["dropped"] += 1
            return
        with self.path.open("ab") as stream:
            stream.write(raw)
        self.used += len(raw)
        if current["timestamp"] > self.meta["timestamp"]:
            self.meta["after"] += 1
