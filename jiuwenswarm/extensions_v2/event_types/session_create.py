# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Hook for new sessions before the host first persists their metadata."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from openjiuwen.core.events import Event, EventHandler, EventHandlerOps, EventNext, ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

logger = logging.getLogger(__name__)
SESSION_CREATE_EVENT = "session.create"


@dataclass(frozen=True, slots=True)
class SessionCreateEventInput:
    """Read-only creation details. The host binds the allocated ID to the session context."""

    mode: str
    work_mode: str


@dataclass(frozen=True, slots=True)
class SessionCreateDenied:
    deny: str


def validate_session_create_input(value: object) -> bool:
    # A false validator result would skip the policy and continue with the original input.
    if not isinstance(value, SessionCreateEventInput):
        raise TypeError("session.create requires SessionCreateEventInput")
    return True


def creation_handler(handler: EventHandler) -> EventHandler:
    """The bus skips failed handlers. A failed create policy must stop creation."""
    async def decide(event: Event, ops: EventHandlerOps, next_handler: EventNext):
        try:
            return await handler(event, ops, next_handler)
        except Exception as exc:
            logger.warning("session.create handler failed (%s)", exc.__class__.__name__)
            return SessionCreateDenied("session.create handler failed")

    return decide


async def session_create_core(
    event: Event, ops: EventHandlerOps | None, next_handler: EventNext,
) -> bool:
    """Allow creation by default. Only the provisioner can persist the session."""
    return True


def register_session_create_event(bus: ExtensionEventBus) -> None:
    bus.register_event_type(
        SESSION_CREATE_EVENT, match_pattern_subset, session_create_core,
        input_validator=validate_session_create_input,
    )
