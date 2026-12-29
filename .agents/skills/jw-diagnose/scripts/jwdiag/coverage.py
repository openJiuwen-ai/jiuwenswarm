# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Preserve deployment-wide measurements independently of journal retention."""

from collections import Counter, OrderedDict


class Coverage:
    """Track extrema and sparse five-minute Worker low-water marks in bounded memory."""

    def __init__(self, interval: float, duration: float):
        self.interval = interval
        self.workers = OrderedDict()
        self.previous = None
        self.start = 0.0
        self.stats = {
            "requested_seconds": duration, "samples": 0, "late_intervals": 0, "max_gap_seconds": 0,
            "worker_evictions": 0, "no_worker_samples": 0, "trigger_samples": Counter(), "extrema": {},
        }

    def _extreme(self, name: str, value: float | None, stamp: float, minimum: bool = False) -> None:
        if value is None:
            return
        extrema = self.stats["extrema"]
        old = extrema.get(name)
        if old is None or (value < old["value"] if minimum else value > old["value"]):
            extrema[name] = {"value": value, "timestamp": stamp}

    def record(self, current: dict) -> None:
        stats = self.stats
        now = current["monotonic"]
        stamp = current["timestamp"]
        system = current["system"]
        if self.previous is None:
            self.start = now
            stats["first_sample"] = stamp
        else:
            elapsed = now - self.previous["monotonic"]
            if elapsed > stats["max_gap_seconds"]:
                stats["max_gap_seconds"] = round(elapsed, 3)
                stats["gap_ended"] = stamp
            if elapsed > self.interval * 1.5:
                stats["late_intervals"] += 1
            before = self.previous["system"].get("disk") or {}
            after = system.get("disk") or {}
            for key in ("read_bytes", "write_bytes"):
                if elapsed > 0 and key in before and key in after and after[key] >= before[key]:
                    self._extreme(key + "_per_second", round((after[key] - before[key]) / elapsed), stamp)
        self.previous = current
        stats["samples"] += 1
        stats["last_sample"] = stamp
        stats["sampled_seconds"] = round(now - self.start, 3)
        stats["trigger_samples"].update(current.get("triggers", ()))
        self._extreme("cpu_pct", system["cpu_pct"], stamp)
        self._extreme("memory_available", system.get("memory_available"), stamp, True)
        for folder, free in system["free_bytes"].items():
            self._extreme(folder + "_free", free, stamp, True)
        workers = [row for row in current["processes"] if row["role"] == "worker"]
        if not workers:
            stats["no_worker_samples"] += 1
        bucket = int((now - self.start) // 300)
        for worker in workers:
            identity = worker["identity"]
            rss = worker["rss"]
            if identity not in self.workers:
                if len(self.workers) == 16:
                    self.workers.popitem(last=False)
                    stats["worker_evictions"] += 1
                self.workers[identity] = {
                    "identity": identity, "first_sample": stamp, "rss_first": rss, "rss_peak": rss,
                    "peak_at": stamp, "samples": 0, "windows": [],
                }
            self.workers.move_to_end(identity)
            row = self.workers[identity]
            row.update(last_sample=stamp, rss_last=rss, samples=row["samples"] + 1)
            if rss > row["rss_peak"]:
                row.update(rss_peak=rss, peak_at=stamp)
            windows = row["windows"]
            if not windows or windows[-1]["offset_seconds"] != bucket * 300:
                if len(windows) == 289:
                    windows.pop(0)
                windows.append({"offset_seconds": bucket * 300, "rss_min": rss, "samples": 0})
            windows[-1]["rss_min"] = min(windows[-1]["rss_min"], rss)
            windows[-1]["samples"] += 1

    def summary(self) -> dict:
        return {**self.stats, "workers": list(self.workers.values())}
