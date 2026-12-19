# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public ``prompt.route`` contract, its keep CORE and the host invocation scope.

AgentServer fires ``prompt.route`` before a Web prompt runs. A package may keep
the stored route, switch the prompt to the other route, or deny the prompt.
The input is a set of host facts that handlers cannot replace, and outputs
count only while the host invocation that started the chain is still live.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

PROMPT_ROUTE_EVENT = "prompt.route"
PROMPT_ROUTES = ("agent", "team")
PROMPT_ROUTE_DECISIONS = ("keep", "switch", "deny")
# Reasons a prompt cannot switch, in the order the host checks them.
PROMPT_ROUTE_BLOCKERS = (
    "enterprise",
    "agent_group",
    "external_agent",
    "scheduled_task",
    "app_role",
    "agent_template",
    "expert_chat",
    "busy",
)
DENY_MESSAGE_MAX_CHARS = 512
_DENY_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


@dataclass(frozen=True, slots=True)
class PromptRouteInput:
    """Host facts about one Web prompt, fixed for the whole handler chain.

    Attributes:
        query: The prompt text.
        requested_mode: The canonical mode the request carries (agent.* or team.*).
        stored_mode: The Session's stored canonical mode; the prompt runs in
            this route unless a switch is committed.
        blocker: Why the prompt cannot switch, or an empty string when it can.
        first_prompt: Whether the Session has no history yet.
    """

    query: str
    requested_mode: str
    stored_mode: str
    blocker: str = ""
    first_prompt: bool = False


@dataclass(frozen=True, slots=True)
class PromptRouteResult:
    """One decision about a Web prompt's route.

    Attributes:
        decision: ``keep``, ``switch`` or ``deny``.
        route: The target route of a switch (``agent`` or ``team``); None otherwise.
        code: The error code of a deny; None otherwise.
        message: The user-facing reason of a deny; None otherwise.
    """

    decision: str = "keep"
    route: str | None = None
    code: str | None = None
    message: str | None = None


@dataclass
class PromptRouteInvocation:
    """Host-owned validity scope of one ``prompt.route`` trigger.

    Attributes:
        original: The input the host built; the only input the chain may carry.
        owner: The task that runs the trigger; validators reject other tasks.
        active: False once the host stopped waiting; later outputs are invalid.
    """

    original: PromptRouteInput
    owner: asyncio.Task | None = None
    active: bool = True


_INVOCATION: ContextVar[PromptRouteInvocation | None] = ContextVar(
    "prompt_route_invocation", default=None,
)


@contextmanager
def bind_prompt_route_invocation(state: PromptRouteInvocation) -> Iterator[PromptRouteInvocation]:
    """Bind ``state`` as the current invocation for the duration of one trigger.

    Args:
        state: The invocation the host created for this trigger.

    Yields:
        The bound invocation.
    """
    token = _INVOCATION.set(state)
    try:
        yield state
    finally:
        _INVOCATION.reset(token)


def _live_invocation() -> PromptRouteInvocation | None:
    state = _INVOCATION.get()
    if state is None or not state.active or state.owner is None:
        return None
    try:
        current = asyncio.current_task()
    except RuntimeError:  # no running loop: never the owner
        return None
    return state if state.owner is current else None


async def prompt_route_core(
    event: Event,
    ops: EventHandlerOps | None,
    next_handler: EventNext,
) -> PromptRouteResult:
    """Keep the stored route; routing policy belongs to extensions."""
    del ops, next_handler
    if not isinstance(event.event_input, PromptRouteInput):
        raise TypeError(f"{PROMPT_ROUTE_EVENT} requires PromptRouteInput")
    return PromptRouteResult()


def valid_prompt_route_input(value: object) -> bool:
    """Accept only the host's original input inside its live invocation."""
    state = _live_invocation()
    return bool(
        state is not None
        and value.__class__ is PromptRouteInput
        and value == state.original
        and _valid_input_fields(value)
    )


def valid_prompt_route_output(value: object) -> bool:
    """Accept a well-formed decision only while the host still waits for it."""
    return _live_invocation() is not None and valid_prompt_route_result(value)


def valid_prompt_route_result(value: object) -> bool:
    """Check the field combination of a decision, without the invocation scope.

    ``keep`` carries no other field. ``switch`` carries a route and nothing
    else. ``deny`` carries a code and a message and no route.
    """
    if value.__class__ is not PromptRouteResult:
        return False
    decision, route, code, message = value.decision, value.route, value.code, value.message
    if decision.__class__ is not str:
        return False
    if decision == "keep":
        return route is None and code is None and message is None
    if decision == "switch":
        return route.__class__ is str and route in PROMPT_ROUTES and code is None and message is None
    if decision == "deny":
        return route is None and _valid_deny_code(code) and _valid_deny_message(message)
    return False


def _valid_input_fields(value: PromptRouteInput) -> bool:
    return (
        value.query.__class__ is str
        and bool(value.query.strip())
        and _valid_mode(value.requested_mode)
        and _valid_mode(value.stored_mode)
        and value.blocker.__class__ is str
        and (value.blocker == "" or value.blocker in PROMPT_ROUTE_BLOCKERS)
        and value.first_prompt.__class__ is bool
    )


def _valid_mode(value: object) -> bool:
    return value.__class__ is str and value.partition(".")[0] in PROMPT_ROUTES


def _valid_deny_code(value: object) -> bool:
    return value.__class__ is str and _DENY_CODE.fullmatch(value) is not None


def _valid_deny_message(value: object) -> bool:
    # The same bound as other explicit refusals, such as session.send denials.
    return value.__class__ is str and 0 < len(value.strip()) <= DENY_MESSAGE_MAX_CHARS


def register_prompt_route_events(bus: ExtensionEventBus) -> None:
    """Register the host event type and its keep CORE handler."""
    bus.register_event_type(
        PROMPT_ROUTE_EVENT,
        match_pattern_subset,
        prompt_route_core,
        input_validator=valid_prompt_route_input,
        output_validator=valid_prompt_route_output,
    )
