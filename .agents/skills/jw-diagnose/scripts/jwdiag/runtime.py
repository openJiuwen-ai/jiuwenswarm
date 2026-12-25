# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Correlate independent stack samples and host counters without treating idle waits as hangs."""

from collections import defaultdict


def cycles(edges: list[dict]) -> list[tuple]:
    owners = {e["waiter"]: e["owner"] for e in edges if e.get("owner")}
    found = set()
    for actor in owners:
        path = []
        while actor in owners:
            if actor in path:
                loop = path[path.index(actor):]
                index = loop.index(min(loop))
                found.add(tuple(loop[index:] + loop[:index]))
                break
            path.append(actor)
            actor = owners[actor]
    return sorted(found)


def _analyze_target(points: list[tuple], leads: list[dict]) -> dict:
    sample, row = points[-1]
    identity = row["identity"]
    result = {"identity": identity, "role": row["role"], "samples": len(points), "peak_lag": 0,
              "runtime": row["probe"]["runtime"], "locks": [], "persistent": [], "pool_peak": 0}
    previous = {}
    best = {}
    previous_cycles = set()
    previous_pools = set()
    reported = set()
    last = None
    last_row = None
    delayed_stacks = set()

    def report(code: str, subject: str) -> None:
        if code not in reported:
            leads.append({"code": code, "refs": [last["ref"], sample["ref"]] if last else [sample["ref"]],
                          "subject": identity + " " + subject})
            reported.add(code)

    for sample, row in points:
        probe = row["probe"]
        busy = False
        if last_row:
            elapsed = sample["monotonic"] - last["monotonic"]
            busy = elapsed > 0 and (row["cpu_seconds"] - last_row["cpu_seconds"]) / elapsed >= 0.85
        waits = list(probe["waits"])
        waits.extend({"waiter": task["actor"], "owner": task["awaiting"], "lock": "await"}
                     for task in probe["tasks"] if task.get("awaiting"))
        if len(waits) > len(result["locks"]):
            result["locks"] = waits
        # Require the same directed cycle in two different probe snapshots.
        current_cycles = set(cycles(waits))
        for cycle in current_cycles & previous_cycles:
            report("lock_cycle", " → ".join((*cycle, cycle[0])))
        previous_cycles = current_cycles
        delayed = set()
        pools = set()
        for loop in probe["loops"]:
            result["peak_lag"] = max(result["peak_lag"], loop["lag"])
            if loop["lag"] >= 1:
                delayed.add(loop["thread"])
                if busy:
                    report("busy_loop", f"{loop['lag']:.2f}s")
                report("schedule", f"{loop['thread']} {loop['lag']:.2f}s")
            queued = loop.get("pool_queued", 0)
            result["pool_peak"] = max(result["pool_peak"], queued)
            if queued and loop["pool_threads"] >= loop["pool_limit"]:
                pools.add(loop["loop"])
                if loop["loop"] in previous_pools:
                    report("pool", f"{loop['pool_threads']} / {loop['pool_limit']} +{queued}")
        previous_pools = pools
        current = {}
        for actor in probe["threads"] + probe["tasks"]:
            stack = actor["stack"]
            if not stack:
                continue
            key = (actor["actor"], tuple(stack))
            if actor["actor"] in delayed:
                delayed_stacks.add(key)
            count, start = previous.get(key, (0, sample["ref"]))
            current[key] = (count + 1, start)
            if count and count + 1 > best.get(key, {}).get("count", 0):
                best[key] = {"actor": actor["actor"], "stack": stack, "count": count + 1,
                             "refs": [start, sample["ref"]]}
        previous = current
        last, last_row = sample, row
    for key in sorted(best, key=lambda k: (k not in delayed_stacks, -best[k]["count"]))[:20]:
        item = best[key]
        if key in delayed_stacks and item["count"] >= 3 and "repeated_stack" not in reported:
            leads.append({"code": "repeated_stack", "subject": identity + " " + item["stack"][-1],
                          "refs": item["refs"]})
            reported.add("repeated_stack")
        result["persistent"].append(item)
    return result


def inspect_runtime(data: dict, leads: list[dict]) -> dict:
    groups = defaultdict(list)
    workers = set()
    transfers = []
    competitors = []
    sockets = []
    thread_previous = {}
    hot = {}
    for sample in data["samples"]:
        ref = sample["ref"]
        peers = {}
        external = sample["system"].get("external", [])
        if external:
            competitors.append({"ref": ref, "processes": external})
            if sample["system"]["cpu_pct"] >= 90 and any(p.get("cpu_pct", 0) >= 50 for p in external):
                leads.append({"code": "competition", "refs": [ref], "subject": "CPU"})
        current = set()
        for row in sample["processes"]:
            identity = row["identity"]
            if row["role"] == "worker":
                current.add(identity)
            if row.get("fd_limit") and (row.get("handles") or 0) >= 0.9 * row["fd_limit"]:
                leads.append({"code": "fd_pressure", "refs": [ref], "subject": identity})
            if row.get("probe"):
                points = groups[identity]
                if not points or points[-1][1]["probe"]["timestamp"] != row["probe"]["timestamp"]:
                    points.append((sample, row))
            for tid, cpu in row.get("thread_cpu_seconds", []):
                key = identity, tid
                previous = thread_previous.get(key)
                if previous and sample["monotonic"] > previous[0] and cpu > previous[1]:
                    pct = 100 * (cpu - previous[1]) / (sample["monotonic"] - previous[0])
                    if pct > hot.get(key, {}).get("cpu_pct", 0):
                        hot[key] = {"identity": identity, "tid": tid, "cpu_pct": round(pct, 2),
                                    "refs": [previous[2], ref]}
                thread_previous[key] = (sample["monotonic"], cpu, ref)
            for local, remote, state in row.get("local_links", []):
                peer = peers.get((remote, local))
                if peer:
                    sockets.append({"from": peer, "to": identity, "ports": [remote, local], "state": state, "ref": ref})
                peers[local, remote] = identity
        if current != workers:
            transfers.append({"previous": sorted(workers), "current": sorted(current), "ref": ref,
                              "timestamp": sample["timestamp"]})
            workers = current
    if data.get("manifest", {}).get("probe_requested"):
        targets = {row["identity"] for s in data["samples"] for row in s["processes"] if row["role"] != "worker_child"}
        if targets - groups.keys():
            data["gaps"]["probe_missing"] += len(targets - groups.keys())
    return {"runtime": [_analyze_target(points, leads) for points in groups.values()],
            "worker_changes": transfers[-40:], "local_sockets": sockets[-40:], "competitors": competitors[-4:],
            "hot_threads": sorted(hot.values(), key=lambda e: -e["cpu_pct"])[:10]}
