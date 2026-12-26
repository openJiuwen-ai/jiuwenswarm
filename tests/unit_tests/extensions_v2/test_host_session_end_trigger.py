# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session runtime release publishes the host-owned session.end event."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openjiuwen.core.events import Event, ExtensionEventBus
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE, HandlerLevel

import jiuwenswarm.extensions_v2.assembly as extension_assembly
import jiuwenswarm.server.runtime.session.session_metadata as session_metadata
from jiuwenswarm.extensions_v2.compat import host_api
from jiuwenswarm.extensions_v2.event_types.session_end import SESSION_END_EVENT, register_session_end_event


@pytest.mark.asyncio
async def test_session_end_notifies_packages_with_trusted_context(monkeypatch) -> None:
    seen = []

    async def observe(event, ops, next_handler):
        seen.append((event.event_input, ops.session_context))
        return await next_handler(event)

    bus = ExtensionEventBus()
    register_session_end_event(bus)
    bus.register_event_handler(SESSION_END_EVENT, observe, {}, HandlerLevel.USER)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    runtime = SimpleNamespace(
        active_packages=lambda: (),
        begin_calls=lambda package_ids: None,
        end_calls=lambda package_ids: None,
    )
    manager = SimpleNamespace(
        initialized=True,
        registry=SimpleNamespace(runtime=runtime),
    )
    monkeypatch.setattr(extension_assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(extension_assembly, "get_extension_manager", lambda: manager)
    monkeypatch.setattr(
        session_metadata,
        "get_session_metadata",
        lambda session_id, **_kwargs: {"project_dir": "C:/work/project"},
    )

    completed = await host_api.notify_session_end("session-end", reason="clear")

    assert completed is True
    assert len(seen) == 1
    event_input, context = seen[0]
    assert event_input.reason == "clear"
    assert event_input.sessionId == "session-end"
    assert event_input.resume.id == "session-end"
    assert context.session_id == "session-end"
    assert context.metadata["project_root"] == "C:/work/project"
