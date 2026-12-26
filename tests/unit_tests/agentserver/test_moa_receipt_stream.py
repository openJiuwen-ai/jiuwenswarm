# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""MoA receipts reach the primary model and the product stream unchanged."""

from copy import deepcopy
from unittest.mock import AsyncMock

import httpx
import pytest

from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.session.agent import Session
from openjiuwen.core.sys_operation import SysOperation, SysOperationCard
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.moa import JevConfig, MoAConfig

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.server.runtime.moa_progress import MoaProgress, ProgressJevSystemOneClient, ReferenceProgressModel


def _model() -> Model:
    return Model(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="test", api_base="https://example.test"),
        model_config=ModelRequestConfig(model="test-model", max_tokens=1024),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("persist", [True, False])
@pytest.mark.parametrize("case,success", [("empty", True), ("filtered", True), ("unavailable", False)])
async def test_moa_receipt_stream_matches_primary_tool_message(persist: bool, case: str, success: bool) -> None:
    async def handle(request: httpx.Request) -> httpx.Response:
        if case == "unavailable":
            return httpx.Response(451, json={"detail": "private service response"})
        return httpx.Response(200, json={
            "model": "test-jev", "usage": {"input_tokens": 1, "output_tokens": 1},
            "answers": {"reference-1": {
                "type": "score", "score": 0.93, "confidence": 0.0,
                "legend": {"0": "low", "1": "medium", "2": "high"},
                "probabilities": {"0": 0.4, "1": 0.27, "2": 0.33},
            }},
        })

    main, reference = _model(), _model()
    reference.invoke = AsyncMock(return_value=AssistantMessage(content="" if case == "empty" else "candidate"))
    responses = [
        AssistantMessage(content="", tool_calls=[
            ToolCall(id="probe-1", type="function", name="probe_evidence", arguments="{}"),
        ]),
        AssistantMessage(content="", tool_calls=[
            ToolCall(id="consult-1", type="function", name="consult_reference_models", arguments="{}"),
        ]),
        AssistantMessage(content="Continue the original task."),
    ]
    requests = []

    async def stream(messages, **kwargs):
        requests.append(deepcopy(messages))
        response = responses.pop(0)
        yield AssistantMessageChunk(content=response.content, tool_calls=response.tool_calls)

    main.stream = stream
    progress = MoaProgress()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = ProgressJevSystemOneClient(api_key="test", http_client=http, transient_max_attempts=1)
        client.progress = progress
        config = MoAConfig(
            reference_models=(ReferenceProgressModel(reference, progress),), mode="jev_routed",
            jev=JevConfig(client=client), persist_reference_proposals=persist,
        )
        deep = create_deep_agent(
            model=main, moa=config, rails=[JiuSwarmStreamEventRail()],
            tools=[LocalFunction(ToolCard(id="probe_evidence", name="probe_evidence"), lambda: "Evidence checked.")],
            enable_sys_operation=True, sys_operation=SysOperation(SysOperationCard(id=f"moa-receipt-{case}-{persist}")),
            enable_task_loop=False, auto_create_workspace=False,
            enable_security_rail=False, enable_model_anomaly_detection_rail=False, enable_read_image_multimodal=False,
        )
        chunks = [chunk async for chunk in progress.stream(
            deep.stream("repair duplicate requests", session=Session(card=deep.card)),
        )]

    payloads = [getattr(chunk, "payload", {}) for chunk in chunks]
    results = [payload["tool_result"] for payload in payloads if isinstance(payload, dict) and "tool_result" in payload]
    result = next(item for item in results if item.get("tool_name") == "consult_reference_models")
    message = next(item for item in requests[-1] if getattr(item, "tool_call_id", None) == "consult-1")
    assert result["rendered_result"] == message.content
    assert result["success"] is success
    assert "Retained proposals: 0." in result["rendered_result"]
    assert "Continue the original task using the existing context." in result["rendered_result"]
    assert "private service response" not in result["rendered_result"]
    assert len(requests) == 3 and not responses
    if success:
        assert "This is a normal outcome." in message.content
    else:
        assert "Failed stage(s): proposal scoring." in message.content
