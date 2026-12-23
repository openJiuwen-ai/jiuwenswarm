# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Correlate Team mailbox and task signals without assuming a successful wakeup."""

import re
from collections import defaultdict

ID = r"[\w.@+-]{1,160}"
UUID = re.compile(r"[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12}")
HEADER = re.compile(
    r"^\d{4}-\d\d-\d\d[ T][\d:.,+-]+Z?\s*\|\s*team\s*\|\s*([^|]{0,160})\|\s*"
    r"(DEBUG|INFO|WARNING|ERROR)\s*\|\s*(.*)$"
)
CORE_HEADER = re.compile(
    r"^\d{4}-\d\d-\d\d[ T][\d:.,+-]+Z?\s*\|\s*"
    r"(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s*\|\s*team\s*\|\s*([^|]{0,160})\|\s*(.*)$"
)
SIGNALS = (
    ("message_published", rf"(?:Message|Broadcast) event published: (?P<message_id>{ID})"),
    ("message_publish_failed", rf"Failed to publish (?:message|broadcast) event for (?P<message_id>{ID}):.*"),
    ("message_deferred", rf"\[(?P<recipient>{ID})\] deferring mailbox message (?P<message_id>{ID}) "
                         "until pending interrupt is resolved"),
    ("delivery_attempt", rf"\[(?P<recipient>{ID})\] message from=(?P<sender>{ID}), id=(?P<message_id>{ID})"),
    ("message_read", rf"Message (?P<message_id>{ID}) marked as read by (?P<recipient>{ID})"),
    ("task_completed", rf"Task (?P<task_id>{ID}) (?:verified \(passed\) and )?completed"),
    ("task_published", rf"Published: Task (?:completed|verified) event for (?P<task_id>{ID})"),
    ("task_publish_failed", rf"Failed to publish Task (?:completed|verified) event for (?P<task_id>{ID}):.*"),
    ("board_nudge", rf"task trigger detected, nudging idle agent: member_name=(?P<recipient>{ID})"),
    ("scheduled_board", rf"\[(?P<recipient>{ID})\] scheduled dispatch: board event [\w.:-]+ observed, no nudge"),
    ("member_woken", rf"Woke member (?P<recipient>{ID}) for a message from (?P<sender>{ID})"),
)


def signal(text: str) -> dict:
    text = text.strip()
    header = CORE_HEADER.fullmatch(text)
    session = None
    if header:
        level, correlation, body = header.groups()
        correlation_keys = dict(part.split("=", 1) for part in correlation.split() if "=" in part)
        session = correlation_keys.get("session_id")
        trace = correlation_keys.get("trace_id", "")
    else:
        header = HEADER.fullmatch(text)
        if not header:
            return {}
        trace, level, body = header.groups()
    for name, pattern in SIGNALS:
        match = re.fullmatch(pattern, body)
        if match:
            item = {"type": "team." + name, **match.groupdict()}
            if level in ("ERROR", "CRITICAL"):
                item["severity"] = level
            if session and re.fullmatch(ID, session):
                item["session_id"] = session
            if re.fullmatch("[0-9a-fA-F]{32}", trace.strip()) and int(trace.strip(), 16):
                item["trace_id"] = trace.strip().lower()
            return item
    return {}


def _identity(row: dict) -> tuple[str, str] | None:
    for key in ("message_id", "task_id"):
        if row.get(key):
            return key, row[key]
    return None


def link_team(events: list[dict], session: dict) -> None:
    """Bind ID-only Core logs through UUIDs, or trace-only signals through a session span."""
    sid = session.get("session_id")
    if not sid:
        return
    links = defaultdict(set)
    for table, rows in session.get("team", {}).items():
        if table.startswith(("team_message_", "team_task_")) and not table.startswith("team_task_dependency_"):
            for row in rows:
                key = _identity(row)
                if key:
                    links[key] = set()
    for row in events:
        if row.get("session_id") != sid:
            continue
        key = None
        if row.get("source") == "history" and row["type"].startswith("team."):
            key = _identity(row)
        elif row.get("source") == "trajectory" and row.get("trace_id"):
            key = ("trace_id", row["trace_id"])
        if key:
            links[key].add(row.get("request_id"))
    for row in events:
        if row.get("source") not in ("core", "core_run") or not row["type"].startswith("team."):
            continue
        key = _identity(row)
        by_trace = ("trace_id", row.get("trace_id"))
        if not key or not UUID.fullmatch(key[1]):
            key = by_trace
        if key not in links or row.get("session_id", sid) != sid:
            continue
        row["session_id"] = sid
        row["linked_by"] = key[0]
        candidates = links[key] | links.get(by_trace, set())
        if len(candidates) == 1 and None not in candidates:
            row["request_id"] = next(iter(candidates))


def paths(events: list[dict], tables: dict) -> dict:
    """Keep current mailbox receipts separate from the ordered log and history facts."""
    stored = {}
    for name, rows in tables.items():
        if name.startswith("team_message_"):
            for row in rows:
                stored[row.get("message_id")] = row
    flows = {}
    wakes = []
    for row in events:
        if not row["type"].startswith("team.") or row.get("source") not in ("core", "core_run", "history"):
            continue
        key = _identity(row)
        step = {"stage": row.get("team_event") or row["type"], "ref": row["ref"]}
        for name in ("recipient", "sender", "status", "linked_by"):
            if row.get(name):
                step[name] = row[name]
        if not key:
            if row.get("linked_by") == "trace_id":
                wakes.append(step)
            continue
        path = flows.setdefault(key, {key[0]: key[1], "steps": []})
        path["steps"].append(step)
        if key[0] == "message_id" and key[1] in stored:
            entry = stored[key[1]]
            path["stored"] = True
            if entry.get("broadcast") == 0 and entry.get("is_read") in (0, 1):
                path["read"] = bool(entry["is_read"])
            if entry.get("broadcast") == 1:
                path["broadcast"] = True
                path["handled"] = entry.get("handled", {})
    result = list(flows.values())[-100:]
    for path in result:
        path["steps"] = path["steps"][-24:]
    return {"paths": result, "wake_signals": wakes[-32:]}
