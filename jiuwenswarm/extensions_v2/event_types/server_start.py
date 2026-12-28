# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Notification sent when a Worker first opens request admission."""

from dataclasses import dataclass

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

SERVER_START = "server.start"


@dataclass(frozen=True, slots=True)
class ServerStartInput:
    """Worker lifecycle information, independent of any session."""

    reason: str = "worker_start"


@dataclass(frozen=True, slots=True)
class ServerStartOutput:
    """Acknowledge delivery without changing Worker readiness."""

    completed: bool = True


def register_server_start_event(bus: ExtensionEventBus) -> None:
    """Register the notification and its default receipt."""

    async def core(event: Event, ops: EventHandlerOps, next_handler: EventNext) -> ServerStartOutput:
        return ServerStartOutput()

    bus.register_event_type(
        SERVER_START, match_pattern_subset, core,
        input_validator=lambda value: isinstance(value, ServerStartInput),
        output_validator=lambda value: isinstance(value, ServerStartOutput),
    )
