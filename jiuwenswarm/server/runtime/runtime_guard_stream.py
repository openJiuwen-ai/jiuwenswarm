"""Keep existing Desktop approval stream semantics on the running Agent request.

Only the transport request id changes after a streamed approval answer. The
Agent request, tool call and OS process remain owned by the original execution.
"""

import logging
from asyncio import Lock
from dataclasses import dataclass, field

from jiuwenswarm.common.e2a.constants import E2A_RESPONSE_KIND_E2A_COMPLETE
from jiuwenswarm.common.e2a.wire_codec import encode_agent_response_for_wire
from jiuwenswarm.common.schema.agent import AgentResponse


logger = logging.getLogger(__name__)


@dataclass(eq=False)
class RuntimeReplyStream:
    transport: object
    request_id: str
    session_id: str
    channel_id: str
    send_lock: Lock | None = None
    resume_tool_call_id: str = ""
    current_id: str = ""
    sequence: int = -1
    finished: bool = False
    receipt_for: str | None = None
    retired: list[str] = field(default_factory=list)
    aliases: set[str] = field(default_factory=set)
    cards: set[str] = field(default_factory=set)
    rail_cards: set[str] = field(default_factory=set)
    deferred_resume_ids: set[str] = field(default_factory=set)

    def answer(self, card_id: str, reply_id: str) -> None:
        self.retired.extend([self.current_id or self.request_id, card_id])
        self.aliases.update([self.request_id, card_id, reply_id])
        self.current_id = reply_id


_STREAMS: dict[tuple[int, str], RuntimeReplyStream] = {}
_CARDS: dict[str, RuntimeReplyStream] = {}


def is_duplicate_request(transport, request) -> bool:
    """The existing producer owns this wire id and will send its response."""
    request_id = request.request_id
    duplicate = (id(transport), request_id) in _STREAMS or any(
        stream.transport is transport and (request_id in stream.aliases or request_id in stream.deferred_resume_ids)
        for stream in _STREAMS.values()
    )
    if duplicate:
        logger.warning("Ignored duplicate DLL stream request request_id=%s session_id=%s channel=%s",
                       request_id, request.session_id, request.channel_id)
    return duplicate


def begin(transport, request, send_lock: Lock | None = None) -> RuntimeReplyStream:
    if (id(transport), request.request_id) in _STREAMS:
        raise ValueError("Duplicate active DLL stream request")
    stream = RuntimeReplyStream(transport, request.request_id, request.session_id, request.channel_id, send_lock)
    params = getattr(request, "params", None)
    if isinstance(params, dict) and params.get("source") == "permission_interrupt":
        stream.resume_tool_call_id = str(params.get("request_id") or "")
        request._runtime_reply_stream = stream
    _STREAMS[id(transport), request.request_id] = stream
    return stream


def close(stream: RuntimeReplyStream) -> None:
    stream.finished = True
    _STREAMS.pop((id(stream.transport), stream.request_id), None)
    for card_id in stream.cards:
        if _CARDS.get(card_id) is stream:
            _CARDS.pop(card_id, None)


def close_transport(transport) -> None:
    for stream in list(_STREAMS.values()):
        if stream.transport is transport:
            close(stream)


def mark_rail_resume_deferred(request) -> None:
    """Keep the existing reader as owner when the rail answer only acknowledges input."""
    reply = getattr(request, "_runtime_reply_stream", None)
    if reply is None or not reply.resume_tool_call_id:
        return
    owners = [stream for stream in _STREAMS.values()
              if not stream.finished and stream.receipt_for is None
              and stream.transport is reply.transport and stream.session_id == reply.session_id
              and stream.channel_id == reply.channel_id and reply.resume_tool_call_id in stream.rail_cards]
    if len(owners) != 1:
        logger.warning(
            "Cannot bind deferred rail resume to a unique DLL reply stream: session_id=%s request_id=%s candidates=%d",
            reply.session_id, reply.request_id, len(owners),
        )
        return
    owner = owners[0]
    owner.deferred_resume_ids.add(reply.request_id)
    reply.receipt_for = owner.current_id or owner.request_id


def bind_card(transport, owner_id: str, card_id: str, session_id: str, *,
              tool_call_id: str | None = None, find_push_owner: bool = False) -> RuntimeReplyStream | None:
    """Pin a push to its unique execution stream, even after the channel map changes."""
    existing = _CARDS.get(card_id)
    if existing is not None:
        return existing if existing.session_id == session_id and not existing.finished else None
    candidates = [stream for stream in _STREAMS.values()
                  if stream.session_id == session_id and not stream.finished and stream.receipt_for is None
                  and (stream.transport is transport or (
                      find_push_owner and stream.channel_id == "desktop" and stream.send_lock is not None))]
    owners = [stream for stream in candidates
              if stream.request_id == owner_id or owner_id in stream.deferred_resume_ids]
    if not owners and tool_call_id:
        # A resumed tool can retain the initial invocation id after its reader
        # has moved to the rail answer. Match the tool call in that exact session.
        owners = [stream for stream in candidates if stream.resume_tool_call_id == tool_call_id]
    if len(owners) > 1 and find_push_owner:
        raise RuntimeError("Runtime approval has multiple candidate output streams")
    if len(owners) != 1:
        return None
    stream = owners[0]
    stream.cards.add(card_id)
    _CARDS[card_id] = stream
    return stream


def wrong_answer_route(transport, channel_id: str, session_id: str, card_id: str) -> bool:
    stream = _CARDS.get(card_id)
    return bool(stream is not None and (
        stream.session_id != session_id or stream.transport is not transport or stream.channel_id != channel_id
    ))


def answer(transport, session_id: str, card_id: str, reply_id: str) -> bool:
    stream = _CARDS.get(card_id)
    if stream is None or stream.transport is not transport or stream.session_id != session_id or stream.finished:
        return False
    stream.answer(card_id, reply_id)
    return True


def cancel_stream(transport, session_id: str, request_id: str) -> RuntimeReplyStream | None:
    """Resolve a stop to the output owner, including closed reply-only streams."""
    for stream in _STREAMS.values():
        if stream.transport is not transport or stream.session_id != session_id or stream.receipt_for is not None:
            continue
        if (request_id == stream.request_id or request_id in stream.aliases
                or request_id in stream.deferred_resume_ids):
            return stream
    return None


def _mark_receipt(wire: dict, result_request_id: str | None) -> dict:
    metadata = {**(wire.get("metadata") or {}), "receipt_only": True}
    if result_request_id is not None:
        metadata["result_request_id"] = result_request_id
    return {**wire, "metadata": metadata}


def completed(request_id: str, channel_id: str, *, result_request_id: str | None = None) -> dict:
    wire = encode_agent_response_for_wire(
        AgentResponse(request_id=request_id, channel_id=channel_id, ok=True, payload={}),
        response_id=request_id,
    )
    return _mark_receipt(wire, result_request_id)


def route(transport, wire: dict) -> list[dict]:
    """Route reply chunks and close obsolete bindings at the producer's terminal frame."""
    stream = _STREAMS.get((id(transport), wire.get("request_id")))
    if stream is None:
        return [wire]
    body = wire.get("body")
    if stream.receipt_for is not None and isinstance(body, dict):
        empty_completion = (wire.get("is_final") and wire.get("response_kind") == E2A_RESPONSE_KIND_E2A_COMPLETE
                            and body.get("result") == {})
        # The adapter and stream wrapper can both emit the empty receipt terminal.
        if empty_completion and stream.finished:
            return []
        if empty_completion or body.get("event_type") == "runtime.accepted":
            wire = _mark_receipt(wire, stream.receipt_for)
    if isinstance(body, dict) and body.get("event_type") == "chat.ask_user_question":
        payload = body.get("delta")
        if isinstance(payload, dict) and payload.get("source") == "permission_interrupt":
            card_id = payload.get("request_id")
            if isinstance(card_id, str) and card_id and not card_id.startswith("dll-runtime:"):
                stream.rail_cards.add(card_id)
    stream.sequence = max(stream.sequence + 1, wire.get("sequence", 0))
    forwarded = dict(wire, sequence=stream.sequence)
    if stream.current_id:
        forwarded.update(request_id=stream.current_id, response_id=stream.current_id)
    if not wire.get("is_final"):
        return [forwarded]

    stream.finished = True
    retired = [completed(old_id, stream.channel_id, result_request_id=stream.current_id)
               for old_id in dict.fromkeys(stream.retired)
               if old_id != stream.current_id]
    stream.retired.clear()
    return [*retired, forwarded]
