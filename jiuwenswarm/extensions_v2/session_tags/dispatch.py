# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Task-owned label calls and authoritative, once-only commit receipts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
import logging
from types import MappingProxyType

from openjiuwen.core.events import Event, EventHandlerOps, ExtensionEventBus, SessionContext

from jiuwenswarm.extensions_v2.event_types.session_tags import (
    SESSION_TAG_EVENT, SESSION_TAGS_EVENT, SessionTagDenied, SessionTagError,
    SessionTagResult, TagAction, normalize_tag_input, valid_tag_output, valid_tags_output,
)
from jiuwenswarm.extensions_v2.query_dispatch import detached_copy
from jiuwenswarm.server.runtime.session.session_tags import read_session_tags, session_tag_snapshot, update_session_tag

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _TagFrame:
    context: SessionContext
    action: str
    task: asyncio.Task
    generation: int = 0
    active: bool = True
    receipt: SessionTagResult | None = None
    failure: BaseException | None = None
    committing: bool = False
    source_tag: str | None = None


_FRAME: ContextVar[_TagFrame | None] = ContextVar("session_tag_call", default=None)
_READS: ContextVar[tuple[_TagFrame, ...]] = ContextVar("session_tags_reads", default=())


def current_tag_frame() -> _TagFrame | None:
    frame = _FRAME.get()
    return frame if frame is not None and frame.active and frame.task is asyncio.current_task() else None


async def commit_tag(event: Event, ops: EventHandlerOps | None) -> dict:
    """CORE alone starts a write; repeated next calls reuse its actual outcome."""
    from jiuwenswarm.extensions_v2.event_types.session_tags import valid_tag_input

    frame = current_tag_frame()
    if frame is None or ops is None or ops.session_context != frame.context:
        raise SessionTagError("UNBOUND_INVOCATION")
    if not valid_tag_input(event.event_input):
        raise SessionTagError("INVALID_TAG_INPUT")
    if frame.failure is not None:
        raise frame.failure
    if frame.receipt is not None:
        return {"value": detached_copy(frame.receipt)}
    if frame.committing:
        raise SessionTagError("TAG_REENTRANT")
    frame.committing = True
    if frame.action == "rename":
        operation = asyncio.to_thread(
            update_session_tag, frame.context, event.event_input["tag"], frame.action, frame.generation,
            new_tag=event.event_input["new_tag"],
        )
    else:
        operation = asyncio.to_thread(
            update_session_tag, frame.context, event.event_input["tag"], frame.action, frame.generation,
        )
    worker = asyncio.create_task(operation)
    try:
        try:
            frame.receipt = await asyncio.shield(worker)
        except asyncio.CancelledError:
            # An accepted filesystem write cannot be cancelled by cancelling its awaiter.
            # Drain it before releasing the private frame, including repeated cancellation.
            while not worker.done():
                try:
                    # Waiting for completion must not replace cancellation with a write error.
                    await asyncio.wait((worker,))
                except asyncio.CancelledError:
                    continue
            if not worker.cancelled() and worker.exception() is None:
                frame.receipt = worker.result()
            else:
                logger.warning("session.tag write failed during cancellation; propagating cancellation")
            raise
        return {"value": detached_copy(frame.receipt)}
    except BaseException as failure:
        frame.failure = failure
        raise
    finally:
        frame.committing = False


class SessionTagService:
    """Dispatch bound queries and mutations from live package Handler invocations."""

    def __init__(self, bus: ExtensionEventBus, *, invocation_guard: Callable[[EventHandlerOps], bool]) -> None:
        self.bus = bus
        self._invocation_guard = invocation_guard

    def _context(self, ops: EventHandlerOps) -> SessionContext:
        if ops.session_context is None or not self._invocation_guard(ops):
            raise SessionTagError("UNBOUND_INVOCATION")
        return ops.session_context

    async def tags(self, ops: EventHandlerOps) -> list[str]:
        """Read via session.tags, permitting validated query views and denials."""
        context = self._context(ops)
        frames = tuple(frame for frame in _READS.get() if frame.active)
        if any(frame.context.session_id == context.session_id for frame in frames):
            raise SessionTagError("TAG_REENTRANT")
        frame = _TagFrame(context, "read", asyncio.current_task())
        token = _READS.set((*frames, frame))
        try:
            # Authorize before USER short-circuiting; never mask a wrong owner as empty.
            await asyncio.to_thread(read_session_tags, context)
            output = await self.bus.trigger(Event(SESSION_TAGS_EVENT, MappingProxyType({})), context)
            if not valid_tags_output(output):
                raise SessionTagError("INVALID_TAG_RESULT")
            self._context(ops)
            if "deny" in output:
                raise SessionTagDenied(output["deny"].strip())
            return detached_copy(output["value"])
        finally:
            frame.active = False
            _READS.reset(token)

    async def tag(
        self, ops: EventHandlerOps, tag: str, *, action: TagAction = "add", new_tag: str | None = None,
    ) -> SessionTagResult:
        """Mutate one label through policy and return only a real CORE receipt."""
        context = self._context(ops)
        arguments = normalize_tag_input(tag, action, new_tag=new_tag)
        if current_tag_frame() is not None:
            raise SessionTagError("TAG_REENTRANT")
        _, generation = await asyncio.to_thread(session_tag_snapshot, context)
        frame = _TagFrame(context, action, asyncio.current_task(), generation, source_tag=arguments["tag"])
        token = _FRAME.set(frame)
        try:
            try:
                output = await self.bus.trigger(
                    Event(SESSION_TAG_EVENT, arguments), context,
                )
            except Exception:
                if frame.receipt is None:
                    raise
                logger.warning("session.tag policy failed after commit; retaining real receipt")
                return detached_copy(frame.receipt)
            if frame.receipt is not None:
                return detached_copy(frame.receipt)
            if not valid_tag_output(output):
                raise SessionTagError("INVALID_TAG_RESULT")
            if "deny" in output:
                raise SessionTagDenied(output["deny"].strip())
            raise SessionTagError("UNCOMMITTED_RESULT")
        finally:
            frame.active = False
            _FRAME.reset(token)
