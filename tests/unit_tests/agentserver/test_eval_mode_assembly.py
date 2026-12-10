"""Evaluation mode trims Work/Code/Normal assembly to unattended-run needs.

The shared switch is ``JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1``. These tests
pin the capability boundaries: memory, review/approval, evolution, research,
multi-agent, skill-library and ask_user stay out of the initial assembly.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.common import eval_mode as eval_mode_module
from jiuwenswarm.server.runtime.agent_adapter import interface_code as code_module
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as deep_module
from jiuwenswarm.server.runtime.agent_adapter import interface_minimal as minimal_module

EVAL_ENV = "JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY"

_WORK_TRIMMED = frozenset({
    "_web_research_budget_rail", "_ssas_rail", "_model_anomaly_detection_rail",
    "_heartbeat_rail", "_session_messaging_route_rail", "_circuit_breaker_rail",
    "_avatar_rail", "_memory_forbidden_rail", "_cron_storage_rail", "_subagent_rail",
    "_cua_delegation_approval_rail", "_skill_rail", "_skill_retrieval_prompt_rail",
    "_symphony_orchestration_rail", "_symphony_graph_evolution_rail", "_ask_user_rail",
    "_work_agent_mode_rail", "_work_plan_approval_rail", "_eternal_conversation_rail",
    "_security_rail", "_permission_rail", "_response_prompt_rail",
})

_WORK_KEPT = frozenset({
    "_runtime_prompt_rail", "_stream_event_rail", "_context_processor_rail",
    "_filesystem_rail", "_multimodal_image_rail", "_task_planning_rail",
})

_CODE_KEPT = frozenset({
    "_runtime_prompt_rail", "_stream_event_rail", "_context_processor_rail",
    "_code_filesystem_rail", "_agent_md_prompt_rail", "_code_task_planning_rail",
})


def test_is_eval_mode_requires_exact_switch(monkeypatch):
    monkeypatch.delenv(EVAL_ENV, raising=False)
    assert eval_mode_module.is_eval_mode() is False
    monkeypatch.setenv(EVAL_ENV, "1")
    assert eval_mode_module.is_eval_mode() is True
    monkeypatch.setenv(EVAL_ENV, "true")
    assert eval_mode_module.is_eval_mode() is False


def _capture_work_rail_names(adapter, monkeypatch):
    captured: list[str] = []
    monkeypatch.setattr(
        adapter,
        "_instantiate_rails",
        lambda infos, config_base: captured.extend(info.attr_name for info in infos) or [],
    )
    adapter._build_agent_rails(
        {}, {"models": {}, "permissions": {"enabled": False}},
        mode="agent", composition_scope="single_agent",
    )
    return set(captured)


def test_work_rails_leave_out_eval_capabilities(monkeypatch):
    adapter = deep_module.JiuWenSwarmDeepAdapter()
    adapter._config_base_cache = {"models": {}, "permissions": {"enabled": False}}
    adapter._instance_overrides = {}
    adapter._session_instance_agent_definition = None

    monkeypatch.delenv(EVAL_ENV, raising=False)
    full = _capture_work_rail_names(adapter, monkeypatch)
    monkeypatch.setenv(EVAL_ENV, "1")
    trimmed = _capture_work_rail_names(adapter, monkeypatch)

    assert _WORK_TRIMMED <= full
    assert not (_WORK_TRIMMED & trimmed)
    assert trimmed == _WORK_KEPT


def _capture_code_rail_names(adapter, monkeypatch):
    captured: list[str] = []
    monkeypatch.setattr(
        adapter,
        "_instantiate_rails",
        lambda infos, config_base: captured.extend(info.attr_name for info in infos) or [],
    )
    adapter._build_agent_rails(
        {}, {"models": {}, "permissions": {"enabled": False}}, mode="code",
    )
    return set(captured)


def test_code_rails_leave_out_eval_capabilities(monkeypatch):
    adapter = code_module.JiuwenSwarmCodeAdapter()
    adapter._config_base_cache = {"models": {}, "permissions": {"enabled": False}}
    adapter._instance_overrides = {}
    adapter._session_instance_agent_definition = None

    monkeypatch.delenv(EVAL_ENV, raising=False)
    full = _capture_code_rail_names(adapter, monkeypatch)
    monkeypatch.setenv(EVAL_ENV, "1")
    trimmed = _capture_code_rail_names(adapter, monkeypatch)

    assert "_design_rail" in full
    assert trimmed == _CODE_KEPT


@pytest.mark.parametrize("adapter_type", [deep_module.JiuWenSwarmDeepAdapter, code_module.JiuwenSwarmCodeAdapter])
def test_eval_todo_writes_are_available_within_the_agent_tool_policy(monkeypatch, adapter_type):
    monkeypatch.setenv(EVAL_ENV, "1")
    manager = SimpleNamespace(list=lambda: [], list_tool_info=None, execute=None)
    adapter = adapter_type()
    adapter._instance = SimpleNamespace(ability_manager=manager)

    adapter._install_startup_tool_allowlist({"tools": ["todo_write", "read_file", "ask_user"]})

    assert manager.jiuwenswarm_tool_allowlist == {"todo_write", "read_file"}


class _FakeCard:
    def __init__(self, name: str = "") -> None:
        self.name = name
        self.description = ""
        self.input_params = {"properties": {"limit": {"description": ""}}}


class _FakeTool:
    def __init__(self, *_args, **_kwargs) -> None:
        self.card = _FakeCard()


def test_minimal_tools_drop_skill_tool_in_eval_mode(monkeypatch):
    monkeypatch.setattr(minimal_module, "BashTool", _FakeTool)
    monkeypatch.setattr(minimal_module, "ReadFileTool", _FakeTool)
    monkeypatch.setattr(minimal_module, "SkillTool", _FakeTool)

    monkeypatch.delenv(EVAL_ENV, raising=False)
    full = minimal_module._build_session_tools(object(), lambda: [])
    monkeypatch.setenv(EVAL_ENV, "1")
    trimmed = minimal_module._build_session_tools(object(), lambda: [])

    assert len(full) == 3
    assert len(trimmed) == 2


def test_eval_disables_smart_permission_during_session_preparation(monkeypatch):
    adapter = deep_module.JiuWenSwarmDeepAdapter()
    monkeypatch.setattr(adapter, "_auto_permission_capability_enabled", lambda: True)
    config = {"permissions": {"enabled": True, "mode": "auto"}}

    monkeypatch.delenv(EVAL_ENV, raising=False)
    assert adapter._uses_smart_permission_lifecycle(config)
    monkeypatch.setenv(EVAL_ENV, "1")
    assert not adapter._uses_smart_permission_lifecycle(config)


@pytest.mark.parametrize("enabled", [False, True])
def test_history_io_switch_follows_eval_mode(monkeypatch, enabled):
    """The module-level alias stays patchable and equal to the shared switch."""
    import importlib

    from jiuwenswarm.server.runtime.session import history_io

    monkeypatch.setenv(EVAL_ENV, "1" if enabled else "0")
    module = importlib.reload(history_io)
    try:
        assert module._SKIP_EVAL_PROCESS_HISTORY is enabled
    finally:
        monkeypatch.delenv(EVAL_ENV, raising=False)
        importlib.reload(history_io)
