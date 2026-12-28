# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default label queries and mutations through existing session storage."""

import asyncio

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError
from jiuwenswarm.server.runtime.session.session_tags import read_session_tags, update_session_tag


async def session_tags_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    del event, next_handler
    if ops is None or ops.session_context is None:
        raise SessionTagError("UNBOUND_INVOCATION")
    return {"value": await asyncio.to_thread(read_session_tags, ops.session_context)}


async def session_tag_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    del next_handler
    if ops is None or ops.session_context is None:
        raise SessionTagError("UNBOUND_INVOCATION")
    arguments = event.event_input
    return {"value": await asyncio.to_thread(
        update_session_tag, ops.session_context, arguments["tag"], arguments["action"],
        new_tag=arguments.get("new_tag"),
    )}
