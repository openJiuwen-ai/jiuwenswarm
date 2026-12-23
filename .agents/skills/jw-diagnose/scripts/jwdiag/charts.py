# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Self-contained SVG views of measured trends, process relationships and request timings."""

from collections import defaultdict
from math import isfinite
from xml.sax.saxutils import escape

from jwdiag.render import clock


def _envelope(points: list[tuple]) -> list[tuple]:
    """Keep peaks and troughs when reducing long observations to screen resolution."""
    if len(points) <= 800:
        return points
    stride = (len(points) + 399) // 400
    reduced = [points[0]]
    for offset in range(0, len(points), stride):
        part = points[offset:offset + stride]
        reduced.extend(sorted((min(part, key=lambda p: p[1]), max(part, key=lambda p: p[1]))))
    return [*reduced, points[-1]]


def _series(data: dict, zh: bool) -> list[tuple]:
    samples = data["samples"]
    charts = []
    for key, label in (("cpu_pct", "主机 CPU" if zh else "Host CPU"),
                       ("memory_pct", "主机内存" if zh else "Host memory")):
        charts.append((label, "%", [(s["timestamp"], s["system"].get(key)) for s in samples]))
    disk = []
    workers = defaultdict(list)
    for sample in samples:
        for proc in sample["processes"]:
            if proc["role"] == "worker":
                workers[proc["identity"]].append((sample, proc))
    for first, second in zip(samples, samples[1:]):
        elapsed = second["monotonic"] - first["monotonic"]
        a, b = first["system"].get("disk") or {}, second["system"].get("disk") or {}
        keys = ("read_bytes", "write_bytes")
        if elapsed > 0 and all(k in a and k in b and b[k] >= a[k] for k in keys):
            disk.append((second["timestamp"], sum(b[k] - a[k] for k in keys) / elapsed / 1024**2))
    charts.append(("主机磁盘读写" if zh else "Host disk IO", "MiB/s", disk))
    for identity, rows in sorted(workers.items(), key=lambda pair: -len(pair[1]))[:4]:
        pid = identity.split("@")[0]
        cpu = []
        for (s1, p1), (s2, p2) in zip(rows, rows[1:]):
            elapsed = s2["monotonic"] - s1["monotonic"]
            delta = p2["cpu_seconds"] - p1["cpu_seconds"]
            if elapsed > 0 and delta >= 0:
                cpu.append((s2["timestamp"], delta * 100 / elapsed))
        charts.append((f"Worker {pid} CPU", "%", cpu))
        charts.append((f"Worker {pid} RSS", "MiB", [(s["timestamp"], p["rss"] / 1024**2) for s, p in rows]))
    queues = defaultdict(list)
    for event in data["events"]:
        if event["type"] != "supervisor.diagnostics" or event.get("timestamp") is None:
            continue
        worker = event.get("worker_instance") or event.get("worker_pid") or event.get("pid")
        if worker is None or "generation" not in event:
            continue
        for field in ("forward_queued", "send_pending", "receive_pending"):
            if field in event:
                queues[worker, event["generation"], field].append((event["timestamp"], event[field]))
    for (worker, generation, name), points in list(queues.items())[-6:]:
        charts.append((f"{name} · {str(worker)[:8]}@{generation}", "", points))
    return charts


def diagram(data: dict, report: dict, lang: str) -> str:
    """Use only structural fields from a scoped replay. No scripts or external resources."""
    zh = lang == "zh"
    parts = []

    def tr(en: str, cn: str) -> str:
        return cn if zh else en

    def text(x: int, y: int, value: str, size: int = 15, color: str = "#213955", weight: int = 400) -> None:
        safe = escape("".join(c for c in value if c.isprintable()))
        parts.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}">{safe}</text>')

    def section(y: int, title: str) -> int:
        parts.append(f'<path d="M32 {y}H1088" stroke="#cfdae3"/>')
        text(32, y + 33, title, 19, "#133757", 700)
        return y + 68

    title = tr("JiuwenSwarm · diagnostic evidence", "JiuwenSwarm · 诊断证据")
    parts.append('<rect width="1120" height="112" fill="#102e4c"/>')
    text(32, 44, title, 26, "#ffffff", 700)
    text(32, 81, "UTC   " + "   —   ".join(clock(t) for t in report["window"]), 15, "#c8e8f5")
    y = 142
    series = []
    for name, unit, raw in _series(data, zh):
        points = [(t, v) for t, v in raw if isinstance(v, (float, int)) and isfinite(v) and v >= 0]
        if points:
            series.append((name, unit, points))
    if series:
        y = section(y, tr("Observed resources · independent scales", "资源观测 · 各行独立刻度"))
        start = min(t for _, _, points in series for t, _ in points)
        stop = max(t for _, _, points in series for t, _ in points)
        text(300, y, clock(start), 13)
        text(700, y, clock(stop), 13)
        text(946, y, tr("Peak", "峰值"), 13)
        y += 28
        for name, unit, points in series:
            peak = max(v for t, v in points)
            text(32, y + 22, name[:30], 14, "#244963", 600)
            text(945, y + 22, f"{peak:,.2f} {unit}", 14)
            parts.append(f'<rect x="300" y="{y - 6}" width="620" height="44" rx="4" fill="#eaf3f6"/>')
            coords = []
            for t, v in _envelope(points):
                x = 300 + 620 * (t - start) / (stop - start) if stop > start else 610
                coords.append(f"{x:.1f},{y + 33 - 34 * v / (peak or 1):.1f}")
            if len(coords) == 1:
                x, top = coords[0].split(",")
                parts.append(f'<circle cx="{x}" cy="{top}" r="4" fill="#087c77"/>')
            else:
                parts.append(f'<polyline points="{" ".join(coords)}" fill="none" stroke="#087c77" stroke-width="2"/>')
            y += 61
    processes = report.get("processes", [])
    if processes:
        y = section(y, tr("Parent PID → observed process", "父进程 PID → 观测进程"))
        for proc in processes[:18]:
            text(32, y, f"PID {proc.get('ppid')}")
            text(190, y, "→", 19, "#087c77")
            text(270, y, f"{proc['role']}   {proc['identity']}", 15, "#143c59", 600)
            text(824, y, f"n = {proc['samples']}", 14)
            y += 30
    transport = report["transport"]
    if transport["links"]:
        y = section(y, tr("Observed protocol handoffs", "协议交接记录"))
        for link in transport["links"][:12]:
            text(32, y, f"{link['from']}   →   {link['to']}", 16)
            text(825, y, f"× {link['count']}", 15, "#087c77", 600)
            y += 30
    routes = [route for route in transport["routes"] if route["hops"]]
    if routes:
        selected = max(routes, key=lambda route: max(hop["ms"] for hop in route["hops"]))
        y = section(y, tr("Request with the longest measured hop", "含最长观测跳段的请求"))
        text(32, y, selected["request_id"][:90], 14)
        y += 38
        hops = selected["hops"]
        limit = max(hop["ms"] for hop in hops) or 1
        for hop in sorted(hops, key=lambda item: -item["ms"])[:12]:
            text(32, y, f"{hop['from'][:31]} → {hop['to'][:31]}", 14)
            width = 310 * max(0, hop["ms"]) / limit
            parts.append(f'<rect x="610" y="{y - 13}" width="{width:.2f}" height="14" rx="3" fill="#ce641a"/>')
            text(944, y, f"{hop['ms']:,.2f} ms", 14)
            y += 31
    for row in report.get("runtime", [])[:8]:
        if row["locks"]:
            y = section(y, tr("Waiter → lock → owner", "等待者 → 锁 → 持有者") + "   ·   " + row["identity"])
            for lock in row["locks"][:8]:
                text(32, y, f"{lock['waiter']}   →   {lock['lock']}   →   {lock['owner'] or '?'}"[:102])
                y += 30
    if y == 142:
        text(32, y, tr("No graphable samples in this selection.", "所选范围内没有可绘制的样本。"))
        y += 32
    text(32, y + 20, tr("Observed samples only. Check coverage and original references in the report.",
                        "仅显示已观测样本。覆盖范围和原始证据位置见报告。"), 14)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="{y + 50}" '
            f'viewBox="0 0 1120 {y + 50}" font-family="system-ui,sans-serif" role="img">'
            f'<title>{title}</title><rect width="100%" height="100%" fill="#ffffff"/>' + "".join(parts) + "</svg>")
