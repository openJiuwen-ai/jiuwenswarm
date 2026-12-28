# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persist Full-duplex conversation events in the AgentServer session store."""

import asyncio
import math
import threading

from agent_gateway.common.protocol_ids import validate_session_id
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.server.context import RequestContext

# The history writer queues appends. Serialize the check and durable append
# for a session so a concurrent retry cannot enqueue the same event twice.
_SESSION_LOCKS = tuple(threading.Lock() for _ in range(64))
_EVENT_FIELDS = {
    None: (),
    "chat.final": ("presentation",),
    "chat.reasoning": ("reasoning_content", "reasoning_started_at", "reasoning_updated_at"),
    "chat.tool_call": ("tool_call",),
    "chat.tool_result": ("tool_result",),
    "chat.file": ("files",),
}


def append_video_conversation(request: AgentRequest) -> dict:
    from jiuwenswarm.server.runtime.session import session_history, session_metadata
    from jiuwenswarm.server.runtime.session.lifecycle import guard

    session = validate_session_id(request.session_id)
    params = request.params or {}
    event_id = params.get("event_id")
    role = params.get("role")
    content = params.get("content")
    event_type = params.get("event_type")
    timestamp = params.get("timestamp")
    extra = params.get("extra")
    invalid_event = "Invalid Full-duplex conversation event"
    if session == "new" or role not in ("user", "assistant"):
        raise ValueError(invalid_event)
    if not isinstance(event_id, str):
        raise ValueError(invalid_event)
    if not event_id.strip() or len(event_id) > 160:
        raise ValueError(invalid_event)
    if not isinstance(content, str) or len(content) > 100_000:
        raise ValueError(invalid_event)
    if event_type is not None and not isinstance(event_type, str):
        raise ValueError(invalid_event)
    if event_type not in _EVENT_FIELDS:
        raise ValueError(invalid_event)
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        raise ValueError(invalid_event)
    if not math.isfinite(timestamp) or timestamp <= 0:
        raise ValueError(invalid_event)
    if extra is not None and not isinstance(extra, dict):
        raise ValueError(invalid_event)

    safe_extra = {key: extra[key] for key in _EVENT_FIELDS[event_type] if extra and key in extra}
    request_id = f"video-duplex-{event_id}"
    with _SESSION_LOCKS[hash(session) % len(_SESSION_LOCKS)]:
        guard(session)
        metadata = session_metadata.get_session_metadata(
            session, cache_bust=True, enable_writeback=False,
        )
        if not metadata or str(metadata.get("user_id") or "").strip() != (request.user_id or ""):
            raise ValueError("Conversation is unavailable to this user")
        previous_title = str(metadata.get("title") or "")
        if role == "user" and content.strip() and previous_title == "Full-duplex conversation":
            session_metadata.update_session_metadata(
                session_id=session, clear_title=True, user_content=content,
                touch_last_message_at=False, sync_write=True,
            )
        prepared = session_history.prepare_history_record(
            session_id=session, request_id=request_id, channel_id="video_duplex",
            role=role, content=content, timestamp=timestamp, event_type=event_type,
            extra=safe_extra or None,
            mode=str(metadata.get("mode") or ("team.design" if metadata.get("work_mode") == "design" else "agent")),
        )
        if prepared is None:
            raise ValueError(invalid_event)
        from jiuwenswarm.server.runtime.session.session_history_ops import original_fingerprint

        receipt = session_history.enqueue_history_commit(
            prepared, append_key=request_id,
            fingerprint=original_fingerprint({"role": role, "content": content,
                                              "event_type": event_type, "extra": safe_extra}),
        )
    persisted = receipt.done() and receipt.exception() is None
    result = {"accepted": True, "persisted": persisted}
    if persisted and role == "user" and content.strip():
        title = str(session_metadata.get_session_metadata(session).get("title") or "")
        if title and title != previous_title:
            result["updated_title"] = title
    return result


async def append_video_conversation_request(request: AgentRequest) -> dict:
    """Accept immediately; confirmation awaits one writer receipt without holding a thread."""
    payload = await asyncio.to_thread(append_video_conversation, request)
    if (request.params or {}).get("wait_for_persistence") and not payload["persisted"]:
        from jiuwenswarm.server.runtime.session import session_history, session_metadata

        receipt = session_history.history_commit_receipt(
            request.session_id, "video-duplex-" + request.params["event_id"],
        )
        if receipt is None:
            raise RuntimeError("History confirmation expired; retry the original event")
        await asyncio.shield(asyncio.wrap_future(receipt))
        payload["persisted"] = True
        if request.params.get("role") == "user":
            metadata = await asyncio.to_thread(session_metadata.get_session_metadata, request.session_id)
            if metadata.get("title"):
                payload["updated_title"] = metadata["title"]
    return payload


async def handle_video_conversation_append(ctx: RequestContext) -> None:
    request = ctx.request
    try:
        payload = await append_video_conversation_request(request)
        ok = True
    except (ValueError, OSError, RuntimeError) as exc:
        payload = {"error": str(exc), "code": "VIDEO_HISTORY_UNAVAILABLE"}
        ok = False
    await ctx.sink.send_response(AgentResponse(
        request_id=request.request_id, channel_id=request.channel_id, ok=ok, payload=payload,
    ))
