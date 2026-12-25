# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""真实 Core 循环回归：历史图片临时 URL 不可达时摘图重试。

直接调用 ``rail.on_model_exception`` 的单测只覆盖分支本身；本用例走真实
DeepAgent + agent-core ``@rail`` 重试循环，验证：

1. 首轮模型调用收到已物化的历史图片像素；
2. 模型抛 URL 不可达 400 后，rail 就地摘图并触发重试；
3. 第二轮模型调用不再携带图片块，且历史状态行已改写为
   ``omitted: image url unreachable``。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from openjiuwen.core.foundation.llm import AssistantMessage, UsageMetadata
from openjiuwen.core.foundation.llm.model import Model
from openjiuwen.core.foundation.llm.schema.config import (
    ModelClientConfig,
    ModelRequestConfig,
)
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.runner import Runner
from openjiuwen.harness import create_deep_agent

from jiuwenswarm.agents.harness.common.multimodal import count_image_content_blocks
from jiuwenswarm.agents.harness.common.rails.multimodal_image_rail import (
    MultimodalImageRail,
)

# 最小合法 2x2 PNG：需通过 image_processing 的真实解码（PIL load）。
_MINIMAL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP8zwACTGCSAQANHQEDgslx/wAAAABJRU5ErkJggg=="
)
_URL_UNREACHABLE_ERROR = (
    "[181001] model call failed, reason: openAI API async stream error: "
    "BadRequestError: Error code: 400 - Bad request,InvalidParamException: "
    "Failed to get image content from URL https://example.invalid/a.png, "
    "please check the input url."
)


def _all_text(messages: list[Any]) -> str:
    parts: list[str] = []
    for message in messages:
        content = (
            message.get("content")
            if isinstance(message, dict)
            else getattr(message, "content", None)
        )
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    text = part.get("text")
                else:
                    text = getattr(part, "text", None)
                if text:
                    parts.append(str(text))
    return "\n".join(parts)


class _RetryModel:
    def __init__(self) -> None:
        self.calls = 0
        self.image_counts: list[int] = []
        self.message_texts: list[str] = []

    def _respond(self, messages: list[Any]) -> AssistantMessage:
        self.calls += 1
        self.image_counts.append(count_image_content_blocks(messages))
        self.message_texts.append(_all_text(messages))
        if self.calls == 1:
            raise Exception(_URL_UNREACHABLE_ERROR)
        return AssistantMessage(
            content="retry ok",
            usage_metadata=UsageMetadata(model_name="mock", finish_reason="stop"),
        )

    async def invoke(self, messages, **kwargs):
        return self._respond(list(messages))

    async def stream(self, messages, **kwargs):
        response = self._respond(list(messages))
        yield AssistantMessageChunk(
            content=response.content,
            usage_metadata=response.usage_metadata,
        )


def _model() -> Model:
    return Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="test",
            api_base="https://example.invalid/v1",
            verify_ssl=False,
        ),
        model_config=ModelRequestConfig(model="mock-model"),
    )


@pytest.mark.asyncio
async def test_real_core_retry_strips_history_images(tmp_path: Path) -> None:
    image_path = tmp_path / "a.png"
    image_path.write_bytes(_MINIMAL_PNG)
    image_files = [
        {
            "path": str(image_path),
            "filename": "a.png",
            "mime_type": "image/png",
            "size": image_path.stat().st_size,
        }
    ]
    rail = MultimodalImageRail(enable_image_multimodal=True, image_files=image_files)
    agent = create_deep_agent(
        model=_model(),
        rails=[rail],
        system_prompt="Test",
        enable_task_loop=False,
        max_iterations=2,
        enable_read_image_multimodal=True,
        enable_security_rail=False,
        enable_llm_retry_rail=False,
        enable_task_planning=False,
    )
    fake = _RetryModel()
    await Runner.start()
    try:
        with (
            patch(
                "openjiuwen.core.foundation.llm.model.Model.invoke",
                side_effect=fake.invoke,
            ),
            patch(
                "openjiuwen.core.foundation.llm.model.Model.stream",
                side_effect=fake.stream,
            ),
        ):
            result = await Runner.run_agent(
                agent=agent,
                inputs={
                    "query": (
                        f"[image #1] path={image_path} filename=a.png "
                        f"mime=image/png size={image_path.stat().st_size}\n请描述这张图"
                    ),
                    "conversation_id": "core-image-url-retry",
                },
            )
    finally:
        await Runner.stop()

    assert fake.calls == 2
    assert fake.image_counts == [1, 0]
    assert "omitted: image url unreachable" in fake.message_texts[1]
    assert result["output"] == "retry ok"
