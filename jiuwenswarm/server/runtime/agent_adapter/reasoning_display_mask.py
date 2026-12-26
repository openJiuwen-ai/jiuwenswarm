# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mask secrets in the reasoning frames one turn sends to its clients.

``StreamResponsePipeline`` passes every outbound frame through
``mask_reasoning_frames`` before yielding it and calls
``release_reasoning_frames`` once it has no more frames. A ``chat.reasoning``
frame gets its text masked. The next non-reasoning frame of the same output
stream releases the text the masker was still holding, ahead of that frame.

Only the display copy changes. ``HistoryCommitter`` records the unmasked text
before a frame reaches this mask, and the model keeps reading its own reasoning.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from jiuwenswarm.agents.harness.common.recommendation.prompt_suggestion import USER_INTERACTION_EVENTS
from jiuwenswarm.common.config import (
    DEFAULT_REASONING_SECRET_MASK_ENABLED,
    get_reasoning_secret_mask_enabled,
)
from jiuwenswarm.common.reasoning_secret_mask import (
    REASONING_EVENT_TYPE,
    ReasoningSecretStreamMasker,
)
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter.team_member_stream_history import (
    MEMBER_SEGMENT_BOUNDARY_EVENTS,
    team_member_stream_key,
)

# These events end the reasoning segment of one output stream. Any other event
# can arrive between two reasoning frames of the same segment, so it must not
# release held text: a secret may still be arriving.
_SEGMENT_BOUNDARY_EVENTS = frozenset({
    "chat.delta",
    "chat.error",
    "chat.final",
    "chat.tool_call",
    "chat.tool_result",
    "chat.tool_update",
}) | MEMBER_SEGMENT_BOUNDARY_EVENTS | USER_INTERACTION_EVENTS

# Fields that tell a client which speaker a released tail belongs to.
_IDENTITY_FIELDS = ("role", "member_name", "team_id", "team_name", "stream_source_id", "source_channel")


class ReasoningDisplayMask:
    """Holds one stream masker per output stream for the lifetime of a turn."""

    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled
        self._maskers: dict[str, ReasoningSecretStreamMasker] = {}
        # The latest reasoning frame of a stream, reused to shape a released tail.
        self._frames: dict[str, AgentResponseChunk] = {}

    @classmethod
    def from_config(cls) -> ReasoningDisplayMask:
        """Build the mask from the environment switch or the ``config.yaml`` switch.

        A config that cannot be read keeps masking off.
        """
        enabled = DEFAULT_REASONING_SECRET_MASK_ENABLED
        try:
            enabled = get_reasoning_secret_mask_enabled()
        except Exception:  # noqa: BLE001 - masking must not fail a turn
            enabled = DEFAULT_REASONING_SECRET_MASK_ENABLED
        return cls(enabled=enabled)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def handle_chunk(self, chunk: AgentResponseChunk) -> list[AgentResponseChunk]:
        """Return the frames to emit in place of ``chunk``, in order.

        A reasoning frame comes back with its text masked, possibly shortened
        or emptied while text is held back. A frame that ends a reasoning
        segment is preceded by one reasoning frame carrying the held text.
        """
        if not self._enabled:
            return [chunk]
        payload = getattr(chunk, "payload", None)
        if not isinstance(payload, dict):
            return [chunk]
        event_type = payload.get("event_type")
        key = team_member_stream_key(payload) or ""
        if event_type == REASONING_EVENT_TYPE:
            return [self._mask_reasoning(chunk, payload, key)]
        if event_type in _SEGMENT_BOUNDARY_EVENTS:
            tail = self._release(key)
            if tail:
                return [self._tail_frame(key, tail), chunk]
        return [chunk]

    def release_all(self) -> list[AgentResponseChunk]:
        """Release every held tail. Call once the turn has no more frames."""
        frames: list[AgentResponseChunk] = []
        for key in list(self._maskers):
            tail = self._release(key)
            if tail:
                frames.append(self._tail_frame(key, tail))
        return frames

    def _mask_reasoning(
        self, chunk: AgentResponseChunk, payload: dict[str, Any], key: str
    ) -> AgentResponseChunk:
        content = payload.get("content")
        if not isinstance(content, str) or not content:
            return chunk
        masker = self._maskers.get(key)
        if masker is None:
            masker = ReasoningSecretStreamMasker()
            self._maskers[key] = masker
        self._frames[key] = chunk
        masked = masker.push(content)
        if masked == content:
            return chunk
        return replace(chunk, payload={**payload, "content": masked})

    def _release(self, key: str) -> str:
        masker = self._maskers.get(key)
        if masker is None:
            return ""
        return masker.finish()

    def _tail_frame(self, key: str, tail: str) -> AgentResponseChunk:
        payload: dict[str, Any] = {"event_type": REASONING_EVENT_TYPE, "content": tail}
        source = self._frames.get(key)
        if source is not None and isinstance(source.payload, dict):
            for field in _IDENTITY_FIELDS:
                value = source.payload.get(field)
                if isinstance(value, str) and value:
                    payload[field] = value
        base = source or AgentResponseChunk(request_id="", channel_id="", payload=None)
        return replace(base, payload=payload, is_complete=False)


def _carries_reasoning(chunk: AgentResponseChunk) -> bool:
    payload = getattr(chunk, "payload", None)
    return (
        isinstance(payload, dict)
        and payload.get("event_type") == REASONING_EVENT_TYPE
        and isinstance(payload.get("content"), str)
        and bool(payload["content"])
    )


def mask_reasoning_frames(pipeline: Any, chunk: AgentResponseChunk) -> list[AgentResponseChunk]:
    """Mask secrets in the reasoning text of one frame a turn is about to emit.

    The mask is kept on ``pipeline.reasoning_mask``. It is created by the first
    frame that carries reasoning, so a turn without reasoning never reads the
    switch.

    Args:
        pipeline: The turn that emits the frame. Any object with a
            ``reasoning_mask`` attribute; the attribute is created when missing.
        chunk: The frame about to be emitted.

    Returns:
        The frames to emit in place of ``chunk``, in order.
    """
    mask = getattr(pipeline, "reasoning_mask", None)
    if mask is None:
        if not _carries_reasoning(chunk):
            return [chunk]
        mask = ReasoningDisplayMask.from_config()
        pipeline.reasoning_mask = mask
    return mask.handle_chunk(chunk)


def release_reasoning_frames(pipeline: Any) -> list[AgentResponseChunk]:
    """Release reasoning text still held when a turn has no more frames.

    Args:
        pipeline: The turn whose frames have all been emitted.

    Returns:
        Reasoning frames carrying the held text, at most one per output stream.
    """
    mask = getattr(pipeline, "reasoning_mask", None)
    if mask is None:
        return []
    return mask.release_all()


__all__ = ["ReasoningDisplayMask", "mask_reasoning_frames", "release_reasoning_frames"]
