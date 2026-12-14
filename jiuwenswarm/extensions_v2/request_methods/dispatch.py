# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Task-scoped method dispatch with trusted session binding and recursion limits."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass

from openjiuwen.core.events import Event, EventHandlerOps, ExtensionEventBus, SessionContext

from jiuwenswarm.extensions_v2.event_types.request_method import (
    REQUEST_METHOD_EVENT, JsonValue, RequestMethodError, normalize_request_input, normalize_request_output,
)

MAX_METHOD_DEPTH = 16


@dataclass(slots=True)
class _MethodFrame:
    bus: ExtensionEventBus
    method: str
    context: SessionContext | None
    task: asyncio.Task
    active: bool = True


_FRAMES: ContextVar[tuple[_MethodFrame, ...]] = ContextVar("request_method_frames", default=())


def current_method_frame() -> _MethodFrame | None:
    """Return only this task's live innermost request, never an inherited caller."""
    frames = _FRAMES.get()
    if not frames:
        return None
    frame = frames[-1]
    return frame if frame.active and frame.task is asyncio.current_task() else None


def require_method_context(ops: EventHandlerOps | None) -> None:
    """Check that CORE is handling the context fixed by the host dispatcher."""
    frame = current_method_frame()
    if frame is None or ops is None or ops.session_context != frame.context:
        raise RequestMethodError("UNBOUND_INVOCATION")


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
        RequestMethodError: Input, recursion, result or business failure.
    """
    if session_context is not None and not isinstance(session_context, SessionContext):
        raise RequestMethodError("INVALID_METHOD_CONTEXT")
    request = normalize_request_input(method, args)
    frames = tuple(frame for frame in _FRAMES.get() if frame.active)
    if any(frame.bus is bus and frame.method == method for frame in frames):
        raise RequestMethodError("METHOD_REENTRANT")
    if len(frames) >= MAX_METHOD_DEPTH:
        raise RequestMethodError("METHOD_DEPTH_EXCEEDED")
    frame = _MethodFrame(bus, method, session_context, asyncio.current_task())
    token = _FRAMES.set((*frames, frame))
    try:
        output = await bus.trigger(Event(REQUEST_METHOD_EVENT, request), session_context)
        result = normalize_request_output(output)
        if "error" in result:
            raise RequestMethodError(result["error"]["code"], result["error"]["message"])
        return result["value"]
    finally:
        frame.active = False
        _FRAMES.reset(token)
