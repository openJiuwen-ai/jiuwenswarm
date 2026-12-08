# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify the stored system round before acknowledging it to Relay."""

from jiuwenswarm.server.runtime.agent_adapter.deep.stream_source import (
    _is_foreign_stream_source,
)
from jiuwenswarm.server.runtime.session.session_history import (
    flush_session_history,
    load_history_records,
)


def reconcile_background_history(owner, request, root, notices, final_request_id, result):
    sid = request.session_id
    flush_session_history(sid, str(root))
    records = load_history_records(sid, str(root))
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
            and row.get("content")
            and not _is_foreign_stream_source(row)
        ):
            if event == "chat.final":
                result["content"] = row["content"]
            break
    else:
        content = result.get("error") or result.get("content")
        if content:
            missing.append((final_request_id, event, content, {}))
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
        flush_session_history(sid, str(root))
        stored = load_history_records(sid, str(root))
        for wire_id, kind, _, extra in missing:
            if not any(
                row.get("request_id") == wire_id
                and row.get("event_type") == kind
                and (not extra.get("id") or row.get("id") == extra["id"])
                for row in stored
            ):
                raise OSError("System turn history write is unconfirmed")
    return result
