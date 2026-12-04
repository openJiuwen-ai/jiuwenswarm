from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from openjiuwen.core.single_agent.schema.agent_card import AgentCard

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


class _Context:
    def __init__(self, token_counter):
        self._token_counter = token_counter

    def token_counter(self):
        return self._token_counter

    @staticmethod
    def get_messages():
        return [SimpleNamespace(content="hello")]


def _make_adapter(*, token_counter, tools):
    context = _Context(token_counter)
    react_agent = SimpleNamespace(
        context_engine=SimpleNamespace(get_context=lambda session_id: context),
        ability_manager=SimpleNamespace(list=lambda: tools),
    )
    instance = SimpleNamespace(
        react_agent=react_agent,
        get_context_usage=lambda session_id: {
            "total_tokens": 0,
            "context_window_tokens": 1000,
            "usage_percent": 0,
        },
    )
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._is_session_scoped_adapter = True
    adapter._instance = instance
    adapter._get_agent_system_prompt = lambda: "system prompt"
    return adapter


@pytest.mark.asyncio
async def test_context_usage_estimates_registered_tools_without_token_counter():
    adapter = _make_adapter(
        token_counter=None,
        tools=[
            SimpleNamespace(
                name="read_file",
                description="Read a file from disk",
                input_params={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            )
        ],
    )

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] > 0
    assert result["total_tokens"] == (
        result["system_prompt_tokens"]
        + result["messages_tokens"]
        + result["tools_tokens"]
    )


@pytest.mark.asyncio
async def test_context_usage_keeps_token_counter_tool_count():
    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    adapter = _make_adapter(
        token_counter=token_counter,
        tools=[SimpleNamespace(name="read_file", description="Read", input_params={})],
    )

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] == 33
    token_counter.count_tools.assert_called_once()


@pytest.mark.asyncio
async def test_context_usage_keeps_zero_tools_when_none_are_registered():
    adapter = _make_adapter(token_counter=None, tools=[])

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] == 0


@pytest.mark.asyncio
async def test_manual_compact_counts_agent_cards_without_input_schema():
    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    adapter = _make_adapter(
        token_counter=token_counter,
        tools=[AgentCard(name="helper", description="Delegate a task")],
    )
    context_engine = adapter._instance.react_agent.context_engine
    context_engine.compress_context = AsyncMock(return_value="noop")

    result = await adapter.compress_context("session-1")

    assert result["result"] == "noop"
    context_engine.compress_context.assert_awaited_once()
    tools, = token_counter.count_tools.call_args.args
    assert [(tool.name, tool.parameters) for tool in tools] == [("helper", {})]


@pytest.mark.asyncio
async def test_context_usage_counts_agent_cards_without_input_schema():
    token_counter = MagicMock()
    token_counter.count.return_value = 11
    token_counter.count_messages.return_value = 22
    token_counter.count_tools.return_value = 33
    adapter = _make_adapter(
        token_counter=token_counter,
        tools=[AgentCard(name="helper", description="Delegate a task")],
    )

    result = await adapter.get_context_usage("session-1")

    assert result["tools_tokens"] == 33
    tools, = token_counter.count_tools.call_args.args
    assert [(tool.name, tool.parameters) for tool in tools] == [("helper", {})]


@pytest.mark.parametrize("measurements", [[RuntimeError("before")], [1000, RuntimeError("after")]])
@pytest.mark.asyncio
async def test_manual_compact_saves_context_when_token_statistics_fail(monkeypatch, measurements):
    from jiuwenswarm.server.runtime.session import context_snapshot

    adapter = _make_adapter(token_counter=None, tools=[])
    context_engine = adapter._instance.react_agent.context_engine
    context_engine.compress_context = AsyncMock(return_value={"result": "compressed", "compact_summary": "summary"})
    adapter._count_full_context_tokens = AsyncMock(side_effect=measurements)
    save_snapshot = AsyncMock()
    monkeypatch.setattr(context_snapshot, "save_context_snapshot", save_snapshot)
    session = object()

    result = await adapter.compress_context("session-1", session=session)

    assert result == {"result": "compressed", "stats": None, "summary": "summary", "compact_summary": "summary"}
    context_engine.compress_context.assert_awaited_once()
    save_snapshot.assert_awaited_once_with(context_engine=context_engine, session=session)
