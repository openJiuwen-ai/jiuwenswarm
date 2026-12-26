# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.common.tools import image_tools
from jiuwenswarm.agents.harness.common.tools.image_tools import (
    GenerateImageTool,
    ImageGenRuntimeConfig,
)


_RUNTIME = ImageGenRuntimeConfig(
    api_key="test-key",
    api_base="https://image.example/v1",
    model="image-model",
    provider="OpenAI",
)


@pytest.mark.asyncio
async def test_generate_image_stream_forwards_invoke_result(monkeypatch):
    monkeypatch.setattr(
        image_tools,
        "_generate_image_with_runtime",
        AsyncMock(return_value="saved:/tmp/generated.png"),
    )
    tool = GenerateImageTool(_RUNTIME)
    chunks = [chunk async for chunk in tool.stream({"prompt": "a fox"})]
    assert chunks == ["saved:/tmp/generated.png"]


@pytest.mark.asyncio
async def test_generate_image_stream_forwards_invoke_error():
    tool = GenerateImageTool(None)
    chunks = [chunk async for chunk in tool.stream({"prompt": "a fox"})]
    assert chunks == [
        "[ERROR]: IMAGE_GEN_API_KEY or API_KEY is not configured for image generation."
    ]
