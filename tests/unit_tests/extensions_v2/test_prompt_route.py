"""The prompt.route contract: keep CORE, fixed input, live-scope output and field rules."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel, SessionContext

from jiuwenswarm.extensions_v2.bootstrap import register_event_types
from jiuwenswarm.extensions_v2.event_types.prompt_route import (
    PROMPT_ROUTE_BLOCKERS,
    PROMPT_ROUTE_EVENT,
    PromptRouteInput,
    PromptRouteInvocation,
    PromptRouteResult,
    bind_prompt_route_invocation,
    register_prompt_route_events,
    valid_prompt_route_input,
    valid_prompt_route_output,
    valid_prompt_route_result,
)

FACTS = PromptRouteInput(
    query="Plan a release with three teams",
    requested_mode="agent.code.normal",
    stored_mode="agent.code.normal",
)
SESSION = SessionContext("session-1", cwd=None, metadata={"request_id": "req-1", "channel_id": "web"})


async def _bus() -> ExtensionEventBus:
    bus = ExtensionEventBus()
    register_prompt_route_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return bus


async def _route(bus: ExtensionEventBus, facts: PromptRouteInput = FACTS) -> PromptRouteResult:
    """Trigger the event the way the host does: inside a live invocation owned by this task."""
    state = PromptRouteInvocation(facts, owner=asyncio.current_task())
    with bind_prompt_route_invocation(state):
        return await bus.trigger(Event(PROMPT_ROUTE_EVENT, facts), SESSION)


@pytest.mark.asyncio
async def test_core_keeps_the_stored_route() -> None:
    assert await _route(await _bus()) == PromptRouteResult()


@pytest.mark.asyncio
async def test_a_trigger_without_the_host_scope_is_refused() -> None:
    bus = await _bus()
    with pytest.raises(Exception, match="input"):
        await bus.trigger(Event(PROMPT_ROUTE_EVENT, FACTS), SESSION)


@pytest.mark.asyncio
async def test_the_scope_belongs_to_one_live_task() -> None:
    decision = PromptRouteResult(decision="switch", route="team")
    state = PromptRouteInvocation(FACTS, owner=asyncio.current_task())
    with bind_prompt_route_invocation(state):
        assert valid_prompt_route_input(FACTS) is True
        assert valid_prompt_route_output(decision) is True
        # A task started by a handler copies the context but is not the owner.
        other = asyncio.create_task(_check_in_child(decision))
        assert await other == (False, False)
        state.active = False
        assert valid_prompt_route_input(FACTS) is False
        assert valid_prompt_route_output(decision) is False
    assert valid_prompt_route_input(FACTS) is False


async def _check_in_child(decision: PromptRouteResult) -> tuple[bool, bool]:
    return valid_prompt_route_input(FACTS), valid_prompt_route_output(decision)


class _ResultSubclass(PromptRouteResult):
    pass


class _Text(str):
    pass


@pytest.mark.parametrize("result, valid", [
    (PromptRouteResult(), True),
    (PromptRouteResult(decision="switch", route="team"), True),
    (PromptRouteResult(decision="switch", route="agent"), True),
    (PromptRouteResult(decision="deny", code="MODE_ROUTER_ERROR", message="The router failed."), True),
    (PromptRouteResult(decision="deny", code="X", message="x" * 512), True),
    (PromptRouteResult(decision="keep", route="team"), False),
    (PromptRouteResult(decision="keep", code="X", message="no"), False),
    (PromptRouteResult(decision="switch"), False),
    (PromptRouteResult(decision="switch", route="ptc"), False),
    (PromptRouteResult(decision="switch", route=["team"]), False),
    (PromptRouteResult(decision="switch", route=_Text("team")), False),
    (PromptRouteResult(decision="switch", route="team", code="X"), False),
    (PromptRouteResult(decision="deny", code="X"), False),
    (PromptRouteResult(decision="deny", message="no code"), False),
    (PromptRouteResult(decision="deny", code="lower_case", message="no"), False),
    (PromptRouteResult(decision="deny", code="A" * 65, message="no"), False),
    (PromptRouteResult(decision="deny", code=b"X", message="no"), False),
    (PromptRouteResult(decision="deny", code="X", message="   "), False),
    (PromptRouteResult(decision="deny", code="X", message="x" * 513), False),
    (PromptRouteResult(decision="deny", code="X", message="no", route="agent"), False),
    (PromptRouteResult(decision="maybe"), False),
    (PromptRouteResult(decision=1), False),
    (PromptRouteResult(decision=["keep"]), False),
    (_ResultSubclass(), False),
    ({"decision": "keep"}, False),
    (None, False),
])
def test_result_fields_must_form_one_decision(result, valid) -> None:
    assert valid_prompt_route_result(result) is valid


@pytest.mark.parametrize("facts", [
    replace(FACTS, query="   "),
    replace(FACTS, requested_mode="ptc.code.normal"),
    replace(FACTS, stored_mode=""),
    replace(FACTS, blocker="unknown"),
    replace(FACTS, first_prompt=1),
])
@pytest.mark.asyncio
async def test_input_fields_are_checked_even_for_the_original(facts) -> None:
    state = PromptRouteInvocation(facts, owner=asyncio.current_task())
    with bind_prompt_route_invocation(state):
        assert valid_prompt_route_input(facts) is False


def test_no_running_task_is_never_the_owner() -> None:
    with bind_prompt_route_invocation(PromptRouteInvocation(FACTS, owner=None)):
        assert valid_prompt_route_input(FACTS) is False
        assert valid_prompt_route_output(PromptRouteResult()) is False


def test_blocker_codes_are_the_documented_ones() -> None:
    assert PROMPT_ROUTE_BLOCKERS == (
        "enterprise", "agent_group", "external_agent", "scheduled_task",
        "app_role", "agent_template", "expert_chat", "busy",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", [
    PromptRouteResult(decision="switch", route="team"),
    PromptRouteResult(decision="deny", code="MODE_ROUTER_ERROR", message="The router failed."),
])
async def test_a_user_handler_decides(decision) -> None:
    bus = await _bus()
    seen = []

    async def route(event, ops, _next_handler):
        seen.append((event.event_input, ops.session_context.metadata["request_id"]))
        return decision

    bus.register_event_handler(PROMPT_ROUTE_EVENT, route, {}, HandlerLevel.USER)

    assert await _route(bus) == decision
    assert seen == [(FACTS, "req-1")]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["raise", "bad_combination", "not_a_result"])
async def test_a_broken_handler_is_skipped_and_the_prompt_keeps(broken) -> None:
    bus = await _bus()

    async def route(_event, _ops, _next_handler):
        if broken == "raise":
            raise RuntimeError("router down")
        if broken == "bad_combination":
            return PromptRouteResult(decision="keep", route="team")
        return {"decision": "switch", "route": "team"}

    bus.register_event_handler(PROMPT_ROUTE_EVENT, route, {}, HandlerLevel.USER)

    assert await _route(bus) == PromptRouteResult()


@pytest.mark.asyncio
async def test_a_handler_cannot_forward_changed_facts() -> None:
    """An outer handler that rewrites the facts is skipped; inner handlers see the host's input."""
    bus = await _bus()
    busy = replace(FACTS, blocker="busy")
    seen = []

    async def outer(event, _ops, next_handler):
        return await next_handler(Event(PROMPT_ROUTE_EVENT, replace(event.event_input, blocker="")))

    async def inner(event, _ops, next_handler):
        seen.append(event.event_input.blocker)
        return await next_handler(event)

    bus.register_event_handler(PROMPT_ROUTE_EVENT, outer, {}, HandlerLevel.USER)
    bus.register_event_handler(PROMPT_ROUTE_EVENT, inner, {}, HandlerLevel.USER)

    assert await _route(bus, busy) == PromptRouteResult()
    assert seen == ["busy"]


def test_bootstrap_registers_prompt_route() -> None:
    bus = ExtensionEventBus()
    register_event_types(bus, SimpleNamespace(register_event_types=lambda _bus: None))

    async def route(event, _ops, next_handler):
        return await next_handler(event)

    # Registering a handler fails for an event type the host does not know.
    bus.register_event_handler(PROMPT_ROUTE_EVENT, route, {}, HandlerLevel.USER)
