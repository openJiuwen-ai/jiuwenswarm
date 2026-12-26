"""Evaluation mode trims Work/Code/Normal assembly to unattended-run needs.

The shared switch is ``JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1``. These tests
pin the capability boundaries: memory, review/approval, evolution, research,
multi-agent, skill-library and ask_user stay out of the initial assembly.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common import eval_mode as eval_mode_module
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo
from jiuwenswarm.server.runtime.agent_adapter import interface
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


@pytest.mark.asyncio
@pytest.mark.parametrize("checkpoint_enabled", [False, True])
async def test_model_step_checkpoints_can_be_disabled_without_losing_stream_events(monkeypatch, checkpoint_enabled):
    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail

    rail = JiuSwarmStreamEventRail(checkpoint_model_steps=checkpoint_enabled)
    save = AsyncMock(return_value=None)
    signal = AsyncMock()
    monkeypatch.setattr(rail, "_save_effective_context", save)
    monkeypatch.setattr(rail, "_resolve_sid", lambda *_: "normal-test")
    monkeypatch.setattr(rail, "_wait_for_resume", AsyncMock())
    monkeypatch.setattr(rail, "_emit_llm_call_signal", signal)
    ctx = SimpleNamespace(session=None, context=None, inputs=SimpleNamespace(), extra={})

    await rail.before_model_call(ctx)
    await rail.after_react_iteration(ctx)

    signal.assert_awaited_once_with(ctx, "llm_call_start")
    assert [call.kwargs["source"] for call in save.await_args_list] == (
        ["before_model_call", "after_react_iteration"] if checkpoint_enabled else []
    )


@pytest.mark.parametrize("eval_enabled", [False, True])
def test_normal_turn_reuses_language_without_changing_user_input(monkeypatch, eval_enabled):
    monkeypatch.setenv(EVAL_ENV, "1" if eval_enabled else "0")
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    config_reads = []

    def get_config():
        config_reads.append(True)
        return {"preferred_language": "zh", "memory": {"mode": "cloud"}}

    monkeypatch.setattr(interface, "get_config", get_config)
    request = AgentRequest(
        request_id="normal-input", channel_id="default",
        params={"mode": "normal", "query": "Reply as requested.", "skills": ["example"]},
    )
    facade = object.__new__(interface.JiuWenSwarm)
    with bind_preferred_language_memo(user_id=None, language="zh"):
        inputs, memory_mode, turn = facade._build_inputs(request, render_prompt=False)

    assert len(config_reads) == (0 if eval_enabled else 1)
    assert inputs["query"] == turn.text == "Reply as requested."
    assert inputs["language"] == "zh"
    assert inputs["enable_memory"] is False
    assert memory_mode == "off"
    assert inputs["run"]["context"]["extra"]["skills"] == ["example"]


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


def test_code_graph_profile_rail_follows_the_eval_switch(monkeypatch):
    """The on-root profile rail must match the eval-forced "off" prompt profile."""
    adapter = code_module.JiuwenSwarmCodeAdapter()
    adapter._config_base_cache = {"models": {}, "permissions": {"enabled": False}}
    adapter._instance_overrides = {}
    adapter._session_instance_agent_definition = None

    flags = SimpleNamespace(on_root=True)
    monkeypatch.setattr(adapter, "_code_graph_flags", lambda _config_base: flags)
    sentinel = object()
    monkeypatch.setattr(adapter, "_build_code_graph_profile_rail", lambda _config_base: sentinel)

    def _build():
        captured: list[str] = []
        monkeypatch.setattr(
            adapter,
            "_instantiate_rails",
            lambda infos, config_base: captured.extend(info.attr_name for info in infos) or [],
        )
        rails = adapter._build_agent_rails(
            {}, {"models": {}, "permissions": {"enabled": False}}, mode="code",
        )
        return set(captured), rails

    monkeypatch.delenv(EVAL_ENV, raising=False)
    _, full_rails = _build()
    monkeypatch.setenv(EVAL_ENV, "1")
    _, eval_rails = _build()

    assert sentinel in full_rails
    assert eval_rails == []


def test_eval_tool_cards_keep_only_local_document_readers(monkeypatch):
    """Eval tool discovery returns the shared readers and skips every discovery toolset."""
    monkeypatch.setenv(EVAL_ENV, "1")
    adapter = deep_module.JiuWenSwarmDeepAdapter()
    shared_cards = [object(), object()]
    calls: list[str] = []
    monkeypatch.setattr(
        adapter,
        "_prepare_work_shared_tool_cards",
        lambda: calls.append("shared") or shared_cards,
    )
    # Would build WebPaidSearchTool if the eval early return regressed.
    monkeypatch.setattr(deep_module, "is_paid_search_enabled", lambda: True)

    cards = adapter._get_tool_cards_sync("eval-owner")

    assert calls == ["shared"]
    assert cards is shared_cards
    assert not getattr(adapter, "_paid_search_registered", False)


@pytest.mark.parametrize("adapter_type", [deep_module.JiuWenSwarmDeepAdapter, code_module.JiuwenSwarmCodeAdapter])
def test_eval_todo_writes_are_available_within_the_agent_tool_policy(monkeypatch, adapter_type):
    monkeypatch.setenv(EVAL_ENV, "1")
    manager = SimpleNamespace(list=lambda: [], list_tool_info=None, execute=None)
    adapter = adapter_type()
    adapter._instance = SimpleNamespace(ability_manager=manager)

    adapter._install_startup_tool_allowlist({"tools": ["todo_write", "read_file", "ask_user"]})

    assert manager.jiuwenswarm_tool_allowlist == {"todo_write", "read_file"}


@pytest.mark.parametrize(("platform", "search_tool"), [("nt", "bash"), ("posix", "grep")])
def test_minimal_tools_drop_skill_tool_in_eval_mode(monkeypatch, platform, search_tool):
    monkeypatch.setattr(minimal_module, "os", SimpleNamespace(name=platform))
    operation = object()
    sdk_read = minimal_module.ReadFileTool(operation, language="en", enable_image_multimodal=True).card
    sdk_bash = minimal_module.BashTool(operation, language="en").card

    monkeypatch.delenv(EVAL_ENV, raising=False)
    full = minimal_module._build_session_tools(operation, lambda: [])
    monkeypatch.setenv(EVAL_ENV, "1")
    trimmed = minimal_module._build_session_tools(operation, lambda: [])

    expected = {"bash", "read_file", "edit_file", "glob", "write_file", search_tool}
    for tools, names in ((full, expected | {"skill_tool"}), (trimmed, expected)):
        cards = {tool.card.name: tool.card for tool in tools}
        assert set(cards) == names
        assert len(tools) == len(names)
        assert cards["read_file"].description == sdk_read.description.replace("grep", search_tool)
        assert cards["read_file"].input_params == sdk_read.input_params
        assert cards["bash"].input_params == sdk_bash.input_params
        for name in ("bash", "read_file"):
            assert f"{search_tool} to locate text" in cards[name].description
        for name in ("edit_file", "write_file"):
            assert f"{search_tool}, cat and sed" in cards[name].description
        if platform == "nt":
            assert all("grep" not in card.description for card in cards.values())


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


@pytest.mark.asyncio
async def test_eval_validates_saved_permission_without_loading_reload_config(monkeypatch):
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setenv(EVAL_ENV, "1")
    root = deep_module.JiuWenSwarmDeepAdapter()
    request = AgentRequest(request_id="r", session_id="s", channel_id="web", params={"query": "hello"})
    monkeypatch.setattr(root, "_auto_permission_profile_supported", lambda: True)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    monkeypatch.setattr(deep_module, "get_config", lambda: pytest.fail("unexpected reload config"))
    monkeypatch.setattr(lifecycle, "raw_metadata", lambda sid: {"channel_id": "web", "permission_selection": {}})
    select = AsyncMock()
    monkeypatch.setattr(root, "_get_or_create_session_adapter", select)
    with pytest.raises(ValueError, match="invalid_permission_selection"):
        await root._get_session_adapter_for_request(request, reserve_activity=True)
    select.assert_not_awaited()
    monkeypatch.setattr(lifecycle, "raw_metadata", lambda sid: {"channel_id": "web"})
    await root._get_session_adapter_for_request(request, reserve_activity=True)
    select.assert_awaited_once()


@pytest.mark.asyncio
async def test_eval_reuses_only_matching_shared_tools(monkeypatch):
    monkeypatch.setenv(EVAL_ENV, "1")
    adapter = deep_module.JiuWenSwarmDeepAdapter()
    tool = SimpleNamespace(card=SimpleNamespace(id="reader", stateless=True))
    registry = {"reader": tool}
    manager = SimpleNamespace(get_tool=registry.get)
    monkeypatch.setattr(deep_module, "Runner", SimpleNamespace(resource_mgr=manager))
    monkeypatch.setattr(deep_module, "_WORK_SHARED_TOOLS", (tool,))
    repair = AsyncMock(return_value=["repaired"])
    monkeypatch.setattr(deep_module, "run_history_io", repair)

    assert await adapter._get_tool_cards("first") == [tool.card]
    repair.assert_not_awaited()
    registry.clear()
    assert await adapter._get_tool_cards("second") == ["repaired"]
    repair.assert_awaited_once_with(adapter._get_tool_cards_sync, "second")


@pytest.mark.parametrize("mode", ["agent.work.normal", "agent.code.normal"])
@pytest.mark.parametrize("enabled", [True, False])
def test_eval_plain_text_skips_interactive_prompt_only(monkeypatch, mode, enabled):
    from jiuwenswarm.common.context_keys import JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY

    monkeypatch.setenv(EVAL_ENV, "1" if enabled else "0")
    monkeypatch.setattr(interface, "get_config", lambda: {"preferred_language": "en"})
    request = AgentRequest(request_id="text", channel_id="web", params={"mode": mode, "query": "hello"})
    facade = object.__new__(interface.JiuWenSwarm)
    inputs, _, _ = facade._build_inputs(request, render_prompt=False)
    assert inputs["run"]["context"]["extra"].get(JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY, False) is enabled
    request.params["query"] = {"type": "a2ui.client_event", "event": {}}
    inputs, _, _ = facade._build_inputs(request, render_prompt=False)
    assert not inputs.get("skip_a2ui")


@pytest.mark.parametrize("mode", ["normal", "minimal", "agent.work.normal", "agent.code.normal"])
def test_eval_metadata_is_local_to_one_root_and_turn(tmp_path, monkeypatch, mode):
    from jiuwenswarm.common import eval_sessions
    from jiuwenswarm.common.model_selection_store import get_session_model_selection
    from jiuwenswarm.server.runtime.session import session_metadata as store

    monkeypatch.setenv(EVAL_ENV, "1")
    root = tmp_path / "sessions"
    monkeypatch.setattr(eval_sessions, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(store, "get_agent_sessions_dir", lambda: root)
    sid = "single-use-eval"
    selection = {"type": "model", "id": "test-model"}
    store.init_session_metadata(session_id=sid, mode=mode, model_selection=selection, project_dir=str(tmp_path))
    try:
        assert eval_sessions.contains(sid)
        eval_sessions.publish_runtime(sid, {"model": "test-model"})
        assert eval_sessions.runtime(sid) == {"model": "test-model"}
        snapshot = store.get_session_metadata(sid, cache_bust=True)
        snapshot["model_selection"]["id"] = "other"
        assert get_session_model_selection(sid).id == "test-model"
        store.sync_session_request_metadata(session_id=sid, mode=mode, explicit_mode_provided=True)
        assert store.get_session_metadata(sid)["project_dir"] == str(tmp_path)
        with monkeypatch.context() as other:
            other.setattr(eval_sessions, "get_agent_sessions_dir", lambda: tmp_path / "other")
            assert eval_sessions.read(sid) is None
        assert not (root / sid).exists()
    finally:
        eval_sessions.release(sid)
    assert eval_sessions.read(sid) is None
    assert eval_sessions.runtime(sid) is None


@pytest.mark.parametrize("work_mode", ["work", "code"])
@pytest.mark.parametrize("enabled", [True, False])
def test_implicit_default_route_uses_resolved_mode_only_for_evaluation(tmp_path, monkeypatch, work_mode, enabled):
    from jiuwenswarm.common import eval_sessions
    from jiuwenswarm.runtime.request import resolve_runtime_mode
    from jiuwenswarm.server.runtime.session import session_metadata as store

    monkeypatch.setenv(EVAL_ENV, "1" if enabled else "0")
    root = tmp_path / "sessions"
    monkeypatch.setattr(eval_sessions, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(store, "get_agent_sessions_dir", lambda: root)
    sid = "implicit-default"
    mode = resolve_runtime_mode({}, work_mode=work_mode).canonical_mode
    if not enabled:
        from unittest.mock import Mock

        enqueue = Mock()
        monkeypatch.setattr(store, "_enqueue_write", enqueue)
    try:
        store.sync_session_request_metadata(
            session_id=sid, mode=mode, work_mode=work_mode, explicit_mode_provided=False,
        )
        if enabled:
            assert eval_sessions.read(sid)["mode"] == mode
            assert not (root / sid).exists()
        else:
            assert not eval_sessions.contains(sid)
            assert enqueue.call_args.args[1]["mode"] == "unknown"
    finally:
        eval_sessions.release(sid)


@pytest.mark.parametrize("mode", ["team.work.normal", "team.code.normal", "agent.code.plan", "agent.work.plan"])
def test_non_chat_routes_keep_persistence(monkeypatch, mode):
    monkeypatch.setenv(EVAL_ENV, "1")
    assert not eval_mode_module.is_single_use_evaluation(mode)
