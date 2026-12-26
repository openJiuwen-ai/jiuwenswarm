from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwenswarm.server.runtime.agent_adapter import interface_code, interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


class _AbilityManager:
    def __init__(self) -> None:
        self.added: list[str] = []
        self.removed: list[str] = []

    def add(self, card) -> None:
        self.added.append(card.name)

    def remove(self, name: str) -> None:
        self.removed.append(name)


def _vision_config() -> dict:
    return {
        "models": {
            "vision": {
                "model_client_config": {
                    "api_base": "https://vision.example/v1",
                    "api_key": "secret",
                    "model_name": "vision-model",
                    "client_provider": "OpenAI",
                }
            }
        }
    }


@pytest.mark.parametrize("adapter_type", [JiuWenSwarmDeepAdapter, interface_code.JiuwenSwarmCodeAdapter])
def test_multimodal_switch_hot_reload_registers_and_removes_vision_tools(
    monkeypatch: pytest.MonkeyPatch, adapter_type,
) -> None:
    card = SimpleNamespace(name="image_ocr", stateless=False)
    tool = SimpleNamespace(card=card, vision_model_config=None)
    registered: list[tuple[object, str | None]] = []
    unregistered: list[object] = []

    monkeypatch.setattr(interface_deep, "create_vision_tools", lambda **_kwargs: [tool])
    monkeypatch.setattr(
        interface_deep,
        "register_tool",
        lambda value, owner_id=None: registered.append((value, owner_id)),
    )
    monkeypatch.setattr(
        interface_deep, "unregister_tool", lambda value: unregistered.append(value)
    )
    monkeypatch.setenv("AUDIO_ENABLED", "false")
    monkeypatch.setenv("VIDEO_ENABLED", "false")
    monkeypatch.delenv("IMAGE_GEN_API_KEY", raising=False)

    adapter = adapter_type()
    ability_manager = _AbilityManager()
    native_config = SimpleNamespace(enable_read_image_multimodal=None)
    adapter._instance = SimpleNamespace(
        ability_manager=ability_manager,
        deep_config=native_config,
    )
    adapter._tool_cards = []
    config = _vision_config()

    config["models"]["vision"]["enabled"] = False
    monkeypatch.setenv("VISION_ENABLED", "true")
    adapter._refresh_multimodal_configs(config)
    adapter._sync_multimodal_tools_for_runtime()
    assert adapter._vision_tools_registered is False
    assert registered == []

    config["models"]["vision"]["enabled"] = True
    monkeypatch.setenv("VISION_ENABLED", "false")
    adapter._refresh_multimodal_configs(config)
    adapter._sync_multimodal_tools_for_runtime()
    assert adapter._vision_tools_registered is True
    assert registered == [(tool, adapter._tool_owner_id())]
    assert ability_manager.added == ["image_ocr"]
    assert [item.name for item in adapter._tool_cards] == ["image_ocr"]

    config["models"]["vision"]["model_client_config"]["model_name"] = "replacement-model"
    adapter._refresh_multimodal_configs(config)
    adapter._sync_multimodal_tools_for_runtime()
    assert adapter._vision_tools == [tool]
    assert tool.vision_model_config.model == "replacement-model"
    assert registered == [(tool, adapter._tool_owner_id())]

    config["models"]["vision"]["enabled"] = False
    adapter._refresh_multimodal_configs(config)
    adapter._sync_multimodal_tools_for_runtime()
    assert adapter._vision_tools_registered is False
    assert unregistered == [tool]
    assert ability_manager.removed == ["image_ocr"]
    assert adapter._tool_cards == []
    assert adapter._resolve_enable_read_image_multimodal({}) is None
    assert adapter._resolve_enable_read_image_multimodal(
        {"enable_read_image_multimodal": True}
    ) is True
    assert native_config.enable_read_image_multimodal is None


def test_multimodal_sync_reports_registration_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    card = SimpleNamespace(name="image_ocr", stateless=False)
    tool = SimpleNamespace(card=card, vision_model_config=None)
    monkeypatch.setattr(interface_deep, "create_vision_tools", lambda **_kwargs: [tool])
    monkeypatch.setattr(
        interface_deep,
        "register_tool",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("register failed")),
    )
    monkeypatch.setattr(interface_deep, "unregister_tool", lambda _tool: None)
    monkeypatch.setenv("AUDIO_ENABLED", "false")
    monkeypatch.setenv("VIDEO_ENABLED", "false")
    monkeypatch.delenv("IMAGE_GEN_API_KEY", raising=False)

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(
        ability_manager=_AbilityManager(),
        deep_config=SimpleNamespace(enable_read_image_multimodal=None),
    )
    adapter._tool_cards = []
    config = _vision_config()
    config["models"]["vision"]["enabled"] = True
    adapter._refresh_multimodal_configs(config)

    assert adapter._sync_multimodal_tools_for_runtime() is False
    assert adapter._vision_tools == []
    assert adapter._vision_tools_registered is False


def test_multimodal_reload_preserves_video_and_visual_generation_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._video_gen_model_config = {"api_key": "test-key"}
    adapter._visual_gen_model_config = {"api_key": "test-key"}
    sync_groups = MagicMock(
        side_effect=lambda **kwargs: (kwargs["create_fn"]() if kwargs["enabled"] else [], kwargs["enabled"])
    )
    monkeypatch.setattr(adapter, "_sync_tool_group", sync_groups)
    monkeypatch.setattr(adapter, "_iter_runtime_audio_tools", lambda _agent_id: [])

    adapter._sync_multimodal_tools_for_runtime()

    groups = {
        call.kwargs["warn_label"]: call.kwargs
        for call in sync_groups.call_args_list
    }
    assert [tool.card.name for tool in groups["generate_video tools"]["create_fn"]()] == [
        "generate_video", "check_video_status",
    ]
    assert [tool.card.name for tool in groups["generate_visual tool"]["create_fn"]()] == [
        "generate_visual",
    ]
    assert adapter._video_gen_tool_registered is True
    assert adapter._visual_gen_tool_registered is True

    adapter._video_gen_model_config = None
    adapter._visual_gen_model_config = None
    adapter._sync_multimodal_tools_for_runtime()
    assert adapter._video_gen_tool_registered is False
    assert adapter._visual_gen_tool_registered is False


def test_native_image_auto_uses_probe_cache_independently_of_vision_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._vision_model_config = SimpleNamespace(model="vision-model")
    model = object()

    monkeypatch.setattr(
        interface_deep,
        "get_cached_image_support",
        lambda candidate: candidate is model,
    )

    assert adapter._native_image_input_enabled({}, model) is True
    assert adapter._native_image_input_enabled({}, object()) is False
    assert adapter._native_image_input_enabled(
        {"enable_read_image_multimodal": False},
        model,
    ) is False


def test_image_fallback_prompt_reports_missing_vision_capability() -> None:
    request = SimpleNamespace(
        params={
            "query": "这张图片是什么？",
            "media_items": [
                {
                    "type": "image",
                    "filename": "sample.png",
                    "path": "C:/tmp/sample.png",
                    "mime_type": "image/png",
                }
            ],
        }
    )
    inputs = {
        "query": "这张图片是什么？",
        "_multimodal_image_files": request.params["media_items"],
    }

    updated = JiuWenSwarmDeepAdapter._prepare_react_image_tool_prompt(
        request,
        inputs,
        enable_read_image_multimodal=False,
        vision_tool_available=False,
    )

    assert "没有配置可用的视觉模型工具" in updated["query"]
    assert "不要猜测图片内容" in updated["query"]


@pytest.mark.asyncio
async def test_multimodal_scope_uses_targeted_reload_without_resetting_other_runtimes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace()
    config = _vision_config()
    targeted_snapshot = AsyncMock(return_value=config)
    full_snapshot = AsyncMock()
    sync_tools = MagicMock()
    fan_out = AsyncMock()

    monkeypatch.setattr(
        adapter,
        "_apply_multimodal_reload_snapshot",
        targeted_snapshot,
    )
    monkeypatch.setattr(adapter, "_apply_reload_config_snapshot", full_snapshot)
    monkeypatch.setattr(adapter, "_sync_multimodal_tools_for_runtime", sync_tools)
    monkeypatch.setattr(adapter, "_fan_out_reload_to_session_adapters", fan_out)

    await adapter.reload_agent_config(
        config,
        {"VISION_ENABLED": "true"},
        reload_scopes={"multimodal"},
    )

    targeted_snapshot.assert_awaited_once_with(
        config,
        {"VISION_ENABLED": "true"},
    )
    full_snapshot.assert_not_awaited()
    sync_tools.assert_called_once_with()
    fan_out.assert_awaited_once_with(
        config,
        {"VISION_ENABLED": "true"},
        None,
        {"multimodal"},
        permission_notification=False,
    )
