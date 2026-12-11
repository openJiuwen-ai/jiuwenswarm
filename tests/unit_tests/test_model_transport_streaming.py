# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise native model transport through both Swarm construction paths."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from agent_gateway.common.model_selection import ResolvedModel
from openai.resources.chat.completions import AsyncCompletions
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from openjiuwen.core.foundation.llm import Model
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.foundation.tool import tool
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.agents.react_agent import ReActAgent, ReActAgentConfig
from openjiuwen.core.single_agent.schema.agent_card import AgentCard

from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry
from jiuwenswarm.server.runtime.model_compiler_adapter import build_model_from_selection


_MODEL = "test-chat-model"
_TOOL = {
    "type": "function",
    "function": {
        "name": "weather",
        "description": "Look up the weather",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


def _build_model(
    builder: str,
    *,
    disable_provider_streaming: bool,
    request_defaults: dict[str, Any] | None = None,
) -> Model:
    client_options = {"use_shared_llm_http_client": False}
    if disable_provider_streaming:
        client_options["provider_streaming"] = False
    if builder == "entry":
        return build_model_from_entry(
            {
                "model_name": _MODEL,
                "client_provider": "OpenAI",
                "api_base": "https://example.test/v1",
                "api_key": "test-key",
                **client_options,
            },
            request_defaults or {},
        )
    return build_model_from_selection(
        ResolvedModel(
            model_id="mdl_test",
            source="defaults",
            model_name=_MODEL,
            provider="OpenAI",
            api_base="https://example.test/v1",
            api_key="test-key",
            client_options=client_options,
            request_defaults=request_defaults or {},
        ),
    )


def _completion() -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "completion-test",
        "object": "chat.completion",
        "created": 0,
        "model": _MODEL,
        "choices": [{
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": "I will check.",
                "reasoning_content": "I need the city's weather.",
                "tool_calls": [{
                    "id": "call-weather",
                    "type": "function",
                    "function": {"name": "weather", "arguments": '{"city":"Beijing"}'},
                }],
            },
        }],
        "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
    })


async def _streamed_completion() -> AsyncIterator[ChatCompletionChunk]:
    for part, finish_reason in [("first", None), (" second", "stop")]:
        yield ChatCompletionChunk.model_validate({
            "id": "completion-test",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": _MODEL,
            "choices": [{
                "index": 0,
                "delta": {"content": part},
                "finish_reason": finish_reason,
            }],
        })


def _final_completion() -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "completion-final",
        "object": "chat.completion",
        "created": 0,
        "model": _MODEL,
        "choices": [{
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": "It is sunny in Beijing."},
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    })


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def create(
        _self: AsyncCompletions, **kwargs: Any,
    ) -> ChatCompletion | AsyncIterator[ChatCompletionChunk]:
        calls.append(kwargs)
        if kwargs["stream"]:
            return _streamed_completion()
        return _completion() if len(calls) == 1 else _final_completion()

    monkeypatch.setattr(AsyncCompletions, "create", create)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("builder", ["entry", "selection"])
async def test_model_stream_can_use_non_streaming_provider(
    builder: str, requests: list[dict[str, Any]],
) -> None:
    model = _build_model(
        builder,
        disable_provider_streaming=True,
        request_defaults={"stream_options": {"include_usage": True}},
    )

    chunks = [
        chunk async for chunk in model.stream(
            "Check the weather", tools=[_TOOL], stream_options={"include_usage": True},
        )
    ]

    assert [request["stream"] for request in requests] == [False]
    assert requests[0]["tools"] == [_TOOL]
    assert "provider_streaming" not in requests[0]
    assert "stream_options" not in requests[0]
    [chunk] = chunks
    assert isinstance(chunk, AssistantMessageChunk)
    assert chunk.content == "I will check."
    assert chunk.reasoning_content == "I need the city's weather."
    assert chunk.finish_reason == "tool_calls"
    assert chunk.usage_metadata is not None
    assert (chunk.usage_metadata.input_tokens, chunk.usage_metadata.output_tokens) == (3, 5)
    assert chunk.tool_calls is not None
    [tool_call] = chunk.tool_calls
    assert (tool_call.id, tool_call.name, tool_call.arguments) == (
        "call-weather", "weather", '{"city":"Beijing"}',
    )


@pytest.mark.asyncio
async def test_model_stream_uses_provider_streaming_by_default(requests: list[dict[str, Any]]) -> None:
    model = _build_model("entry", disable_provider_streaming=False)

    chunks = [chunk async for chunk in model.stream("Hello")]

    assert [request["stream"] for request in requests] == [True]
    assert [chunk.content for chunk in chunks] == ["first", " second"]


@pytest.mark.asyncio
async def test_react_stream_keeps_tool_round_and_answer(requests: list[dict[str, Any]]) -> None:
    model = _build_model("selection", disable_provider_streaming=True)
    looked_up_cities: list[str] = []

    @tool(description="Look up the weather")
    def weather(city: str) -> str:
        looked_up_cities.append(city)
        return "sunny"

    await Runner.start()
    try:
        agent = ReActAgent(card=AgentCard(id="test-provider-transport"))
        config = ReActAgentConfig()
        config.configure_prompt_template([{"role": "system", "content": "Answer the weather question."}])
        agent.configure(config)
        agent.set_llm(model)
        Runner.resource_mgr.add_tool(weather, tag=agent.card.id)
        agent.ability_manager.add(weather.card)

        frames = [frame async for frame in agent.stream({
            "query": "Check the weather in Beijing",
            "conversation_id": "test-provider-transport",
        })]
    finally:
        await Runner.stop()

    assert [request["stream"] for request in requests] == [False, False]
    assert looked_up_cities == ["Beijing"]
    assert any(
        message["role"] == "tool" and message["tool_call_id"] == "call-weather"
        for message in requests[1]["messages"]
    )
    outputs = [frame for frame in frames if frame.type in {"llm_output", "answer"}]
    assert [frame.type for frame in outputs] == ["llm_output", "llm_output", "llm_output", "answer"]
    intro, tool_delta, reply, answer = (frame.payload for frame in outputs)
    assert intro["content"] == "I will check."
    [call] = tool_delta["tool_calls"]
    assert (call["id"], call["name"]) == ("call-weather", "weather")
    assert json.loads(call["arguments"]) == {"city": "Beijing"}
    assert reply["content"] == "It is sunny in Beijing."
    assert answer["result_type"] == "answer"
    assert answer["output"] == reply["content"]
