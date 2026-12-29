# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default label queries and mutations before and after the first session save."""

import asyncio

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError, normalize_tag_input
from jiuwenswarm.server.runtime.session.session_tags import (
    apply_session_tag, pending_tags, read_session_tags, update_session_tag,
)


async def session_tags_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    del event, next_handler
    if ops is None or ops.session_context is None:
        raise SessionTagError("UNBOUND_INVOCATION")
    tags = pending_tags(ops.session_context)
    if tags is not None:
        return {"value": list(tags)}
    return {"value": await asyncio.to_thread(read_session_tags, ops.session_context)}


async def session_tag_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    del next_handler
    if ops is None or ops.session_context is None:
        raise SessionTagError("UNBOUND_INVOCATION")
    arguments = event.event_input
    tags = pending_tags(ops.session_context)
    if tags is not None:
        # EventNext validates rewrites but passes the original text to CORE.
        arguments = normalize_tag_input(arguments["tag"], arguments["action"], new_tag=arguments.get("new_tag"))
        # Finish in the handler task so no worker thread can outlive creation.
        return {"value": apply_session_tag(tags, arguments)}
    return {"value": await asyncio.to_thread(
        update_session_tag, ops.session_context, arguments["tag"], arguments["action"],
        new_tag=arguments.get("new_tag"),
    )}
