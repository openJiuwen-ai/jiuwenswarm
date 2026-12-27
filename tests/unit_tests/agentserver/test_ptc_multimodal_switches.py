# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Capability switches determine which multimodal tools are registered."""

from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.swarm.providers import tools as swarm_tools
from jiuwenswarm.server.runtime.agent_adapter import interface_code
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


@pytest.mark.parametrize(
    "adapter_type", [JiuWenSwarmDeepAdapter, interface_code.JiuwenSwarmCodeAdapter]
)
def test_multimodal_registration_respects_existing_capability_gates(monkeypatch, adapter_type):
    model = {
        "api_key": "test-key",
        "api_base": "https://example.invalid/v1",
        "model_name": "test-model",
        "client_provider": "OpenAI",
    }
    config = {"models": {
        name: {"model_config": dict(model)}
        for name in ("vision", "audio", "video", "image_gen")
    }}
    for key in (
        "VISION_ENABLED", "AUDIO_ENABLED", "VIDEO_ENABLED",
        "VIDEO_GEN_ENABLED", "VISUAL_GEN_ENABLED",
    ):
        monkeypatch.setenv(key, "false")
    for prefix in ("VISION", "AUDIO", "VIDEO", "IMAGE_GEN"):
        for field in ("API_KEY", "API_BASE", "MODEL_NAME", "PROVIDER"):
            monkeypatch.setenv(f"{prefix}_{field}", "")
    for prefix in ("VIDEO_GEN", "VISUAL_GEN"):
        monkeypatch.setenv(f"{prefix}_API_KEY", "test-key")
        monkeypatch.setenv(f"{prefix}_API_BASE", "https://example.invalid/v1")
        monkeypatch.setenv(f"{prefix}_MODEL_NAME", "test-model")
    adapter = adapter_type()

    def registered_names():
        adapter._refresh_multimodal_configs(config)
        return {
            tool.card.name
            for group in adapter._build_multimodal_tool_groups("test").values()
            for tool in group
        }

    # The legacy image generator is independently configured by IMAGE_GEN_*.
    assert registered_names() == {"generate_image"}
    monkeypatch.setenv("VISION_ENABLED", "true")
    assert registered_names() == {"generate_image", "image_ocr", "visual_question_answering"}
    monkeypatch.setenv("AUDIO_ENABLED", "true")
    monkeypatch.setenv("VIDEO_ENABLED", "true")
    monkeypatch.setenv("VIDEO_GEN_ENABLED", "true")
    monkeypatch.setenv("VISUAL_GEN_ENABLED", "true")
    assert registered_names() == {
        "image_ocr", "visual_question_answering", "audio_transcription", "audio_question_answering",
        "audio_metadata", "video_understanding", "generate_video", "check_video_status",
        "generate_image", "generate_visual",
    }
    monkeypatch.setenv("VISUAL_GEN_ENABLED", "false")
    assert "generate_image" in registered_names()
    assert "generate_visual" not in registered_names()


def test_xiaoyi_image_reading_has_its_own_switch(monkeypatch):
    monkeypatch.setenv("VISION_ENABLED", "true")
    ctx = SimpleNamespace(config={"channels": {"xiaoyi": {"phone_tools_enabled": False}}})
    assert swarm_tools._build_xiaoyi_phone_tools(ctx) == []
    ctx.config["channels"]["xiaoyi"]["phone_tools_enabled"] = True
    monkeypatch.setenv("VISION_ENABLED", "false")
    assert "image_reading" in {tool.card.name for tool in swarm_tools._build_xiaoyi_phone_tools(ctx)}
