# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Pre-execution custom chat parameter contract and identity CORE."""

from __future__ import annotations

from dataclasses import dataclass

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, ExtensionEventBus

from jiuwenswarm.common.schema.chat_params import ChatParams, ChatParamsError, freeze_chat_params
from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

CHAT_PARAMS_EVENT = "chat.params"


@dataclass(frozen=True, slots=True)
class ChatParamsInput:
    params: ChatParams

    def __post_init__(self) -> None:
        object.__setattr__(self, "params", freeze_chat_params(self.params))


@dataclass(frozen=True, slots=True)
class ChatParamsResult:
    params: ChatParams

    def __post_init__(self) -> None:
        object.__setattr__(self, "params", freeze_chat_params(self.params))


@dataclass(frozen=True, slots=True)
class ChatParamsDenied:
    deny: str


def valid_chat_params_input(value: object) -> bool:
    if not isinstance(value, ChatParamsInput):
        return False
    try:
        freeze_chat_params(value.params)
    except ChatParamsError:
        return False
    return True


def valid_chat_params_output(value: object) -> bool:
    if isinstance(value, ChatParamsDenied):
        return isinstance(value.deny, str) and 0 < len(value.deny.strip()) <= 512
    if not isinstance(value, ChatParamsResult):
        return False
    try:
        freeze_chat_params(value.params)
    except ChatParamsError:
        return False
    return True


async def chat_params_core(
    event: Event, ops: EventHandlerOps | None, next_handler: EventNext,
) -> ChatParamsResult:
    """Prepare a candidate; binding happens after the entire chain returns."""
    del ops, next_handler
    return ChatParamsResult(params=event.event_input.params)


def register_chat_params_events(bus: ExtensionEventBus) -> None:
    bus.register_event_type(
        CHAT_PARAMS_EVENT, match_pattern_subset, chat_params_core,
        input_validator=valid_chat_params_input,
        output_validator=valid_chat_params_output,
    )
