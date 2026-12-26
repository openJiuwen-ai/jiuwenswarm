# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extract structural evidence without copying message text, arguments or raw log lines."""

import hashlib
import json
import math
import re
from collections import Counter, deque
from datetime import datetime
from pathlib import Path

from agent_gateway.common.protocol_ids import is_valid_session_id
from jiuwenswarm.common import paths

from jwdiag.application import enrich_history, skill_profile
from jwdiag.team import signal
from jwdiag.host import log_files, log_sources, mapping, read_yaml


IDENTIFIERS = (
    "session_id", "request_id", "dispatch_id", "round_id", "tool_call_id", "task_id", "subagent_id",
    "member_name", "context_owner_id", "execution_session_id", "invocation_id",
    "attempt", "trace_id", "span_id", "parent_span_id", "connection_id", "worker_instance", "wire_id", "run_id", "query_id",
)
NUMBERS = (
    "pid", "sequence", "generation", "duration_ms", "worker_loop_beat_age", "event_loop_lag_seconds",
    "forward_queued", "forward_seconds", "last_rx_age", "receive_pending", "receive_pending_bytes",
    "send_pending", "send_pending_bytes", "priority_send_pending", "priority_send_pending_bytes",
    "worker_exit_code", "after_interactions", "tokens_used", "context_max", "input_tokens", "output_tokens",
    "last_tx_age", "send_seconds", "recv_seconds", "write_lock_seconds", "lock_wait_seconds", "ws_send_seconds",
    "backoff_ms", "owner_generation", "status_code", "sent", "filtered", "frame_count", "worker_pid",
    "total_tokens", "rss", "threads", "system_memory_available", "pending_messages", "pending_bytes",
)
FLAGS = ("requires_ack", "delivered", "delivered_to_gateway", "is_processing", "after_processing", "ok", "receive_credit_control")
TEXT_KEYS = ("method", "event", "code", "stage", "outcome", "status", "tool_name", "via", "error_type")
STAMP = re.compile(r"(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:\d\d)?)")
MARK = re.compile(r"\[(Front|Worker|Supervisor|Runtime|Gateway|Web|WebSocket|WebClient|WebHttpClient|IPC|Socket|HTTP|SSE|Client)\] ([\w.]+)")
PAIR = re.compile(r"\b(\w+)=([A-Za-z0-9_.:@-]+)")
FRAME = re.compile(r'File "([^"]+)", line (\d+)(?:, in ([\w.<>]+))?')
MAX_LINE = 1024 * 1024


def label(value: object) -> str | None:
    """Admit short technical labels only."""
    if isinstance(value, (int, str)) and re.fullmatch(r"[\w.:@+-]{1,160}", str(value)):
        if str(value) not in {"None", "null"}:
            return str(value)
    return None


def timestamp(value: object) -> float | None:
    try:
        if isinstance(value, str) and "-" in value:
            return datetime.fromisoformat(value.replace(",", ".")).timestamp()
        seconds = float(value)
        if math.isfinite(seconds) and 0 <= seconds < 253402300799000:
            return seconds / 1000 if seconds >= 1e11 else seconds
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return None


def fields(data: dict) -> dict:
    result = {}
    for key in IDENTIFIERS + TEXT_KEYS:
        value = label(data.get(key))
        if value:
            result[key] = value
    if data.get("reason") in ("duplicate_sequence", "wrong_generation", "route_replaced", "no_ipc",
                              "stale_generation", "ipc_detached", "no_pending_waiter", "invalid_payload",
                              "send_failed", "connection_changed", "delivery_generation_changed", "retired_stream",
                              "ipc_send_failed", "sender_returned_false", "unknown_wire", "generation_mismatch"):
        result["reason"] = data["reason"]
    for key in NUMBERS:
        val = data.get(key)
        if val is None:
            continue
        try:
            if type(val) is int or (isinstance(val, str) and re.fullmatch(r"-?\d{1,32}", val)):
                result[key] = int(val)
                continue
            num = float(val)
            if math.isfinite(num):
                result[key] = int(num) if num.is_integer() else num
        except (ValueError, TypeError, OverflowError):
            continue
    for key in FLAGS:
        val = str(data.get(key)).lower()
        if val in ("true", "false"):
            result[key] = val == "true"
    return result


def json_object(raw: str) -> dict:
    try:
        return mapping(json.loads(raw))
    except (ValueError, RecursionError):
        return {}


def frame_name(path: str, line: object, function: object) -> str:
    filename = label(re.split(r"[/\\]", path)[-1]) or "?"
    return f"{filename}:{label(line) or '?'}:{label(function) or '?'}"


def parse_log(text: str, source: str, ref: str) -> dict | None:
    """Keep provenance and allowlisted fields even for diagnostics wrapped by a logger."""
    data = json_object(text) if text.startswith("{") else {}
    message = data.get("message") if isinstance(data.get("message"), str) else text
    if "[Supervisor] dispatch_future_settled " in message:
        message = message.partition(" error=")[0]
    mark = MARK.search(message)
    match = STAMP.match(text.lstrip("["))
    clock = timestamp(data.get("timestamp", data.get("observed_at", data.get("time"))))
    if clock is None and match:
        clock = timestamp(match.group(1))
    item = {"source": source, "ref": ref, "timestamp": clock}
    if source in ("core", "core_run"):
        team = signal(message)
        if team:
            return {**item, **team}
    if "runtime diagnostics: " in message:
        data = json_object(message.partition("runtime diagnostics: ")[2])
    if "worker_loop_beat_age" in data or ("ipc" in data and "observed_at" in data):
        item.update(fields(data))
        item.update(fields(mapping(data.get("ipc"))))
        item.update(fields(mapping(data.get("gateway"))))
        forward = label(data.get("forward_request_id"))
        if forward:
            item["forward_request_id"] = forward
        item.update(fields(mapping(data.get("resources"))))
        item["timestamp"] = timestamp(data.get("observed_at")) or clock
        item["type"] = "supervisor.diagnostics"
        if "generation" in item:
            item["supervisor_generation"] = item["generation"]
        stall = mapping(data.get("worker_stall_context"))
        if stall:
            item["stall"] = fields(stall)
            if stall.get("operation") in ("request", "event_loop_callback", "unattributed_task", "runtime_load"):
                item["stall"]["operation"] = stall["operation"]
            for key in ("session_id", "request_id", "dispatch_id", "round_id"):
                if key in item["stall"]:
                    item[key] = item["stall"][key]
            stack = stall.get("stack")
            if isinstance(stack, list):
                item["stack"] = [frame_name(str(f.get("file")), f.get("line"), f.get("function"))
                                 for f in stack[:16] if isinstance(f, dict)]
        return item
    if mark:
        item["type"] = f"{mark.group(1).lower()}.{mark.group(2)[:64]}"
        for raw, name in (
            ("[Worker] dispatch cancelled:", "worker.dispatch_cancelled"),
            ("[Worker] dispatch failed:", "worker.dispatch_failed"),
            ("[Supervisor] Gateway forwarding timed out;", "supervisor.gateway_timeout"),
            ("[Supervisor] dropped worker wire; Gateway forward failed", "supervisor.gateway_failed"),
        ):
            if message.startswith(raw, mark.start()):
                item["type"] = name
                break
        values = dict(PAIR.findall(message))
        item.update(fields(values))
        if item["type"] == "supervisor.gateway_timeout" and "generation" in item:
            item["supervisor_generation"] = item.pop("generation")
        if item["type"] == "front.slow" and "slow Gateway send" in message:
            for key in ("lock_wait", "ws_send"):
                item.update(fields({key + "_seconds": values.get(key, "").removesuffix("s")}))
        if "{" in message:
            item.update(fields(json_object(message[message.index("{"):])))
    elif data:
        item["type"] = label(data.get("event_type")) or f"{source}.record"
    else:
        item["type"] = f"{source}.record"
    item.update(fields(data))
    severity = re.search(r"\b(ERROR|CRITICAL|WARNING|WORKER_CLOSED|TimeoutError|MemoryError)\b", text[:300])
    if severity:
        item["severity"] = severity.group()
    if source in {"core", "fault", "async", "agent_async", "worker", "legacy_worker", "legacy_worker_run", "supervisor"}:
        frame = FRAME.search(text)
        if frame:
            item.update(type="dump.frame", frame=frame_name(*frame.groups()))
        elif "ASYNCIO TASKS" in text or "pending=" in text or "waiters=" in text or "getters=" in text:
            item["type"] = "dump.waiters"
            for key, count in re.findall(r"\b(pending|total|waiters|getters|putters)=(\d{1,10})", text):
                item[key] = int(count)
        elif re.match(r"\s*[\w/\\:.-]+\.py:\d+ ", text):
            location, function = text.strip().split(" ", 1)
            path, line = location.rsplit(":", 1)
            item.update(type="dump.frame", frame=frame_name(path, line, function))
        elif "Timeout (" in text or "Fatal Python error" in text:
            item["type"] = "dump.fault"
    if item["type"].endswith(".record") and len(item) == 4:
        return None
    return item


class LogReader:
    """Tail each file by inode. A partial final record is retried after the next append."""

    def __init__(self) -> None:
        self.offsets: dict[tuple, int] = {}
        self.gaps: Counter = Counter()

    def poll(self, first: bool = False, worker_since: float | None = None) -> list[dict]:
        events = deque(maxlen=3000)
        current = {}
        roots = log_sources()
        mirrored = Counter()
        # Prefer component logs. Only suppress exact, timestamped copies in full.log.
        for bucket, path, stat in sorted(log_files(), key=lambda row: (
            row[1].name.startswith("full.log"), row[2].st_mtime,
        )):
            if worker_since is not None and (bucket != "worker" or stat.st_mtime < worker_since):
                continue
            source = "core" if bucket in {"core_worker", "legacy_core"} else bucket
            file_id = (bucket, stat.st_dev, stat.st_ino or path.name)
            pos = self.offsets.get(file_id, 0)
            if pos > stat.st_size:
                pos = 0
                self.gaps["log_truncated"] += 1
            end = stat.st_size
            budget = (512 if first else 256) * 1024
            current[file_id] = pos
            if end == pos:
                continue
            try:
                with path.open("rb") as stream:
                    if end - pos > budget:
                        self.gaps["log_tail_only"] += 1
                        stream.seek(end - budget)
                        stream.readline(budget)
                        current[file_id] = stream.tell()
                    else:
                        stream.seek(pos)
                    while stream.tell() < end:
                        start = stream.tell()
                        raw = stream.readline(end - start)
                        if not raw.endswith(b"\n") and not path.name.endswith(".txt"):
                            break
                        current[file_id] = stream.tell()
                        relative = path.relative_to(roots[bucket]) if path.is_relative_to(roots[bucket]) else path.name
                        ref = f"{bucket}/{relative}@{start}"
                        event = parse_log(raw.decode("utf-8", "replace").strip(), source, ref)
                        if event:
                            if event["timestamp"] is None:
                                event["file_modified"] = stat.st_mtime
                            elif bucket == "agent":
                                digest = hashlib.blake2s(raw, digest_size=16).digest()
                                if path.name.startswith("full.log"):
                                    if mirrored[digest]:
                                        mirrored[digest] -= 1
                                        continue
                                elif len(mirrored) < 10000:
                                    mirrored[digest] += 1
                            if len(events) == events.maxlen:
                                self.gaps["event_limit"] += 1
                            events.append(event)
            except OSError:
                self.gaps["log_unreadable"] += 1
        self.offsets = current
        return list(events)


def separate_forwarding(events: list[dict]) -> list[dict]:
    """A Supervisor can forward one request while the Worker stalls on another."""
    result = []
    for row in events:
        forward = row.get("forward_request_id")
        if row["type"] == "supervisor.diagnostics" and forward and forward != row.get("request_id"):
            current = {"type": "supervisor.forwarding", "request_id": forward}
            for key in ("source", "ref", "timestamp", "file_modified", "forward_seconds",
                        "lock_wait_seconds", "ws_send_seconds", "forward_queued"):
                if key in row:
                    current[key] = row[key]
            result.append(current)
            row = dict(row)
            for key in ("forward_request_id", "forward_seconds", "lock_wait_seconds", "ws_send_seconds"):
                row.pop(key, None)
        result.append(row)
    return result


def selection(events: list[dict], sid: str | None, request: str | None) -> list[dict]:
    """Use explicit request/dispatch links only. Preserve separate host context elsewhere."""
    if not sid and not request:
        return events
    matching = [e for e in events if not sid or e.get("session_id") == sid]
    requests = {e["request_id"] for e in matching if e.get("request_id")}
    if request:
        requests = {request} if not sid or request in requests else set()
    foreign = [e for e in events if sid and e.get("session_id") and e["session_id"] != sid]
    ambiguous = {e.get("request_id") for e in foreign}
    known = {e["dispatch_id"] for e in matching if e.get("request_id") in requests and e.get("dispatch_id")}
    safe_requests = requests - ambiguous
    known.update(e["dispatch_id"] for e in events
                 if e.get("dispatch_id") and e.get("request_id") in safe_requests)
    known.difference_update(e.get("dispatch_id") for e in foreign)
    result = []
    for event in events:
        if sid and event.get("session_id", sid) != sid:
            continue
        rid = event.get("request_id")
        if sid and event.get("session_id") == sid and (not request or request == rid):
            result.append(event)
        elif rid in safe_requests or (event.get("dispatch_id") in known and (not rid or rid in requests)):
            result.append(event)
    return result


def history_rows(data: dict, sid: str, line: int) -> list[dict]:
    kind = label(data.get("event_type")) or f"history.{label(data.get('role')) or 'record'}"
    item = fields(data)
    item.update(source="history", type=kind, session_id=sid, ref=f"history.jsonl#{line}",
                timestamp=timestamp(data.get("timestamp")))
    enrich_history(item, data)
    if kind in ("team.task", "team.message", "team.message.p2p", "team.message.broadcast"):
        inner = mapping(data.get("event"))
        name = label(inner.get("type") or data.get("type"))
        if name and name.startswith("team."):
            item["team_event"] = name
        for original, key in (("message_id", "message_id"), ("task_id", "task_id"), ("status", "status"),
                              ("from_member", "sender"), ("to_member", "recipient")):
            value = label(inner.get(original) or data.get(original))
            if value:
                item[key] = value
    if kind == "chat.tool_result":
        item["rendered"] = "rendered_result" in data
    if kind == "chat.tool_call":
        calls = data.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            calls = [data.get("tool_call") or data]
        results = []
        for raw in calls[:128]:
            call = mapping(raw)
            nested = mapping(call.get("function"))
            result = dict(item)
            call_id = call.get("id") if call is not data else None
            result["tool_call_id"] = label(call.get("tool_call_id") or call_id or item.get("tool_call_id"))
            result["tool_name"] = label(call.get("name") or nested.get("name") or call.get("tool_name"))
            results.append(result)
        return results
    return [item]


def read_session(sid: str) -> tuple[dict, list[dict], Counter]:
    if not is_valid_session_id(sid) or Path(sid).name != sid or sid in {".", ".."}:
        raise ValueError("session_id")
    profile = paths.get_profile_data_dir()
    agent = profile / "agent"
    folder = agent / "sessions" / sid
    if not folder.is_dir():
        folder = agent / "sessions_archived" / sid
    if not folder.is_dir() or folder.is_symlink() or not folder.resolve().is_relative_to(agent.resolve()):
        raise FileNotFoundError("session")
    gaps = Counter()
    summary = {"session_id": sid, "archived": folder.parent.name == "sessions_archived"}
    try:
        meta = folder / "metadata.json"
        if meta.stat().st_size > 2_000_000:
            raise ValueError("metadata")
        data = json_object(meta.read_text(encoding="utf-8"))
        if not data or data.get("session_id", sid) != sid:
            raise ValueError("metadata")
        for key in ("mode", "work_mode", "team_name", "session_team_dispatch_mode", "model"):
            if label(data.get(key)):
                summary[key] = data[key]
        model = mapping(data.get("model_selection"))
        summary["model_name"] = label(model.get("model_name"))
    except (ValueError, OSError):
        gaps["metadata_unavailable"] += 1
    state = paths.get_runtime_state_path(sid)
    status, runtime = read_yaml(state)
    summary["runtime_state"] = status
    summary["runtime_model"] = label(runtime.get("model_name") or runtime.get("model"))
    summary["skill_budget_files"] = sum(1 for _ in state.parent.glob(f"{state.stem}.*.skill-retrieval.json"))
    summary["skill_profile"] = skill_profile(state, sid, gaps)
    events = deque(maxlen=5000)
    counts = Counter()
    try:
        with (folder / "history.jsonl").open("rb") as stream:
            line = 0
            while True:
                raw = stream.readline(MAX_LINE)
                if not raw:
                    break
                line += 1
                if len(raw) == MAX_LINE and not raw.endswith(b"\n"):
                    while raw and not raw.endswith(b"\n"):
                        raw = stream.readline(MAX_LINE)
                    gaps["history_oversize"] += 1
                    continue
                record = json_object(raw.decode("utf-8", "replace"))
                if not record or record.get("session_id", sid) != sid:
                    gaps["invalid_history"] += 1
                    continue
                for row in history_rows(record, sid, line):
                    if row["type"] == "chat.tool_result" and isinstance(record.get("rendered_result"), str):
                        row["_rendered"] = hashlib.sha256(record["rendered_result"].encode("utf-8", "replace")).digest()
                    counts[row["type"]] += 1
                    if len(events) == events.maxlen:
                        gaps["history_limit"] += 1
                    events.append(row)
    except OSError:
        gaps["history_unavailable"] += 1
    summary["counts"] = dict(counts)
    return summary, list(events), gaps
