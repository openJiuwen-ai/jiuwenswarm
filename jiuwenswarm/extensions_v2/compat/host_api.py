"""dev-stable 宿主能力兼容适配层。

覆盖 V2 依赖的会话、历史、消息与统计辅助能力；在宿主能力尚未对齐前提供
可导入、可降级的最小实现，避免扩展基础设施导入失败。
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import time
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jiuwenswarm.extensions_v2.compat.gateway_api import is_valid_session_id

logger = logging.getLogger(__name__)

SESSION_MODEL_INFO_KEY = "session_model_info"
SESSION_USAGE_INFO_KEY = "session_usage_info"
MAX_SESSION_MESSAGE_BYTES = 1024 * 1024

_MAX_SESSION_MESSAGES = 4096
_NON_MESSAGES = frozenset({
    "context.usage", "chat.usage_summary", "chat.usage_metadata", "chat.llm_usage",
    "chat.reasoning", "chat.notice", "system.notice",
    "context.compact_boundary", "context.compact_summary", "context.rewind_summary",
    "chat.subagent_activity", "chat.ptc_activity", "chat.subtask_update", "chat.error",
    "context.compression_state",
})


class SessionHistoryError(RuntimeError):
    """Stable capability failure without underlying file contents or paths."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class SessionMessagingError(RuntimeError):
    """Session messaging capability failure."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code


def require_session_id(session_id: object) -> str:
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        raise SessionHistoryError("INVALID_SESSION")
    return session_id


def sanitize_model_info(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise TypeError("session.model requires a model-info mapping")
    return dict(value)


def capture_runtime_model_info(model: object) -> dict[str, object] | None:
    """Snapshot the already-bound primary model without creating a client."""
    name = model if isinstance(model, str) else getattr(getattr(model, "model_config", None), "model_name", None)
    if not isinstance(name, str) or not name.strip():
        return None
    return {
        "selection": None,
        "model_name": name.strip(),
        "provider": None,
        "source": "runtime",
        "activated": True,
    }


def get_session_model_info(session_id: str) -> dict[str, object] | None:
    """Read the saved model name, if the current session has persisted one."""
    if not is_valid_session_id(session_id):
        raise ValueError("invalid session_id")
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        metadata = get_session_metadata(session_id, enable_writeback=False)
    except Exception:
        return None
    model_name = metadata.get("model") if isinstance(metadata, Mapping) else None
    if not isinstance(model_name, str) or not model_name.strip():
        return None
    return {
        "selection": None,
        "model_name": model_name.strip(),
        "provider": None,
        "source": "session",
        "activated": None,
    }


def _number(value: object, field: str) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"invalid usage {field}")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"invalid usage {field}")
    return value


def _normalize_context_usage(session_id: str, raw: object, *, team_leader: bool = False) -> dict | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("context_window"), Mapping):
        return None
    if raw.get("session_id") != session_id or raw.get("depth", 0) != 0:
        return None
    if raw.get("parent_invocation_id"):
        return None
    if team_leader:
        role = raw.get("role")
        if not isinstance(role, str) or role.strip().lower() != "leader":
            return None
        if raw.get("subagent_id") or raw.get("mode") == "subagent" or raw.get("delegation_id"):
            return None
    elif raw.get("member_name") or raw.get("team_id"):
        return None
    window = raw["context_window"]
    for key in ("limit_tokens", "input_tokens", "local_estimated_input_tokens", "occupancy_rate"):
        _number(window.get(key), key)
    parts = raw.get("parts")
    if parts is not None and not isinstance(parts, Mapping):
        return None
    for part in (parts or {}).values():
        if isinstance(part, Mapping):
            _number(part.get("tokens"), "parts.tokens")
    return {
        "request_id": raw.get("request_id"),
        "phase": raw.get("phase"),
        "timestamp": raw.get("timestamp"),
        "sequence": raw.get("sequence"),
        "context_window": copy.deepcopy(dict(window)),
        "measurement": copy.deepcopy(raw.get("measurement")),
        "parts": copy.deepcopy(dict(parts or {})),
    }


def _normalize_turn_usage(raw: object) -> dict | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("usage"), Mapping):
        return None
    usage = raw["usage"]
    values = {}
    for key in ("input_tokens", "output_tokens", "total_tokens", "cache_tokens"):
        values[key] = _number(usage.get(key), key)
    if all(value is None for value in values.values()):
        return None
    return {
        "request_id": raw.get("request_id"),
        "timestamp": raw.get("timestamp"),
        "source": "provider_usage",
        **values,
    }


def build_usage_snapshot(
    session_id: str,
    *,
    context_usage: dict | None = None,
    turn_usage: dict | None = None,
    source: str = "host",
    team_leader: bool = False,
) -> dict | None:
    if not is_valid_session_id(session_id):
        raise ValueError("invalid session_id")
    try:
        context = _normalize_context_usage(session_id, context_usage, team_leader=team_leader)
    except (TypeError, ValueError):
        context = None
    try:
        turn = _normalize_turn_usage(turn_usage)
    except (TypeError, ValueError):
        turn = None
    if context is None and turn is None:
        return None
    return {
        "schema_version": "session-usage.v1",
        "session_id": session_id,
        "source": source,
        "context": context,
        "turn": turn,
    }


def _copy_usage_value(value):
    if isinstance(value, Mapping):
        return {key: _copy_usage_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_copy_usage_value(item) for item in value]
    return copy.deepcopy(value)


def select_usage_breakdown(snapshot: object, breakdown: bool) -> dict | None:
    if not isinstance(breakdown, bool):
        raise TypeError("session.usage breakdown must be a bool")
    if not isinstance(snapshot, Mapping):
        return None
    result = _copy_usage_value(snapshot)
    context = result.get("context")
    if not breakdown and isinstance(context, Mapping):
        context.pop("parts", None)
    return result


def _history_records(session_id: str) -> list[dict[str, Any]]:
    from jiuwenswarm.server.runtime.session.session_history import read_session_history_records

    return read_session_history_records(session_id)


def _has_history(session_id: str) -> bool:
    from jiuwenswarm.server.runtime.session.session_history import history_exists

    return history_exists(session_id)


def _is_team_record(record: Mapping[str, Any]) -> bool:
    return bool(record.get("member_name") or record.get("team_id"))


def _count_session_turns(records: list[dict[str, Any]]) -> int:
    keys: set[tuple[str, str]] = set()
    legacy_inputs = 0
    for record in records:
        if record.get("role") not in ("user", "human"):
            continue
        if record.get("subagent_id") or record.get("extension_message_id"):
            continue
        if record.get("feedback_only"):
            continue
        if record.get("is_compact_summary") or record.get("mode") == "subagent":
            continue
        if record.get("channel_id") in ("cron", "heartbeat") or record.get("source"):
            continue
        metadata = record.get("metadata")
        automation = metadata.get("automation") if isinstance(metadata, dict) else None
        if isinstance(automation, dict) and automation.get("kind") == "heartbeat":
            continue
        request_id = record.get("request_id")
        record_id = record.get("id")
        if isinstance(request_id, str) and request_id.strip():
            keys.add(("request", request_id))
        elif isinstance(record_id, str) and record_id:
            keys.add(("record", record_id))
        else:
            legacy_inputs += 1
    return len(keys) + legacy_inputs


def read_session_turns(session_id: str) -> int | None:
    if not is_valid_session_id(session_id):
        raise ValueError("invalid session_id")
    try:
        if not _has_history(session_id):
            return None
        return _count_session_turns(_history_records(session_id))
    except (OSError, ValueError):
        return None


def read_session_usage(session_id: str, breakdown: bool = False) -> dict | None:
    if not isinstance(breakdown, bool):
        raise TypeError("session.usage breakdown must be a bool")
    if not is_valid_session_id(session_id):
        raise ValueError("invalid session_id")
    try:
        if not _has_history(session_id):
            return None
        records = _history_records(session_id)
    except (OSError, ValueError):
        return None
    context = None
    turn = None
    for record in reversed(records):
        if record.get("subagent_id") or record.get("mode") == "subagent":
            continue
        if record.get("session_id") not in (None, "", session_id) or record.get("depth", 0) != 0:
            continue
        if record.get("parent_invocation_id"):
            continue
        event_type = record.get("event_type")
        if context is None and event_type == "context.usage":
            try:
                context = _normalize_context_usage(session_id, record)
            except (TypeError, ValueError):
                context = None
        if (
            turn is None
            and event_type == "chat.usage_summary"
            and not _is_team_record(record)
        ):
            try:
                turn = _normalize_turn_usage(record)
            except (TypeError, ValueError):
                turn = None
        if context is not None and turn is not None:
            break
    if context is None and turn is None:
        return None
    snapshot = {
        "schema_version": "session-usage.v1",
        "session_id": session_id,
        "source": "history",
        "context": context,
        "turn": turn,
    }
    return select_usage_breakdown(snapshot, breakdown)


def _public_remote(value: str) -> str | None:
    """Remove URL credentials and query/fragment tokens from public metadata."""
    if not value or any(character in value for character in ("\n", "\r", "\0")):
        return None
    if "://" not in value:
        return value
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        if hostname is None:
            return value if parsed.scheme == "file" else None
        if ":" in hostname:
            hostname = f"[{hostname}]"
        authority = hostname + (f":{parsed.port}" if parsed.port is not None else "")
        return urlunsplit((parsed.scheme, authority, parsed.path, "", ""))
    except ValueError:
        return None


def read_session_repo(cwd: str) -> dict | None:
    """Return root/remote/internal/name for a Git work tree, if available."""
    if not isinstance(cwd, str) or not cwd or not Path(cwd).is_absolute():
        return None
    if not Path(cwd).is_dir():
        return None
    executable = shutil.which("git")
    if executable is None:
        return None
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    environment.update({
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "LC_ALL": "C",
        "LANG": "C",
        "LANGUAGE": "C",
    })

    def query(arguments: list[str], *, allow_missing: bool = False) -> str | None:
        try:
            result = subprocess.run(
                [executable, "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", *arguments],
                cwd=cwd,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
                shell=False,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode == 1 and allow_missing:
            return None
        if result.returncode != 0:
            return None
        return result.stdout.rstrip("\r\n")

    root_text = query(["rev-parse", "--show-toplevel"])
    if not root_text:
        return None
    root = Path(root_text).resolve()
    try:
        common_text = query(["rev-parse", "--git-common-dir"])
        if common_text:
            common_dir = Path(common_text)
            if not common_dir.is_absolute():
                common_dir = Path(cwd) / common_dir
            common_dir = common_dir.resolve()
            if (root / ".git").is_file() and common_dir.name == ".git":
                root = common_dir.parent
    except (OSError, RuntimeError, ValueError):
        return None
    remote = query(["config", "--get", "remote.origin.pushurl"], allow_missing=True)
    if remote is None:
        remote = query(["config", "--get", "remote.origin.url"], allow_missing=True)
    return {
        "root": str(root),
        "remote": _public_remote(remote) if remote else None,
        "internal": False,
        "name": None,
    }


def _record_text(record: Mapping[str, Any]) -> str:
    content = record.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text_blocks = []
        for block in content:
            if isinstance(block, Mapping) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    text_blocks.append(text)
        return "".join(text_blocks)
    return ""


def _tool_use(call: object) -> dict[str, Any] | None:
    if not isinstance(call, Mapping):
        return None
    identifier = call.get("id") or call.get("tool_call_id") or call.get("tool_use_id")
    function = call.get("function")
    function = function if isinstance(function, Mapping) else call
    name = function.get("name") or call.get("tool_name") or call.get("tool")
    arguments = function.get("arguments", call.get("input"))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if not isinstance(identifier, str) or not identifier:
        return None
    if not isinstance(name, str) or not name:
        return None
    if not isinstance(arguments, Mapping):
        return None
    return {"tool_use_id": identifier, "tool": name, "input": copy.deepcopy(dict(arguments))}


def _tool_result(record: Mapping[str, Any]) -> dict[str, Any] | None:
    identifier = record.get("tool_call_id")
    if not isinstance(identifier, str) or not identifier:
        return None
    text = _record_text(record)
    result: dict[str, Any] = {
        "tool_use_id": identifier,
        "text": text,
        "isError": record.get("is_error") is True or record.get("isError") is True,
    }
    if "result" in record:
        result["result"] = copy.deepcopy(record["result"])
    return result


def _pair_result(
    calls: dict[tuple[object, str], list[dict[str, Any]]],
    request_id: object,
    result: Mapping[str, Any],
) -> None:
    for call in calls.get((request_id, str(result["tool_use_id"])), []):
        call["text"] = result["text"]
        if "result" in result:
            call["result"] = copy.deepcopy(result["result"])
        if result["isError"]:
            call["isError"] = True


def _read_message_views(session_id: str) -> list[dict[str, Any]]:
    require_session_id(session_id)
    try:
        records = _history_records(session_id)
    except (OSError, ValueError) as error:
        raise SessionHistoryError("HISTORY_IO_FAILED") from error
    messages: list[dict[str, Any]] = []
    calls: dict[tuple[object, str], list[dict[str, Any]]] = {}
    for record in records:
        if record.get("event_type") in _NON_MESSAGES or record.get("subagent_id"):
            continue
        if record.get("mode") == "subagent" or record.get("depth", 0) != 0:
            continue
        if record.get("parent_invocation_id") or record.get("member_name") or record.get("team_id"):
            continue
        if record.get("session_id") not in (None, "", session_id):
            continue
        role = record.get("role")
        event_type = record.get("event_type")
        is_tool_result = role == "tool" or event_type == "chat.tool_result"
        if not is_tool_result and role not in ("user", "human", "assistant"):
            continue
        request_id = record.get("request_id")
        if is_tool_result:
            result = _tool_result(record)
            if result is None:
                continue
            messages.append({"role": "user", "text": "", "toolUses": [], "toolResults": [result]})
            _pair_result(calls, request_id, result)
            continue
        text = _record_text(record)
        message_role = "assistant" if role == "assistant" else "user"
        message: dict[str, Any] = {"role": message_role, "text": text, "toolUses": []}
        if message_role == "assistant":
            raw_calls = record.get("tool_calls")
            if isinstance(raw_calls, list):
                for raw_call in raw_calls:
                    call = _tool_use(raw_call)
                    if call is not None and all(
                        call["tool_use_id"] != existing["tool_use_id"]
                        for existing in message["toolUses"]
                    ):
                        message["toolUses"].append(call)
                        calls.setdefault((request_id, call["tool_use_id"]), []).append(call)
        messages.append(message)
    return copy.deepcopy(messages[-_MAX_SESSION_MESSAGES:])


def _absolute_path(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("path must be a string or None")
    if not value or not Path(value).is_absolute():
        raise ValueError("path must be absolute")
    return value


def _usage_snapshot_from_context(context: Any) -> dict | None:
    metadata = getattr(context, "metadata", None)
    if isinstance(metadata, Mapping) and SESSION_USAGE_INFO_KEY in metadata:
        snapshot = metadata.get(SESSION_USAGE_INFO_KEY)
        if snapshot is not None and (
            not isinstance(snapshot, Mapping)
            or snapshot.get("session_id") != getattr(context, "session_id", None)
        ):
            raise ValueError("session.usage requires a matching host snapshot")
        return select_usage_breakdown(snapshot, True)
    return None


def _is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _usage_category(name: object, part: object) -> dict[str, Any] | None:
    if not isinstance(name, str) or not isinstance(part, Mapping):
        return None
    tokens = part.get("tokens")
    if not _is_finite_number(tokens) or tokens < 0:
        return None
    return {
        "name": name,
        "tokens": tokens,
        "color": "promptBorder",
        "isDeferred": False,
        "kind": "used",
    }


def _usage_public(snapshot: Mapping | None, arguments: Mapping[str, object]) -> dict[str, Any]:
    output: dict[str, Any] = {"context": {}, "rateLimits": []}
    raw = snapshot.get("context") if isinstance(snapshot, Mapping) else None
    if not isinstance(raw, Mapping):
        return output
    window = raw.get("context_window")
    window = window if isinstance(window, Mapping) else {}
    for key in ("input_tokens", "limit_tokens"):
        if key not in window:
            continue
        observed = window[key]
        if observed is not None:
            _number(observed, key)
    public = output["context"]
    limit = window.get("limit_tokens")
    if _is_finite_number(limit) and limit > 0:
        public["window"] = limit
    measurement = raw.get("measurement")
    authoritative = isinstance(measurement, Mapping) and measurement.get("authoritative_total") is True
    tokens = window.get("input_tokens")
    if authoritative and _is_finite_number(tokens) and tokens >= 0:
        public["tokens"] = tokens
        if "window" in public:
            public["percent"] = min(100, math.floor(tokens / public["window"] * 100 + 0.5))
    if arguments.get("breakdown") == "summary":
        parts = raw.get("parts")
        if isinstance(parts, Mapping):
            categories = []
            for name, part in parts.items():
                category = _usage_category(name, part)
                if category is not None:
                    categories.append(category)
            if categories:
                public["breakdown"] = {
                    "categories": categories,
                    "totalTokens": sum(category["tokens"] for category in categories),
                }
    return output


def _cursor(offset: int, session_id: str) -> str:
    payload = json.dumps({"v": 1, "session_id": session_id, "offset": offset}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def _decode_cursor_offset(payload: object, session_id: str) -> int | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("v") != 1 or payload.get("session_id") != session_id:
        return None
    offset = payload.get("offset")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return None
    return offset


def _decode_cursor(cursor: str, session_id: str) -> int:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        offset = _decode_cursor_offset(payload, session_id)
        if offset is None:
            raise ValueError("invalid cursor")
        return offset
    except Exception as error:
        raise SessionHistoryError("INVALID_CURSOR") from error


def read_session_messages(session_id: str, limit: int = 50, cursor: str | None = None) -> dict[str, object]:
    """Read one newest-first page of the current main transcript records."""
    require_session_id(session_id)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise SessionHistoryError("INVALID_MESSAGE_LIMIT")
    if cursor is not None and (not isinstance(cursor, str) or not cursor.strip()):
        raise SessionHistoryError("INVALID_CURSOR")
    try:
        records = _history_records(session_id)
    except (OSError, ValueError) as error:
        raise SessionHistoryError("HISTORY_IO_FAILED") from error
    offset = 0 if cursor is None else _decode_cursor(cursor, session_id)
    newest_first = list(reversed(records))
    page = [_public_history_record(record) for record in newest_first[offset:offset + limit]]
    next_cursor = _cursor(offset + limit, session_id) if offset + limit < len(newest_first) else None
    snapshot_id = hashlib.sha256(
        json.dumps([record.get("id") for record in records], sort_keys=True).encode("utf-8")
    ).hexdigest()
    return {
        "messages": copy.deepcopy(page),
        "next_cursor": next_cursor,
        "has_more": next_cursor is not None,
        "snapshot_id": snapshot_id,
    }


async def read_session_query(event_type: str, arguments, context) -> object:
    metadata = getattr(context, "metadata", None)
    metadata = metadata if isinstance(metadata, Mapping) else {}
    session_id = getattr(context, "session_id", None)
    values = arguments if isinstance(arguments, Mapping) else {}
    if event_type == "session.cwd":
        return _absolute_path(getattr(context, "cwd", None))
    if event_type == "session.root":
        return _absolute_path(metadata.get("project_root"))
    if event_type == "session.model":
        snapshot = metadata.get(SESSION_MODEL_INFO_KEY)
        info = sanitize_model_info(snapshot) if snapshot is not None else await asyncio.to_thread(
            get_session_model_info, session_id,
        )
        if info is None:
            return None
        model_name = info.get("model_name")
        return model_name if isinstance(model_name, str) and model_name.strip() else None
    if event_type == "session.repo":
        cwd = _absolute_path(getattr(context, "cwd", None))
        return None if cwd is None else await asyncio.to_thread(read_session_repo, cwd)
    if event_type == "session.messages":
        return await asyncio.to_thread(_read_message_views, session_id)
    if event_type == "session.turns":
        return await asyncio.to_thread(read_session_turns, session_id)
    if event_type == "session.usage":
        breakdown = values.get("breakdown")
        if breakdown == "full":
            from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError

            raise SessionQueryError("FULL_BREAKDOWN_UNAVAILABLE")
        snapshot = _usage_snapshot_from_context(context)
        if SESSION_USAGE_INFO_KEY not in (getattr(context, "metadata", None) or {}):
            snapshot = await asyncio.to_thread(read_session_usage, session_id, True)
        return _usage_public(snapshot, values)
    from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError

    raise SessionQueryError("UNKNOWN_QUERY")


_MESSAGE_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")


@dataclass
class PreparedHistoryRecord:
    """Host-owned record prepared for one transcript append."""

    session_id: str
    record: dict[str, Any]
    metadata: dict[str, Any] | None = None
    generation: tuple[int, int, int] | None = None


@dataclass
class AppendInvocation:
    """Private dispatch state used by validators and the persistence CORE."""

    prepared: PreparedHistoryRecord
    original: Any
    message_id: str
    append_key: str
    fingerprint: str
    update_metadata: bool
    receipt: Any = None


_INVOCATION: ContextVar[AppendInvocation | None] = ContextVar("session_append_invocation", default=None)


def append_invocation() -> AppendInvocation | None:
    """Return private dispatch state for validators and the platform CORE."""
    return _INVOCATION.get()


def current_append_invocation() -> AppendInvocation:
    """Require the real platform entrance before allowing persistence."""
    state = append_invocation()
    if state is None:
        raise SessionHistoryError("APPEND_CONTEXT_REQUIRED")
    return state


def _message_view_text(message: object) -> str:
    content = getattr(message, "content", None)
    if not isinstance(content, list):
        return ""
    chunks: list[str] = []
    for block in content:
        if isinstance(block, Mapping) and block.get("type") == "text" and isinstance(block.get("text"), str):
            chunks.append(block["text"])
    return "".join(chunks)


def _message_view_from_mapping(raw: object, *, extension_note: bool) -> Any:
    from jiuwenswarm.extensions_v2.event_types.session_history import SessionAppendMessage

    if not isinstance(raw, Mapping):
        raise ValueError("message must be a mapping")
    allowed = {"type", "content", "role", "name", "is_meta", "tool_call_id", "tool_calls"}
    if set(raw) - allowed:
        raise ValueError("message contains unsupported fields")
    message_type = raw.get("type")
    if not isinstance(message_type, str) or message_type not in ("user", "assistant", "system"):
        raise ValueError("invalid message type")
    role = raw.get("role", message_type)
    if role is None:
        role = message_type
    if not isinstance(role, str) or (extension_note and role != message_type):
        raise ValueError("invalid message role")
    content = raw.get("content")
    if isinstance(content, str):
        blocks = [{"type": "text", "text": content}]
    elif isinstance(content, list):
        blocks = []
        for block in content:
            if not isinstance(block, Mapping) or block.get("type") != "text":
                raise ValueError("extension notes accept text blocks only")
            if not isinstance(block.get("text"), str):
                raise ValueError("text block must be a string")
            blocks.append(copy.deepcopy(dict(block)))
    else:
        raise ValueError("invalid message content")
    name = raw.get("name")
    if name is not None and not isinstance(name, str):
        raise ValueError("invalid message name")
    is_meta = raw.get("is_meta", False)
    if not isinstance(is_meta, bool):
        raise ValueError("invalid message metadata flag")
    if raw.get("tool_call_id") is not None or raw.get("tool_calls") is not None:
        raise ValueError("unsupported tool message")
    return SessionAppendMessage(
        type=message_type,
        content=blocks,
        role=role,
        name=name,
        is_meta=is_meta,
        tool_call_id=None,
        tool_calls=None,
    )


def _json_equal(first: object, second: object) -> bool:
    try:
        return json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
            second, ensure_ascii=False, sort_keys=True
        )
    except (TypeError, ValueError):
        return False


def _json_size(value: object) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as error:
        raise ValueError("message is not JSON serializable") from error


def valid_message_rewrite(original, message) -> bool:
    """Allow text edits while pinning every other field and block position."""
    from jiuwenswarm.extensions_v2.event_types.session_history import SessionAppendMessage

    if not isinstance(original, SessionAppendMessage) or not isinstance(message, SessionAppendMessage):
        return False
    try:
        old, new = original.to_dict(), message.to_dict()
        old_content, new_content = old.pop("content"), new.pop("content")
        if not _json_equal(old, new) or not isinstance(new_content, list) or len(old_content) != len(new_content):
            return False
        for before, after in zip(old_content, new_content):
            if not isinstance(after, Mapping):
                return False
            if before.get("type") == "text":
                if not isinstance(after.get("text"), str):
                    return False
                before_metadata = {key: item for key, item in before.items() if key != "text"}
                after_metadata = {key: item for key, item in after.items() if key != "text"}
                if not _json_equal(before_metadata, after_metadata):
                    return False
            elif not _json_equal(before, after):
                return False
        if _message_view_text(original).strip() and not _message_view_text(message).strip():
            return False
        return _json_size(message.to_dict()) <= max(MAX_SESSION_MESSAGE_BYTES, _json_size(original.to_dict()))
    except (TypeError, ValueError):
        return False


def message_from_record(record):
    """Build a public message view from a transcript record."""
    from jiuwenswarm.extensions_v2.event_types.session_history import SessionAppendMessage

    if not isinstance(record, Mapping):
        return None
    raw_view = record.get("transcript_message")
    if isinstance(raw_view, Mapping):
        try:
            return _message_view_from_mapping(raw_view, extension_note=False)
        except ValueError:
            pass
    role = record.get("role")
    if role == "human":
        role = "user"
    if role not in ("user", "assistant", "system"):
        role = "assistant" if role == "tool" else "user"
    return SessionAppendMessage(
        type=role,
        content=[{"type": "text", "text": _record_text(record)}],
        role=role,
        name=record.get("name") if isinstance(record.get("name"), str) else None,
        is_meta=record.get("is_meta") is True,
        tool_call_id=None,
        tool_calls=None,
    )


def apply_message(prepared: PreparedHistoryRecord, message, original) -> PreparedHistoryRecord:
    """Merge allowed content into the prepared row without replacing host facts."""
    record = copy.deepcopy(prepared.record)
    if message is not None and hasattr(message, "to_dict"):
        if "transcript_message" in record:
            record["transcript_message"] = message.to_dict()
        record["content"] = _message_view_text(message)
    return replace(prepared, record=record, metadata=copy.deepcopy(prepared.metadata))


def _fingerprint_append_message(message: Mapping[str, Any]) -> str:
    original = {key: value for key, value in message.items() if key != "timestamp"}
    try:
        normalized = json.loads(json.dumps(original, ensure_ascii=False))
    except (TypeError, ValueError) as error:
        raise SessionHistoryError("INVALID_MESSAGE") from error
    return hashlib.sha256(
        json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def prepare_extension_append(session_id: str, package_id: str, message: object):
    """Validate a user message and create a deterministic extension transcript row."""
    require_session_id(session_id)
    if not isinstance(message, Mapping) or set(message) not in ({"id", "role", "content"}, {"id", "message"}):
        raise SessionHistoryError("INVALID_MESSAGE")
    message_id = message["id"]
    if not isinstance(message_id, str) or _MESSAGE_ID.fullmatch(message_id) is None:
        raise SessionHistoryError("INVALID_MESSAGE")
    try:
        if "message" not in message:
            if message["role"] not in ("user", "assistant") or not isinstance(message["content"], str):
                raise ValueError("invalid legacy note")
            view = _message_view_from_mapping(
                {"type": message["role"], "content": message["content"], "is_meta": True},
                extension_note=True,
            )
        else:
            view = _message_view_from_mapping(message["message"], extension_note=True)
            view = replace(view, is_meta=True)
        record_role = "user" if view.type == "user" else "assistant"
        content = _message_view_text(view)
        if not content.strip() or _json_size(view.to_dict()) > MAX_SESSION_MESSAGE_BYTES:
            raise ValueError("invalid or oversized note")
    except (KeyError, TypeError, ValueError):
        raise SessionHistoryError("INVALID_MESSAGE") from None
    if not isinstance(package_id, str) or not package_id:
        raise SessionHistoryError("PACKAGE_CONTEXT_REQUIRED")
    key = hashlib.sha256(f"{package_id}\0{message_id}".encode("utf-8")).hexdigest()
    timestamp = time.time()
    record: dict[str, Any] = {
        "id": "ext:" + key,
        "uuid": "ext:" + key,
        "role": record_role,
        "request_id": "ext-" + key[:32],
        "channel_id": "extension",
        "timestamp": timestamp,
        "content": content,
        "session_id": session_id,
        "extension_message_id": message_id,
        "extension_package_id": package_id,
        "message_origin": "extension",
        "transcript_only": True,
        "transcript_message": view.to_dict(),
    }
    if record_role == "assistant":
        record["event_type"] = "chat.final"
    prepared = PreparedHistoryRecord(
        session_id,
        record,
        {"timestamp": timestamp},
    )
    return prepared, message_id, "extension:" + key, _fingerprint_append_message(dict(message))


def _public_history_record(record: Mapping[str, Any]) -> dict[str, Any]:
    return copy.deepcopy({key: value for key, value in record.items() if key != "_session_append"})


def _history_io(action, *args, **kwargs):
    from jiuwenswarm.server.runtime.session.session_history import HistoryCommitError

    try:
        return action(*args, **kwargs)
    except HistoryCommitError as error:
        raise SessionHistoryError(str(error)) from error
    except (OSError, ValueError) as error:
        raise SessionHistoryError("HISTORY_IO_FAILED") from error


async def commit_session_message(
    prepared: PreparedHistoryRecord,
    append_key: str,
    fingerprint: str,
    update_metadata: bool,
) -> tuple[dict[str, Any], bool]:
    """Persist one transcript row and report whether it was already committed."""
    from jiuwenswarm.server.runtime.session.session_history import commit_history_append

    writer = asyncio.create_task(asyncio.to_thread(
        _history_io, commit_history_append, prepared.session_id, prepared.record,
        append_key, fingerprint, prepared.generation,
        metadata=prepared.metadata if update_metadata else None,
    ))
    try:
        row, duplicate = await asyncio.shield(writer)
    except asyncio.CancelledError:
        # A cancelled waiter must not leave an unobserved write racing a retry.
        await asyncio.gather(writer, return_exceptions=True)
        raise
    return _public_history_record(row), duplicate


def _origin_for_record(prepared: PreparedHistoryRecord, source: str):
    from jiuwenswarm.extensions_v2.event_types.session_history import SessionAppendOrigin

    if source == "extension":
        return "note", SessionAppendOrigin(
            "extension",
            prepared.record.get("extension_package_id"),
            "ops.session.append",
        )
    event_type = prepared.record.get("event_type", "")
    if event_type == "chat.tool_result" or prepared.record.get("role") == "tool":
        door, kind, name = "tool-result", "tool", prepared.record.get("tool_name") or prepared.record.get("name")
    elif event_type in {"chat.tool_call", "chat.client_tool_request"}:
        door, kind, name = "tool-call", "model", None
    elif event_type in ("chat.attachment", "attachment"):
        door, kind, name = "attachment", "platform", None
    elif event_type in ("context.compact_boundary", "chat.notice", "system.notice"):
        door, kind, name = "notice", "platform", None
    elif prepared.record.get("role") == "user":
        door, kind, name = "prompt", "user", None
    else:
        door, kind, name = "response", "model", None
    if source == "history.append_record":
        kind, name = "platform", "history.append_record"
    return door, SessionAppendOrigin(kind, name, source)


async def dispatch_session_append(
    bus,
    context,
    prepared: PreparedHistoryRecord,
    *,
    message_id: str,
    source: str,
    append_key: str,
    fingerprint: str,
    update_metadata: bool,
    native_message=None,
):
    """Await the session.append chain and one real commit."""
    from openjiuwen.core.events import Event
    from jiuwenswarm.extensions_v2.event_types.session_history import (
        SESSION_APPEND_EVENT,
        SessionAppendInput,
        SessionAppendRejection,
        SessionAppendResult,
    )

    if append_invocation() is not None:
        raise SessionHistoryError("APPEND_REENTRANT")
    if context.session_id != prepared.session_id:
        raise SessionHistoryError("INVALID_SESSION")
    message = native_message if native_message is not None else message_from_record(prepared.record)
    if message is None:
        raise SessionHistoryError("INVALID_MESSAGE")
    from jiuwenswarm.server.runtime.session.session_history import history_generation

    if prepared.generation is None:
        generation = await asyncio.to_thread(_history_io, history_generation, prepared.session_id)
        prepared = replace(prepared, generation=generation)
    door, origin = _origin_for_record(prepared, source)
    original = SessionAppendInput(
        message=message,
        door=door,
        origin=origin,
        uuid=str(prepared.record.get("uuid") or prepared.record.get("id") or ""),
    )
    state = AppendInvocation(
        prepared=prepared,
        original=original,
        message_id=message_id,
        append_key=append_key,
        fingerprint=fingerprint,
        update_metadata=update_metadata,
    )
    token = _INVOCATION.set(state)
    try:
        result = await bus.trigger(Event(SESSION_APPEND_EVENT, copy.deepcopy(original)), context)
        if state.receipt is not None:
            return copy.deepcopy(state.receipt)
        if isinstance(result, SessionAppendRejection) and origin.kind == "extension" and door == "note":
            return SessionAppendResult(
                "rejected",
                prepared.session_id,
                message_id,
                reason=result.reason.strip(),
            )
        raise SessionHistoryError("APPEND_RESULT_INVALID")
    finally:
        _INVOCATION.reset(token)


async def notify_session_end(
    session_id: str, *, reason: str = "clear", sessions_root: Path | None = None, project_root: Path | None = None,
) -> bool:
    """Notify packages after the live generation stops, even if its archive is gone."""
    if not isinstance(session_id, str) or not is_valid_session_id(session_id):
        raise ValueError("invalid session_id")
    from jiuwenswarm.runtime.session_lifecycle import SessionRunEndReason

    try:
        end_reason = SessionRunEndReason(reason)
    except ValueError as error:
        raise ValueError("invalid session.end reason") from error
    try:
        from openjiuwen.core.events import Event, SessionContext
        from jiuwenswarm.extensions_v2.assembly import get_extension_bus, get_extension_manager
        from jiuwenswarm.extensions_v2.event_types.session_end import (
            SESSION_END_EVENT,
            EndInvocation,
            SessionEndInput,
            SessionResume,
            bind_end_invocation,
        )
    except ImportError:
        return False
    bus = get_extension_bus()
    manager = get_extension_manager()
    if bus is None or manager is None or not manager.initialized:
        return False
    metadata: dict[str, object] = {}
    if project_root is not None and project_root.is_absolute():
        metadata["project_root"] = str(project_root)
    else:
        try:
            from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

            session_metadata = await asyncio.to_thread(
                get_session_metadata,
                session_id,
                sessions_root=sessions_root,
                enable_writeback=False,
            )
            project_dir = session_metadata.get("project_dir") if isinstance(session_metadata, dict) else None
            if isinstance(project_dir, str) and project_dir:
                if Path(project_dir).is_absolute() or PureWindowsPath(project_dir).is_absolute():
                    metadata["project_root"] = project_dir
        except Exception:
            logger.debug("[ExtensionsV2] session.end metadata unavailable", exc_info=True)
    value = SessionEndInput(
        reason=end_reason.value,
        sessionId=session_id,
        resume=SessionResume(session_id),
    )
    state = EndInvocation(value)
    context = SessionContext(session_id, metadata=metadata)
    runtime = manager.registry.runtime
    packages = tuple(record.package_id for record in runtime.active_packages())
    runtime.begin_calls(packages)
    try:
        with bind_end_invocation(state):
            try:
                # wait_for creates a child task on Python 3.11, which would
                # break the task-scoped end-invocation validator. Use timeout()
                # to keep the trigger in the current task under the same bound.
                async with asyncio.timeout(1.5):
                    result = await bus.trigger(Event(SESSION_END_EVENT, state.original), context)
            except asyncio.TimeoutError:
                state.active = False
                logger.warning(
                    "[ExtensionsV2] session.end timed out; session release continues: session_id=%s",
                    session_id,
                )
                return False
            if state.receipt is None or result != state.receipt:
                raise RuntimeError("session.end did not return the actual CORE receipt")
        return True
    except Exception:
        logger.warning(
            "[ExtensionsV2] session.end failed; session release continues: session_id=%s",
            session_id,
            exc_info=True,
        )
        return False
    finally:
        runtime.end_calls(packages)


def send_invocation():
    from jiuwenswarm.server.runtime.session.session_message_events import send_invocation as current_send

    return current_send()


def receive_invocation():
    from jiuwenswarm.server.runtime.session.session_message_events import receive_invocation as current_receive

    return current_receive()


def require_delivery_invocation(capability: str, ops) -> object:
    from jiuwenswarm.server.runtime.session.session_message_events import require_delivery_invocation as require

    return require(capability, ops)
