# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify the stored system round before acknowledging it to Relay."""

import json
import os

from jiuwenswarm.server.runtime.agent_adapter.deep.stream_source import (
    _is_foreign_stream_source,
)
from jiuwenswarm.server.runtime.session.session_history import (
    flush_session_history,
    get_read_history_path,
    load_history_records,
)


def background_history_cursor(sid, root):
    path = get_read_history_path(sid, str(root))
    try:
        with path.open("rb") as stream:
            if stream.read(1) == b"[":
                return None
            info = os.fstat(stream.fileno())
            stream.seek(max(0, info.st_size - 64))
            anchor = stream.read(64)
            if anchor and not anchor.endswith(b"\n"):
                return None
            return path, info.st_ino, info.st_size, anchor
    except OSError:
        return None


def _round_records(sid, root, cursor):
    if cursor:
        path, inode, offset, anchor = cursor
        if get_read_history_path(sid, str(root)) == path and path.exists():
            with path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                if inode == info.st_ino and offset <= info.st_size:
                    stream.seek(offset - len(anchor))
                    if stream.read(len(anchor)) == anchor:
                        return [json.loads(line) for line in stream if line.strip()]
    return load_history_records(sid, str(root))


def find_background_terminal(sid, root, cursor, wire_ids, turn_id):
    flush_session_history(sid, str(root), session_only=True)
    for row in reversed(_round_records(sid, root, cursor)):
        if row.get("request_id") not in wire_ids or _is_foreign_stream_source(row):
            continue
        if row.get("background_turn_id") not in (None, turn_id):
            continue
        kind = row.get("event_type")
        if kind in ("chat.final", "chat.error") and (row.get("content") or row.get("background_terminal")):
            return row
    return None


def reconcile_background_history(owner, request, root, notices, final_request_id, result, cursor=None):
    sid = request.session_id
    flush_session_history(sid, str(root), session_only=True)
    records = _round_records(sid, root, cursor)
    stored_ids = {row.get("id") for row in records if row.get("event_type") == "chat.background_tool_notification"}
    missing = []
    for item_id, (wire_id, payload) in notices.items():
        if item_id not in stored_ids:
            extra = {k: v for k, v in payload.items() if k not in ("event_type", "content")}
            missing.append((wire_id, "chat.background_tool_notification", payload.get("content", ""), extra))
    event = "chat.error" if result.get("error") else "chat.final"
    for row in reversed(records):
        if (
            row.get("request_id") == final_request_id
            and row.get("event_type") == event
            and (row.get("content") or row.get("background_terminal"))
            and not _is_foreign_stream_source(row)
        ):
            if event == "chat.final":
                result["content"] = row["content"]
            break
    else:
        content = result.get("error") or result.get("content")
        missing.append((final_request_id, event, content or "", {"background_terminal": True}))
    for wire_id, event_type, content, extra in missing:
        owner._append_history_record(
            request=request,
            sessions_root=root,
            session_id=sid,
            request_id=wire_id,
            channel_id=request.channel_id,
            timestamp=result["completed_at"],
            role="assistant",
            mode="flash",
            event_type=event_type,
            content=content,
            extra={**extra, "source": "background_tool_notification", "background_turn_id": result["turn_request_id"]},
        )
    if missing:
        flush_session_history(sid, str(root), session_only=True)
        stored = _round_records(sid, root, cursor)
        for wire_id, kind, _, extra in missing:
            if not any(
                row.get("request_id") == wire_id
                and row.get("event_type") == kind
                and (not extra.get("id") or row.get("id") == extra["id"])
                for row in stored
            ):
                raise OSError("System turn history write is unconfirmed")
    return result
