# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Trigger a custom method event with the host-provided session context."""

from __future__ import annotations

from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext

from jiuwenswarm.extensions_v2.event_types.request_method import (
    REQUEST_METHOD_EVENT, JsonValue, RequestMethodError, normalize_request_input, normalize_request_output,
)


async def dispatch_request_method(
    bus: ExtensionEventBus,
    method: str,
    args: object = None,
    *,
    session_context: SessionContext | None = None,
) -> JsonValue:
    """Run one custom method and return its independent JSON value.

    Args:
        bus: The host-owned bus with request.method registered.
        method: A qualified custom name such as example.sum.
        args: JSON arguments for the selected extension implementation.
        session_context: Trusted host binding; None supports sessionless methods.

    Raises:
        RequestMethodError: Input, result or business failure.
    """
    if session_context is not None and not isinstance(session_context, SessionContext):
        raise RequestMethodError("INVALID_METHOD_CONTEXT")
    request = normalize_request_input(method, args)
    output = await bus.trigger(Event(REQUEST_METHOD_EVENT, request), session_context)
    result = normalize_request_output(output)
    if "error" in result:
        raise RequestMethodError(result["error"]["code"], result["error"]["message"])
    return result["value"]
