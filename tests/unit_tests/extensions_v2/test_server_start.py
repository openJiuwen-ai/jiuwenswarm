# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Worker admission and the sessionless server.start notification."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel, OPS_BUILD_EVENT_TYPE

from jiuwenswarm.extensions_v2 import assembly, bootstrap
from jiuwenswarm.extensions_v2.event_types.server_start import SERVER_START, ServerStartInput, ServerStartOutput
from jiuwenswarm.extensions_v2.handler_ops.session_ops import register_session_ops
from jiuwenswarm.server.ipc.startup import startup_acceptance
from jiuwenswarm.server.worker import service
from jiuwenswarm.server.worker.runtime_host import WorkerRuntime


@pytest_asyncio.fixture
async def bus(monkeypatch) -> ExtensionEventBus:
    bus = ExtensionEventBus()
    bootstrap.register_event_types(bus, Mock())
    register_session_ops(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    return bus


@pytest.mark.asyncio
async def test_server_start_without_subscribers(bus) -> None:
    assert await bus.trigger(Event(SERVER_START, ServerStartInput())) == ServerStartOutput(completed=True)


@pytest.mark.parametrize(
    ("pattern", "expected_calls"),
    [({}, 1), ({"reason": "worker_start"}, 1), ({"reason": "worker_exit"}, 0)],
)
@pytest.mark.asyncio
async def test_server_start_matches_reason(bus, pattern, expected_calls) -> None:
    handler = AsyncMock(return_value=ServerStartOutput())
    bus.register_event_handler(SERVER_START, handler, pattern, HandlerLevel.USER)

    await assembly.notify_server_start()

    assert handler.await_count == expected_calls


@pytest.mark.asyncio
async def test_worker_notifies_once_after_admission(bus, monkeypatch) -> None:
    incoming = asyncio.Queue()
    calls = []
    runtime = WorkerRuntime(server=object(), stop_event=asyncio.Event())
    monkeypatch.setattr(runtime, "shutdown", AsyncMock())

    async def load_runtime(host, port, signals, dispatcher, loaded, trace_state):
        loaded["runtime"] = runtime

        async def on_start(event, ops, next_handler):
            result = await next_handler(event)
            version = await ops.session.version()
            calls.append((
                dispatcher._ready, event.event_input.reason, ops.session_context, bool(version["version"]), result,
            ))
            await incoming.put({"kind": "shutdown"})
            return result

        bus.register_event_handler(SERVER_START, on_start, {}, HandlerLevel.USER)
        signals.warmup_retry("retry")
        signals.runtime_base_ready()
        signals.agent_ready()
        return runtime

    async def send(frame):
        if frame["kind"] == "hello":
            await incoming.put(startup_acceptance(frame))

    conn = SimpleNamespace(send=send, recv=incoming.get, close=AsyncMock())
    source = SimpleNamespace(start=AsyncMock(), accept=AsyncMock(return_value=conn), close=AsyncMock(), generation=1)
    monkeypatch.setattr(service, "_load_runtime", load_runtime)
    monkeypatch.setattr(service, "_reap_owned_subprocesses", Mock())
    async with asyncio.timeout(10):
        await service.serve_worker("", host="127.0.0.1", port=0, session_source=source, code_identity_value="test")
    assert calls == [(True, "worker_start", None, True, ServerStartOutput(completed=True))]
