# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise expert planning through the SDK and the desktop gateway's SSE formats."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import AsyncOpenAI
from openjiuwen.core.foundation.llm import (
    AssistantMessageChunk,
    ModelClientConfig,
    ModelRequestConfig,
    OpenAIModelClient,
)

from jiuwenswarm import llm_sse_patch
from jiuwenswarm.common.invocation_context.model_trace import TraceAwareModel
from jiuwenswarm.symphony import expert_team


PLAN = '{"status":"ready","nodes":[{"id":"writer","task":"写报告"}],"edges":[]}'


@pytest.fixture
def planning_round(monkeypatch):
    expert = expert_team.LocalExpert("writer", "写作专家", "撰写报告", object())
    monkeypatch.setattr(expert_team, "scan_local_experts", AsyncMock(return_value={expert.id: expert}))
    monkeypatch.setattr(expert_team, "_subagent_config", lambda *_args: object())

    def make_round(model):
        return expert_team.DynamicExpertRound(object(), "写报告", model)

    return make_round


def _plan_sse(gateway):
    frames = []
    for text in (PLAN[:24], PLAN[24:], ""):
        choice = {"index": 0, "finish_reason": None if text else "stop"}
        if gateway:
            choice["message"] = {"token_text": text}
        else:
            choice["delta"] = {"content": text}
        frames.append("data: " + json.dumps({"choices": [choice]}) + "\n\n")
    return "".join(frames) + "data: [DONE]\n\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("gateway", [True, False], ids=["token_text", "delta"])
async def test_expert_plan_collects_sse_without_event_ids(monkeypatch, planning_round, gateway):
    # Restore both SDK parsing hooks after exercising the same patches as AgentServer.
    monkeypatch.setattr(llm_sse_patch, "_PATCH_APPLIED", llm_sse_patch._PATCH_APPLIED)
    for name in ("_parse_response", "_parse_stream_chunk", "_sse_invoke_patch_applied", "_sse_stream_patch_applied"):
        monkeypatch.setattr(OpenAIModelClient, name, getattr(OpenAIModelClient, name, False), raising=False)
    llm_sse_patch.apply_openai_sse_invoke_patch()
    llm_sse_patch.apply_openai_sse_stream_patch()
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=_plan_sse(gateway))

    model = TraceAwareModel(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI", api_key="test", api_base="https://test.invalid/v1",
        ),
        model_config=ModelRequestConfig(model="test"),
    )
    async with AsyncOpenAI(
        api_key="test",
        base_url="https://test.invalid/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    ) as sdk:
        monkeypatch.setattr(OpenAIModelClient, "_create_async_openai_client", lambda self, timeout=None: sdk)
        round_state = planning_round(model)
        result = await round_state.compose("写报告")

    assert result == {"success": True, "status": "awaiting_confirmation"}
    assert round_state.pending_plan["nodes"]["writer"]["task"] == "写报告"
    assert round_state.model is model
    assert [request["stream"] for request in requests] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["empty", "reasoning_only", "interrupted"])
async def test_expert_plan_never_uses_reasoning_or_incomplete_stream(planning_round, mode):
    async def stream(*, messages, timeout):
        assert timeout == 60
        assert json.loads(messages[-1]["content"])["query"] == "写报告"
        if mode == "reasoning_only":
            yield AssistantMessageChunk(content="", reasoning_content=PLAN)
        elif mode == "interrupted":
            yield AssistantMessageChunk(content=PLAN)
            raise RuntimeError("stream interrupted")

    model = SimpleNamespace(stream=stream, invoke=AsyncMock())
    round_state = planning_round(model)
    result = await round_state.compose("写报告")

    assert result["reason"] == "expert_planning_failed"
    expected = "stream interrupted" if mode == "interrupted" else "response content is empty"
    assert expected in result["detail"]
    assert round_state.pending_plan is None
    model.invoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_closing_round_cancels_expert_plan_stream(planning_round):
    started = asyncio.Event()

    async def stream(**kwargs):
        yield AssistantMessageChunk(content=PLAN)
        started.set()
        await asyncio.Event().wait()

    round_state = planning_round(SimpleNamespace(stream=stream))
    task = asyncio.create_task(round_state.compose("写报告"))
    await asyncio.wait_for(started.wait(), timeout=2)
    await round_state.close()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert round_state.pending_plan is None
