# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Wiring tests for the cua (desktop automation) sub-agent.

cua_agent drives the host desktop with real mouse and keyboard input, so it is
opt-in everywhere: only an explicit ``react.subagents.cua_agent.enabled: true``
mounts it, in the single-agent, code and team paths alike. It must also stay on
the synchronous ``task_tool`` when the persistent subagent runtime is on,
because agent-core's TaskTool owns its explicit resume / ``cua_result`` handling.
"""

from __future__ import annotations

import inspect
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from filelock import Timeout as FileLockTimeout
from openjiuwen.core.foundation.tool import ToolInfo
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness.image_modality_probe import (
    probe_cache_key,
    reset_image_support_cache,
    set_cached_image_support,
)
from openjiuwen.harness.prompts import SystemPromptBuilder
from openjiuwen.harness.rails.subagent import SubagentRail
from openjiuwen.harness.prompts import SystemPromptBuilder
from openjiuwen.harness.schema.deep_agent_spec import SubAgentConfig
from openjiuwen.harness.subagents.cua_agent import (
    DEFAULT_CUA_AGENT_DESCRIPTION,
    create_cua_agent,
)

from jiuwenswarm.agents.harness.common import cua_factory
from jiuwenswarm.agents.harness.common.cua_defaults import (
    CUA_AGENT_CARD_DESCRIPTION,
    DEFAULT_CUA_AGENT_MAX_ITERATIONS,
    DEFAULT_CUA_SNAPSHOT_KEEP_LAST_K,
    resolve_cua_factory_options,
)
from jiuwenswarm.agents.harness.common.prompt.cua_task_prompt import (
    build_cua_task_prompt,
)
from jiuwenswarm.agents.harness.common.rails.subagent_tool_activity_rail import (
    SubagentToolActivityRail,
)
from jiuwenswarm.agents.harness.common.rails.browser_task_prompt_rail import (
    BrowserTaskPromptRail,
)
from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.config_specs import build_member_subagent_specs
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.agents.swarm.providers.code_subagents import (
    SWARM_CUA_AGENT,
    build_swarm_cua_agent,
)
from jiuwenswarm.agents.swarm.registry import register_swarm_providers
from jiuwenswarm.common import cua_config
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


def _names(subagents) -> list[str]:
    return [spec.agent_card.name for spec in (subagents or [])]


def _cua_spec(subagents):
    return next(spec for spec in subagents if spec.agent_card.name == "cua_agent")


@pytest.fixture(autouse=True)
def repl_available_by_default(monkeypatch):
    monkeypatch.setattr(cua_config, "is_cua_repl_available", lambda: True)


# ── single-agent (agent mode) path ───────────────────────────────────────


def _deep_adapter(monkeypatch, tmp_path) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._sys_operation = MagicMock()
    monkeypatch.setattr(adapter, "_browser_runtime_enabled", lambda: False)
    return adapter


def test_single_agent_mounts_cua_agent_only_when_explicitly_enabled(
    monkeypatch, tmp_path
):
    adapter = _deep_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(),
        {"subagents": {"cua_agent": {"enabled": True, "max_iterations": 7}}},
        {},
    )

    spec = _cua_spec(subagents)
    assert spec.factory_name == cua_factory.COMPUTER_USE_FACTORY_NAME
    assert spec.max_iterations == 7
    assert "Never use `subprocess`" in spec.system_prompt
    # Shares the parent's filesystem boundary like every other built-in spec.
    assert spec.sys_operation is adapter._sys_operation
    assert spec.workspace == str(tmp_path)
    # Without it the subagent panel shows only thinking (issue #8637).
    assert any(isinstance(rail, SubagentToolActivityRail) for rail in spec.rails)


def test_single_agent_skips_cua_agent_when_absent_or_disabled(monkeypatch, tmp_path):
    adapter = _deep_adapter(monkeypatch, tmp_path)

    absent, _ = adapter._build_configured_subagents(MagicMock(), {"subagents": {}}, {})
    disabled, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"enabled": False}}}, {}
    )
    # An entry with only max_iterations must not count as opt-in.
    params_only, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"max_iterations": 7}}}, {}
    )

    for subagents in (absent, disabled, params_only):
        assert "cua_agent" not in _names(subagents)


def test_single_agent_cua_default_iteration_budget(monkeypatch, tmp_path):
    adapter = _deep_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"enabled": True}}}, {}
    )

    assert _cua_spec(subagents).max_iterations == DEFAULT_CUA_AGENT_MAX_ITERATIONS


# ── code mode path ───────────────────────────────────────────────────────


def _code_adapter(monkeypatch, tmp_path) -> JiuwenSwarmCodeAdapter:
    adapter = JiuwenSwarmCodeAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._project_dir = str(tmp_path)
    adapter._coding_memory_rail = None
    adapter._sys_operation = MagicMock()
    monkeypatch.setattr(adapter, "_browser_runtime_enabled", lambda: False)
    return adapter


def test_code_mode_mounts_cua_agent_when_enabled(monkeypatch, tmp_path):
    adapter = _code_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"enabled": True}}}, {}
    )

    spec = _cua_spec(subagents)
    assert spec.factory_name == cua_factory.COMPUTER_USE_FACTORY_NAME
    assert spec.sys_operation is adapter._sys_operation
    # Code mode never lets sub-agents create their own workspace.
    assert spec.factory_kwargs["auto_create_workspace"] is False
    # Without it the subagent panel shows only thinking (issue #8637).
    assert any(isinstance(rail, SubagentToolActivityRail) for rail in spec.rails)


def test_code_mode_skips_cua_agent_when_absent(monkeypatch, tmp_path):
    adapter = _code_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {}}, {}
    )

    assert "cua_agent" not in _names(subagents)


# ── swarm / team path ────────────────────────────────────────────────────


def test_team_specs_mount_cua_agent_in_every_mode_when_enabled():
    config = {
        "react": {"subagents": {"cua_agent": {"enabled": True, "max_iterations": 9}}}
    }

    for mode in ("code.team", "team"):
        specs = build_member_subagent_specs(config, mode, "leader")
        cua = [s for s in specs if s.factory_name == registry.SWARM_CUA_AGENT]
        assert len(cua) == 1, mode
        assert cua[0].agent_card.name == "cua_agent"
        assert cua[0].factory_kwargs["max_iterations"] == 9


def test_team_specs_skip_cua_agent_when_absent_or_disabled():
    for config in (
        {},
        {"react": {"subagents": {"cua_agent": {"enabled": False}}}},
        {"react": {"subagents": {"cua_agent": {"max_iterations": 9}}}},
    ):
        specs = build_member_subagent_specs(config, "code.team", "leader")
        assert all(s.factory_name != registry.SWARM_CUA_AGENT for s in specs)


def test_team_specs_cua_default_iteration_budget():
    specs = build_member_subagent_specs(
        {"react": {"subagents": {"cua_agent": {"enabled": True}}}},
        "code.team",
        "leader",
    )
    cua = next(s for s in specs if s.factory_name == SWARM_CUA_AGENT)

    assert cua.factory_kwargs["max_iterations"] == DEFAULT_CUA_AGENT_MAX_ITERATIONS


def test_swarm_cua_provider_skips_without_parent_model():
    register_swarm_providers()
    ctx = SwarmBuildContext(
        mode="code.team", role="leader", member_name="leader", session_id="s", config={}
    )

    assert build_swarm_cua_agent({}, ctx) is None


def test_swarm_cua_provider_builds_cua_factory_spec():
    register_swarm_providers()
    ctx = SwarmBuildContext(
        mode="code.team", role="leader", member_name="leader", session_id="s", config={}
    )
    ctx.extras["_parent_model"] = MagicMock()

    spec = build_swarm_cua_agent({"max_iterations": 11}, ctx)

    assert spec is not None
    assert spec.factory_name == cua_factory.COMPUTER_USE_FACTORY_NAME
    assert spec.agent_card.name == "cua_agent"
    assert spec.max_iterations == 11
    # agent-core's cua_* kwargs survive; the swarm only adds the workspace flag.
    assert spec.factory_kwargs["auto_create_workspace"] is False


# ── snapshot retention / pause knobs ─────────────────────────────


def test_cua_knobs_map_onto_agent_core_factory_kwargs():
    assert resolve_cua_factory_options({"snapshot_keep_last_k": 1}) == {
        "cua_snapshot_keep_last_k": 1
    }
    # Absent knobs leave agent-core's defaults in charge.
    assert resolve_cua_factory_options({"enabled": True}) == {}


def test_pause_on_user_input_knob_maps_and_validates():
    assert resolve_cua_factory_options({"pause_on_user_input": False}) == {
        "cua_pause_on_user_input": False
    }
    assert resolve_cua_factory_options({"pause_on_user_input": "true"}) == {
        "cua_pause_on_user_input": True
    }
    assert resolve_cua_factory_options({"pause_on_user_input": "maybe"}) == {}


def test_team_specs_carry_pause_on_user_input_to_the_provider():
    register_swarm_providers()
    specs = build_member_subagent_specs(
        {
            "react": {
                "subagents": {
                    "cua_agent": {"enabled": True, "pause_on_user_input": False}
                }
            }
        },
        "code.team",
        "leader",
    )
    cua = next(s for s in specs if s.factory_name == SWARM_CUA_AGENT)
    assert cua.factory_kwargs["pause_on_user_input"] is False

    ctx = SwarmBuildContext(
        mode="code.team", role="leader", member_name="leader", session_id="s", config={}
    )
    ctx.extras["_parent_model"] = MagicMock()
    spec = build_swarm_cua_agent(dict(cua.factory_kwargs), ctx)
    assert spec.factory_kwargs["cua_pause_on_user_input"] is False


def test_team_path_pause_default_matches_the_single_agent_path():
    # With pause_on_user_input unset, the deep/code paths pass nothing and get
    # agent-core's default; the team provider must land on the same value, or
    # one config.yaml behaves differently per mode.
    register_swarm_providers()
    specs = build_member_subagent_specs(
        {"react": {"subagents": {"cua_agent": {"enabled": True}}}},
        "code.team",
        "leader",
    )
    cua = next(s for s in specs if s.factory_name == SWARM_CUA_AGENT)
    assert "pause_on_user_input" not in cua.factory_kwargs

    ctx = SwarmBuildContext(
        mode="code.team", role="leader", member_name="leader", session_id="s", config={}
    )
    ctx.extras["_parent_model"] = MagicMock()
    spec = build_swarm_cua_agent(dict(cua.factory_kwargs), ctx)
    agent_core_default = (
        inspect.signature(create_cua_agent).parameters["cua_pause_on_user_input"].default
    )
    assert spec.factory_kwargs["cua_pause_on_user_input"] is agent_core_default is False


def test_invalid_cua_knobs_are_dropped_instead_of_aborting_the_build():
    # agent-core raises ValueError on these; the adapter must not pass them on.
    assert resolve_cua_factory_options({"snapshot_keep_last_k": 0}) == {}
    assert resolve_cua_factory_options({"snapshot_keep_last_k": True}) == {}


def test_stale_delivery_mode_key_is_ignored():
    # agent-core dropped cua_delivery_mode (input is always real foreground
    # input now); an old user config that still sets it must not reach the
    # factory, where the unknown kwarg would abort the whole agent build.
    assert resolve_cua_factory_options({"delivery_mode": "foreground"}) == {}


def test_single_agent_passes_cua_knobs_to_the_factory(monkeypatch, tmp_path):
    adapter = _deep_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(),
        {
            "subagents": {
                "cua_agent": {
                    "enabled": True,
                    "snapshot_keep_last_k": 1,
                    "delivery_mode": "foreground",
                }
            }
        },
        {},
    )

    kwargs = _cua_spec(subagents).factory_kwargs
    assert kwargs["cua_snapshot_keep_last_k"] == 1
    assert "cua_delivery_mode" not in kwargs


def test_single_agent_cua_knob_defaults(monkeypatch, tmp_path):
    adapter = _deep_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"enabled": True}}}, {}
    )

    kwargs = _cua_spec(subagents).factory_kwargs
    assert kwargs["cua_snapshot_keep_last_k"] == DEFAULT_CUA_SNAPSHOT_KEEP_LAST_K


def test_team_specs_carry_cua_knobs_to_the_provider():
    register_swarm_providers()
    specs = build_member_subagent_specs(
        {
            "react": {
                "subagents": {
                    "cua_agent": {
                        "enabled": True,
                        "snapshot_keep_last_k": 1,
                        "delivery_mode": "foreground",
                    }
                }
            }
        },
        "code.team",
        "leader",
    )
    cua = next(s for s in specs if s.factory_name == SWARM_CUA_AGENT)
    assert cua.factory_kwargs["snapshot_keep_last_k"] == 1
    assert "delivery_mode" not in cua.factory_kwargs

    ctx = SwarmBuildContext(
        mode="code.team", role="leader", member_name="leader", session_id="s", config={}
    )
    ctx.extras["_parent_model"] = MagicMock()
    spec = build_swarm_cua_agent(dict(cua.factory_kwargs), ctx)
    assert spec.factory_kwargs["cua_snapshot_keep_last_k"] == 1
    assert "cua_delivery_mode" not in spec.factory_kwargs


# ── synchronous delegation ───────────────────────────────────────────────


def test_cua_agent_stays_synchronous_under_subagent_runtime():
    rail = BrowserTaskPromptRail(enable_subagent_runtime=True)

    assert "cua_agent" in rail.synchronous_subagent_types
    assert "browser_agent" in rail.synchronous_subagent_types


# ── parent-side routing prompt ───────────────────────────────────────────
#
# The generic task-tool prompt tells the model to skip the task tool for
# tasks "not related to the subagent descriptions", and never says when a
# desktop task should be delegated. Without an explicit routing section the
# model handles GUI requests itself (or refuses), so cua_agent never fires.


def _rail_agent(*names: str):
    subagents = [
        SubAgentConfig(agent_card=AgentCard(name=n, description=n), system_prompt=n)
        for n in names
    ]
    return SimpleNamespace(
        agent=SimpleNamespace(deep_config=SimpleNamespace(subagents=subagents))
    )


def test_desktop_routing_rules_injected_only_when_cua_agent_is_mounted():
    rail = BrowserTaskPromptRail()

    text = rail._task_prompt_extension(_rail_agent("cua_agent"), "en")

    assert text is not None
    assert "## Desktop Capability Routing Rules" in text
    assert 'set `subagent_type` to `"cua_agent"`' in text
    assert "Do not use `subagent_spawn` for cua_agent" in text
    # Overrides the generic "only delegate when asked" rule, like the browser one.
    assert "overrides generic subagent rules" in text
    # No browser text and no browser-vs-desktop choice when only cua is mounted.
    assert "Browser Agent Routing Rules" not in text
    assert "Choosing between browser and desktop" not in text
    assert "桌面能力路由规则" in build_cua_task_prompt("cn")


@pytest.mark.parametrize(("language", "fidelity_rule", "unspecified_rule"), [
    ("cn", "忠实传达用户的指令", "未指定的参数保持未指定"),
    ("en", "faithfully relay the user's instructions", "Leave unspecified parameters unspecified"),
])
@pytest.mark.asyncio
async def test_parent_task_prompt_preserves_user_intent(language, fidelity_rule, unspecified_rule):
    rail = BrowserTaskPromptRail()
    rail.system_prompt_builder = SystemPromptBuilder(language=language)
    rail.tools = [SimpleNamespace(card=SimpleNamespace(name="task_tool"))]
    ctx = _rail_agent("cua_agent")
    ctx.inputs = SimpleNamespace(tools=[ToolInfo(name="task_tool", description="Delegate a synchronous task")])
    ctx.extra = {}

    await rail.before_model_call(ctx)

    section = rail.system_prompt_builder.get_section("subagent_delegation")
    assert section is not None
    assert fidelity_rule in section.content[language]
    assert unspecified_rule in section.content[language]


def test_no_routing_rules_without_browser_or_cua():
    rail = BrowserTaskPromptRail()

    assert rail._task_prompt_extension(_rail_agent("explore_agent"), "en") is None
    assert rail._task_prompt_extension(_rail_agent(), "en") is None


def test_browser_only_keeps_the_original_browser_section():
    rail = BrowserTaskPromptRail()

    text = rail._task_prompt_extension(_rail_agent("browser_agent"), "en")

    assert text is not None
    assert "## Browser Agent Routing Rules" in text
    assert "Desktop Capability Routing Rules" not in text


def test_both_mounted_adds_a_choice_rule_after_both_sections():
    rail = BrowserTaskPromptRail()

    text = rail._task_prompt_extension(_rail_agent("browser_agent", "cua_agent"), "en")

    assert text is not None
    browser_at = text.index("## Browser Agent Routing Rules")
    desktop_at = text.index("## Desktop Capability Routing Rules")
    choice_at = text.index("### Choosing between browser and desktop")
    assert browser_at < desktop_at < choice_at
    assert "use `browser_agent`" in text
    assert "use `cua_agent`" in text
    assert "浏览器与桌面能力的选择" in build_cua_task_prompt(
        "cn", browser_available=True
    )


# ── card description ─────────────────────────────────────────────────────
#
# The card description is the only per-subagent text in the "Available
# subagent types" list, so it must name example desktop tasks rather than
# agent-core's one-liner.


def test_single_agent_cua_card_names_example_desktop_tasks(monkeypatch, tmp_path):
    adapter = _deep_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"enabled": True}}}, {}
    )

    desc = _cua_spec(subagents).agent_card.description
    assert desc in CUA_AGENT_CARD_DESCRIPTION.values()
    assert desc not in DEFAULT_CUA_AGENT_DESCRIPTION.values()


def test_code_mode_cua_card_names_example_desktop_tasks(monkeypatch, tmp_path):
    adapter = _code_adapter(monkeypatch, tmp_path)

    subagents, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"enabled": True}}}, {}
    )

    desc = _cua_spec(subagents).agent_card.description
    assert desc in CUA_AGENT_CARD_DESCRIPTION.values()
    assert desc not in DEFAULT_CUA_AGENT_DESCRIPTION.values()


def test_cua_card_description_names_example_tasks_in_both_languages():
    assert "launching apps" in CUA_AGENT_CARD_DESCRIPTION["en"]
    assert "native windows" in CUA_AGENT_CARD_DESCRIPTION["en"]
    assert "启动应用" in CUA_AGENT_CARD_DESCRIPTION["cn"]


def test_swarm_cua_provider_uses_task_oriented_card():
    register_swarm_providers()
    ctx = SwarmBuildContext(
        mode="code.team", role="leader", member_name="leader", session_id="s", config={}
    )
    ctx.extras["_parent_model"] = MagicMock()

    spec = build_swarm_cua_agent({"language": "en"}, ctx)

    assert spec is not None
    assert spec.agent_card.description == CUA_AGENT_CARD_DESCRIPTION["en"]


# ── vision gate ──────────────────────────────────────────────────────────
#
# cua_agent sees the screen only through screenshots. On a model that rejects
# image input every call after the first capture 404s and the run burns its
# whole iteration budget before reporting "Max iterations reached", so the
# adapters must not mount it when the probe cache already says "no images".


@pytest.fixture
def image_cache():
    reset_image_support_cache()
    yield
    reset_image_support_cache()


def _model(name: str, *, supports_images: bool | None):
    model = SimpleNamespace(
        model_client_config=SimpleNamespace(api_base="https://example.test/v1"),
        model_config=SimpleNamespace(model_name=name),
    )
    if supports_images is not None:
        set_cached_image_support(probe_cache_key(model), supports_images)
    return model


def test_single_agent_skips_cua_agent_on_a_text_only_model(
    monkeypatch, tmp_path, image_cache
):
    adapter = _deep_adapter(monkeypatch, tmp_path)
    config = {"subagents": {"cua_agent": {"enabled": True}}}

    blind, _ = adapter._build_configured_subagents(
        _model("text-only", supports_images=False), config, {}
    )
    seeing, _ = adapter._build_configured_subagents(
        _model("vision", supports_images=True), config, {}
    )
    unknown, _ = adapter._build_configured_subagents(
        _model("unprobed", supports_images=None), config, {}
    )

    assert "cua_agent" not in _names(blind)
    assert "cua_agent" in _names(seeing)
    # No verdict yet (probe pending or inconclusive) keeps the agent available.
    assert "cua_agent" in _names(unknown)


def test_code_mode_skips_cua_agent_on_a_text_only_model(
    monkeypatch, tmp_path, image_cache
):
    adapter = _code_adapter(monkeypatch, tmp_path)
    config = {"subagents": {"cua_agent": {"enabled": True}}}

    blind, _ = adapter._build_configured_subagents(
        _model("text-only", supports_images=False), config, {}
    )
    seeing, _ = adapter._build_configured_subagents(
        _model("vision", supports_images=True), config, {}
    )

    assert "cua_agent" not in _names(blind)
    assert "cua_agent" in _names(seeing)


def test_swarm_cua_provider_skips_a_text_only_parent_model(image_cache):
    register_swarm_providers()
    ctx = SwarmBuildContext(
        mode="code.team", role="leader", member_name="leader", session_id="s", config={}
    )

    ctx.extras["_parent_model"] = _model("text-only", supports_images=False)
    assert build_swarm_cua_agent({}, ctx) is None

    ctx.extras["_parent_model"] = _model("vision", supports_images=True)
    assert build_swarm_cua_agent({}, ctx) is not None


def test_parent_is_told_why_cua_agent_is_missing():
    # Without the notice the parent believes no desktop capability exists and
    # falls back to scripting the GUI or quietly faking the outcome.
    rail = BrowserTaskPromptRail(cua_agent_enabled=True)

    text = rail._task_prompt_extension(_rail_agent("browser_agent"), "en")

    assert text is not None
    assert "## Desktop Capability Unavailable" in text
    assert "cannot read image input" in text
    assert "Desktop Capability Routing Rules" not in text


def test_mounted_cua_is_found_when_ctx_agent_is_the_inner_react_agent(mocker):
    # At model-call time ctx.agent is the inner ReActAgent, which has no
    # deep_config. Reading subagents from it found nothing, so every session
    # with cua enabled was told the model cannot read images (#8436) and
    # instruction-following models refused desktop tasks outright.
    mocker.patch.object(SubagentRail, "init")
    rail = BrowserTaskPromptRail(cua_agent_enabled=True)
    rail.init(_rail_agent("browser_agent", "cua_agent").agent)
    react_ctx = SimpleNamespace(agent=SimpleNamespace())

    text = rail._task_prompt_extension(react_ctx, "en")

    assert "Desktop Capability Routing Rules" in text
    assert "## Browser Agent Routing Rules" in text
    assert "Desktop Capability Unavailable" not in text


def test_cua_is_withdrawn_when_the_request_model_rejects_images(mocker, image_cache):
    # The session adapter mounts cua_agent against the config default model,
    # then swaps in the user's selected model. If that model cannot see the
    # screenshots, routing desktop tasks to cua_agent drives the GUI blind
    # while reporting success, so the parent must be told it is unavailable.
    mocker.patch.object(SubagentRail, "init")
    rail = BrowserTaskPromptRail(cua_agent_enabled=True)
    deep_agent = _rail_agent("cua_agent").agent
    deep_agent.deep_config.model = _model("vision-default", supports_images=True)
    rail.init(deep_agent)
    react_ctx = SimpleNamespace(agent=SimpleNamespace())

    assert "Desktop Capability Routing Rules" in rail._task_prompt_extension(react_ctx, "en")

    deep_agent.deep_config.model = _model("text-only-request", supports_images=False)
    text = rail._task_prompt_extension(react_ctx, "en")

    assert "## Desktop Capability Unavailable" in text
    assert "Desktop Capability Routing Rules" not in text


def test_no_unavailable_notice_when_cua_is_mounted_or_not_enabled():
    mounted = BrowserTaskPromptRail(cua_agent_enabled=True)._task_prompt_extension(
        _rail_agent("cua_agent"), "en"
    )
    assert "Desktop Capability Routing Rules" in mounted
    assert "Desktop Capability Unavailable" not in mounted

    # cua not enabled in config: nothing about the desktop at all.
    assert (
        BrowserTaskPromptRail()._task_prompt_extension(
            _rail_agent("explore_agent"), "en"
        )
        is None
    )


def test_enabled_cua_is_skipped_when_the_host_has_no_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(cua_config, "is_cua_repl_available", lambda: False)
    react = {"subagents": {"cua_agent": {"enabled": True}}}
    model = MagicMock()
    for adapter in (_deep_adapter(monkeypatch, tmp_path), _code_adapter(monkeypatch, tmp_path)):
        subagents, _ = adapter._build_configured_subagents(model, react, {})
        assert "cua_agent" not in _names(subagents)
    assert not any(spec.factory_name == SWARM_CUA_AGENT for spec in build_member_subagent_specs(
        mode="work", role="leader", config={"react": react},
    ))
    ctx = SwarmBuildContext(extras={"_parent_model": model})
    assert build_swarm_cua_agent({}, ctx) is None

    prompt = BrowserTaskPromptRail(cua_agent_enabled=True)._task_prompt_extension(_rail_agent(), "en")
    assert "No computer control backend is available" in prompt


@pytest.mark.parametrize(("language", "guidance"), [("cn", "直接调用同步 SDK 方法"), ("en", "Call SDK methods synchronously")])
def test_cua_factory_keeps_caller_rails_with_repl(monkeypatch, language, guidance):
    from jiuwenswarm.agents.harness.common.rails.cua_extension_rail import CuaExtensionRail

    sdk_instructions = pytest.importorskip("computer_use_mcp.instructions").DESCRIPTION
    monkeypatch.setattr(cua_config, "is_cua_repl_available", lambda: True)
    caller_rail = object()

    spec = cua_factory.build_cua_agent_config(
        MagicMock(), card=AgentCard(name="cua_agent"), rails=[caller_rail], language=language,
    )

    assert spec.rails[0] is caller_rail
    assert any(isinstance(rail, CuaExtensionRail) for rail in spec.rails)
    assert spec.factory_name == cua_factory.COMPUTER_USE_FACTORY_NAME
    assert spec.system_prompt.count(sdk_instructions) == 1
    host_prompt = spec.system_prompt.removesuffix(sdk_instructions)
    assert "get_window_state" not in host_prompt
    assert guidance in spec.system_prompt
    launch_rule = "Never use `subprocess`" if language == "en" else "永远不要使用 `subprocess`"
    assert host_prompt.count(launch_rule) == 1
    assert "macOS" not in host_prompt
    assert 'app.read(view="both")' in host_prompt
    assert ("无需打印或截取" if language == "cn" else "no need to print or slice") in host_prompt


@pytest.mark.asyncio
async def test_repl_only_subagent_is_a_computer_use_agent(monkeypatch, tmp_path):
    from computer_use_agent import ComputerUseAgent
    from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig
    from openjiuwen.core.runner import Runner
    from openjiuwen.harness import create_deep_agent

    model = Model(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="offline", api_base="http://127.0.0.1:1/v1"),
        model_config=ModelRequestConfig(model="offline"),
    )
    subagents, _ = _deep_adapter(monkeypatch, tmp_path)._build_configured_subagents(
        model, {"subagents": {"cua_agent": {"enabled": True}}}, {},
    )
    parent = create_deep_agent(
        model=model, subagents=subagents, workspace=str(tmp_path),
        enable_read_image_multimodal=False, enable_sys_operation=False,
    )
    child = parent.create_subagent("cua_agent", "repl-only-test")
    sibling = parent.create_subagent("cua_agent", "repl-only-sibling")
    try:
        assert isinstance(child, ComputerUseAgent)
        for agent in (child, sibling):
            await agent.ensure_initialized()
            assert {tool.name for tool in await agent.ability_manager.list_tool_info()} == {"cua_repl"}
        child_tool = child.ability_manager.get("cua_repl")
        sibling_tool = sibling.ability_manager.get("cua_repl")
        assert child_tool.id != sibling_tool.id
        await child.cleanup_task_resources()
        assert Runner.resource_mgr.get_tool(child_tool.id) is None
        assert Runner.resource_mgr.get_tool(sibling_tool.id) is not None
    finally:
        await child.cleanup_task_resources()
        await sibling.cleanup_task_resources()
        await child.stop()
        await sibling.stop()
        await parent.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "cleanup_fails"),
    [("win32", False), ("win32", True), ("darwin", False), ("linux", False)],
)
async def test_repl_owns_windows_activity_banner(monkeypatch, platform, cleanup_fails):
    from computer_use_mcp import session as sdk_session, windows_banner

    from jiuwenswarm.agents.harness.common.tools import cua_runtime

    monkeypatch.setattr(cua_runtime, "sys", SimpleNamespace(platform=platform, frozen=True))
    banner = SimpleNamespace(close=AsyncMock())
    make_banner = MagicMock(return_value=banner)
    monkeypatch.setattr(windows_banner, "WindowsExecutionBanner", make_banner)
    session = SimpleNamespace(
        execute=AsyncMock(return_value={"content": [{"type": "text", "text": "ok"}]}),
        close=AsyncMock(return_value={
            "isError": cleanup_fails,
            "content": [{"type": "text", "text": "Native worker is still running"}],
        }),
    )
    make_session = MagicMock(return_value=session)
    monkeypatch.setattr(sdk_session, "ExecutionSession", make_session)

    runtime = cua_runtime.ReplRuntime()
    make_banner.assert_not_called()
    try:
        await runtime.execute("print('first')")
        await runtime.execute("print('second')")
        if platform == "win32":
            make_banner.assert_called_once_with(windows_banner.DEFAULT_AGENT_DISPLAY_NAME)
            make_session.assert_called_once_with(banner=banner)
        else:
            make_banner.assert_not_called()
            make_session.assert_called_once_with(banner=None)
    finally:
        if cleanup_fails:
            with pytest.raises(RuntimeError, match="Native worker is still running"):
                await runtime.close()
        else:
            await runtime.close()
            await runtime.close()
    session.close.assert_awaited_once()
    if platform == "win32":
        banner.close.assert_awaited_once()
    else:
        banner.close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (FileLockTimeout("native-build.lock"), "Another session is preparing the desktop driver"),
        (FileNotFoundError("Swift compiler unavailable"), "Swift compiler unavailable"),
    ],
)
async def test_repl_can_retry_after_driver_preparation_fails(monkeypatch, error, detail):
    from computer_use_mcp import session as sdk_session

    from jiuwenswarm.agents.harness.common.tools import cua_runtime
    from jiuwenswarm.agents.harness.common.tools.cua_repl import CuaReplTool

    prepare = MagicMock(side_effect=[error, None])
    monkeypatch.setattr(cua_runtime, "_prepare_native_driver", prepare)
    session = SimpleNamespace(
        execute=AsyncMock(return_value={"content": [{"type": "text", "text": "ok"}]}),
        close=AsyncMock(return_value={"isError": False}),
    )
    monkeypatch.setattr(sdk_session, "ExecutionSession", MagicMock(return_value=session))
    runtime = cua_runtime.ReplRuntime()
    tool = CuaReplTool(runtime, "test")
    try:
        failed = await tool.invoke({"code": "print('ok')"})
        assert not failed.success
        assert detail in failed.error
        assert "No REPL code was executed" in failed.error
        session.execute.assert_not_awaited()

        recovered = await tool.invoke({"code": "print('ok')"})
        assert recovered.success
        session.execute.assert_awaited_once()
    finally:
        await runtime.close()


def test_wheel_driver_retries_incomplete_native_build(monkeypatch, tmp_path):
    from computer_use import paths
    from computer_use_native_tools import native
    from jiuwenswarm.agents.harness.common.tools import cua_runtime

    _prepare_native_driver = cua_runtime._prepare_native_driver
    monkeypatch.setattr(cua_runtime, "cua_repl_unavailable_reason", lambda: "")

    driver = tmp_path / "driver"
    monkeypatch.setattr(paths, "repository_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "native_driver", lambda **kwargs: {"command": str(driver)})

    def fail_after_creating_driver(*, root):
        driver.touch()
        raise RuntimeError("build interrupted")

    build = MagicMock(side_effect=fail_after_creating_driver)
    monkeypatch.setattr(native, "build_native", build)
    with pytest.raises(RuntimeError, match="build interrupted"):
        _prepare_native_driver()

    build.side_effect = None
    _prepare_native_driver()
    monkeypatch.setattr(cua_runtime, "FileLock", MagicMock(side_effect=PermissionError("read-only driver cache")))
    _prepare_native_driver()
    assert build.call_count == 2


def test_wheel_driver_skips_preparation_after_install_build_failure(monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import cua_runtime

    monkeypatch.setattr(cua_runtime, "cua_repl_unavailable_reason", lambda: "native_build_failed")
    lock = MagicMock()
    monkeypatch.setattr(cua_runtime, "FileLock", lock)
    with pytest.raises(RuntimeError, match="native_build_failed"):
        cua_runtime._prepare_native_driver()
    lock.assert_not_called()


def test_panel_rail_is_added_to_the_cua_default_rails_not_replacing_them(monkeypatch, tmp_path):
    # The adapter puts the panel rail on the spec; agent-core's factory must
    # append its own desktop rails after it. If it ever switched to replacing
    # them, the subagent would lose its desktop runtime and context window.
    from openjiuwen.harness.subagents import cua_agent as core_cua_agent
    from openjiuwen.harness.tools.cua.rails import CuaRuntimeRail

    adapter = _deep_adapter(monkeypatch, tmp_path)
    subagents, _ = adapter._build_configured_subagents(
        MagicMock(), {"subagents": {"cua_agent": {"enabled": True}}}, {}
    )
    captured = {}
    monkeypatch.setattr(core_cua_agent, "create_deep_agent", lambda **kwargs: captured.update(kwargs))

    create_cua_agent(MagicMock(), rails=list(_cua_spec(subagents).rails))

    rails = captured["rails"]
    assert isinstance(rails[0], SubagentToolActivityRail)
    assert any(isinstance(rail, CuaRuntimeRail) for rail in rails)
