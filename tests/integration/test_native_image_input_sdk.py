# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Native attachments must survive the real session-scoped SDK task handoff."""

import asyncio
import base64
import copy
import io
import json
import uuid

import pytest
from PIL import Image

from openjiuwen.core.foundation.llm import (
    AssistantMessage, ModelClientConfig, ModelRequestConfig, ToolCall, UsageMetadata,
)
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.runner import Runner
from openjiuwen.core.session import InteractiveInput
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY, ToolInterruptionState
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.schema.interaction import SendInputRequest

from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
    reset_current_multimodal_image_files, set_current_multimodal_image_files,
)
from jiuwenswarm.agents.harness.common.rails.multimodal_image_rail import MultimodalImageRail
from jiuwenswarm.agents.harness.common.rails.ask_user_rail import StructuredAskUserRail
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
        yield AssistantMessageChunk(
            content=response.content, tool_calls=response.tool_calls, usage_metadata=response.usage_metadata,
        )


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


async def _send_round(agent, sid, images, *, query=None, abort_active_round=True):
    # The SDK supervisor already exists before this host request binds its
    # ContextVar, matching normal AgentServer session execution.
    request = AgentRequest(
        request_id=uuid.uuid4().hex, session_id=sid, channel_id="web",
        params={"content": "Process image and document @/documents/input.pdf", "media_items": [
            *images, {"type": "document", "path": "/documents/input.pdf", "mime_type": "application/pdf"},
        ]},
    )
    inputs = Adapter._prepare_multimodal_image_inputs(
        request, {"query": request.params["content"] if query is None else query},
    )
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
        await stream.close(abort_active_round=abort_active_round)
        if not reader.done():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


async def _agent(tmp_path, model=None, image_rail=None):
    model = model if model is not None else RecordingImageModel()
    image_rail = image_rail if image_rail is not None else MultimodalImageRail(True)
    agent = create_deep_agent(
        model=model, tools=[], rails=[StructuredAskUserRail(), image_rail], workspace=str(tmp_path),
        enable_task_loop=True, max_iterations=4, enable_model_anomaly_detection_rail=False,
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


class RecordingQuestionModel(RecordingImageModel):
    def __init__(self, questions=1, block_resume=False):
        super().__init__()
        self.questions = questions
        self.block_resume = block_resume
        self.resume_entered = asyncio.Event()
        self.resume_cancelled = asyncio.Event()

    async def invoke(self, messages, **kwargs):
        response = await super().invoke(messages, **kwargs)
        number = len(self.messages)
        if self.block_resume and number == 2:
            self.resume_entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.resume_cancelled.set()
        if number <= self.questions:
            return AssistantMessage(
                content="Choose the output.", tool_calls=[ToolCall(
                    id=f"image-question-{number}", type="function", name="ask_user",
                    arguments=json.dumps({"query": "Which output?", "questions": [{
                        "header": "Output", "question": "Which output?",
                        "options": [{"label": "PDF", "description": "PDF output"},
                                    {"label": "PNG", "description": "PNG output"}],
                    }]}),
                )], usage_metadata=UsageMetadata(model_name="native-image-test", finish_reason="tool_calls"),
            )
        return response


def _answer(number):
    answer = InteractiveInput()
    answer.update(f"image-question-{number}", {"answers": {"Which output?": "PDF output"}})
    return answer


def _assert_question_pending(agent, number):
    state = agent.loop_session.get_state(INTERRUPTION_KEY)
    assert isinstance(state, ToolInterruptionState)
    assert f"image-question-{number}" in state.interrupted_tools
    assert state.interrupted_tools[f"image-question-{number}"].interrupt_requests


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_image", [False, True])
async def test_native_images_survive_repeated_ask_user_resume(tmp_path, replace_image):
    await Runner.start()
    agent = None
    try:
        agent, model, sid = await _agent(tmp_path / "workspace", RecordingQuestionModel(questions=2))
        first, first_payload = _image(tmp_path, "first", "red")
        second, second_payload = _image(tmp_path, "second", "blue")
        await _send_round(agent, sid, [first], abort_active_round=False)
        _assert_question_pending(agent, 1)
        await _send_round(agent, sid, [second] if replace_image else [],
                          query=_answer(1), abort_active_round=False)
        _assert_question_pending(agent, 2)
        await _send_round(agent, sid, [], query=_answer(2))
        assert agent.loop_session.get_state(INTERRUPTION_KEY) is None
        await _send_round(agent, sid, [])
        resumed = second_payload if replace_image else first_payload
        assert [_model_images(messages) for messages in model.messages] == [
            [first_payload], [resumed], [resumed], [],
        ]
    finally:
        if agent is not None:
            await agent.stop()
        await Runner.stop()


@pytest.mark.asyncio
async def test_concurrent_interrupted_sessions_keep_native_images_separate(tmp_path):
    await Runner.start()
    agents = []
    try:
        for index in range(2):
            agents.append(await _agent(tmp_path / f"workspace-{index}", RecordingQuestionModel()))
        fixtures = [_image(tmp_path, f"input-{index}", color) for index, color in enumerate(["red", "blue"])]
        await asyncio.gather(*[_send_round(agent, sid, [fixtures[index][0]], abort_active_round=False)
                               for index, (agent, _, sid) in enumerate(agents)])
        for agent, _, _ in agents:
            _assert_question_pending(agent, 1)
        await asyncio.gather(*[_send_round(agent, sid, [], query=_answer(1)) for agent, _, sid in agents])
        for index, (_, model, _) in enumerate(agents):
            assert [_model_images(messages) for messages in model.messages] == [
                [fixtures[index][1]], [fixtures[index][1]],
            ]
    finally:
        for agent, _, _ in agents:
            await agent.stop()
        await Runner.stop()


@pytest.mark.asyncio
async def test_cancelled_image_resume_does_not_leak_into_next_task(tmp_path):
    await Runner.start()
    agent = None
    reader = None
    try:
        agent, model, sid = await _agent(tmp_path / "workspace", RecordingQuestionModel(block_resume=True))
        image, payload = _image(tmp_path, "input", "red")
        await _send_round(agent, sid, [image], abort_active_round=False)
        _assert_question_pending(agent, 1)
        reader = asyncio.create_task(_send_round(agent, sid, [], query=_answer(1)))
        await asyncio.wait_for(model.resume_entered.wait(), 20)
        assert await agent.cancel_round(reason="image-resume-test")
        await asyncio.wait_for(reader, 20)
        await asyncio.wait_for(model.resume_cancelled.wait(), 20)
        assert agent.active_round is None
        await _send_round(agent, sid, [])
        assert [_model_images(messages) for messages in model.messages] == [[payload], [payload], []]
    finally:
        if agent is not None:
            await agent.stop()
        if reader is not None and not reader.done():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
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
async def test_disabling_native_images_clears_the_previous_window_adapter(tmp_path):
    await Runner.start()
    agent = None
    try:
        agent, model, sid = await _agent(tmp_path / "workspace", image_rail=MultimodalImageRail())
        image, payload = _image(tmp_path, "input", "red")
        await _send_round(agent, sid, [image])
        agent.deep_config.enable_read_image_multimodal = False
        await _send_round(agent, sid, [])
        agent.deep_config.enable_read_image_multimodal = True
        await _send_round(agent, sid, [])
        assert [_model_images(messages) for messages in model.messages] == [[payload], [], []]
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
