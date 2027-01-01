# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from openjiuwen.core.runner import Runner
from openjiuwen.harness import AudioModelConfig, VisionModelConfig

from jiuwenswarm.agents.harness.code import spec as code_spec
from jiuwenswarm.agents.harness.common.tools import skill_retrieval_toolkits
from jiuwenswarm.server.runtime.agent_adapter import interface_code, interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from tests.unit_tests.agentserver.permissions.test_code_smart_f01 import _create
from tests.unit_tests.agentserver.permissions.test_code_smart_f01 import code_cold as shared_code_cold


code_cold = shared_code_cold


def _stub_code_snapshot(monkeypatch, adapter, spec, *, owner=None):
    """Fill the adapter's candidate context just as the config converter does."""
    def snapshot(config_base, config, _model, *, context):
        context.config_base = config_base
        context.react_config = config
        if owner is not None:
            context.tool_owner_id = owner
        return spec, context

    builder = MagicMock(side_effect=snapshot)
    monkeypatch.setattr(adapter, "_build_code_spec_snapshot", builder)
    return builder


@pytest.fixture
async def code_skill_retrieval(code_cold, tmp_path, monkeypatch):
    adapter = code_cold.adapter
    monkeypatch.setattr(skill_retrieval_toolkits, "get_config", lambda: code_cold.raw)
    for name in (
        "_build_skill_retrieval_prompt_rail",
        "_sync_skill_retrieval_tools_for_runtime",
        "_sync_skill_retrieval_prompt_rail_for_runtime",
    ):
        monkeypatch.setattr(adapter, name, getattr(JiuwenSwarmCodeAdapter, name).__get__(adapter))
    skill_root = tmp_path / "skills"
    skill_dir = skill_root / "inventory-check"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: inventory-check\ndescription: Check warehouse inventory.\n---\nCheck inventory.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter, "_skill_scan_dirs", lambda: [str(skill_root)])
    code_cold.raw["react"]["skill_mode"] = "auto_list"
    code_cold.raw["modes"]["code"] = {"tools": [], "rails": ["SkillUseRail"]}
    code_cold.raw["symphony"] = {
        "retrieval": {"enabled": True},
        "capability": {"sources": [{"type": "skill", "root": str(skill_root)}]},
        "storage": {"artifact_root": str(tmp_path / "symphony")},
    }
    try:
        yield code_cold
    finally:
        if adapter._skill_retrieval_toolkit is not None:
            await adapter._skill_retrieval_toolkit.aclose()


async def _assert_skill_retrieval_projection(adapter, *, enabled, legacy_list=True):
    instance = adapter._instance
    rail = adapter._skill_retrieval_prompt_rail
    if rail is not None:
        await rail.before_invoke(SimpleNamespace(agent=instance))
    manager = instance.react_agent.ability_manager
    names = [tool.name for tool in await manager.list_tool_info()]
    assert names.count("capability_search") == int(enabled)
    assert names.count("list_skill") == int(not enabled and legacy_list)
    if enabled:
        assert rail in instance.configured_rails()
        card = manager.get("capability_search")
        search = Runner.resource_mgr.get_tool(card.id)
        result = await search.invoke({"type": ["skill"], "query": ["warehouse inventory"]})
        assert "inventory-check" in result.detailed_output["observed_skill_ids"]
    else:
        assert rail is None
        assert manager.get("capability_search") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("sub_mode,progressive", [("normal", False), ("plan", True)])
async def test_code_skill_retrieval_uses_spec_snapshot(code_skill_retrieval, sub_mode, progressive, monkeypatch):
    h = code_skill_retrieval
    monkeypatch.setattr(skill_retrieval_toolkits, "get_config", lambda: {})
    h.raw["progressive_tool_enabled"] = progressive
    h.raw["progressive_tool_optimize"] = progressive
    await _create(h, sub_mode=sub_mode)
    await _assert_skill_retrieval_projection(h.adapter, enabled=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("skill_mode", ["all", "auto_list"])
async def test_code_skill_retrieval_disabled_at_start_stays_disabled_after_reload(code_skill_retrieval, skill_mode):
    h = code_skill_retrieval
    h.raw["react"]["skill_mode"] = skill_mode
    h.raw["symphony"]["retrieval"]["enabled"] = False
    await _create(h)
    await _assert_skill_retrieval_projection(h.adapter, enabled=False, legacy_list=skill_mode == "auto_list")

    h.raw["symphony"]["retrieval"]["enabled"] = True
    await h.adapter.reload_agent_config(h.raw, {})
    await _assert_skill_retrieval_projection(h.adapter, enabled=False, legacy_list=skill_mode == "auto_list")


@pytest.mark.asyncio
async def test_code_skill_retrieval_restores_saved_disabled_state(code_skill_retrieval):
    h = code_skill_retrieval
    previous = JiuwenSwarmCodeAdapter()
    session_id = h.adapter._parent_session_id
    previous.mark_as_session_scoped(session_id)
    previous._skill_retrieval_session_enabled = False
    previous.persist_skill_retrieval_session_profile()
    profile = previous._load_skill_retrieval_session_profile(session_id)
    assert profile["enabled"] is False

    h.adapter.restore_skill_retrieval_session(profile, set(), None)
    await _create(h)
    await _assert_skill_retrieval_projection(h.adapter, enabled=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("skill_mode", ["all", "auto_list"])
async def test_code_skill_retrieval_falls_back_to_configured_skill_mode(code_skill_retrieval, skill_mode):
    h = code_skill_retrieval
    h.raw["react"]["skill_mode"] = skill_mode
    h.raw["modes"]["code"]["tools"] = ["skill_retrieval"]
    await _create(h)
    await _assert_skill_retrieval_projection(h.adapter, enabled=True)

    h.raw["symphony"]["retrieval"]["enabled"] = False
    await h.adapter.reload_agent_config(h.raw, {})
    await _assert_skill_retrieval_projection(h.adapter, enabled=False, legacy_list=skill_mode == "auto_list")
    assert h.adapter._skill_rail.skill_mode == skill_mode

    h.raw["symphony"]["retrieval"]["enabled"] = True
    await h.adapter.reload_agent_config(h.raw, {})
    await _assert_skill_retrieval_projection(h.adapter, enabled=True)


@pytest.mark.asyncio
async def test_code_skill_retrieval_ignores_legacy_tool_list_changes(code_skill_retrieval):
    h = code_skill_retrieval
    h.raw["modes"]["code"]["tools"] = ["skill_retrieval", "skill_retrieval"]
    await _create(h)
    await _assert_skill_retrieval_projection(h.adapter, enabled=True)
    assert [tool.card.name for tool in h.adapter._code_build_context.artifacts.tools].count("capability_search") == 1
    toolkit = h.adapter._skill_retrieval_toolkit

    h.raw["modes"]["code"]["tools"] = []
    await h.adapter.reload_agent_config(h.raw, {})
    await _assert_skill_retrieval_projection(h.adapter, enabled=True)
    assert h.adapter._skill_retrieval_toolkit is toolkit


class _FakeDeepAgent:
    def __init__(self, rails: list[object]) -> None:
        self.rails = rails
        self._registered_rails: list[object] = []
        self.ensure_initialized = AsyncMock()
        self.unregistered: list[object] = []
        self.registered: list[object] = []
        self.deep_config = _FakeDeepConfig(marker="old")

    def configured_rails(self) -> list[object]:
        return list(self.rails)

    async def unregister_rail(self, rail: object) -> None:
        self.unregistered.append(rail)
        self.rails = [item for item in self.rails if item is not rail]

    async def register_rail(self, rail: object) -> None:
        self.registered.append(rail)
        if rail not in self.rails:
            self.rails.append(rail)

    def configure(self, config) -> None:
        self.deep_config = config


class _FakeDeepConfig(SimpleNamespace):
    def model_copy(self, *, deep: bool = False):
        del deep
        return _FakeDeepConfig(**vars(self))


@pytest.mark.asyncio
async def test_code_reload_resolves_and_applies_spec_without_replacing_agent(
    monkeypatch: pytest.MonkeyPatch,
):
    old_spec_rail = object()
    external_rail = object()
    new_spec_rail = object()
    instance = _FakeDeepAgent([old_spec_rail, external_rail])

    adapter = JiuwenSwarmCodeAdapter()
    adapter._instance = instance
    adapter._code_spec_rails = [old_spec_rail]
    adapter._retired_spec_rail = old_spec_rail
    adapter._config_cache = {"agent_name": "reloaded", "max_iterations": 9}
    adapter._config_base_cache = {"react": {"agent_name": "old"}}
    template_record = object()
    plugin_record = object()
    adapter._loaded_agent_template = ("template-a", template_record, "1")
    adapter._loaded_plugins = {"plugin-a": (plugin_record, "1")}

    parts = SimpleNamespace(
        config=SimpleNamespace(tool_owner_id=None, rails=None),
        rails=[new_spec_rail],
    )
    spec = MagicMock()
    spec.resolve_parts.return_value = parts
    config_base = {"react": dict(adapter._config_cache)}

    monkeypatch.setattr(
        adapter,
        "_apply_reload_config_snapshot",
        AsyncMock(return_value=config_base),
    )
    cached_model = object()
    monkeypatch.setattr(adapter, "_create_model", lambda _config: cached_model)
    builder = _stub_code_snapshot(monkeypatch, adapter, spec, owner="code-spec-owner")
    monkeypatch.setattr(adapter, "_load_active_packages", AsyncMock())
    monkeypatch.setattr(adapter, "load_user_rails", AsyncMock())
    monkeypatch.setattr(
        adapter,
        "_sync_mcp_servers_for_runtime",
        AsyncMock(),
    )
    monkeypatch.setattr(
        adapter,
        "_fan_out_reload_to_session_adapters",
        AsyncMock(),
    )
    monkeypatch.setattr(
        adapter,
        "_handle_memory_rail_by_config",
        AsyncMock(),
    )
    monkeypatch.setattr(
        adapter,
        "_sync_active_evolution_review_agent_after_reload",
        MagicMock(),
    )
    sync_multimodal = MagicMock()
    sync_paid_search = MagicMock()
    sync_symphony = MagicMock()
    sync_skill_retrieval = MagicMock()
    sync_skill_prompt = AsyncMock()
    monkeypatch.setattr(adapter, "_sync_multimodal_tools_for_runtime", sync_multimodal)
    monkeypatch.setattr(adapter, "_sync_paid_search_tool_for_runtime", sync_paid_search)
    monkeypatch.setattr(adapter, "_sync_symphony_tools_for_runtime", sync_symphony)
    monkeypatch.setattr(
        adapter,
        "_sync_skill_retrieval_tools_for_runtime",
        sync_skill_retrieval,
    )
    monkeypatch.setattr(
        adapter,
        "_sync_skill_retrieval_prompt_rail_for_runtime",
        sync_skill_prompt,
    )

    def apply_parts(agent, resolved_parts) -> None:
        assert agent is instance
        assert resolved_parts is parts
        assert resolved_parts.config.tool_owner_id == "code-spec-owner"
        assert resolved_parts.config.rails == []
        assert resolved_parts.config.model is cached_model
        instance.rails.append(new_spec_rail)

    monkeypatch.setattr(interface_code, "apply_deep_agent_parts", apply_parts)

    await adapter.reload_agent_config(config_base, {})

    assert adapter._instance is instance
    builder.assert_called_once()
    context = builder.call_args.kwargs["context"]
    assert adapter._code_agent_spec is spec
    assert adapter._code_build_context is context
    assert adapter._code_spec_rails == [new_spec_rail]
    assert instance.unregistered == [old_spec_rail]
    assert instance.configured_rails() == [external_rail, new_spec_rail]
    assert adapter._retired_spec_rail is None
    assert adapter._loaded_agent_template == (
        "template-a",
        template_record,
        "1",
    )
    assert adapter._loaded_plugins == {"plugin-a": (plugin_record, "1")}
    spec.resolve_parts.assert_called_once_with(context)
    instance.ensure_initialized.assert_awaited_once()
    sync_multimodal.assert_not_called()
    sync_paid_search.assert_called_once_with()
    sync_symphony.assert_called_once_with(config_base)
    sync_skill_retrieval.assert_called_once_with(config_base)
    sync_skill_prompt.assert_awaited_once_with(config_base)


@pytest.mark.asyncio
async def test_code_multimodal_reload_syncs_model_enabled_tools(
    monkeypatch: pytest.MonkeyPatch,
):
    adapter = JiuwenSwarmCodeAdapter()
    adapter._instance = _FakeDeepAgent([])
    adapter._vision_model_config = VisionModelConfig(
        api_key="test-key", base_url="https://vision.example/v1", model="vision-model",
    )
    adapter._audio_model_config = AudioModelConfig(
        api_key="test-key", base_url="https://audio.example/v1",
    )
    adapter._video_model_config = True
    adapter._image_gen_model_config = True
    config_base = {
        "react": {"agent_name": "code"},
        "modes": {"code": {"tools": ["visual_question_answering"]}},
    }
    env_overrides = {}
    async def refresh_snapshot(config, overrides):
        adapter._config_base_cache = config
        return config

    refresh = AsyncMock(side_effect=refresh_snapshot)
    fan_out = AsyncMock()
    synced = []

    def sync_group(**kwargs):
        synced.append((kwargs["warn_label"], kwargs["enabled"]))
        return [], False

    monkeypatch.setattr(adapter, "_apply_multimodal_reload_snapshot", refresh)
    monkeypatch.setattr(adapter, "_fan_out_reload_to_session_adapters", fan_out)
    monkeypatch.setattr(adapter, "_sync_tool_group", sync_group)

    await adapter.reload_agent_config(
        config_base, env_overrides, reload_scopes={"multimodal"}
    )

    refresh.assert_awaited_once_with(config_base, env_overrides)
    fan_out.assert_awaited_once_with(
        config_base,
        env_overrides,
        None,
        {"multimodal"},
        permission_notification=False,
    )
    assert synced == [
        ("vision tools", True),
        ("audio tools", True),
        ("video tool", True),
        ("generate_image tool", True),
        ("generate_video tools", False),
        ("generate_visual tool", False),
    ]
    assert not adapter._vision_tools
    assert not adapter._audio_tools


@pytest.mark.asyncio
async def test_code_reload_rolls_back_spec_rails_when_apply_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    old_spec_rail = object()
    external_rail = object()
    candidate_rail = object()
    instance = _FakeDeepAgent([old_spec_rail, external_rail])

    adapter = JiuwenSwarmCodeAdapter()
    adapter._instance = instance
    old_spec = object()
    old_context = SimpleNamespace(
        tool_owner_id="old-owner",
        artifacts=SimpleNamespace(tools=[]),
    )
    adapter._code_agent_spec = old_spec
    adapter._code_build_context = old_context
    adapter._code_spec_rails = [old_spec_rail]
    adapter._config_cache = {"agent_name": "old"}
    adapter._config_base_cache = {"react": {"agent_name": "old"}}
    old_model = object()
    old_model_client_config = object()
    old_model_request_config = object()
    adapter._model = old_model
    adapter._model_client_config = old_model_client_config
    adapter._model_request_config = old_model_request_config
    adapter._default_model_name = "old-model"
    adapter._last_models_config_fingerprint = "old-fingerprint"
    adapter._model_cache = {"old-model": old_model}
    adapter._model_name_to_keys = {"old-model": ["old-model"]}
    adapter._model_recipes = {"old-model": {"model_id": "old-id"}}
    adapter._model_alias_to_key = {"old-alias": "old-model"}
    adapter._global_index_to_cache_key = {1: "old-model"}
    adapter._model_id_to_key = {"old-id": "old-model"}
    adapter._model_group_cache = {"old-group": old_model}
    adapter._kernel_identity = "old-kernel"
    template_state = ("template-a", object(), "1")
    plugin_state = {"plugin-a": (object(), "1")}
    adapter._loaded_agent_template = template_state
    adapter._loaded_plugins = plugin_state.copy()

    config_base = {"react": {"agent_name": "new"}}
    parts = SimpleNamespace(
        config=SimpleNamespace(tool_owner_id=None, rails=None),
        rails=[candidate_rail],
    )
    new_spec = MagicMock()
    new_spec.resolve_parts.return_value = parts

    monkeypatch.setattr(
        adapter,
        "_apply_reload_config_snapshot",
        AsyncMock(return_value=config_base),
    )
    new_model = object()

    def create_model(_config):
        adapter._model = new_model
        adapter._model_client_config = object()
        adapter._model_request_config = object()
        adapter._default_model_name = "new-model"
        adapter._last_models_config_fingerprint = "new-fingerprint"
        adapter._model_cache = {"new-model": new_model}
        adapter._model_name_to_keys = {"new-model": ["new-model"]}
        adapter._model_recipes = {"new-model": {"model_id": "new-id"}}
        adapter._model_alias_to_key = {"new-alias": "new-model"}
        adapter._global_index_to_cache_key = {2: "new-model"}
        adapter._model_id_to_key = {"new-id": "new-model"}
        adapter._model_group_cache = {"new-group": new_model}
        adapter._kernel_identity = "new-kernel"
        return new_model

    monkeypatch.setattr(adapter, "_create_model", create_model)
    _stub_code_snapshot(monkeypatch, adapter, new_spec, owner="new-owner")
    monkeypatch.setattr(adapter, "_refresh_multimodal_configs", MagicMock())
    monkeypatch.setattr(
        interface_code,
        "apply_deep_agent_parts",
        MagicMock(side_effect=RuntimeError("apply failed")),
    )

    with pytest.raises(RuntimeError, match="apply failed"):
        await adapter.reload_agent_config(config_base, {})

    assert adapter._code_agent_spec is old_spec
    assert adapter._code_build_context is old_context
    assert adapter._code_spec_rails == [old_spec_rail]
    assert instance.configured_rails() == [external_rail, old_spec_rail]
    assert instance.registered == [old_spec_rail]
    assert adapter._loaded_agent_template is template_state
    assert adapter._loaded_plugins == plugin_state
    assert adapter._agent_name == "main_agent"
    assert adapter._model is old_model
    assert adapter._model_client_config is old_model_client_config
    assert adapter._model_request_config is old_model_request_config
    assert adapter._default_model_name == "old-model"
    assert adapter._last_models_config_fingerprint == "old-fingerprint"
    assert adapter._model_cache == {"old-model": old_model}
    assert adapter._model_name_to_keys == {"old-model": ["old-model"]}
    assert adapter._model_recipes == {"old-model": {"model_id": "old-id"}}
    assert adapter._model_alias_to_key == {"old-alias": "old-model"}
    assert adapter._global_index_to_cache_key == {1: "old-model"}
    assert adapter._model_id_to_key == {"old-id": "old-model"}
    assert adapter._model_group_cache == {"old-group": old_model}
    assert adapter._kernel_identity == "old-kernel"


@pytest.mark.asyncio
async def test_code_reload_validation_failure_does_not_reregister_active_tools(
    monkeypatch: pytest.MonkeyPatch,
):
    instance = _FakeDeepAgent([])
    old_tool = object()
    old_context = SimpleNamespace(
        tool_owner_id="old-owner",
        artifacts=SimpleNamespace(tools=[old_tool]),
    )
    adapter = JiuwenSwarmCodeAdapter()
    adapter._instance = instance
    adapter._code_build_context = old_context
    adapter._config_cache = {"agent_name": "old", "max_iterations": 7}
    adapter._config_base_cache = {"react": dict(adapter._config_cache)}

    config_base = {
        "react": {"agent_name": "invalid", "max_iterations": "not-an-int"}
    }
    monkeypatch.setattr(
        adapter,
        "_apply_reload_config_snapshot",
        AsyncMock(return_value=config_base),
    )
    monkeypatch.setattr(adapter, "_create_model", lambda _config: object())
    monkeypatch.setattr(
        adapter,
        "_build_code_spec_snapshot",
        MagicMock(side_effect=ValueError("invalid max_iterations")),
    )
    monkeypatch.setattr(adapter, "_refresh_multimodal_configs", MagicMock())
    register_tool_mock = MagicMock()
    monkeypatch.setattr(interface_code, "register_tool", register_tool_mock)

    with pytest.raises(ValueError, match="invalid max_iterations"):
        await adapter.reload_agent_config(config_base, {})

    register_tool_mock.assert_not_called()
    assert adapter._code_build_context is old_context
    assert adapter._config_cache == {"agent_name": "old", "max_iterations": 7}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["after_bundle", "build", "registration"])
async def test_failed_spec_resolution_restores_hot_reloaded_multimodal_instances(monkeypatch, failure):
    adapter = JiuwenSwarmCodeAdapter()
    adapter._instance = _FakeDeepAgent([])
    adapter._config_base_cache = {"modes": {"code": {"tools": []}}}
    adapter._tool_cards = []
    adapter._vision_model_config = VisionModelConfig(
        api_key="test-key", base_url="https://vision.example/v1", model="vision-model",
    )
    adapter._audio_model_config = AudioModelConfig(
        api_key="test-key", base_url="https://audio.example/v1",
    )
    adapter._video_gen_model_config = True
    old_context = code_spec.CodeBuildContext(
        adapter=adapter, config_base=adapter._config_base_cache,
        tool_owner_id=adapter._tool_owner_id(),
    )
    adapter._code_build_context = old_context
    registered = {}

    def register(tool, _owner_id):
        registered[tool.card.name] = tool

    def unregister(tool):
        if not tool.card.stateless:
            registered.pop(tool.card.name, None)

    monkeypatch.setattr(interface_deep, "register_tool", register)
    monkeypatch.setattr(interface_deep, "unregister_tool", unregister)
    monkeypatch.setattr(interface_code, "register_tool", register)
    monkeypatch.setattr(interface_code, "unregister_tool", unregister)
    candidate_vision_config = adapter._vision_model_config
    if failure == "registration":
        # Vision is new in the candidate; rollback cannot rely on overwriting
        # these registrations with instances from the previous build context.
        adapter._vision_model_config = None
    adapter._sync_multimodal_tools_for_runtime()
    old_tools = list(old_context.artifacts.tools)
    old_cards = list(adapter._instance.deep_config.tools)
    adapter._vision_model_config = candidate_vision_config
    if failure == "build":
        monkeypatch.setattr(
            interface_deep, "create_audio_tools",
            MagicMock(side_effect=RuntimeError("audio build failed")),
        )
    elif failure == "registration":
        def fail_registration(tool, owner_id):
            register(tool, owner_id)
            if tool.card.name == "audio_question_answering":
                raise RuntimeError("audio registration failed")

        monkeypatch.setattr(interface_deep, "register_tool", fail_registration)

    def resolve_parts(context):
        code_spec._build_code_tool_bundle({"include_multimodal": True}, context)
        if failure != "after_bundle":
            pytest.fail("candidate tool failure must abort Spec replacement")
        assert context.artifacts.tools[0] is not old_tools[0]
        assert adapter._get_multimodal_tools() == old_tools
        raise RuntimeError("candidate resolution failed")

    candidate_spec = SimpleNamespace(resolve_parts=resolve_parts)
    monkeypatch.setattr(adapter, "_apply_reload_config_snapshot", AsyncMock(return_value=adapter._config_base_cache))
    monkeypatch.setattr(adapter, "_create_model", lambda _config: object())
    _stub_code_snapshot(monkeypatch, adapter, candidate_spec)
    monkeypatch.setattr(adapter, "_refresh_multimodal_configs", MagicMock())

    error = "candidate resolution failed" if failure == "after_bundle" else f"audio {failure} failed"
    with pytest.raises(RuntimeError, match=error):
        await adapter.reload_agent_config(adapter._config_base_cache, {})

    assert adapter._code_build_context is old_context
    assert adapter._get_multimodal_tools() == old_tools
    assert adapter._instance.deep_config.tools == old_cards
    assert registered == {tool.card.name: tool for tool in old_tools}


@pytest.mark.asyncio
async def test_config_reload_does_not_replace_caller_supplied_spec(
    monkeypatch: pytest.MonkeyPatch,
):
    adapter = JiuwenSwarmCodeAdapter()
    custom_spec = object()
    custom_context = object()
    instance = object()
    adapter._custom_code_spec_active = True
    adapter._code_agent_spec = custom_spec
    adapter._code_build_context = custom_context
    adapter._instance = instance
    config_base = {"react": {"agent_name": "config-reload"}}
    apply_snapshot = AsyncMock(return_value=config_base)
    fan_out = AsyncMock()
    monkeypatch.setattr(adapter, "_apply_reload_config_snapshot", apply_snapshot)
    monkeypatch.setattr(adapter, "_fan_out_reload_to_session_adapters", fan_out)
    build_snapshot = MagicMock()
    monkeypatch.setattr(adapter, "_build_code_spec_snapshot", build_snapshot)

    await adapter.reload_agent_config(config_base, {"API_KEY": "updated"})

    apply_snapshot.assert_awaited_once_with(
        config_base,
        {"API_KEY": "updated"},
    )
    fan_out.assert_awaited_once_with(
        config_base,
        {"API_KEY": "updated"},
        None,
        permission_notification=False,
    )
    build_snapshot.assert_not_called()
    assert adapter._instance is instance
    assert adapter._code_agent_spec is custom_spec
    assert adapter._code_build_context is custom_context
