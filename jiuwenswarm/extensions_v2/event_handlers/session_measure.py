# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Default receipt for the host's session.measure notification."""

from collections.abc import Mapping
from types import MappingProxyType

from openjiuwen.core.events import Event, EventHandlerOps, EventNext


async def session_measure_core(event: Event, ops: EventHandlerOps | None, next_handler: EventNext) -> Mapping:
    """Echo the change list without re-reading or modifying session usage."""
    del ops, next_handler
    return MappingProxyType({"changed": event.event_input["changed"]})
