# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from jiuwenswarm.agents.harness.common.tools import video_tools
from jiuwenswarm.agents.harness.common.tools.video_tools import (
    VideoUnderstandingRuntimeConfig,
    VideoUnderstandingTool,
)


_RUNTIME = VideoUnderstandingRuntimeConfig(
    api_key="test-key",
    api_base="https://video.example/v1",
    model="glm-4.6v",
)


@pytest.mark.asyncio
async def test_video_understanding_stream_forwards_invoke_result(monkeypatch):
    response = SimpleNamespace(
        ok=True, json=lambda: {"choices": [{"message": {"content": "test video answer"}}]},
    )
    monkeypatch.setattr(video_tools, "_http_post", MagicMock(return_value=response))
    tool = VideoUnderstandingTool(_RUNTIME)
    chunks = [
        chunk
        async for chunk in tool.stream({
            "query": "Describe this video",
            "video_path": "https://media.example/video.mp4",
        })
    ]
    assert chunks == ["test video answer"]


@pytest.mark.asyncio
async def test_video_understanding_stream_forwards_invoke_error():
    tool = VideoUnderstandingTool(None)
    chunks = [
        chunk
        async for chunk in tool.stream({
            "query": "Describe this video",
            "video_path": "https://media.example/video.mp4",
        })
    ]
    assert chunks == ["[ERROR]: glm video understanding failed: Video model config is not set for this session."]
