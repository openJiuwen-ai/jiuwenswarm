# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local collections with a fixed-size rotating journal and offline replay."""

import json
import re
import time
import uuid
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

import psutil

from jwdiag.coverage import Coverage
from jwdiag.causality import ambiguous_links
from jwdiag.evidence import LogReader, read_session, selection, separate_forwarding
from jwdiag.host import capabilities, competition, discover, external_load, sample, space
from jwdiag.incident import Incident, triggers
from jwdiag.readiness import enrich, log_bounds
from jwdiag.team import link_team
from jwdiag.transport import correlate
from jwdiag.stores import runtime_spans, session_spans, team_state


def run_folder(root: Path, run: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", run):
        raise ValueError("diagnosis_id")
    path = root / run
    if not path.is_dir() or path.is_symlink():
        raise FileNotFoundError("diagnosis_id")
    return path


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def write_new(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8") as f:
        f.write(text)


class Journal:
    """Retain recent complete records. Never rotate application files."""

    def __init__(self, directory: Path, limit: int) -> None:
        self.path = directory / "samples.jsonl"
        self.previous = directory / "previous.jsonl"
        self.limit = limit // 2
        self.rolls = 0
        self.dropped = 0
        self.size = 0

    def append(self, entry: dict) -> None:
        line = (encode(entry) + "\n").encode("utf-8")
        if len(line) > self.limit:
            self.dropped += 1
            return
        if self.size + len(line) > self.limit:
            self.path.replace(self.previous)
            self.size = 0
            self.rolls += 1
        with self.path.open("ab") as stream:
            stream.write(line)
        self.size += len(line)


def in_window(event: dict, since: float, until: float) -> bool:
    stamp = event.get("timestamp")
    if stamp is None and event.get("file_modified", since) < since:
        return False
    return stamp is None or since <= stamp <= until


def business(sid: str, gaps: Counter) -> tuple[dict, list[dict]]:
    summary, rows, missing = read_session(sid)
    gaps.update(missing)
    rows.extend(session_spans(sid, gaps, rows))
    for row in rows:
        row.pop("_rendered", None)
    if summary.get("team_name"):
        summary["team"] = team_state(sid, summary["team_name"], gaps)
    return summary, rows


def live(sid: str | None, since: float, until: float) -> dict:
    reader = LogReader()
    summary, rows = business(sid, reader.gaps) if sid else ({}, [])
    rows.extend(reader.poll(first=True))
    if not sid:
        rows.extend(runtime_spans(reader.gaps, since))
    caps = capabilities()
    caps["log_bounds"] = log_bounds()
    return {"session": summary, "events": rows, "samples": [], "gaps": reader.gaps,
            "capabilities": caps, "since": since, "until": until}


def collect(
    root: Path, duration: float, interval: float, budget: int,
    sid: str | None, scenario: str, lookback: float,
    probe_dir: Path | None = None, window: float = 10, storage: int = 1024,
) -> str:
    """Write a new private run only. A zero duration takes a single external sample."""
    started = time.time()
    since = started - lookback
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:10]
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (space(root) or 0) < 32 * 1024**2:
        raise OSError("space")
    used = sum(
        path.stat().st_size for folder in root.iterdir() if not folder.is_symlink() and folder.is_dir()
        for path in folder.iterdir() if not path.is_symlink() and path.is_file()
    )
    if used + (budget + 4) * 1024**2 > storage * 1024**2:
        raise OSError("storage")
    directory = root / run
    directory.mkdir(mode=0o700)
    manifest = {"schema": 1, "diagnosis_id": run, "scenario": scenario, "started": started,
                "since": since, "session_id": sid, "interval": interval, "budget_mib": budget, "trigger_window": window,
                "probe_requested": bool(probe_dir)}
    write_new(directory / "manifest.json", encode(manifest))
    caps = capabilities()
    write_new(directory / "capabilities.json", encode(caps))
    reader = LogReader()
    reserve = min(budget * 1024**2 // 3, 4 * 1024**2) if duration else 0
    journal = Journal(directory, budget * 1024**2 - reserve)
    incident = Incident(directory, reserve, window)
    coverage = Coverage(interval, duration)
    previous = {}
    next_discovery = 0
    next_full_scan = 0
    excluded = set()
    identities = []
    burst_until = 0
    outsiders = []
    last_detail = 0
    observer = psutil.Process()
    peak_rss = 0
    start_cpu = sum(observer.cpu_times()[:2])
    begin = time.monotonic()
    psutil.cpu_times_percent()
    psutil.cpu_percent(percpu=True)
    time.sleep(0.1)
    first = True
    next_detail = deadline = time.monotonic()
    deadline += duration
    try:
        while True:
            now = time.monotonic()
            detailed = now >= next_detail
            if detailed:
                next_detail = now + 15
            if now >= next_discovery:
                if now >= next_full_scan or not identities:
                    # Take the inventory first so a racing arrival remains eligible at the next refresh.
                    previous_pids = set(psutil.pids())
                    identities = discover()
                    excluded = previous_pids - {p["pid"] for p in identities}
                    next_full_scan = now + 15
                else:
                    excluded.intersection_update(psutil.pids())
                    identities = discover(excluded)
                next_discovery = now + (5 if identities else 2)
            current = sample(detailed, identities)
            if current["not_sampled"] or len(current["processes"]) < len(previous.get("processes", [])):
                next_discovery = next_full_scan = 0
            enrich(current["processes"], probe_dir)
            if detailed:
                candidates = external_load({p["pid"] for p in current["processes"]})
                current["system"]["external"] = competition(outsiders, candidates, now - last_detail)
                outsiders, last_detail = candidates, now
            if current["not_sampled"]:
                reader.gaps["process_unavailable"] += current["not_sampled"]
            events = [event for event in reader.poll(first=first) if in_window(event, since, time.time() + 1)]
            reasons = triggers(previous, current, events)
            if reasons:
                current["triggers"] = reasons
                if now > burst_until + window:
                    burst_until = now + window
                    if not detailed and next_detail - now < 12:
                        next_detail = now
            if duration:
                coverage.record(current)
                incident.record(current, events, reasons)
            previous = current
            journal.append({"sample": current})
            for event in events:
                journal.append({"event": event})
            peak_rss = max(peak_rss, observer.memory_info().rss)
            first = False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if (space(root) or 0) < 32 * 1024**2:
                reader.gaps["space_limit"] += 1
                break
            cadence = min(interval, 0.5) if now < burst_until else interval
            if not next_discovery:
                cadence = min(cadence, 0.5)
            time.sleep(min(remaining, max(0.1, cadence - (time.monotonic() - now))))
    except KeyboardInterrupt:
        reader.gaps["interrupted"] += 1
    if sid:
        try:
            summary, events = business(sid, reader.gaps)
            write_new(directory / "session.json", encode(summary))
            for event in events:
                if in_window(event, since, time.time() + 1):
                    journal.append({"event": event})
        except FileNotFoundError:
            reader.gaps["session_unavailable"] += 1
    else:
        for event in runtime_spans(reader.gaps, since):
            journal.append({"event": event})
    if journal.rolls > 1:
        reader.gaps["segments_evicted"] += journal.rolls - 1
    if journal.dropped:
        reader.gaps["records_dropped"] += journal.dropped
    elapsed = time.monotonic() - begin
    cost = {"seconds": round(elapsed, 3), "rss_peak": peak_rss,
            "cpu_pct_one_core": round(100 * (sum(observer.cpu_times()[:2]) - start_cpu) / elapsed, 3)}
    write_new(directory / "end.json", encode({
        "ended": time.time(), "gaps": reader.gaps, "incident": incident.meta, "observer": cost,
        "log_bounds": log_bounds(), "coverage": coverage.summary() if duration else None,
    }))
    return run


def read_object(path: Path) -> dict:
    if path.is_symlink() or path.stat().st_size > 2_000_000:
        raise ValueError("input")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("input")
    return data


def replay(root: Path, run: str, incident: bool = False) -> dict:
    directory = run_folder(root, run)
    info = read_object(directory / "manifest.json")
    if info.get("schema") != 1 or info.get("diagnosis_id") != run:
        raise ValueError("manifest")
    caps = read_object(directory / "capabilities.json")
    summary = read_object(directory / "session.json") if (directory / "session.json").exists() else {}
    end = read_object(directory / "end.json") if (directory / "end.json").exists() else {}
    gaps = Counter(end.get("gaps", {}))
    if not end:
        gaps["incomplete"] += 1
    samples = deque(maxlen=12000)
    events = deque(maxlen=10000)
    if incident and not (directory / "incident.jsonl").is_file():
        raise ValueError("incident")
    for filename in (("incident.jsonl",) if incident else ("previous.jsonl", "samples.jsonl")):
        path = directory / filename
        if not path.exists() or path.is_symlink():
            continue
        with path.open(encoding="utf-8") as stream:
            for number, raw in enumerate(stream, 1):
                try:
                    row = json.loads(raw)
                    if "sample" in row:
                        item = row["sample"]
                        item["ref"] = f"{filename}#{number}"
                        if len(samples) == samples.maxlen:
                            gaps["sample_limit"] += 1
                        samples.append(item)
                    elif "event" in row:
                        if len(events) == events.maxlen:
                            gaps["event_limit"] += 1
                        events.append(row["event"])
                except ValueError:
                    gaps["incomplete_line"] += 1
    if incident and samples:
        # A polled record may predate the first sample or arrive during the last poll.
        stamps = [e["timestamp"] for e in events if e.get("timestamp") is not None]
        info["since"] = max(info["since"], min([samples[0]["timestamp"], *stamps]))
        end["ended"] = min(end.get("ended", time.time()), max([samples[-1]["timestamp"], *stamps]))
    caps["log_bounds"] = end.get("log_bounds", {})
    coverage = None if incident else end.get("coverage")
    if coverage:
        coverage["retained_samples"] = len(samples)
        coverage["retained_since"] = samples[0]["timestamp"] if samples else None
    return {"manifest": info, "capabilities": caps, "session": summary, "samples": list(samples),
            "coverage": coverage,
            "incident": end.get("incident"), "observer": end.get("observer"),
            "events": list(events), "gaps": gaps, "since": info["since"], "until": end.get("ended", time.time())}


def scope(data: dict, sid: str | None, request: str | None, since: float, until: float) -> None:
    """Filter before computing deltas. Unknown clocks remain explicitly unordered."""
    manifest = data.get("manifest", {})
    recorded = manifest.get("session_id")
    if sid and recorded and sid != recorded:
        raise ValueError("session_id")
    sid = sid or recorded
    start, stop = max(since, data["since"]), min(until, data["until"])
    if start > stop:
        raise ValueError("window")
    if request or sid != recorded or start > data["since"] or stop < data["until"]:
        data.pop("coverage", None)
    # An earlier attempt or another session can make a sparse ID ambiguous even outside this window.
    retained = separate_forwarding(data["events"])
    correlate(retained)
    link_team(retained, data.get("session", {}))
    data["ambiguous_links"] = ambiguous_links(retained)
    selected = selection(retained, sid, request)
    events = [e for e in selected if in_window(e, start, stop)]
    refs = {e["ref"] for e in events if e.get("source") == "history"}
    for event in events:
        if event.get("model_input"):
            model = event["model_input"]
            model["matches"] = [m for m in model["matches"] if m["ref"] in refs]
    events.sort(key=lambda e: (e["timestamp"] is None, e["timestamp"] or 0))
    if not events and (sid or request):
        data["gaps"]["no_correlated_events"] += 1
    untimed = sum(e["timestamp"] is None for e in events)
    if untimed:
        data["gaps"]["unknown_time"] += untimed
    if start == 0:
        start = next((event["timestamp"] for event in events if event["timestamp"] is not None), None)
    data.update(events=events, samples=[s for s in data["samples"] if in_window(s, start, stop)],
                since=start, until=stop, session_id=sid, request_id=request)
