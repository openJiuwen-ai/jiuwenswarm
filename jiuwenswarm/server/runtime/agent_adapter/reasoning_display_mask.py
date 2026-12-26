# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mask secrets in the reasoning frames one turn sends to its clients.

``StreamResponsePipeline`` passes every outbound frame through
``mask_reasoning_frames`` and calls ``release_reasoning_frames`` once it has no
more frames. A ``chat.reasoning`` frame gets its text masked. The next frame
that ends a reasoning segment releases the text still held, ahead of it.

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
    "chat.delta", "chat.error", "chat.final", "chat.tool_call", "chat.tool_result", "chat.tool_update",
}) | MEMBER_SEGMENT_BOUNDARY_EVENTS | USER_INTERACTION_EVENTS


class ReasoningDisplayMask:
    """Holds one stream masker per output stream for the lifetime of a turn."""

    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled
        self._maskers: dict[str, ReasoningSecretStreamMasker] = {}
        # The latest reasoning frame of a stream; a released tail reuses its fields.
        self._frames: dict[str, AgentResponseChunk] = {}

    @classmethod
    def from_config(cls) -> ReasoningDisplayMask:
        """Build the mask from the environment switch or the ``config.yaml`` switch."""
        try:
            enabled = get_reasoning_secret_mask_enabled()
        except Exception:  # noqa: BLE001 - masking must not fail a turn
            enabled = DEFAULT_REASONING_SECRET_MASK_ENABLED
        return cls(enabled=enabled)

    def handle_chunk(self, chunk: AgentResponseChunk) -> list[AgentResponseChunk]:
        """Return the frames to emit in place of ``chunk``, in order."""
        if not self._enabled:
            return [chunk]
        payload = getattr(chunk, "payload", None)
        if not isinstance(payload, dict):
            return [chunk]
        key = team_member_stream_key(payload) or ""
        event_type = payload.get("event_type")
        if event_type == REASONING_EVENT_TYPE:
            return [self._mask(chunk, payload, key)]
        if event_type in _SEGMENT_BOUNDARY_EVENTS:
            return [*self._release(key), chunk]
        return [chunk]

    def release_all(self) -> list[AgentResponseChunk]:
        """Release every held tail. Call once the turn has no more frames."""
        frames: list[AgentResponseChunk] = []
        for key in list(self._maskers):
            frames.extend(self._release(key))
        return frames

    def _release(self, key: str) -> list[AgentResponseChunk]:
        masker = self._maskers.get(key)
        source = self._frames.get(key)
        tail = masker.finish() if masker is not None else ""
        if not tail or source is None:
            return []
        # Keep every other field of the last reasoning frame, such as the speaker.
        return [replace(source, payload={**source.payload, "content": tail}, is_complete=False)]

    def _mask(self, chunk: AgentResponseChunk, payload: dict[str, Any], key: str) -> AgentResponseChunk:
        content = payload.get("content")
        if not isinstance(content, str) or not content:
            return chunk
        if key not in self._maskers:
            self._maskers[key] = ReasoningSecretStreamMasker()
        self._frames[key] = chunk
        masked = self._maskers[key].push(content)
        if masked == content:
            return chunk
        return replace(chunk, payload={**payload, "content": masked})


def mask_reasoning_frames(pipeline: Any, chunk: AgentResponseChunk) -> list[AgentResponseChunk]:
    """Mask secrets in the reasoning text of one frame a turn is about to emit.

    The mask is kept on ``pipeline.reasoning_mask`` and created by the first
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
        payload = getattr(chunk, "payload", None)
        is_reasoning = isinstance(payload, dict) and payload.get("event_type") == REASONING_EVENT_TYPE
        if not is_reasoning or not payload.get("content"):
            return [chunk]
        mask = ReasoningDisplayMask.from_config()
        pipeline.reasoning_mask = mask
    return mask.handle_chunk(chunk)


def release_reasoning_frames(pipeline: Any) -> list[AgentResponseChunk]:
    """Release reasoning text still held when a turn has no more frames."""
    mask = getattr(pipeline, "reasoning_mask", None)
    return [] if mask is None else mask.release_all()


__all__ = ["ReasoningDisplayMask", "mask_reasoning_frames", "release_reasoning_frames"]
