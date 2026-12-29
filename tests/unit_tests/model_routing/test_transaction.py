"""Exercise the production dispatcher including its failed-handler continuation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openjiuwen.core.events import Event, OPS_BUILD_EVENT_TYPE, PackageMetadata

from jiuwenswarm.extensions_v2.assembly import _AgentServerEventBus
from jiuwenswarm.extensions_v2.event_types.model_before_bind import (
    Candidate, EVENT, PACKAGE, Recommendation, SUBSCRIPTION,
    register_model_before_bind_event, subscription,
)
from jiuwenswarm.extensions_v2.handler_ops.model import model_select, register_model_ops


async def setup(callback):
    bus = _AgentServerEventBus()
    register_model_before_bind_event(bus)
    register_model_ops(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    handle = bus.register_event_handler(EVENT, callback, {}, package_metadata=PackageMetadata(PACKAGE))
    runtime = Mock()
    runtime.get_active.return_value = SimpleNamespace(generation=1, domain="agentserver")
    runtime.published_handlers.return_value = (handle,)
    runtime.invocation_generation.return_value = 1
    runtime.is_active_invocation.return_value = True
    models = [Candidate(name, name, "openai", 4096, "v1") for name in "abc"]
    tx = Recommendation(runtime, subscription(runtime, bus), "s", models[0], lambda: models, "test", {})
    return bus, tx, models


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "normal", "throw_before", "throw_after", "skip", "forged", "duplicate", "conflict",
    "child", "expired", "late", "revoke", "other", "retire", "unpublished",
])
async def test_commit_requires_live_terminal_and_ack(case):
    calls = []

    async def callback(event, ops, forward):
        calls.append(event.event_input.input_text)
        if case == "late":
            await forward(event)
        proposed = ops.model.select("b", "complex_task")
        result = await asyncio.create_task(proposed) if case == "child" else await proposed
        if case in ("child", "late"):
            calls.append(result["status"])
            return {"status": "default"}
        if case == "duplicate":
            duplicate = await ops.model.select("b", "complex_task")
            calls.append(duplicate["status"])
        if case == "conflict":
            await ops.model.select("c", "complex_task")
        if case == "throw_before":
            raise ValueError("before")
        if case != "skip":
            await forward(event)
        if case == "throw_after":
            raise ValueError("after")
        if case == "expired":
            tx.deadline = 0
        if case == "revoke":
            models.pop(1)
        if case == "retire":
            tx.runtime.get_active.return_value.generation += 1
        return {"status": "ack", "proposal_id": "bad" if case == "forged" else result["proposal_id"]}

    bus, tx, models = await setup(callback)
    if case == "unpublished":
        bus.unregister_event_handler(tx.runtime.published_handlers()[0])
    if case == "other":
        for package, pattern in [("other", {}), (PACKAGE, {SUBSCRIPTION: "spoof"})]:
            with pytest.raises(ValueError):
                bus.register_event_handler(EVENT, callback, pattern, package_metadata=PackageMetadata(package))
    try:
        chosen = await tx.resolve(bus, 2)
    except Exception:
        # Invalidated transactions are rejected by the bus output validator.
        if case not in {"retire", "expired", "conflict"}:
            raise
        chosen = None
    assert chosen == (models[1] if case in ("normal", "duplicate", "other") else None)
    assert not tx.open
    assert calls.count("test") == int(case != "unpublished")
    if case in ("child", "late"):
        assert calls[-1] == "rejected"
    if case == "duplicate":
        assert calls[-1] == "duplicate"
    assert (await model_select(None, "b", "complex_task"))["status"] == "rejected"


@pytest.mark.asyncio
async def test_timeout_and_cancellation():
    entered = asyncio.Event()

    async def callback(event, ops, forward):
        entered.set()
        await asyncio.sleep(10)

    bus, tx, _ = await setup(callback)
    with pytest.raises(asyncio.TimeoutError):
        await tx.resolve(bus, 0.02)
    assert not tx.open
    entered.clear()
    bus, tx, _ = await setup(callback)
    task = asyncio.create_task(tx.resolve(bus, 5))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not tx.open
