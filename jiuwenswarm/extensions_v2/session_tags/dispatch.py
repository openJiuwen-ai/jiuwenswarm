# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Invoke tag events with the caller's existing session binding."""

from __future__ import annotations

from collections.abc import Callable
from types import MappingProxyType

from openjiuwen.core.events import Event, EventHandlerOps, ExtensionEventBus, SessionContext

from jiuwenswarm.extensions_v2.event_types.session_tags import (
    SESSION_TAG_EVENT, SESSION_TAGS_EVENT, SessionTagDenied, SessionTagError,
    SessionTagResult, TagAction, normalize_tag_input, valid_tag_output, valid_tags_output,
)
from jiuwenswarm.extensions_v2.query_dispatch import detached_copy


class SessionTagService:
    """Dispatch bound label queries and mutations through the existing EventBus."""

    def __init__(self, bus: ExtensionEventBus, *, invocation_guard: Callable[[EventHandlerOps], bool]) -> None:
        self.bus = bus
        self._invocation_guard = invocation_guard

    def _context(self, ops: EventHandlerOps) -> SessionContext:
        if ops.session_context is None or not self._invocation_guard(ops):
            raise SessionTagError("UNBOUND_INVOCATION")
        return ops.session_context

    async def tags(self, ops: EventHandlerOps) -> list[str]:
        """Read the event chain's label view, or propagate an explicit denial."""
        context = self._context(ops)
        output = await self.bus.trigger(Event(SESSION_TAGS_EVENT, MappingProxyType({})), context)
        if not valid_tags_output(output):
            raise SessionTagError("INVALID_TAG_RESULT")
        if "deny" in output:
            raise SessionTagDenied(output["deny"].strip())
        return detached_copy(output["value"])

    async def tag(
        self, ops: EventHandlerOps, tag: str, *, action: TagAction = "add", new_tag: str | None = None,
    ) -> SessionTagResult:
        """Request a label change and return the event chain's result."""
        context = self._context(ops)
        arguments = normalize_tag_input(tag, action, new_tag=new_tag)
        output = await self.bus.trigger(Event(SESSION_TAG_EVENT, arguments), context)
        if not valid_tag_output(output):
            raise SessionTagError("INVALID_TAG_RESULT")
        if "deny" in output:
            raise SessionTagDenied(output["deny"].strip())
        return detached_copy(output["value"])
