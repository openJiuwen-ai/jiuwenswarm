# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Contribute ops.request.method through the existing ops.build catalog."""

from collections.abc import Callable

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE, Event, EventHandlerOps, EventHandlerOpsBuilder, EventNext, ExtensionEventBus, HandlerLevel,
)

from jiuwenswarm.extensions_v2.event_types.request_method import JsonValue, RequestMethodError
from jiuwenswarm.extensions_v2.request_methods.dispatch import dispatch_request_method


def register_request_ops(
    bus: ExtensionEventBus,
    *,
    invocation_guard: Callable[[EventHandlerOps], bool] | None = None,
) -> None:
    """Register the BUILTIN catalog contribution before Registry initializes Ops."""
    async def method(ops: EventHandlerOps, method: str, args: object = None) -> JsonValue:
        if invocation_guard is not None and not invocation_guard(ops):
            raise RequestMethodError("UNBOUND_INVOCATION")
        return await dispatch_request_method(bus, method, args, session_context=ops.session_context)

    async def build(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> EventHandlerOpsBuilder:
        del ops
        builder = await next_handler(event)
        if not isinstance(builder, EventHandlerOpsBuilder):
            raise TypeError("ops.build must return EventHandlerOpsBuilder")
        builder.add_namespace("request")
        builder.add_method("request", "method", method)
        return builder

    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build, {}, HandlerLevel.BUILTIN)
