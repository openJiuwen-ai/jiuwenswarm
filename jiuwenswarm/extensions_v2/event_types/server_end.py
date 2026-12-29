# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Input, CORE receipt and registration for the Worker server end event."""

from dataclasses import dataclass

from openjiuwen.core.events import ExtensionEventBus

SERVER_END = "server.end"


@dataclass(frozen=True, slots=True)
class ServerEndInput:
    reason: str = "worker_exit"


@dataclass(frozen=True, slots=True)
class ServerEndOutput:
    completed: bool = True


def register_server_end_event(bus: ExtensionEventBus) -> None:
    async def core(event, ops, next_handler):
        return ServerEndOutput()

    bus.register_event_type(
        SERVER_END, lambda value, pattern: not pattern, core,
        input_validator=lambda value: isinstance(value, ServerEndInput),
        output_validator=lambda value: isinstance(value, ServerEndOutput),
    )
