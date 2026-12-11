# coding: utf-8
"""YAML timeout values reach core without creating default per-tool entries."""

from importlib.resources import files
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from jiuwenswarm.common.tool_timeouts import deep_agent_timeout_kwargs
from openjiuwen.core.foundation.tool import ToolCard, McpToolCard
from openjiuwen.core.foundation.tool.mcp.base import mcp_model_tool_name
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.harness.browser_task_deadline import browser_task_budget_s
from openjiuwen.harness.schema.config import DeepAgentConfig
from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec


def test_omitted_config_preserves_all_tool_defaults():
    config = DeepAgentConfig(**deep_agent_timeout_kwargs({}))
    assert config.tool_call_timeouts.tools == {}
    assert config.tool_call_timeouts.mcp == {}
    assert config.subagent_timeouts == {}
    parent = SimpleNamespace(deep_config=config)
    assert browser_task_budget_s(parent, "simple") == 300
    assert browser_task_budget_s(parent, "complex") == 600


@pytest.mark.parametrize("subagents", [
    None,
    [],
    [{"name": "code_agent"}],
    "code_agent",
    True,
    1,
])
def test_non_mapping_subagents_preserve_tool_timeouts(subagents):
    config = DeepAgentConfig(**deep_agent_timeout_kwargs({
        "subagents": subagents,
        "tool_call_timeouts": {"tools": {"probe": 12}},
    }))
    assert config.subagent_timeouts == {}
    assert config.tool_call_timeouts.tools == {"probe": 12}


def test_yaml_overrides_survive_spec_serialization_and_registration():
    react = yaml.safe_load('''
tool_call_timeouts:
  tools:
    free_search: 0.05
    custom_tool: null
  mcp:
    server:
      query: 120
subagents:
  general_agent:
    enabled: true
    turn_timeout_s: 15
  browser_agent:
    task_timeout_s: 12
''')
    spec = DeepAgentSpec(**deep_agent_timeout_kwargs(react))
    restored = DeepAgentSpec.model_validate_json(spec.model_dump_json())
    manager = AbilityManager()
    manager.set_tool_call_timeouts(restored.tool_call_timeouts)
    name = mcp_model_tool_name("server", "query")
    cards = [
        (ToolCard(name="free_search", call_timeout=20), 0.05),
        (ToolCard(name="custom_tool", call_timeout=20), None),
        (McpToolCard(name=name, server_name="server", call_timeout=20), 120),
    ]
    for card, expected_timeout in cards:
        manager.add(card)
        # Core preserves registry ownership and stores execution overrides separately.
        assert manager.get(card.name) is card
        assert card.call_timeout == 20
        assert manager.get_tool_timeout_card(card).call_timeout == expected_timeout
    general = restored.subagent_timeouts["general-purpose"]
    assert general.turn_timeout_s == 15
    assert "task_timeout_s" not in general.model_fields_set
    assert restored.subagent_timeouts["browser_agent"].task_timeout_s == 12


@pytest.mark.parametrize("raw", [
    {"tool_call_timeouts": {"tools": {"probe": 0}}},
    {"tool_call_timeouts": {"mcp": {"server": {"query": -1}}}},
    {"subagents": {"general_agent": {"task_timeout_s": 0}}},
    {"subagents": {"general_agent": {"turn_timeout_s": float("inf")}}},
])
def test_invalid_values_fail_before_agent_creation(raw):
    with pytest.raises(ValidationError):
        deep_agent_timeout_kwargs(raw)


def test_browser_tiers_round_trip_only_for_browser():
    react = yaml.safe_load("""
subagents:
  browser_agent: {simple_task_timeout_s: 900, complex_task_timeout_s: 1800}
  cua_agent: {simple_task_timeout_s: 3, task_timeout_s: 77}
""")
    spec = DeepAgentSpec(**deep_agent_timeout_kwargs(react))
    restored = DeepAgentSpec.model_validate_json(spec.model_dump_json())
    entries = restored.subagent_timeouts
    assert entries["browser_agent"].model_dump() == {"simple_task_timeout_s": 900, "complex_task_timeout_s": 1800}
    assert entries["cua_agent"].model_dump() == {"task_timeout_s": 77}
    parent = SimpleNamespace(deep_config=restored)
    assert browser_task_budget_s(parent, "simple") == 900
    assert browser_task_budget_s(parent, "complex") == 1800


def test_packaged_template_runs_on_an_sdk_without_tier_support(monkeypatch):
    class LegacyTimeouts:
        model_fields = {}

    template = files("jiuwenswarm").joinpath("resources", "config.yaml")
    settings = yaml.safe_load(template.read_text(encoding="utf-8"))["react"]["subagents"]["browser_agent"]
    assert settings["simple_task_timeout_s"] is None and settings["complex_task_timeout_s"] is None
    react = {"subagents": {"browser_agent": settings}}
    monkeypatch.setattr("jiuwenswarm.common.tool_timeouts.SubagentTimeouts", LegacyTimeouts)
    assert deep_agent_timeout_kwargs(react)["subagent_timeouts"] == {}
    settings["simple_task_timeout_s"] = 900
    with pytest.raises(ValueError, match="SDK with browser deadline support"):
        deep_agent_timeout_kwargs(react)


@pytest.mark.parametrize("invalid", [0, -1, False, True, float("nan"), float("inf"), "300s"])
def test_invalid_browser_tier_does_not_reach_dispatch(invalid):
    with pytest.raises(ValueError):
        deep_agent_timeout_kwargs({"subagents": {"browser_agent": {"simple_task_timeout_s": invalid}}})
