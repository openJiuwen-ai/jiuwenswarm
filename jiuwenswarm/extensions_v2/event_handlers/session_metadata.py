# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default metadata query handler over the existing platform reader."""

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.query_dispatch import require_query_context
from jiuwenswarm.server.runtime.session.query_metadata import read_session_metadata_view


async def session_metadata_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> dict:
    """Read the bound identity; never call the public metadata Ops recursively."""
    del event, next_handler
    return {"value": await read_session_metadata_view(require_query_context(ops))}
