# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default Session state query; runtime state is owned by AgentRuntime."""

from __future__ import annotations

from typing import TYPE_CHECKING

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
from jiuwenswarm.extensions_v2.query_dispatch import require_query_context

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.session.query_state import SessionStateReader


async def session_state_core(
    event: Event, ops: EventHandlerOps | None, next_handler: EventNext,
    *, reader: SessionStateReader | None = None,
) -> dict:
    """Read the bound Session, never invoking the public state Ops recursively."""
    del event, next_handler
    context = require_query_context(ops)
    if reader is None:
        raise SessionQueryError("STATE_UNAVAILABLE")
    return {"value": await reader.read(context)}
