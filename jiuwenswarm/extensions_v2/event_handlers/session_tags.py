# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default label queries and one real persistence boundary."""

import asyncio

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError
from jiuwenswarm.extensions_v2.session_tags.dispatch import commit_tag
from jiuwenswarm.server.runtime.session.session_tags import read_session_tags


async def session_tags_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    del event, next_handler
    if ops is None or ops.session_context is None:
        raise SessionTagError("UNBOUND_INVOCATION")
    return {"value": await asyncio.to_thread(read_session_tags, ops.session_context)}


async def session_tag_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    del next_handler
    return await commit_tag(event, ops)
