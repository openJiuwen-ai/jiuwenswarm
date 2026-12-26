# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extension transcript notes use the local session.append event chain."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import pytest_asyncio

from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE
from jiuwenswarm.extensions_v2.compat import host_api
from jiuwenswarm.extensions_v2.event_types.session_history import register_session_history_events
from jiuwenswarm.extensions_v2.event_types.session_queries import register_session_query_events
from jiuwenswarm.extensions_v2.handler_ops.session_ops import register_session_ops
from jiuwenswarm.server.runtime.session import session_metadata, session_history


@pytest_asyncio.fixture
async def host(tmp_path: Path, monkeypatch):
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_metadata, "_METADATA_CACHE", {})
    monkeypatch.delenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", raising=False)
    session_dir = sessions / "s1"
    session_dir.mkdir(parents=True)
    (session_dir / "metadata.json").write_text(
        json.dumps({"session_id": "s1", "title": "Existing title", "mode": "agent"}),
        encoding="utf-8",
    )
    bus = ExtensionEventBus()
    register_session_history_events(bus)
    register_session_query_events(bus)
    register_session_ops(bus)
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    yield bus, session_dir, builder
    session_history.flush_session_history("s1")


@pytest.mark.asyncio
async def test_extension_note_commits_once_and_is_queryable(host) -> None:
    bus, session_dir, _ = host
    context = host_api_session_context("s1")
    message = {"id": "note-1", "role": "assistant", "content": "hello"}
    prepared, message_id, key, fingerprint = host_api.prepare_extension_append("s1", "example.package", message)

    first = await host_api.dispatch_session_append(
        bus,
        context,
        prepared,
        message_id=message_id,
        source="extension",
        append_key=key,
        fingerprint=fingerprint,
        update_metadata=False,
    )
    retry = await host_api.dispatch_session_append(
        bus,
        context,
        host_api.prepare_extension_append("s1", "example.package", message)[0],
        message_id=message_id,
        source="extension",
        append_key=key,
        fingerprint=fingerprint,
        update_metadata=False,
    )

    assert first.status == "persisted"
    assert retry.status == "duplicate"
    assert first.uuid == retry.uuid
    assert first.message_id == retry.message_id == "note-1"
    assert first.message is not None and first.message.content == [{"type": "text", "text": "hello"}]
    history_path = session_history.get_read_history_path("s1")
    stored = [json.loads(line) for line in history_path.read_text(encoding="utf-8").splitlines()]
    assert len(stored) == 1
    assert stored[0]["_session_append"]["fingerprint"] == fingerprint
    assert "_session_append" not in first.to_dict()["history_record"]

    messages = await host_api.read_session_query("session.messages", {}, context)
    assert messages[-1]["text"] == "hello"


def host_api_session_context(session_id: str):
    from openjiuwen.core.events import SessionContext

    return SessionContext(session_id)


@pytest.mark.asyncio
async def test_public_session_ops_append_and_messages(host) -> None:
    _bus, _session_dir, builder = host
    ops = builder.build(session_context=SessionContext("s1"))

    receipt = await ops.session.append({"id": "public-note", "role": "user", "content": "public note"})
    messages = await ops.session.messages()

    assert receipt["status"] == "persisted"
    assert receipt["message_id"] == "public-note"
    assert receipt["message"]["content"] == [{"type": "text", "text": "public note"}]
    assert messages[-1]["text"] == "public note"
