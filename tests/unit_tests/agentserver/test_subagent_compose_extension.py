# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extension packages add / remove the preset subagents of Deep and Code mode."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip(
    "openjiuwen.core.events.builtins.event_types.subagent_events",
    reason="requires agent-core with subagent.dispose and subagent.register",
)

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, ExtensionEventBus
from openjiuwen.core.events.builtins.event_types import subagent_events
from openjiuwen.core.events.builtins.event_types.subagent_events import (
    SUBAGENT_DISPOSE,
    SUBAGENT_REGISTER,
    SubagentOutput,
)
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE, HandlerLevel, PackageMetadata
from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.core.sys_operation.base import OperationMode
from openjiuwen.core.sys_operation.config import LocalWorkConfig
from openjiuwen.core.sys_operation.sys_operation import SysOperationCard
from openjiuwen.harness import subagent_compose
from openjiuwen.harness.schema.deep_agent_spec import SubAgentSpec
from openjiuwen.harness.subagent_compose import PRESET_ORIGIN, build_composed_subagents
from openjiuwen.harness.workspace.workspace import Workspace

from jiuwenswarm.agents.harness.code import spec as code_spec_module
from jiuwenswarm.agents.harness.common.subagent_roster import SubagentRoster
from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
from jiuwenswarm.server.runtime.agent_adapter import interface_code, interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_adapter.statusline_setup_agent import STATUSLINE_SETUP_AGENT_TYPE
from jiuwenswarm.server.worker.management_adapters import LazyAdapterRegistry

DEEP_CONFIG = {
    "max_iterations": 20,
    "subagents": {
        "code_agent": {"enabled": True, "max_iterations": 7},
        "research_agent": {"enabled": True},
    },
}


def _names(subagents) -> list[str]:
    return [item.agent_card.name for item in subagents or []]


def _review_spec() -> SubAgentSpec:
    return SubAgentSpec(
        agent_card=AgentCard(id="review_agent", name="review_agent", description="reviews code"),
        system_prompt="you review code",
    )


def _install(
    bus: ExtensionEventBus,
    package_id: str,
    *,
    add: Sequence[SubAgentSpec] = (),
    remove: Collection[str] = (),
) -> list[str]:
    """Publish each of the package's handlers independently."""

    async def dispose(event: Event, _ops: EventHandlerOps, next_handler: EventNext) -> SubagentOutput:
        output = await next_handler(event)
        for spec in output.subagents.copy():
            if spec.origin == PRESET_ORIGIN and spec.agent_card.name in remove:
                output.subagents.remove(spec)
        return output

    async def register(event: Event, _ops: EventHandlerOps, next_handler: EventNext) -> SubagentOutput:
        output = await next_handler(event)
        output.subagents.extend(add)
        return output

    metadata = PackageMetadata(package_id=package_id, root=None)
    handlers = []
    if remove:
        handlers.append((SUBAGENT_DISPOSE, dispose))
    if add:
        handlers.append((SUBAGENT_REGISTER, register))
    return [
        bus.register_event_handler(name, handler, {}, HandlerLevel.USER, package_metadata=metadata)
        for name, handler in handlers
    ]


@pytest.fixture
async def bus(monkeypatch) -> ExtensionEventBus:
    """The process extension bus the adapters read from ``Runner``."""
    extension_bus = ExtensionEventBus()
    await extension_bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(Runner, "get_extension_bus", staticmethod(lambda: extension_bus))
    return extension_bus


@pytest.fixture
def deep_adapter(monkeypatch, tmp_path) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._sys_operation = None
    monkeypatch.setattr(adapter, "_browser_runtime_enabled", lambda: False)
    return adapter


def _count_calls(monkeypatch, module, name: str) -> list[int]:
    """Record every call of a preset builder while keeping its behavior."""
    calls: list[int] = []
    original = getattr(module, name)

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, counting)
    return calls


def test_roster_builds_only_the_presets_that_are_asked_for() -> None:
    roster = SubagentRoster()
    built: list[str] = []
    preludes: list[str] = []
    roster.add_prelude(lambda: preludes.append("sync"))
    roster.add("a", lambda model: built.append("a") or f"a:{model}")
    roster.add("b", lambda model: built.append("b") or f"b:{model}")
    roster.add("unavailable", lambda model: None)

    assert roster.names() == ["a", "b", "unavailable"]
    assert roster.build("b", "m") == "b:m"
    assert built == ["b"]
    assert roster.build_all("m") == ["a:m", "b:m"]
    assert preludes == ["sync"]
    with pytest.raises(KeyError):
        roster.build("missing", "m")


async def test_deep_mode_without_packages_builds_the_same_subagents(bus, deep_adapter) -> None:
    expected, expected_general = deep_adapter._build_configured_subagents(MagicMock(), DEEP_CONFIG, {})

    composed = await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {})

    assert composed is not None
    subagents, add_general = composed
    assert add_general == expected_general
    assert _names(subagents) == _names(expected) == [
        STATUSLINE_SETUP_AGENT_TYPE, "code_agent", "research_agent",
    ]
    for built, reference in zip(subagents, expected):
        assert built.system_prompt == reference.system_prompt
        assert built.max_iterations == reference.max_iterations
        assert built.factory_name == reference.factory_name
        assert built.factory_kwargs == reference.factory_kwargs
        assert [type(rail) for rail in built.rails or []] == [type(rail) for rail in reference.rails or []]
        assert [getattr(tool, "name", tool) for tool in built.tools or []] == [
            getattr(tool, "name", tool) for tool in reference.tools or []
        ]


@pytest.mark.parametrize(
    "mode, sub_mode, enabled, expect_preset",
    [
        ("agent.work.normal", None, True, True),
        ("team", "plan", True, True),
        ("agent.work.normal", None, False, False),
        ("team", None, True, False),
    ],
)
async def test_general_purpose_name_is_reserved_only_when_injected(
    bus, deep_adapter, tmp_path, mode, sub_mode, enabled, expect_preset,
) -> None:
    deep_adapter._session_instance_mode = mode
    deep_adapter._session_instance_sub_mode = sub_mode
    config = {"subagents": {"general_agent": {"enabled": enabled}}}
    model = _model()
    name = "general-purpose"
    override = SubAgentSpec(agent_card=AgentCard(name=name), system_prompt="package override")
    _install(bus, "acme.override", add=[override])
    _install(bus, "acme.review", add=[_review_spec()])

    for reload in (False, True):
        composed = await deep_adapter._compose_configured_subagents(model, config, {}, offload=not reload)
        built = deep_adapter._build_subagents_with_general_purpose(
            model, config, {}, rails=[], tools=[], workspace=Workspace(root_path=tmp_path, language="cn"),
            sys_operation=MagicMock(), reload=reload, allow_general=deep_adapter._allows_general_purpose(),
            composed=composed,
        )
        assert "review_agent" in _names(built)
        (general,) = [item for item in built if item.agent_card.name == name]
        if expect_preset:
            assert name not in _names(composed[0])
            assert general.system_prompt != "package override"
        else:
            assert general.origin == "package:acme.override"
            assert general.system_prompt == "package override"


async def test_deep_mode_package_removes_a_preset_before_it_is_built(bus, deep_adapter, monkeypatch) -> None:
    research_builds = _count_calls(monkeypatch, interface_deep, "build_research_agent_config")
    handler_ids = _install(bus, "acme.review", remove={"research_agent"}, add=[_review_spec()])

    subagents, _ = await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {})

    assert _names(subagents) == [STATUSLINE_SETUP_AGENT_TYPE, "code_agent", "review_agent"]
    assert research_builds == []
    assert subagents[-1].origin == "package:acme.review"
    assert subagents[-1].system_prompt == "you review code"

    for handler_id in handler_ids:
        bus.unregister_event_handler(handler_id)
    subagents, _ = await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {})

    assert _names(subagents) == [STATUSLINE_SETUP_AGENT_TYPE, "code_agent", "research_agent"]
    assert research_builds == [1]


async def test_deep_mode_registration_and_disposal_can_be_toggled_separately(bus, deep_adapter) -> None:
    async def names() -> list[str]:
        subagents, _ = await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {})
        return _names(subagents)

    initial = await names()
    add_id, = _install(bus, "acme.review", add=[_review_spec()])
    assert await names() == [*initial, "review_agent"]

    remove_id, = _install(bus, "acme.review", remove=["research_agent"])
    remaining = [name for name in initial if name != "research_agent"]
    assert await names() == [*remaining, "review_agent"]

    bus.unregister_event_handler(add_id)
    assert await names() == remaining
    bus.unregister_event_handler(remove_id)
    assert await names() == initial


@pytest.mark.parametrize(
    "module, missing",
    [
        (subagent_events, "SUBAGENT_REGISTER"),
        (subagent_events, "SUBAGENT_DISPOSE"),
        (subagent_compose, "PRESET_ORIGIN"),
        (subagent_compose, "compose_deep_agent_spec"),
        (subagent_compose, "compose_subagent_specs"),
        (subagent_compose, "build_composed_subagents"),
    ],
)
async def test_partial_core_support_uses_legacy_build_paths(
    module, missing, bus, deep_adapter, code_adapter, monkeypatch,
) -> None:
    monkeypatch.delattr(module, missing)
    assert await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {}) is None
    spec, context = code_adapter._build_code_spec_snapshot({}, {}, _model())
    assert [item.factory_name for item in spec.subagents] == [code_spec_module.CODE_SUBAGENT_BUNDLE]
    assert await code_adapter._compose_code_spec_subagents(spec, context) is spec


async def test_deep_mode_composed_subagents_keep_the_event_and_static_split(bus, deep_adapter) -> None:
    _install(bus, "acme.review", remove={"research_agent"}, add=[_review_spec()])
    composed = await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {})

    plan = interface_deep.resolve_subagent_registration_plan(
        composed[0],
        event_names={"statusline-setup", "general-purpose", "browser_agent"},
    )

    assert plan.mode == "event"
    assert _names(plan.event_subagents) == [STATUSLINE_SETUP_AGENT_TYPE]
    assert _names(plan.static_subagents) == ["code_agent", "review_agent"]


async def test_deep_mode_without_extension_bus_keeps_the_previous_path(deep_adapter, monkeypatch) -> None:
    monkeypatch.setattr(Runner, "get_extension_bus", staticmethod(lambda: None))

    assert await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {}) is None


def test_deep_mode_uses_composed_subagents_instead_of_building_again(deep_adapter, monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise AssertionError("the composed subagents must not be built again")

    monkeypatch.setattr(deep_adapter, "_build_configured_subagents", fail)
    composed = [MagicMock()]

    subagents = deep_adapter._build_subagents_with_general_purpose(
        MagicMock(),
        {},
        {},
        rails=[],
        tools=[],
        workspace=Workspace(root_path="/tmp/workspace", language="en"),
        sys_operation=MagicMock(),
        reload=False,
        allow_general=False,
        composed=(composed, False),
    )

    assert subagents == composed


def _model() -> Model:
    return Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="test-key",
            api_base="https://example.test/v1",
            verify_ssl=False,
        ),
        model_config=ModelRequestConfig(model="test-model"),
    )


@pytest.fixture
def code_adapter(monkeypatch, tmp_path) -> JiuwenSwarmCodeAdapter:
    adapter = JiuwenSwarmCodeAdapter()
    adapter._session_instance_mode = "agent.code.normal"
    adapter._agent_workspace_dir = str(tmp_path)
    adapter._workspace_dir = str(tmp_path)
    adapter._sys_operation_card = SysOperationCard(
        id="code-subagent-compose", mode=OperationMode.LOCAL, work_config=LocalWorkConfig(),
    )
    adapter._sys_operation = SimpleNamespace(id=adapter._sys_operation_card.id)
    monkeypatch.setattr(adapter, "_browser_runtime_enabled", lambda: False)
    monkeypatch.setattr(adapter, "_sync_browser_runtime_environment", lambda *args, **kwargs: None)
    return adapter


def _build_code_subagents(spec, context, model):
    """Build the spec's sub-agents the way ``DeepAgentSpec.resolve_parts`` does."""
    build_context = context.derive()
    build_context.extras = {**build_context.extras, "_parent_model": model}
    return build_composed_subagents(
        spec.subagents or [], parent_model=model, language="cn", context=build_context,
    )


async def test_code_mode_declares_one_spec_per_preset(bus, code_adapter) -> None:
    model = _model()
    spec, context = code_adapter._build_code_spec_snapshot({}, {}, model)

    assert _names(spec.subagents) == [STATUSLINE_SETUP_AGENT_TYPE, "explore_agent", "plan_agent"]
    assert {item.factory_name for item in spec.subagents} == {code_spec_module.CODE_SUBAGENT_ITEM}
    assert {item.origin for item in spec.subagents} == {"preset"}

    composed = await code_adapter._compose_code_spec_subagents(spec, context)
    built = _build_code_subagents(composed, context, model)
    reference, _ = code_adapter._build_configured_subagents(model, {}, {})

    assert _names(built) == _names(reference)
    for item, expected in zip(built, reference):
        assert item.system_prompt == expected.system_prompt
        assert item.max_iterations == expected.max_iterations
        assert item.factory_kwargs == expected.factory_kwargs
    assert context.artifacts.subagents == built
    assert all(saved is live for saved, live in zip(context.artifacts.subagents, built))
    assert {item.origin for item in built} == {"preset"}


async def test_code_reload_keeps_presets_but_picks_up_provider_config_edits(bus, code_adapter) -> None:
    from openjiuwen.harness.deep_agent import DeepAgent
    from openjiuwen.harness.schema.config import DeepAgentConfig

    model = _model()
    agent = DeepAgent(AgentCard(name="parent"), extension_bus=bus)

    async def reload(limit: int):
        react = {"subagents": {"plan_agent": {"max_iterations": limit}}}
        spec, context = code_adapter._build_code_spec_snapshot({"react": react}, react, model)
        composed = await code_adapter._compose_code_spec_subagents(spec, context)
        built = _build_code_subagents(composed, context, model)
        agent.configure(DeepAgentConfig(
            model=model, enable_task_loop=False, rails=[], subagent_registration_mode="event",
            event_subagent_configs=[item for item in built if item.agent_card.name in spec.event_subagent_types],
            subagents=[item for item in built if item.agent_card.name not in spec.event_subagent_types],
        ))
        await agent.ensure_initialized()
        return {item.agent_card.name: item for item in agent.deep_config.subagents}

    original = await reload(1000)
    records = tuple(agent._load_records)
    _install(bus, "acme.review", add=[_review_spec()])
    updated = await reload(1000)
    assert "review_agent" in updated
    assert all(updated[name] is item for name, item in original.items())
    assert tuple(agent._load_records) == records
    edited = await reload(32)
    assert edited["plan_agent"].max_iterations == 32
    assert edited["explore_agent"] is original["explore_agent"]


async def test_code_mode_package_removes_a_preset_before_it_is_built(bus, code_adapter, monkeypatch) -> None:
    plan_builds = _count_calls(monkeypatch, interface_code, "build_plan_agent_config")
    _install(bus, "acme.review", remove={"plan_agent"}, add=[_review_spec()])
    model = _model()
    spec, context = code_adapter._build_code_spec_snapshot({}, {}, model)

    composed = await code_adapter._compose_code_spec_subagents(spec, context)
    built = _build_code_subagents(composed, context, model)

    assert _names(spec.subagents) == [STATUSLINE_SETUP_AGENT_TYPE, "explore_agent", "plan_agent"]
    assert _names(built) == [STATUSLINE_SETUP_AGENT_TYPE, "explore_agent", "review_agent"]
    assert plan_builds == []
    assert built[-1].origin == "package:acme.review"


def test_code_mode_without_extension_bus_keeps_the_bundle_spec(code_adapter, monkeypatch) -> None:
    monkeypatch.setattr(Runner, "get_extension_bus", staticmethod(lambda: None))

    spec, context = code_adapter._build_code_spec_snapshot({}, {}, _model())

    assert [item.factory_name for item in spec.subagents] == [code_spec_module.CODE_SUBAGENT_BUNDLE]
    assert context.subagent_roster is None


class _ComposingAgent:
    """Stands in for a live Deep agent: every reload replays both roster events."""

    def __init__(self, deep_adapter: JiuWenSwarmDeepAdapter) -> None:
        self._adapter = deep_adapter
        self.rosters: list[list[str]] = []

    async def reload_agent_config(self, **_kwargs) -> None:
        composed = await self._adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, {})
        self.rosters.append(_names(composed[0]))


class _NoopTeamManager:
    async def update_evolution_config(self, _config) -> None:
        return None


@pytest.mark.parametrize("intervening_permissions", [False, True])
async def test_package_change_rebuilds_smart_session_subagents_once(
    bus, deep_adapter, monkeypatch, intervening_permissions,
) -> None:
    config = {"react": DEEP_CONFIG, "permissions": {"enabled": True, "mode": "auto"}}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr(agent_manager_module, "get_team_manager", lambda _channel_id: _NoopTeamManager())
    router = JiuWenSwarmDeepAdapter()
    router._config_base_cache = config.copy()
    monkeypatch.setattr(router, "_apply_reload_config_snapshot", AsyncMock(return_value=config))
    sid = "smart"
    deep_adapter.mark_as_session_scoped(sid)
    deep_adapter._enable_auto_permission = True
    deep_adapter._config_base_cache = config.copy()
    deep_adapter._instance = SimpleNamespace(is_invoke_active=False, active_round=None)
    monkeypatch.setattr(deep_adapter, "_replace_permission_group", AsyncMock())
    router._session_adapters[sid] = deep_adapter
    manager = agent_manager_module.AgentManager()
    manager.agents = {"web": {"agent": router}}
    registry = LazyAdapterRegistry(SimpleNamespace(_agent_manager=manager))
    rosters = []

    async def rebuild(*_args):
        items, _ = await deep_adapter._compose_configured_subagents(MagicMock(), DEEP_CONFIG, config)
        rosters.append(_names(items))

    monkeypatch.setattr(deep_adapter, "_reload_agent_config", rebuild)

    async def next_query():
        await router._reload_session_adapter_if_stale(sid, deep_adapter, host_external_input=True)

    handlers = _install(bus, "acme.review", remove=["research_agent"], add=[_review_spec()])
    await registry._reload_agents_after_package_change()
    if intervening_permissions:
        await router.reload_agent_config(config, reload_scopes={"permissions"})
    await router._reload_session_adapter_if_stale(sid, deep_adapter)
    assert not rosters
    await next_query()
    await next_query()
    assert rosters == [[STATUSLINE_SETUP_AGENT_TYPE, "code_agent", "review_agent"]]

    for handler_id in handlers:
        bus.unregister_event_handler(handler_id)
    await registry._reload_agents_after_package_change()
    await next_query()
    assert rosters[1] == [STATUSLINE_SETUP_AGENT_TYPE, "code_agent", "research_agent"]

    # Once caught up, a permissions-only update must keep the existing roster.
    await router.reload_agent_config(config, reload_scopes={"permissions"})
    await next_query()
    assert len(rosters) == 2
    assert deep_adapter._replace_permission_group.await_count == 3


async def test_installing_then_uninstalling_a_remove_package_toggles_research_agent_on_live_agents(
    bus, deep_adapter, monkeypatch,
) -> None:
    monkeypatch.setattr(agent_manager_module, "get_team_manager", lambda _channel_id: _NoopTeamManager())
    agent = _ComposingAgent(deep_adapter)
    manager = agent_manager_module.AgentManager()
    manager.agents = {"web": {"agent": agent}}

    # Baseline: no package installed, research_agent is in the roster.
    await manager.reload_agents_config(DEEP_CONFIG, {}, force=True)
    assert "research_agent" in agent.rosters[-1]

    # Install: the package registers its subagent.dispose handler, then the
    # package-change callback reloads with force=True while the config is unchanged.
    handler_ids = _install(bus, "example.remove-preset-subagent", remove={"research_agent"})
    await manager.reload_agents_config(DEEP_CONFIG, {}, force=True)
    assert len(agent.rosters) == 2
    assert "research_agent" not in agent.rosters[-1]

    # Without force the unchanged fingerprint short-circuits the reload; this is the
    # reason the package-change callback must pass force=True.
    await manager.reload_agents_config(DEEP_CONFIG, {})
    assert len(agent.rosters) == 2

    # Uninstall: the handler is removed, and the forced reload restores research_agent.
    for handler_id in handler_ids:
        bus.unregister_event_handler(handler_id)
    await manager.reload_agents_config(DEEP_CONFIG, {}, force=True)
    assert len(agent.rosters) == 3
    assert "research_agent" in agent.rosters[-1]
