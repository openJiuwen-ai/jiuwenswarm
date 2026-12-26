# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from openjiuwen.extensions.observability.demand import (
    get_trajectory_span_processor,
)
from jiuwenswarm.agents.harness.common.tools.session_messaging_toolkit import (
    SESSION_MESSAGING_ROUTE_EXTRA_KEY,
)
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_deep_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.runtime.symphony.llm import SYMPHONY_LLM_CONFIG_REF_KEY


def _assert_symphony_request_model_context(inputs: dict) -> None:
    run = inputs["run"]
    assert run["kind"] == "normal"
    # Other per-invocation resources may ride along in this extensible mapping.
    # Keep the required host metadata without pinning unrelated extra keys.
    assert {
        SYMPHONY_LLM_CONFIG_REF_KEY,
        SESSION_MESSAGING_ROUTE_EXTRA_KEY,
    } <= set(run["context"]["extra"])
    reference = run["context"]["extra"][SYMPHONY_LLM_CONFIG_REF_KEY]
    assert isinstance(reference, str)
    assert len(reference) == 64


@pytest.mark.anyio
async def test_team_evolution_approval_dispatches_core_continuation(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    rail = SimpleNamespace(
        _pending_approval_snapshots={"team_skill_evolve_create_1": None},
        pop_approval_continuation=lambda request_id: (
            "create the approved skill"
            if request_id == "team_skill_evolve_create_1"
            else None
        ),
    )
    manager = SimpleNamespace(interact=AsyncMock(return_value=(True, None)))
    monkeypatch.setattr(adapter, "find_team_skill_rail", lambda *_args: rail)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_team_manager",
        lambda _channel_id: manager,
    )
    monkeypatch.setattr(
        interface_deep_module,
        "approved_record_ids_from_answers",
        lambda _answers, _labels, _record_ids: (True, None),
    )
    approve = AsyncMock()
    monkeypatch.setattr(interface_deep_module, "approve_evolution_records", approve)

    handled = await adapter.handle_team_skill_evolve_approval(
        "team_skill_evolve_create_1",
        [{"selected_options": ["接收"]}],
        "sess-1",
        "web",
    )

    assert handled is True
    approve.assert_awaited_once_with(
        rail,
        "team_skill_evolve_create_1",
        None,
    )
    manager.interact.assert_awaited_once_with("sess-1", "create the approved skill")


@pytest.mark.anyio
async def test_approved_evolution_stays_successful_when_continuation_delivery_fails(
    monkeypatch,
):
    adapter = JiuWenSwarmDeepAdapter()
    rail = SimpleNamespace(
        _pending_approval_snapshots={"team_skill_evolve_create_1": None},
        pop_approval_continuation=lambda _request_id: "create the approved skill",
    )
    manager = SimpleNamespace(interact=AsyncMock(return_value=(False, "session ended")))
    push_resolution = AsyncMock()
    monkeypatch.setattr(adapter, "find_team_skill_rail", lambda *_args: rail)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.team_manager.get_team_manager",
        lambda _channel_id: manager,
    )
    monkeypatch.setattr(
        interface_deep_module,
        "approved_record_ids_from_answers",
        lambda _answers, _labels, _record_ids: (True, None),
    )
    approve = AsyncMock()
    monkeypatch.setattr(interface_deep_module, "approve_evolution_records", approve)
    monkeypatch.setattr(
        adapter,
        "_push_team_skill_evolve_resolution_status",
        push_resolution,
    )

    handled = await adapter.handle_team_skill_evolve_approval(
        "team_skill_evolve_create_1",
        [{"selected_options": ["接收"]}],
        "sess-1",
        "web",
    )

    assert handled is True
    approve.assert_awaited_once_with(rail, "team_skill_evolve_create_1", None)
    manager.interact.assert_awaited_once_with("sess-1", "create the approved skill")
    push_resolution.assert_awaited_once_with(
        "team_skill_evolve_create_1",
        session_id="sess-1",
        channel_id="web",
        accepted=True,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("query", "mode", "slash_command", "expected_output"),
    [
        (
            "/evolve demo-skill improve",
            "agent.fast",
            "evolve",
            "agent.fast 模式下演进功能不可用。",
        ),
        (
            "/evolve_simplify demo-skill",
            "code.normal",
            "evolve_simplify",
            "code.normal 模式下演进功能不可用。",
        ),
        (
            "/evolve demo-skill improve",
            "auto_harness",
            "evolve",
            "auto_harness 模式下演进功能不可用。",
        ),
    ],
)
async def test_evolve_slash_reports_current_mode_when_unsupported(
    query: str,
    mode: str,
    slash_command: str,
    expected_output: str,
):
    adapter = JiuWenSwarmDeepAdapter()

    result = await adapter._handle_slash_command(  # pylint: disable=protected-access
        query,
        session_id="sess-evolve-mode",
        mode=mode,
    )

    assert result is not None
    assert result["slash_command"] == slash_command
    assert result["result_type"] == "error"
    assert result["output"] == expected_output


@pytest.mark.anyio
async def test_evolve_slash_checks_enabled_without_lazy_registering(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": False}}}  # pylint: disable=protected-access

    async def _unexpected_register():
        raise AssertionError("slash enabled check must not register active evolution rails")

    def _unexpected_store(*_args, **_kwargs):
        raise AssertionError("disabled evolution slash must not initialize evolution store")

    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _unexpected_register)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.evolution_slash.EvolutionStore",
        _unexpected_store,
    )

    result = await adapter._handle_slash_command(  # pylint: disable=protected-access
        "/evolve demo-skill improve",
        session_id="sess-evolve-disabled",
        mode="agent.plan",
    )

    assert result is not None
    assert result["slash_command"] == "evolve"
    assert result["result_type"] == "error"
    assert result["output"] == "演进功能未启用。"


@pytest.mark.anyio
async def test_evolve_slash_allows_team_without_lazy_registering(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": True}}}  # pylint: disable=protected-access

    async def _unexpected_register():
        raise AssertionError("team slash availability check must not register single-agent evolution rails")

    async def _fake_handler(_query, context):
        assert context.mode == "team"
        assert context.evolution_enabled is True
        return {"output": "team slash handled", "result_type": "answer"}

    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _unexpected_register)
    monkeypatch.setattr(interface_deep_module, "handle_evolution_slash_command", _fake_handler)

    result = await adapter._handle_slash_command(  # pylint: disable=protected-access
        "/evolve_list demo-skill",
        session_id="sess-team-evolve",
        mode="team",
    )

    assert result is not None
    assert result["slash_command"] == "evolve_list"
    assert result["result_type"] == "answer"
    assert result["output"] == "team slash handled"


@pytest.mark.parametrize("auto_save", [False, True])
@pytest.mark.anyio
async def test_evolve_slash_lazy_init_registers_active_review_rails(monkeypatch, auto_save):
    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)

    class _FakeUnifiedEvolutionRail:
        pass

    class _FakeEvolutionInterruptRail:
        pass

    class _FakeSubagentRail:
        pass

    class _FakeInstance:
        def __init__(self):
            self.registered: list[object] = []

        def add_rail(self, rail):
            self.registered.append(rail)
            return self

        async def register_rail(self, rail):
            self.registered.append(rail)

        def find_rails_by_type(self, rail_types):
            return [rail for rail in self.registered if isinstance(rail, rail_types)]

    class _FakeSkillManager:
        @staticmethod
        def list_execution_disabled_skills():
            return ["disabled-demo"]

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = _FakeInstance()  # pylint: disable=protected-access
    adapter._config_base_cache = {  # pylint: disable=protected-access
        "permissions": {"enabled": not auto_save},
        "react": {
            "evolution": {
                "skill_evolution": True,
                "auto_save": auto_save,
            },
        },
        "model_name": "configured-model",
    }
    adapter._skill_manager = _FakeSkillManager()  # pylint: disable=protected-access
    adapter._default_model_name = "default-model"  # pylint: disable=protected-access
    adapter._model = object()  # pylint: disable=protected-access

    monkeypatch.setattr(interface_deep_module, "UnifiedEvolutionRail", _FakeUnifiedEvolutionRail)
    monkeypatch.setattr(interface_deep_module, "EvolutionInterruptRail", _FakeEvolutionInterruptRail)
    monkeypatch.setattr(interface_deep_module, "SubagentRail", _FakeSubagentRail)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "en")
    monkeypatch.setenv("EVOLUTION_AUTO_SCAN", "true")

    configure_calls = []

    async def _fake_configure(agent, **kwargs):
        configure_calls.append(kwargs)
        await agent.register_rail(_FakeEvolutionInterruptRail())
        await agent.register_rail(_FakeUnifiedEvolutionRail())

    monkeypatch.setattr(
        interface_deep_module,
        "configure_unified_evolution_runtime",
        _fake_configure,
    )

    result = await adapter._ensure_evolution_rail_for_slash("agent.plan")  # pylint: disable=protected-access

    assert result is None
    registered = adapter._instance.registered  # pylint: disable=protected-access
    assert len(registered) == 2
    assert isinstance(registered[0], _FakeEvolutionInterruptRail)
    assert isinstance(registered[1], _FakeUnifiedEvolutionRail)
    assert len(configure_calls) == 1
    manager = configure_calls[0]["manager"]
    modules = configure_calls[0]["modules"]
    assert manager.language == "en"
    assert manager.auto_save is auto_save
    assert manager.trajectory_span_processor is get_trajectory_span_processor()
    skill_evo = next(
        mod for mod in modules if isinstance(mod, interface_deep_module.SkillEvolutionModule)
    )
    skill_create = next(
        mod for mod in modules if isinstance(mod, interface_deep_module.SkillCreateModule)
    )
    assert skill_evo._model == "default-model"  # pylint: disable=protected-access
    assert skill_evo.auto_save is auto_save
    assert skill_evo._disabled_skills == frozenset({"disabled-demo"})  # pylint: disable=protected-access
    assert skill_create is not None


def test_sync_active_evolution_review_agent_after_reload_restores_retained_rail(monkeypatch):
    class _FakeSkillEvolutionRail:
        def __init__(self):
            self.registered_agent = None

        def _register_evolution_review_agent(self, agent):
            self.registered_agent = agent

    class _FakeEvolutionInterruptRail:
        pass

    class _FakeSubagentRail:
        pass

    class _FakeInstance:
        def __init__(self, rails):
            self.rails = rails

        def find_rails_by_type(self, rail_types):
            return [rail for rail in self.rails if isinstance(rail, rail_types)]

    rail = _FakeSkillEvolutionRail()
    interrupt_rail = _FakeEvolutionInterruptRail()
    subagent_rail = _FakeSubagentRail()
    instance = _FakeInstance([subagent_rail, interrupt_rail, rail])
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = instance  # pylint: disable=protected-access
    adapter._skill_evolution_rail = rail  # pylint: disable=protected-access
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": True}}}  # pylint: disable=protected-access

    monkeypatch.setattr(interface_deep_module, "SkillEvolutionRail", _FakeSkillEvolutionRail)
    monkeypatch.setattr(interface_deep_module, "EvolutionInterruptRail", _FakeEvolutionInterruptRail)
    monkeypatch.setattr(interface_deep_module, "SubagentRail", _FakeSubagentRail)

    adapter._sync_active_evolution_review_agent_after_reload()  # pylint: disable=protected-access

    assert rail.registered_agent is instance
    assert adapter._skill_evolution_rail is rail  # pylint: disable=protected-access
    assert adapter._evolution_interrupt_rail is interrupt_rail  # pylint: disable=protected-access
    assert adapter._subagent_rail is subagent_rail  # pylint: disable=protected-access


def test_sync_active_evolution_review_agent_after_reload_skips_when_disabled():
    class _FakeSkillEvolutionRail:
        @staticmethod
        def _register_evolution_review_agent(_agent):
            raise AssertionError("disabled evolution must not restore review agent")

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = object()  # pylint: disable=protected-access
    adapter._skill_evolution_rail = _FakeSkillEvolutionRail()  # pylint: disable=protected-access
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": False}}}  # pylint: disable=protected-access

    adapter._sync_active_evolution_review_agent_after_reload()  # pylint: disable=protected-access


@pytest.mark.anyio
async def test_agent_evolve_simplify_routes_to_slash_handler(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": True}}}  # pylint: disable=protected-access

    async def _fake_handler(_query, context):
        assert context.mode == "agent.plan"
        return {"result_type": "answer", "output": "Already minimal"}

    monkeypatch.setattr(interface_deep_module, "handle_evolution_slash_command", _fake_handler)

    result = await adapter._handle_slash_command(  # pylint: disable=protected-access
        "/evolve_simplify demo-skill",
        session_id="sess-agent-evolve",
        mode="agent.plan",
    )

    assert result is not None
    assert result["slash_command"] == "evolve_simplify"
    assert result["result_type"] == "answer"
    assert result["output"] == "Already minimal"


@pytest.mark.anyio
async def test_handle_user_answer_routes_regular_evolution_approval_without_request_prefix(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._is_session_scoped_adapter = True  # pylint: disable=protected-access
    seen: list[tuple[str, list[dict[str, list[str]]]]] = []

    async def _fake_handle_evolution_approval(request_id: str, answers: list):
        seen.append((request_id, answers))
        return True

    monkeypatch.setattr(adapter, "_handle_evolution_approval", _fake_handle_evolution_approval)

    response = await adapter.handle_user_answer(
        AgentRequest(
            request_id="answer-1",
            channel_id="web",
            session_id="sess-agent-evolve",
            req_method=ReqMethod.CHAT_ANSWER,
            params={
                "request_id": "regular_123",
                "answers": [{"selected_options": ["接收"]}],
                "source": "skill_evolution_approval",
                "approval_schema": "openjiuwen.skill_evolution_approval.v1",
                "evolution_meta": {
                    "event_kind": "approval",
                    "rail_kind": "regular",
                    "approval_kind": "evolve",
                },
            },
        )
    )

    assert seen == [("regular_123", [{"selected_options": ["接收"]}])]
    assert response.payload == {"accepted": True, "resolved": True}


@pytest.mark.anyio
async def test_handle_user_answer_does_not_route_call_interrupt_approval_to_regular_rail(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._is_session_scoped_adapter = True  # pylint: disable=protected-access

    async def _unexpected_handle_evolution_approval(*_args, **_kwargs):
        raise AssertionError("call_* interrupt approval must not use regular evolution rail")

    monkeypatch.setattr(adapter, "_handle_evolution_approval", _unexpected_handle_evolution_approval)

    response = await adapter.handle_user_answer(
        AgentRequest(
            request_id="answer-1",
            channel_id="web",
            session_id="sess-agent-evolve",
            req_method=ReqMethod.CHAT_ANSWER,
            params={
                "request_id": "call_123",
                "answers": [{"selected_options": ["allow_once"]}],
                "source": "skill_evolution_approval",
                "approval_schema": "openjiuwen.skill_evolution_approval.v1",
                "evolution_meta": {
                    "event_kind": "approval",
                    "rail_kind": "regular",
                    "approval_kind": "evolve",
                    "approval_transport": "interrupt",
                },
            },
        )
    )

    assert response.payload == {"accepted": True, "resolved": False}


@pytest.mark.anyio
async def test_agent_evolve_rebuild_routes_to_slash_adapter(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": True}}}  # pylint: disable=protected-access

    async def _fake_handler(query, _context):
        assert query == "/evolve_rebuild demo-skill"
        return {
            "result_type": "followup",
            "action": "run_rebuild_followup",
            "followup_prompt": "review and rebuild demo-skill",
            "skill_name": "demo-skill",
        }

    monkeypatch.setattr(interface_deep_module, "handle_evolution_slash_command", _fake_handler)

    result = await adapter._handle_slash_command(  # pylint: disable=protected-access
        "/evolve_rebuild demo-skill",
        session_id="sess-agent-evolve",
        mode="agent.plan",
    )

    assert result is not None
    assert result["slash_command"] == "evolve_rebuild"
    assert result["result_type"] == "followup"
    assert result["action"] == "run_rebuild_followup"
    assert result["skill_name"] == "demo-skill"


@pytest.mark.anyio
async def test_agent_evolve_rollback_routes_to_slash_without_rail(monkeypatch):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": True}}}  # pylint: disable=protected-access
    adapter._skill_evolution_rail = None  # pylint: disable=protected-access

    async def _unexpected_ensure_rail(_mode: str):
        raise AssertionError("rollback slash must not initialize or require SkillEvolutionRail")

    async def _fake_handler(query, context):
        assert query == "/evolve_rollback demo-skill latest"
        assert context.mode == "agent.plan"
        return {"result_type": "answer", "output": "rolled back"}

    monkeypatch.setattr(adapter, "_ensure_evolution_rail_for_slash", _unexpected_ensure_rail)
    monkeypatch.setattr(interface_deep_module, "handle_evolution_slash_command", _fake_handler)

    result = await adapter._handle_slash_command(  # pylint: disable=protected-access
        "/evolve_rollback demo-skill latest",
        session_id="sess-agent-evolve",
        mode="agent.plan",
    )

    assert result is not None
    assert result["slash_command"] == "evolve_rollback"
    assert result["result_type"] == "answer"
    assert result["output"] == "rolled back"


@pytest.mark.parametrize(
    "action",
    [
        "run_rebuild_followup",
        "run_evolve_followup",
        "run_simplify_followup",
    ],
)
def test_agent_slash_followup_prompt_extraction_accepts_all_evolution_followups(action: str):
    result = {
        "action": action,
        "followup_prompt": "review and continue code-runner",
        "result_type": "followup",
    }

    assert (
        JiuWenSwarmDeepAdapter._extract_followup_prompt(result)  # pylint: disable=protected-access
        == "review and continue code-runner"
    )


def _adapter_ready_for_followup_execution(monkeypatch: pytest.MonkeyPatch) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(  # pylint: disable=protected-access
        get_context_usage=lambda **_kwargs: {},
    )
    adapter._is_session_scoped_adapter = True  # pylint: disable=protected-access
    monkeypatch.setattr(adapter, "_has_valid_model_config", lambda _model_name="": True)
    monkeypatch.setattr(adapter, "_bind_runtime_cron_context", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_reset_runtime_cron_context", lambda _tokens: None)
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda _request: None)
    monkeypatch.setattr(
        adapter,
        "_apply_model_to_react_agent",
        lambda _model, **_kwargs: None,
    )
    monkeypatch.setattr(adapter, "_mark_session_active", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_register_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unregister_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unmark_session_active", lambda _session_id, **_kwargs: None)
    async def _noop_update_runtime_config(_runtime_config):
        return None

    monkeypatch.setattr(adapter, "_update_runtime_config", _noop_update_runtime_config)
    return adapter


def _install_interaction_followup_agent(
    adapter: JiuWenSwarmDeepAdapter,
    *,
    chunk: SimpleNamespace,
    seen_inputs: list[dict],
) -> None:
    """Wire attach_output/send_input so slash follow-up continues into interaction."""

    class _FakeInteractionStream:
        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield chunk

        async def close(self, *, abort_active_round: bool = False) -> None:
            return None

    async def _send_input(request) -> None:
        seen_inputs.append(dict(request.inputs))

    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream()
    )
    adapter._instance.send_input = AsyncMock(  # pylint: disable=protected-access
        side_effect=_send_input
    )


def _capture_agent_run_close(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability as swarm_agent_observability

    closed_run_spans: list[dict] = []
    monkeypatch.setattr(
        harness_observability,
        "open_agent_run_span",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        harness_observability,
        "close_agent_run_span",
        lambda _handle, **kwargs: closed_run_spans.append(kwargs),
    )
    monkeypatch.setattr(
        swarm_agent_observability,
        "sync_agent_observability",
        lambda **_kwargs: None,
    )
    return closed_run_spans


@pytest.mark.anyio
async def test_stream_error_answer_aborts_active_round_without_debug_logger(monkeypatch):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    closed_with: list[bool] = []
    opened_run_spans: list[dict] = []
    closed_run_spans: list[dict] = []

    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability as swarm_agent_observability

    monkeypatch.setattr(
        harness_observability,
        "open_agent_run_span",
        lambda **kwargs: opened_run_spans.append(kwargs),
    )
    monkeypatch.setattr(
        harness_observability,
        "close_agent_run_span",
        lambda _handle, **kwargs: closed_run_spans.append(kwargs),
    )
    monkeypatch.setattr(
        swarm_agent_observability,
        "sync_agent_observability",
        lambda **_kwargs: None,
    )

    class _FakeInteractionStream:
        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield SimpleNamespace(
                type="answer",
                payload={
                    "output": "任务循环单轮执行超过 10 秒，已终止本轮任务。",
                    "result_type": "error",
                },
            )

        async def close(self, *, abort_active_round: bool = False) -> None:
            closed_with.append(abort_active_round)

    adapter._instance.attach_output = AsyncMock(return_value=_FakeInteractionStream())
    adapter._instance.send_input = AsyncMock()

    chunks = [
        chunk
        async for chunk in adapter.process_message_stream_impl(
            AgentRequest(
                request_id="req-timeout",
                channel_id="web",
                session_id="sess-timeout",
                params={"query": "run benchmark", "mode": "agent.plan"},
                is_stream=True,
            ),
            {"query": "run benchmark"},
        )
    ]

    payloads = [chunk.payload for chunk in chunks if isinstance(chunk.payload, dict)]
    assert {
        "event_type": "chat.error",
        "error": "任务循环单轮执行超过 10 秒，已终止本轮任务。",
    } in payloads
    assert not any(payload.get("event_type") == "chat.final" for payload in payloads)
    assert closed_with == [True]
    assert opened_run_spans[0]["mode"] == "agent.work.plan"
    assert len(closed_run_spans) == 1
    assert closed_run_spans[0]["exception"] is None
    assert closed_run_spans[0]["error_type"] == "answer_error"
    assert closed_run_spans[0]["error_message"] == (
        "任务循环单轮执行超过 10 秒，已终止本轮任务。"
    )


@pytest.mark.anyio
async def test_non_stream_error_answer_closes_root_with_structured_failure(monkeypatch):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    opened_run_spans: list[dict] = []
    closed_run_spans: list[dict] = []
    seen_inputs: list[dict] = []

    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability as swarm_agent_observability

    monkeypatch.setattr(
        harness_observability,
        "open_agent_run_span",
        lambda **kwargs: opened_run_spans.append(kwargs),
    )
    monkeypatch.setattr(
        harness_observability,
        "close_agent_run_span",
        lambda _handle, **kwargs: closed_run_spans.append(kwargs),
    )
    monkeypatch.setattr(
        swarm_agent_observability,
        "sync_agent_observability",
        lambda **_kwargs: None,
    )
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(
            type="answer",
            payload={"output": "provider rejected request", "result_type": "error"},
        ),
        seen_inputs=seen_inputs,
    )

    response = await adapter.process_message_impl(
        AgentRequest(
            request_id="req-provider-error",
            channel_id="web",
            session_id="sess-provider-error",
            params={"query": "run", "mode": "agent.plan"},
        ),
        {"query": "run"},
    )

    assert response.ok is False
    assert response.payload == {"error": "provider rejected request"}
    assert opened_run_spans[0]["mode"] == "agent.work.plan"
    assert len(closed_run_spans) == 1
    assert closed_run_spans[0]["exception"] is None
    assert closed_run_spans[0]["error_type"] == "answer_error"
    assert closed_run_spans[0]["error_message"] == "provider rejected request"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("chunk", "expected_type", "expected_message"),
    [
        (
            SimpleNamespace(
                type=interface_deep_module.ERROR_EVENT_TYPE,
                payload={"code": "provider_failed", "message": "model unavailable"},
            ),
            "provider_failed",
            "model unavailable",
        ),
        (
            SimpleNamespace(
                type="error",
                payload={"error_type": "transport_error", "error": "socket closed"},
            ),
            "transport_error",
            "socket closed",
        ),
        (
            {
                "type": interface_deep_module.ERROR_EVENT_TYPE,
                "payload": {"code": "dict_error", "message": "dict failure"},
            },
            "dict_error",
            "dict failure",
        ),
    ],
)
async def test_stream_structured_errors_close_root_as_error(
    monkeypatch,
    chunk,
    expected_type: str,
    expected_message: str,
):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    closed_run_spans = _capture_agent_run_close(monkeypatch)
    seen_inputs: list[dict] = []
    _install_interaction_followup_agent(
        adapter,
        chunk=chunk,
        seen_inputs=seen_inputs,
    )

    _chunks = [
        item
        async for item in adapter.process_message_stream_impl(
            AgentRequest(
                request_id="req-structured-error",
                channel_id="web",
                session_id="sess-structured-error",
                params={"query": "run", "mode": "agent.plan"},
                is_stream=True,
            ),
            {"query": "run"},
        )
    ]

    assert len(closed_run_spans) == 1
    assert closed_run_spans[0]["exception"] is None
    assert closed_run_spans[0]["error_type"] == expected_type
    assert closed_run_spans[0]["error_message"] == expected_message


@pytest.mark.anyio
async def test_stream_goal_control_error_closes_open_root_as_error(monkeypatch):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    closed_run_spans = _capture_agent_run_close(monkeypatch)
    adapter._instance.attach_output = AsyncMock(return_value=None)  # pylint: disable=protected-access

    async def _goal_error(**_kwargs):
        return {
            "result_type": "goal_error",
            "error_code": "invalid_goal",
            "error": "goal rejected",
        }

    monkeypatch.setattr(adapter, "_dispatch_goal_control", _goal_error)

    chunks = [
        item
        async for item in adapter.process_message_stream_impl(
            AgentRequest(
                request_id="req-goal-error",
                channel_id="web",
                session_id="sess-goal-error",
                req_method=ReqMethod.COMMAND_GOAL,
                params={
                    "query": "",
                    "mode": "agent.plan",
                    "action": "set",
                    "objective": "bad goal",
                },
                is_stream=True,
            ),
            {"query": ""},
        )
    ]

    assert chunks[0].payload["event_type"] == interface_deep_module.ERROR_EVENT_TYPE
    assert chunks[0].payload["code"] == "invalid_goal"
    assert len(closed_run_spans) == 1
    assert closed_run_spans[0]["error_type"] == "invalid_goal"
    assert closed_run_spans[0]["error_message"] == "goal rejected"


@pytest.mark.anyio
async def test_non_stream_error_answer_returns_failure_instead_of_empty_success(monkeypatch):
    """openjiuwen's terminal ``answer/result_type:error`` must reach cron callers."""
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    seen_inputs: list[dict] = []
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(
            type="answer",
            payload={
                "output": "Error code: 401 - model access denied",
                "result_type": "error",
            },
        ),
        seen_inputs=seen_inputs,
    )

    response = await adapter.process_message_impl(
        AgentRequest(
            request_id="req-model-error",
            channel_id="__cron__",
            session_id="cron-session",
            params={"query": "run task", "mode": "agent"},
        ),
        {"query": "run task"},
    )

    assert response.ok is False
    assert response.payload == {"error": "Error code: 401 - model access denied"}
    assert len(seen_inputs) == 1
    assert seen_inputs[0]["query"] == "run task"
    assert "_turn_number" not in seen_inputs[0]
    _assert_symphony_request_model_context(seen_inputs[0])


@pytest.mark.anyio
async def test_agent_non_stream_slash_followup_continues_into_runner(monkeypatch):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    adapter._kv_cache_affinity_enabled = True
    monkeypatch.setattr(
        adapter,
        "_resolve_trajectory_turn",
        lambda _params: SimpleNamespace(turn_id="turn-non-stream", turn_number=3),
    )
    seen_inputs: list[dict] = []
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(type="llm_output", payload={"content": "agent completed"}),
        seen_inputs=seen_inputs,
    )

    async def _fake_slash_command(_query, _session_id, _mode, channel_id=None):
        _ = channel_id
        return {
            "action": "run_evolve_followup",
            "followup_prompt": "review and evolve code-runner",
            "result_type": "followup",
        }

    monkeypatch.setattr(adapter, "_handle_slash_command", _fake_slash_command)

    response = await adapter.process_message_impl(
        AgentRequest(
            request_id="req-followup",
            channel_id="web",
            session_id="sess-followup",
            params={"query": "/evolve code-runner", "mode": "agent.plan"},
        ),
        {"query": "/evolve code-runner"},
    )

    assert len(seen_inputs) == 1
    assert seen_inputs[0]["query"] == "review and evolve code-runner"
    assert seen_inputs[0]["_invoke_turn_id"] == "req-followup"
    assert seen_inputs[0]["_turn_number"] == 3
    _assert_symphony_request_model_context(seen_inputs[0])
    assert response.ok is True
    assert response.payload == {"content": "agent completed"}


@pytest.mark.anyio
async def test_agent_stream_slash_followup_continues_into_runner(monkeypatch):
    adapter = _adapter_ready_for_followup_execution(monkeypatch)
    adapter._kv_cache_affinity_enabled = True
    monkeypatch.setattr(
        adapter,
        "_resolve_trajectory_turn",
        lambda _params: SimpleNamespace(turn_id="turn-stream", turn_number=4),
    )
    seen_inputs: list[dict] = []
    _install_interaction_followup_agent(
        adapter,
        chunk=SimpleNamespace(type="llm_output", payload={"content": "agent delta"}),
        seen_inputs=seen_inputs,
    )

    async def _fake_slash_command(_query, _session_id, _mode, channel_id=None):
        _ = channel_id
        return {
            "action": "run_simplify_followup",
            "followup_prompt": "review and simplify code-runner",
            "result_type": "followup",
        }

    monkeypatch.setattr(adapter, "_handle_slash_command", _fake_slash_command)

    chunks = []
    async for chunk in adapter.process_message_stream_impl(
        AgentRequest(
            request_id="req-followup-stream",
            channel_id="web",
            session_id="sess-followup-stream",
            params={"query": "/evolve_simplify code-runner", "mode": "agent.plan"},
            is_stream=True,
        ),
        {"query": "/evolve_simplify code-runner"},
    ):
        chunks.append(chunk)

    assert len(seen_inputs) == 1
    assert seen_inputs[0]["query"] == "review and simplify code-runner"
    assert seen_inputs[0]["_invoke_turn_id"] == "req-followup-stream"
    assert seen_inputs[0]["_turn_number"] == 4
    _assert_symphony_request_model_context(seen_inputs[0])
    assert chunks[0].payload == {"event_type": "chat.delta", "content": "agent delta"}
    assert chunks[-1].is_complete is True


@pytest.mark.anyio
@pytest.mark.parametrize("image_status", ["unsupported", "disabled", "unknown"])
async def test_team_stream_injects_image_tool_context_for_non_vision_model(monkeypatch, image_status):
    """Team mode must preserve the same local-image tool context as agent mode."""
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace()  # pylint: disable=protected-access
    adapter._is_session_scoped_adapter = True  # pylint: disable=protected-access
    captured: dict[str, object] = {}

    monkeypatch.setattr(adapter, "_has_valid_model_config", lambda _model_name="": True)
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda _request: object())
    monkeypatch.setattr(
        adapter,
        "_apply_model_to_react_agent",
        lambda _model, **_kwargs: None,
    )
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")
    monkeypatch.setattr(adapter, "_native_image_input_status", lambda *_args: image_status)
    monkeypatch.setattr(adapter, "_write_runtime_state", lambda **_kwargs: None)

    async def _capture_team_inputs(_request, inputs, _instance):
        captured.update(inputs)
        if False:
            yield None

    from jiuwenswarm.server.runtime.agent_adapter import team_helpers

    monkeypatch.setattr(team_helpers, "process_team_message_stream", _capture_team_inputs)

    request = AgentRequest(
        request_id="req-team-image",
        channel_id="web",
        session_id="sess-team-image",
        params={
            "mode": "team",
            "query": "解析图片内容",
            "media_items": [
                {
                    "type": "image",
                    "filename": "persisted.png",
                    "path": "agent/sessions/sess-team-image/uploads/persisted.png",
                    "mime_type": "image/png",
                }
            ],
        },
        is_stream=True,
    )

    chunks = [chunk async for chunk in adapter.process_message_stream_impl(request, {"query": "解析图片内容"})]

    assert "jiuwenswarm_image_tool_context" in captured["query"]
    assert "agent/sessions/sess-team-image/uploads/persisted.png" in captured["query"]
    assert f'"imageInputStatus": "{image_status}"' in captured["query"]
    notices = [chunk.payload for chunk in chunks if chunk.payload.get("event_type") == "chat.notice"]
    assert len(notices) == 1
    assert notices[0]["image_input_status"] == image_status
    if image_status == "unknown":
        assert "尚未确认" in notices[0]["content"]
        assert "尚未确认" in captured["query"]
    if image_status != "unsupported":
        assert "不支持" not in notices[0]["content"]
