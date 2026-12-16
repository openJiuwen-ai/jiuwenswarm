# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default for a custom method not implemented by any continuing Handler."""

from openjiuwen.core.events import Event, EventHandlerOps, EventNext


async def request_method_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    """Return an explicit miss; never forward names to a host RPC or Python call."""
    del event, ops, next_handler
    return {"error": {"code": "METHOD_NOT_FOUND", "message": "No extension handled the custom method"}}
