# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Current-host readers backing the seven public session queries."""

from __future__ import annotations

import pytest

from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE
from jiuwenswarm.extensions_v2.compat import host_api
from jiuwenswarm.extensions_v2.event_types.session_queries import (
    register_session_query_events,
    valid_query_output,
)


ROWS = [
    {"id": "u1", "role": "user", "request_id": "r1", "session_id": "s1", "content": "hello", "timestamp": 1},
    {
        "id": "a1", "role": "assistant", "event_type": "chat.tool_call", "request_id": "r2",
        "session_id": "s1", "content": "", "timestamp": 2,
        "tool_calls": [{"id": "call-1", "function": {"name": "lookup", "arguments": "{}"}}],
    },
    {
        "id": "t1", "role": "tool", "event_type": "chat.tool_result", "request_id": "r2",
        "session_id": "s1", "content": "result", "tool_call_id": "call-1", "timestamp": 3,
    },
    {
        "id": "a2", "role": "assistant", "event_type": "chat.final", "request_id": "r2",
        "session_id": "s1", "content": "done", "timestamp": 4,
    },
    {
        "id": "ut", "role": "assistant", "event_type": "context.usage", "request_id": "r2",
        "session_id": "s1", "content": "", "timestamp": 5, "depth": 0,
        "context_window": {"input_tokens": 50, "limit_tokens": 100},
        "parts": {"system_prompt": {"tokens": 10}},
        "measurement": {"authoritative_total": True},
    },
    {
        "id": "us", "role": "assistant", "event_type": "chat.usage_summary", "request_id": "r2",
        "session_id": "s1", "content": "", "timestamp": 6,
        "usage": {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60, "cache_tokens": 5},
    },
]


@pytest.fixture
def records(monkeypatch):
    monkeypatch.setattr(host_api, "_history_records", lambda session_id: list(ROWS))
    monkeypatch.setattr(host_api, "_has_history", lambda session_id: True)


@pytest.mark.asyncio
async def test_message_and_turn_queries_use_local_history(records) -> None:
    context = SessionContext("s1")

    messages = await host_api.read_session_query("session.messages", {}, context)
    assert valid_query_output("session.messages", {"value": messages})
    assert messages[0] == {"role": "user", "text": "hello", "toolUses": []}
    assert messages[1]["toolUses"][0]["tool_use_id"] == "call-1"
    assert messages[2]["toolResults"][0]["tool_use_id"] == "call-1"
    assert messages[3]["text"] == "done"

    turns = await host_api.read_session_query("session.turns", {}, context)
    assert turns == 1
    assert valid_query_output("session.turns", {"value": turns})

    usage = await host_api.read_session_query("session.usage", {}, context)
    assert usage == {
        "context": {"window": 100, "tokens": 50, "percent": 50},
        "rateLimits": [],
    }
    assert valid_query_output("session.usage", {"value": usage})


@pytest.mark.asyncio
async def test_usage_and_model_queries_read_trusted_context_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(host_api, "_history_records", lambda session_id: [])
    monkeypatch.setattr(host_api, "_has_history", lambda session_id: False)
    snapshot = host_api.build_usage_snapshot(
        "s1",
        context_usage={
            "session_id": "s1",
            "request_id": "r1",
            "context_window": {"input_tokens": 20, "limit_tokens": 100},
            "parts": {"memory": {"tokens": 4}},
            "measurement": {"authoritative_total": True},
        },
        turn_usage={"request_id": "r1", "usage": {"input_tokens": 20, "output_tokens": 5, "total_tokens": 25}},
        source="history",
    )
    context = SessionContext(
        "s1",
        metadata={
            host_api.SESSION_USAGE_INFO_KEY: snapshot,
            host_api.SESSION_MODEL_INFO_KEY: {"model_name": "actual-model", "source": "runtime", "activated": True},
        },
    )

    usage = await host_api.read_session_query("session.usage", {"breakdown": "summary"}, context)
    assert usage["context"]["tokens"] == 20
    assert usage["context"]["window"] == 100
    assert usage["context"]["percent"] == 20
    assert usage["context"]["breakdown"]["totalTokens"] == 4
    assert valid_query_output("session.usage", {"value": usage})

    model = await host_api.read_session_query("session.model", {}, context)
    assert model == "actual-model"
    assert valid_query_output("session.model", {"value": model})


@pytest.mark.asyncio
async def test_session_query_event_returns_live_host_answer(records) -> None:
    bus = ExtensionEventBus()
    register_session_query_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    output = await bus.trigger(Event("session.turns", {}), SessionContext("s1"))

    assert output == {"value": 1}
    assert valid_query_output("session.turns", output)


def test_message_page_is_newest_first_and_has_a_stable_cursor(records) -> None:
    page = host_api.read_session_messages("s1", limit=2)
    assert [row["id"] for row in page["messages"]] == ["us", "ut"]
    assert page["has_more"] is True
    following = host_api.read_session_messages("s1", limit=2, cursor=page["next_cursor"])
    assert [row["id"] for row in following["messages"]] == ["a2", "t1"]


@pytest.mark.asyncio
async def test_usage_nested_ops_read_event_snapshot_and_model(monkeypatch):
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.extensions_v2.event_types import context_usage
    from jiuwenswarm.extensions_v2.handler_ops.session_ops import register_session_ops

    bus = ExtensionEventBus()
    register_session_query_events(bus)
    register_session_ops(bus)
    context_usage.register_context_usage_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    result = {}

    async def capture(event, ops, next_handler):
        result["usage"] = await ops.session.usage()
        result["summary"] = await ops.session.usage(breakdown="summary")
        result["model"] = await ops.session.model()
        return await next_handler(event)

    bus.register_event_handler("context.usage.updated", capture, {})
    await context_usage.notify_context_usage(
        context_usage.ContextUsageUpdate(
            session_id="s1", request_id="r2", input_tokens=50, output_tokens=10, total_tokens=60,
            cache_tokens=5, cache_hit_rate=None, context_window_tokens=100, usage_percent=50, model="current",
        ),
        model_info=host_api.capture_runtime_model_info("current"), context_usage=ROWS[4],
    )
    assert result["usage"]["context"] == {"window": 100, "tokens": 50, "percent": 50}
    assert result["summary"]["context"]["breakdown"]["totalTokens"] == 10
    assert result["model"] == "current"


@pytest.mark.asyncio
async def test_unknown_snapshot_does_not_fall_back_to_history(monkeypatch):
    monkeypatch.setattr(host_api, "read_session_usage", lambda *_: pytest.fail("unexpected history read"))
    context = SessionContext("s1", metadata={host_api.SESSION_USAGE_INFO_KEY: None})
    result = await host_api.read_session_query("session.usage", {}, context)
    assert result["context"] == {}
