# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Native attachments must survive the real session-scoped SDK task handoff."""

import asyncio
import base64
import copy
import io
import uuid

import pytest
from PIL import Image

from openjiuwen.core.foundation.llm import (
    AssistantMessage, ModelClientConfig, ModelRequestConfig, UsageMetadata,
)
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.schema.interaction import SendInputRequest

from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
    reset_current_multimodal_image_files, set_current_multimodal_image_files,
)
from jiuwenswarm.agents.harness.common.rails.multimodal_image_rail import MultimodalImageRail
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter as Adapter


class RecordingImageModel:
    """Record actual final model messages; no tool can discover missing files."""

    def __init__(self):
        self.model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="local-test", api_base="http://127.0.0.1:1",
            supports_vision=True,
        )
        self.model_config = ModelRequestConfig(model_name="native-image-test")
        self.messages = []

    async def invoke(self, messages, **kwargs):
        self.messages.append(copy.deepcopy(messages))
        return AssistantMessage(
            content="Completed.",
            usage_metadata=UsageMetadata(model_name="native-image-test", finish_reason="stop"),
        )

    async def stream(self, messages, **kwargs):
        response = await self.invoke(messages, **kwargs)
        yield AssistantMessageChunk(content=response.content, usage_metadata=response.usage_metadata)


def _image(tmp_path, name, color):
    directory = tmp_path / name
    directory.mkdir()
    image = Image.new("RGB", (9, 7), color)
    payload = io.BytesIO()
    image.save(payload, format="PNG")
    path = directory / "attached.png"
    path.write_bytes(payload.getvalue())
    return {"type": "image", "path": str(path), "mime_type": "image/png"}, payload.getvalue()


def _model_images(messages):
    payloads = []
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else message.content
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                url = part["image_url"]["url"]
                if url.startswith("data:image/"):
                    payloads.append(base64.b64decode(url.split(",", 1)[1]))
    return payloads


async def _send_round(agent, sid, images):
    # The SDK supervisor already exists before this host request binds its
    # ContextVar, matching normal AgentServer session execution.
    request = AgentRequest(
        request_id=uuid.uuid4().hex, session_id=sid, channel_id="web",
        params={"content": "Process image and document @/documents/input.pdf", "media_items": [
            *images, {"type": "document", "path": "/documents/input.pdf", "mime_type": "application/pdf"},
        ]},
    )
    inputs = Adapter._prepare_multimodal_image_inputs(request, {"query": request.params["content"]})
    inputs = Adapter._prepare_react_image_tool_prompt(
        request, inputs, enable_read_image_multimodal=True, vision_tool_available=False,
    )
    token = set_current_multimodal_image_files(inputs.pop("_multimodal_image_files", []))
    stream = await agent.attach_output()
    assert stream is not None

    async def collect():
        return [chunk async for chunk in stream]

    reader = asyncio.create_task(collect())
    try:
        await agent.send_input(SendInputRequest(request_id=request.request_id, inputs=inputs))
        await asyncio.wait_for(reader, 20)
    finally:
        reset_current_multimodal_image_files(token)
        await stream.close(abort_active_round=True)
        if not reader.done():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


async def _agent(tmp_path):
    model = RecordingImageModel()
    agent = create_deep_agent(
        model=model, tools=[], rails=[MultimodalImageRail(True)], workspace=str(tmp_path),
        enable_task_loop=True, max_iterations=2, enable_model_anomaly_detection_rail=False,
        enable_read_image_multimodal=True,
    )
    sid = "native-images-" + uuid.uuid4().hex
    session = create_agent_session(session_id=sid, card=agent.card)
    await session.pre_run(inputs={})
    await agent.start(session=session)
    return agent, model, sid


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2])
async def test_native_images_reach_first_sdk_model_call(tmp_path, count):
    await Runner.start()
    agent = None
    try:
        agent, model, sid = await _agent(tmp_path / "workspace")
        fixtures = [_image(tmp_path, f"image-{index}", (index * 50, 40, 90)) for index in range(count)]
        await _send_round(agent, sid, [item for item, _ in fixtures])
        assert _model_images(model.messages[0]) == [payload for _, payload in fixtures]
    finally:
        if agent is not None:
            await agent.stop()
        await Runner.stop()


@pytest.mark.asyncio
async def test_native_images_are_replaced_and_cleared_between_turns(tmp_path):
    await Runner.start()
    agent = None
    try:
        agent, model, sid = await _agent(tmp_path / "workspace")
        first, first_payload = _image(tmp_path, "first", "red")
        second, second_payload = _image(tmp_path, "second", "blue")
        await _send_round(agent, sid, [first])
        await _send_round(agent, sid, [second])
        await _send_round(agent, sid, [])
        assert [_model_images(messages) for messages in model.messages] == [[first_payload], [second_payload], []]
    finally:
        if agent is not None:
            await agent.stop()
        await Runner.stop()


@pytest.mark.asyncio
async def test_concurrent_sessions_keep_native_images_separate(tmp_path):
    await Runner.start()
    agents = []
    try:
        for index in range(2):
            agents.append(await _agent(tmp_path / f"workspace-{index}"))
        fixtures = [_image(tmp_path, f"input-{index}", color) for index, color in enumerate(["red", "blue"])]
        await asyncio.gather(*[_send_round(agent, sid, [fixtures[index][0]])
                               for index, (agent, _, sid) in enumerate(agents)])
        for index, (_, model, _) in enumerate(agents):
            assert _model_images(model.messages[0]) == [fixtures[index][1]]
    finally:
        for agent, _, _ in agents:
            await agent.stop()
        await Runner.stop()
