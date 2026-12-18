# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default receipt for the host's session.measure notification."""

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.event_types.session_measure import SessionMeasureResult


async def session_measure_core(
    event: Event, ops: EventHandlerOps | None, next_handler: EventNext,
) -> SessionMeasureResult:
    """Echo the change list without re-reading or modifying session usage."""
    del ops, next_handler
    return {"changed": list(event.event_input["changed"])}
