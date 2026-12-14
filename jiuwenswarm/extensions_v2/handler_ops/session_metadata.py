# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Register a closed, no-argument metadata query proxy for live package calls."""

from __future__ import annotations

from collections.abc import Callable

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE, Event, EventHandlerOps, EventHandlerOpsBuilder,
    EventNext, ExtensionEventBus, HandlerLevel,
)

from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
from jiuwenswarm.extensions_v2.query_dispatch import dispatch_session_query


def register_metadata_ops(
    bus: ExtensionEventBus, invocation_guard: Callable[[EventHandlerOps], bool] | None,
) -> None:
    """Capture the host bus/guard before the one-time Ops catalog build."""
    async def metadata(ops: EventHandlerOps) -> object:
        if invocation_guard is None or not invocation_guard(ops):
            raise SessionQueryError("METADATA_UNBOUND_INVOCATION")
        value = await dispatch_session_query(bus, ops, "session.metadata", {})
        if not invocation_guard(ops):
            raise SessionQueryError("METADATA_UNBOUND_INVOCATION")
        return value

    async def build(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> EventHandlerOpsBuilder:
        del ops
        builder = await next_handler(event)
        if not isinstance(builder, EventHandlerOpsBuilder):
            raise TypeError("ops.build must return EventHandlerOpsBuilder")
        builder.add_namespace("session")
        builder.add_method("session", "metadata", metadata)
        return builder

    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build, {}, HandlerLevel.BUILTIN)
