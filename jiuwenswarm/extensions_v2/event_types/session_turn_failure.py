# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host event that reports a conversation turn which ended in a terminal error.

The request layer publishes this notification once the error frame has been
sent to the client, so a plugin can offer feedback for the failed turn without
changing how the error itself is delivered or recorded.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass

from openjiuwen.core.events import (
    Event,
    EventHandlerOps,
    EventNext,
    ExtensionEventBus,
    SessionContext,
)

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

logger = logging.getLogger(__name__)

SESSION_TURN_FAILED_EVENT = "session.turn_failed"
# Marks a failed team interaction without belonging to the runtime's terminal set.
TEAM_INTERACTION_FAILED_EVENT = "team.interact.failed"
DEFAULT_ERROR = "Runtime execution failed"
MAX_TEXT_CHARS = 2000
# Payload keys that may carry the upstream reason behind the user-facing error.
# ``execution.error`` carries its text in ``message``, which may also be the reason.
_RAW_ERROR_KEYS = ("raw_error", "raw", "reason", "detail", "message")

_PENDING: set[asyncio.Task] = set()


@dataclass(frozen=True, slots=True)
class SessionTurnFailure:
    """Facts of one conversation turn that ended in a terminal error."""

    session_id: str
    request_id: str
    error: str
    code: str = ""
    raw_error: str = ""
    channel_id: str = ""
    source_event: str = ""
    background: bool = False


@dataclass(frozen=True, slots=True)
class SessionTurnFailureOutput:
    """Receipt returned by the CORE handler when no plugin consumes the event."""

    accepted: bool
    request_id: str = ""


def _text(value: object) -> str:
    return value.strip()[:MAX_TEXT_CHARS] if isinstance(value, str) else ""


def build_turn_failure(
    *,
    session_id: str,
    request_id: str,
    channel_id: str,
    event_type: str,
    ok: bool,
    payload: Mapping[str, object] | None,
    background: bool = False,
) -> SessionTurnFailure | None:
    """Build the notification for one runtime event.

    Returns ``None`` when the event is not a terminal error. The payload is
    read defensively: only the error text is required, every other field is
    taken from the payload when it is present.
    """

    from jiuwenswarm.runtime.events import TERMINAL_ERROR_EVENT_TYPES

    if ok and event_type not in TERMINAL_ERROR_EVENT_TYPES and event_type != TEAM_INTERACTION_FAILED_EVENT:
        return None
    data = payload if isinstance(payload, Mapping) else {}
    # ``chat.error`` reports its text in ``error``, ``execution.error`` in ``message``.
    error = _text(data.get("error")) or _text(data.get("message")) or DEFAULT_ERROR
    raw_error = ""
    for key in _RAW_ERROR_KEYS:
        raw_error = _text(data.get(key))
        if raw_error:
            break
    return SessionTurnFailure(
        session_id=str(session_id or ""),
        request_id=str(request_id or ""),
        error=error,
        code=_text(data.get("code")),
        raw_error="" if raw_error == error else raw_error,
        channel_id=str(channel_id or ""),
        source_event=str(event_type or ""),
        background=background,
    )


async def session_turn_failure_core(
    event: Event,
    ops: EventHandlerOps | None,
    next_handler: EventNext,
) -> SessionTurnFailureOutput:
    """Validate the payload; prompting the user is a plugin concern."""

    del ops, next_handler
    failure = event.event_input
    if not isinstance(failure, SessionTurnFailure):
        raise TypeError(f"{SESSION_TURN_FAILED_EVENT} requires SessionTurnFailure")
    return SessionTurnFailureOutput(accepted=True, request_id=failure.request_id)


def register_session_turn_failure_event(bus: ExtensionEventBus) -> None:
    """Register the host event type and its CORE handler."""

    bus.register_event_type(SESSION_TURN_FAILED_EVENT, match_pattern_subset, session_turn_failure_core)


def notify_turn_failure(
    failure: SessionTurnFailure,
    *,
    metadata: Mapping[str, object] | None = None,
) -> asyncio.Task | None:
    """Schedule the notification on a background task.

    The failing request never waits for plugins and is never affected by them:
    a missing bus, a missing running loop or a failing handler is logged and
    swallowed. Plugins read ``metadata["ws_id"]`` to answer the browser
    connection which issued the request, when the request carried one.
    """

    if not failure.session_id:
        return None
    try:
        from jiuwenswarm.extensions_v2.assembly import get_extension_bus

        bus = get_extension_bus()
    except Exception:  # noqa: BLE001 - reporting must not break the failing request
        logger.debug("[ExtensionsV2] turn failure notification skipped: bus unavailable", exc_info=True)
        return None
    if bus is None:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    context = SessionContext(session_id=failure.session_id, metadata=dict(metadata or {}))
    task = loop.create_task(_dispatch(bus, failure, context))
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)
    return task


async def _dispatch(bus: ExtensionEventBus, failure: SessionTurnFailure, context: SessionContext) -> None:
    try:
        await bus.trigger(Event(SESSION_TURN_FAILED_EVENT, failure), context)
    except Exception:  # noqa: BLE001 - a plugin failure must not break the failing request
        logger.debug("[ExtensionsV2] turn failure event failed", exc_info=True)
