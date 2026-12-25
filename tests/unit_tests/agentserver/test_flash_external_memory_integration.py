"""Flash wiring for the existing external-memory and user-profile lifecycle."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.common.memory import config as memory_module
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.deep.progressive_tools import (
    build_progressive_tool_rail_from_config,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
    JiuwenSwarmFlashAdapter,
)


class RecordingAgent:
    def __init__(self):
        self.rails = []
        self.unregistered = []

    async def register_rail(self, rail):
        assert rail not in self.rails
        self.rails.append(rail)

    async def unregister_rail(self, rail):
        self.rails.remove(rail)
        self.unregistered.append(rail)


@pytest.fixture
def flash_memory(monkeypatch):
    config = {
        # Keep these memory-lifecycle tests focused on their own rails.
        # SkillSleep now defaults to resident (matching Deep), but it has no
        # ``kind`` attribute and is independently gated in its own tests.
        "flash": {"evolution": {"skill_sleep": {"enabled": False}}},
        "memory": {
            "mode": "local",
            "engine": "external",
            "external": {"provider": "officeace_cloud", "user_id": "alice"},
            "office_ace_user_profile": {
                "endpoint": "https://memory.invalid", "api_key": "test-key",
            },
        },
    }
    monkeypatch.setenv("OFFICE_ACE_DEPLOYMENT", "pc")
    monkeypatch.setattr(interface_deep, "get_config", lambda: config)
    monkeypatch.setattr(memory_module, "get_memory_section", lambda cfg=None: (cfg or config)["memory"])
    adapter = JiuwenSwarmFlashAdapter()
    # The full config snapshot gates Flash-only SkillSleep; the react subtree
    # remains the input for tool/runtime react settings.
    adapter._config_base_cache = config
    adapter._config_cache = config.get("react", {})
    adapter._instance = RecordingAgent()
    # Isolate workspace context and built-in memory from the external gates.
    monkeypatch.setattr(adapter, "_ensure_flash_context_rail", AsyncMock())
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", AsyncMock())
    external = SimpleNamespace(kind="external", _provider=SimpleNamespace(on_session_end=AsyncMock()))
    profile = SimpleNamespace(kind="profile")
    monkeypatch.setattr(adapter, "_build_external_memory_rail", lambda: external)
    monkeypatch.setattr(adapter, "_build_office_ace_user_profile_rail", lambda: profile)
    return adapter, config


@pytest.mark.asyncio
@pytest.mark.parametrize("engine,provider,expected", [
    ("external", "officeace_cloud", {"external", "profile"}),
    ("both", "officeace_cloud", {"external", "profile"}),
    ("builtin", "officeace_cloud", set()),
    ("none", "officeace_cloud", set()),
    ("external", "mem0", {"external"}),
    ("external", "", set()),
])
async def test_first_flash_request_obeys_engine_and_provider(flash_memory, engine, provider, expected):
    adapter, config = flash_memory
    config["memory"]["engine"] = engine
    config["memory"]["external"]["provider"] = provider
    await adapter._update_rails_for_mode("flash")
    assert {rail.kind for rail in adapter._instance.rails} == expected
    first = list(adapter._instance.rails)
    await adapter._update_rails_for_mode("flash")
    assert adapter._instance.rails == first
    assert not adapter._instance.unregistered


@pytest.mark.asyncio
async def test_missing_profile_credentials_keeps_external_memory(flash_memory):
    adapter, config = flash_memory
    config["memory"]["office_ace_user_profile"]["api_key"] = ""
    await adapter._update_rails_for_mode("flash")
    assert {rail.kind for rail in adapter._instance.rails} == {"external"}


@pytest.mark.asyncio
async def test_flash_uses_existing_disable_and_reenable_lifecycle(flash_memory):
    adapter, config = flash_memory
    await adapter._update_rails_for_mode("flash")
    external = adapter._external_memory_rail
    config["memory"]["engine"] = "none"
    await adapter._update_rails_for_mode("flash")
    assert adapter._instance.rails == []
    external._provider.on_session_end.assert_awaited_once_with()
    assert not adapter._external_memory_rail_registered
    assert not adapter._office_ace_user_profile_rail_registered
    config["memory"]["engine"] = "external"
    await adapter._update_rails_for_mode("flash")
    assert {rail.kind for rail in adapter._instance.rails} == {"external", "profile"}


def _tool_card(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, id=f"id-{name}", description=f"desc-{name}", input_params={})


@pytest.mark.asyncio
async def test_flash_eager_exposes_external_memory_search_to_model():
    """flash 默认 eager 含外部记忆检索工具：注册即直接进入模型 tools schema。"""
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    merged = adapter._apply_flash_react_override(
        {"react": {"tool_lazy_load": {"enabled": True}}}
    )
    assert "external_memory_search" in merged["react"]["tool_lazy_load"]["eager_tools"]

    rail = build_progressive_tool_rail_from_config(merged["react"], language="cn")
    assert rail is not None and rail.enabled

    cards = [_tool_card("external_memory_search"), _tool_card("web_image_search")]
    ability_manager = SimpleNamespace(
        list=lambda: list(cards),
        get=lambda name: next((card for card in cards if card.name == name), None),
    )
    sections: list[object] = []
    prompt_builder = SimpleNamespace(
        sections=sections,
        add_section=lambda section: sections.append(section),
    )
    agent = SimpleNamespace(ability_manager=ability_manager, system_prompt_builder=prompt_builder)
    rail._deep_agent = agent
    ctx = SimpleNamespace(agent=agent, inputs=SimpleNamespace(tools=list(cards)), extra={})

    await rail.before_model_call(ctx)

    visible = [tool.name for tool in ctx.inputs.tools]
    assert "external_memory_search" in visible
    # flash 的 web 工具由 web_flash 承担，web_image_search 不在 eager 名单里，仍被延迟。
    assert "web_image_search" not in visible
