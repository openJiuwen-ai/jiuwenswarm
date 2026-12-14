# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default for a custom method not implemented by any continuing Handler."""

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.request_methods.dispatch import require_method_context


async def request_method_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    """Return an explicit miss; never forward names to a host RPC or Python call."""
    del event, next_handler
    require_method_context(ops)
    return {"error": {"code": "METHOD_NOT_FOUND", "message": "No extension handled the custom method"}}
