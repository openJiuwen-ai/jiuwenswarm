# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Contribute ops.request methods through the existing ops.build catalog."""

from collections.abc import Callable
from typing import Any

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE, Event, EventHandlerOps, EventHandlerOpsBuilder, EventNext, ExtensionEventBus, HandlerLevel,
)

from jiuwenswarm.extensions_v2.event_types.request_method import JsonValue, RequestMethodError
from jiuwenswarm.extensions_v2.request_methods.dispatch import dispatch_request_method
from jiuwenswarm.runtime.context import current_chat_params, current_request_ext


def register_request_ops(
    bus: ExtensionEventBus,
    *,
    invocation_guard: Callable[[EventHandlerOps], bool],
) -> None:
    """Register the BUILTIN catalog contribution before Registry initializes Ops."""
    async def params(ops: EventHandlerOps) -> dict[str, Any]:
        """Read the confirmed request snapshot, independently of the triggering event."""
        if not invocation_guard(ops):
            raise RuntimeError("UNBOUND_INVOCATION")
        snapshot = current_chat_params.get()
        if snapshot is None:
            raise RuntimeError("REQUEST_CONTEXT_REQUIRED")
        context = ops.session_context
        if context is not None:
            # Nested events may switch sessions or provide only part of the identity.
            identity = context.metadata
            if (
                context.session_id != snapshot.session_id
                or identity.get("request_id", snapshot.request_id) != snapshot.request_id
                or identity.get("channel_id", snapshot.channel_id) != snapshot.channel_id
            ):
                raise RuntimeError("REQUEST_CONTEXT_REQUIRED")
        return snapshot.copy_params()

    async def method(ops: EventHandlerOps, method: str, args: object = None) -> JsonValue:
        if not invocation_guard(ops):
            raise RequestMethodError("UNBOUND_INVOCATION")
        return await dispatch_request_method(bus, method, args, session_context=ops.session_context)

    async def ext_params(ops: EventHandlerOps) -> dict[str, str]:
        """Read a filtered request-ext snapshot for the current invocation only."""
        if not invocation_guard(ops):
            raise RuntimeError("UNBOUND_INVOCATION")
        snapshot = current_request_ext.get()
        if snapshot is None:
            raise RuntimeError("REQUEST_CONTEXT_REQUIRED")
        context = ops.session_context
        if context is None:
            raise RuntimeError("REQUEST_CONTEXT_REQUIRED")
        if (
            context.session_id != snapshot.session_id
            or context.metadata.get("request_id", snapshot.request_id) != snapshot.request_id
        ):
            raise RuntimeError("REQUEST_CONTEXT_REQUIRED")
        return dict(snapshot.values)

    async def build(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> EventHandlerOpsBuilder:
        del ops
        builder = await next_handler(event)
        if not isinstance(builder, EventHandlerOpsBuilder):
            raise TypeError("ops.build must return EventHandlerOpsBuilder")
        builder.add_namespace("request")
        builder.add_method("request", "method", method)
        builder.add_method("request", "params", params)
        builder.add_method("request", "ext_params", ext_params)
        return builder

    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build, {}, HandlerLevel.BUILTIN)
