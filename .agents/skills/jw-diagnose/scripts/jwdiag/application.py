# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded projections of session configuration, execution windows and team state."""

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from jwdiag.host import mapping
from jwdiag.team import paths as team_paths

PARTS = ("system_prompt", "tools", "skills", "messages", "memory")
OWNER = ("session_id", "request_id", "subagent_id", "member_name", "context_owner_id", "execution_session_id")
PROFILE_FIELDS = ("candidate_budget_tokens", "estimated_candidate_tokens", "searchable_count", "context_window_tokens")


def _counts(source: dict, names: tuple[str, ...]) -> dict:
    return {key: source[key] for key in names if type(source.get(key)) is int and 0 <= source[key] < 2**63}


def skill_profile(state: Path, sid: str, gaps: Counter) -> dict:
    """Check the exact session file using the producer's canonical checksum, without loading the toolkit."""
    digest = hashlib.sha256(sid.encode()).hexdigest()[:16]
    path = state.with_name(f"{state.stem}.{digest}.skill-retrieval.json")
    if not path.exists():
        return {}
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024**2:
            raise ValueError("file")
        raw = mapping(json.loads(path.read_bytes()))
        if raw.get("schema_version") != 2 or raw.get("session_id") != sid or type(raw.get("enabled")) is not bool:
            raise ValueError("schema")
        signature = raw.pop("profile_checksum", None)
        body = json.dumps(raw, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if signature != hashlib.sha256(body.encode()).hexdigest():
            raise ValueError("checksum")
        profile = {"enabled": raw["enabled"], "ref": path.name}
        if not raw["enabled"]:
            return profile
        snapshot = mapping(raw.get("prompt_snapshot"))
        profile.update(_counts(raw, PROFILE_FIELDS))
        profile.update(_counts(snapshot, ("total_count", "omitted_branch_count")))
        if snapshot.get("mode") in ("small", "large-flat", "indexed", "indexed-stale"):
            profile["mode"] = snapshot["mode"]
        if snapshot.get("index_state") in ("missing", "fresh", "stale"):
            profile["index_state"] = snapshot["index_state"]
        if isinstance(snapshot.get("entries"), list):
            profile["entry_count"] = len(snapshot["entries"])
        return profile
    except (OSError, ValueError, RecursionError):
        gaps["skill_profile_invalid"] += 1
        return {}


def enrich_history(item: dict, raw: dict) -> None:
    """Retain category counts, never prompt fragments, arguments or model responses."""
    if item["type"] == "context.usage":
        window = _counts(mapping(raw.get("context_window")), ("limit_tokens", "input_tokens"))
        if "limit_tokens" in window:
            item["context_max"] = window["limit_tokens"]
        if "input_tokens" in window:
            item["tokens_used"] = window["input_tokens"]
        parts = mapping(raw.get("parts"))
        item["parts"] = {}
        for name in PARTS:
            part = _counts(mapping(parts.get(name)), ("tokens", "order"))
            if part:
                item["parts"][name] = part
        if raw.get("phase") in ("pre_call", "post_call"):
            item["phase"] = raw["phase"]
    elif item["type"] == "chat.usage_summary":
        item.update(_counts(mapping(raw.get("usage")), ("input_tokens", "output_tokens", "total_tokens")))
    elif item["type"] in ("context.compact_boundary", "context.compact_summary", "context.rewind_summary"):
        item.update(_counts(mapping(raw.get("compact_metadata")), ("summarized_messages", "turn_index")))


def _team(tables: dict) -> dict:
    result = {}
    for table, rows in tables.items():
        if table.startswith("team_task_dependency_"):
            result["unresolved"] = [
                {"task": row["task_id"], "requires": row["depends_on_task_id"]} for row in rows
                if row.get("resolved") == 0 and row.get("task_id") and row.get("depends_on_task_id")
            ]
        elif table.startswith("team_task_"):
            result["task_states"] = dict(Counter(row.get("status") or "?" for row in rows))
        elif table.startswith("team_message_"):
            result["unread_direct"] = sum(row.get("broadcast") == 0 and row.get("is_read") == 0 for row in rows)
            broadcasts = [r for r in rows if r.get("broadcast") == 1 and type(r.get("timestamp")) is int]
            cursors = tables.get("message_read_status_" + table.removeprefix("team_message_"), [])
            result["broadcasts_after_cursor"] = {
                cursor["member_name"]: sum(r["timestamp"] > cursor["read_at"]
                                           and r.get("from_member_name") != cursor["member_name"] for r in broadcasts)
                for cursor in cursors if cursor.get("member_name") and type(cursor.get("read_at")) is int
            }
    return result


def execution(events: list[dict], session: dict) -> dict:
    """Group facts by execution owner. Do not compare sibling context windows."""
    owners = defaultdict(list)
    for event in events:
        if event.get("source") == "history":
            owners[tuple(event.get(key) for key in OWNER)].append(event)
    result = {"turns": [], "owner_count": len(owners)}
    calls = []
    for event in events:
        if event.get("source") == "trajectory" and "model_input" in event:
            call = dict(event["model_input"], ref=event["ref"], request_id=event.get("request_id"))
            calls.append(call)
    if calls:
        result["model_calls"] = calls[-100:]
    handoffs = team_paths(events, session.get("team", {}))
    if handoffs["paths"] or handoffs["wake_signals"]:
        result["team_handoffs"] = handoffs
    if session.get("team"):
        result["team_snapshot"] = _team(session["team"])
    for identity, rows in list(owners.items())[-100:]:
        turn = {k: v for k, v in zip(OWNER, identity) if v is not None}
        turn["refs"] = [rows[0]["ref"], rows[-1]["ref"]]
        turn["outcomes"] = [e["type"] for e in rows if e["type"] in (
            "chat.final", "chat.error", "chat.ask_user", "chat.interrupt",
        )][-8:]
        turn["tool_calls"] = dict(Counter(e.get("tool_name") or "?" for e in rows if e["type"] == "chat.tool_call"))
        turn["usage"] = [{k: e[k] for k in ("ref", "input_tokens", "output_tokens", "total_tokens") if k in e}
                         for e in rows if e["type"] == "chat.usage_summary"][-5:]
        windows = []
        compactions = []
        pending = None
        for row in rows:
            if row["type"] == "context.compact_boundary":
                pending = {"ref": row["ref"], "summarized_messages": row.get("summarized_messages")}
                if windows and turn.get("request_id"):
                    pending["before"] = windows[-1]
                compactions.append(pending)
                windows = []
            elif row["type"] == "context.usage":
                point = {k: row[k] for k in ("tokens_used", "context_max", "parts", "ref", "phase") if k in row}
                if point.get("context_max") and point.get("tokens_used") is not None:
                    point["usage_pct"] = round(point["tokens_used"] * 100 / point["context_max"], 2)
                if pending and turn.get("request_id"):
                    pending["after"] = point
                    pending = None
                windows.append(point)
                turn["latest_context"] = point
        turn["compactions"] = compactions[-5:]
        result["turns"].append(turn)
    return result
