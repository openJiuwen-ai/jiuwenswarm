import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenswarm.server import agent_ws_server as agent_ws_server_module
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime import AgentRuntime
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.runtime.request import resolve_agent_request_mode
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_deep_module


async def _initialize_test_runtime() -> None:
    """Skip process-owned Runtime dependencies in direct handler unit tests."""


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(json.loads(payload))


class AgentWebSocketServerHarness(agent_ws_server_module.AgentWebSocketServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._runtime = AgentRuntime(
            agent_manager=self._agent_manager,
            initializer=_initialize_test_runtime,
            plan_controller=self._runtime.plan_controller,
        )

    async def handle_stream_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.context import build_ws_request_context
        from jiuwenswarm.server.handlers._default import handle_stream

        await handle_stream(build_ws_request_context(self, ws, request, send_lock))


def fake_encode_agent_chunk_for_wire(chunk, response_id, sequence):
    return {
        "response_id": response_id,
        "sequence": sequence,
        "payload": chunk.payload,
        "is_complete": chunk.is_complete,
    }


def test_external_memory_unload_commits_serialized_session_messages(monkeypatch):
    events = []

    class FakeMessage:
        def model_dump(self, *, mode):
            assert mode == "json"
            return {"role": "assistant", "content": "done"}

    class FakeToDictMessage:
        def to_dict(self):
            return {"role": "assistant", "content": "archived"}

    class FakeContext:
        def get_messages(self):
            return [
                {"role": "user", "content": "hello"},
                FakeMessage(),
                FakeToDictMessage(),
            ]

    class FakeContextEngine:
        def __init__(self):
            self.session_id = None

        def get_context(self, *, session_id):
            self.session_id = session_id
            return FakeContext()

    class FakeProvider:
        name = "openviking"

        def __init__(self):
            self.messages = None
            self.call_count = 0

        async def on_session_end(self, messages):
            self.call_count += 1
            self.messages = messages
            events.append("commit")

    class FakeInstance:
        def __init__(self, context_engine):
            self.react_agent = type("ReactAgent", (), {"context_engine": context_engine})()
            self.unregistered = []

        async def unregister_rail(self, rail):
            self.unregistered.append(rail)

    context_engine = FakeContextEngine()
    provider = FakeProvider()
    rail = type("Rail", (), {"_provider": provider})()
    instance = FakeInstance(context_engine)
    adapter = object.__new__(interface_deep_module.JiuWenSwarmDeepAdapter)
    adapter._external_memory_rail = rail
    adapter._external_memory_rail_registered = True
    adapter._external_memory_session_finalized = False
    adapter._parent_session_id = "session-2472"
    adapter._instance = instance
    adapter._eternal_conversation_enabled = False

    from jiuwenswarm.agents.harness.common.memory import external_memory_config

    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    monkeypatch.setattr(external_memory_config, "is_external_memory_enabled", lambda _config: False)

    async def exercise_unload():
        async def finish_sync():
            events.append("sync-start")
            await asyncio.sleep(0)
            events.append("sync-end")

        rail._sync_task = asyncio.create_task(finish_sync())
        await asyncio.gather(
            adapter._finalize_external_memory_session(),
            adapter._finalize_external_memory_session(),
        )
        await adapter._handle_external_memory_rail_by_config()

    asyncio.run(exercise_unload())

    assert context_engine.session_id == "session-2472"
    assert events == ["sync-start", "sync-end", "commit"]
    assert provider.call_count == 1
    assert provider.messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "done"},
        {"role": "assistant", "content": "archived"},
    ]
    assert instance.unregistered == [rail]
    assert adapter._external_memory_rail is None
    assert adapter._external_memory_rail_registered is False


def test_external_memory_finalize_retries_after_commit_failure():
    class FlakyProvider:
        name = "openviking"

        def __init__(self):
            self.call_count = 0

        async def on_session_end(self, _messages):
            self.call_count += 1
            if self.call_count == 1:
                raise RuntimeError("temporary commit failure")

    provider = FlakyProvider()
    adapter = object.__new__(interface_deep_module.JiuWenSwarmDeepAdapter)
    adapter._external_memory_rail = type(
        "Rail", (), {"_provider": provider, "_sync_task": None}
    )()
    adapter._external_memory_session_finalized = False
    adapter._parent_session_id = "session-retry"
    adapter._instance = None

    async def exercise_retry():
        await adapter._finalize_external_memory_session()
        assert adapter._external_memory_session_finalized is False
        await adapter._finalize_external_memory_session()

    asyncio.run(exercise_retry())

    assert provider.call_count == 2
    assert adapter._external_memory_session_finalized is True


def _is_regular_skill_evolution_rail(rail):
    return isinstance(
        rail,
        interface_deep_module.SkillEvolutionRail,
    ) and not isinstance(
        rail,
        interface_deep_module.EvolutionInterruptRail,
    )


@pytest.mark.parametrize(
    ("raw_mode", "expected"),
    [
        ("team", ("team", None, "team")),
        ("agent", ("agent", None, "agent")),
        ("plan", ("agent", None, "agent")),
        ("fast", ("agent", None, "agent")),
        ("code", ("code", "normal", "code.normal")),
        ("agent.fast", ("agent", None, "agent")),
        ("code.plan", ("code", "plan", "code.plan")),
        ("code.team", ("code", "team", "code.team")),
        ("team.plan", ("team", "plan", "team.plan.normal")),
        ("team.plan.normal", ("team", "plan", "team.plan.normal")),
        ("team.plan.code", ("code", "team", "team.plan.code")),
        ("auto_harness", ("auto_harness", "auto_harness", "auto_harness")),
        (None, ("agent", None, "agent")),
    ],
)
def test_resolve_agent_request_mode_accepts_primary_and_dotted_modes(raw_mode, expected):
    assert agent_ws_server_module.resolve_agent_request_mode(raw_mode) == expected


@pytest.mark.parametrize(
    ("raw_mode", "work_mode", "expected"),
    [
        ("agent", "code", ("code", "normal", "code.normal")),
        ("code.normal", "work", ("agent", None, "agent")),
        ("code.plan", "code", ("code", "plan", "code.plan")),
        ("team", "code", ("team", None, "team")),
    ],
)
def test_resolve_agent_request_mode_aligns_single_agent_with_work_mode(
    raw_mode,
    work_mode,
    expected,
):
    assert agent_ws_server_module.resolve_agent_request_mode(
        raw_mode,
        work_mode=work_mode,
    ) == expected


def test_auto_harness_uses_distinct_agent_cache_identity():
    from jiuwenswarm.server.runtime.agent_manager import _make_agent_cache_key

    regular = _make_agent_cache_key("agent", None, None)
    harness = _make_agent_cache_key("agent", "auto_harness", None)

    assert regular != harness


def test_team_plan_params_are_team_mode():
    from jiuwenswarm.server.utils.utils import is_team_params

    assert is_team_params({"mode": "team.plan"})


def test_team_config_loader_ignores_yaml_enable_team_plan():
    from jiuwenswarm.agents.harness.team.config_loader import load_team_spec_dict

    spec = load_team_spec_dict(
        {
            "preferred_language": "zh",
            "models": {"defaults": [{"model_client_config": {}, "model_config_obj": {}}]},
            "modes": {
                "team": {
                    "demo": {
                        "team_name": "demo_team",
                        "enable_team_plan": "true",
                        "teammate_mode": "plan_mode",
                        "agents": {"leader": {}, "teammate": {}},
                    }
                }
            },
        }
    )

    assert "enable_team_plan" not in spec
    assert spec["teammate_mode"] == "plan_mode"


def test_team_plan_mode_sets_spec_field_without_metadata_package():
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    spec = TeamAgentSpec.model_construct(
        team_name="demo_team",
        agents={},
        enable_team_plan=False,
        teammate_mode="build_mode",
        metadata={"keep": "value"},
    )

    TeamManager.apply_team_plan_mode(spec, request_metadata={"mode": "team.plan"})

    assert spec.enable_team_plan is True
    assert spec.teammate_mode == "build_mode"
    assert spec.metadata == {"keep": "value"}
    assert "team_plan" not in spec.metadata


@pytest.mark.parametrize("mode", ["team", "code.team"])
def test_non_plan_team_modes_do_not_enable_team_plan(mode):
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    spec = TeamAgentSpec.model_construct(
        team_name="demo_team",
        agents={},
        enable_team_plan=False,
    )

    TeamManager.apply_team_plan_mode(spec, request_metadata={"mode": mode})

    assert spec.enable_team_plan is False


def test_team_config_loader_defaults_teammate_mode_to_build_mode():
    from jiuwenswarm.agents.harness.team.config_loader import load_team_spec_dict

    spec = load_team_spec_dict(
        {
            "preferred_language": "zh",
            "models": {"defaults": [{"model_client_config": {}, "model_config_obj": {}}]},
            "modes": {
                "team": {
                    "demo": {
                        "team_name": "demo_team",
                        "agents": {"leader": {}, "teammate": {}},
                    }
                }
            },
        }
    )

    assert "enable_team_plan" not in spec
    assert spec["teammate_mode"] == "build_mode"


def test_resolve_request_project_dir_uses_metadata_project_dir_for_control_requests():
    request = AgentRequest(
        request_id="req-control",
        channel_id="tui",
        params={"cwd": "/tmp/current", "trusted_dirs": ["/tmp/trusted"]},
        metadata={"project_dir": "/tmp/project"},
    )

    assert agent_ws_server_module.resolve_request_project_dir(request) == "/tmp/project"


def test_resolve_request_project_dir_prefers_params_project_dir():
    request = AgentRequest(
        request_id="req-chat",
        channel_id="tui",
        params={
            "project_dir": "/tmp/project",
            "cwd": "/tmp/params",
            "trusted_dirs": ["/tmp/trusted"],
        },
        metadata={"project_dir": "/tmp/metadata-project", "cwd": "/tmp/metadata"},
    )

    assert agent_ws_server_module.resolve_request_project_dir(request) == "/tmp/project"


def test_resolve_request_project_dir_falls_back_to_cwd_for_legacy_clients():
    request = AgentRequest(
        request_id="req-chat",
        channel_id="tui",
        params={"cwd": "/tmp/params", "trusted_dirs": ["/tmp/trusted"]},
        metadata={"cwd": "/tmp/metadata"},
    )

    assert agent_ws_server_module.resolve_request_project_dir(request) == "/tmp/params"


@pytest.mark.asyncio
async def test_build_inputs_keeps_stable_project_dir_and_dynamic_cwd(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSkillManager:
        def __init__(self, workspace_dir=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        @staticmethod
        def get_session_id(session_id):
            return session_id or "default"

        async def submit_and_wait(self, _session_id, task_func):
            return await task_func()

    class FakeAdapter:
        def __init__(self):
            self.seen_inputs = None
            self.skill_manager = None

        def set_skill_manager(self, skill_manager):
            self.skill_manager = skill_manager

        async def handle_heartbeat(self, _request):
            return None

        async def process_message_impl(self, request, inputs):
            self.seen_inputs = inputs
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"content": "ok"},
            )

    fake_adapter = FakeAdapter()

    monkeypatch.setattr(
        interface_module,
        "get_config",
        lambda: {"preferred_language": "zh"},
    )
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", lambda _sdk, mode="agent": fake_adapter)
    request = AgentRequest(
        request_id="req-chat",
        channel_id="tui",
        session_id="tui_session",
        params={
            "query": "hello",
            "project_dir": "/tmp/project",
            "cwd": "/tmp/project-worktree",
            "trusted_dirs": ["/tmp/project"],
        },
    )

    await interface_module.JiuWenSwarm().process_message(request)

    inputs = fake_adapter.seen_inputs
    assert inputs["project_dir"] == "/tmp/project"
    assert inputs["cwd"] == "/tmp/project-worktree"
    assert inputs["trusted_dirs"] == ["/tmp/project"]


def test_build_inputs_propagates_user_interaction_capability(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    request = AgentRequest(
        request_id="req-non-interactive",
        channel_id="tui",
        session_id="tui_session",
        params={
            "query": "hello",
            "supports_user_interaction": False,
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert inputs["supports_user_interaction"] is False


def test_build_inputs_does_not_map_team_plan_approval_answers_to_interactive_input(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    answers = [{"selected_options": ["Approve"], "custom_input": ""}]
    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="tui_session",
        params={
            "query": "",
            "request_id": "team_plan_approval_plan_rev1",
            "answers": answers,
            "source": "team_plan_approval",
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert not isinstance(inputs["query"], InteractiveInput)


def test_build_inputs_maps_skill_evolution_interrupt_answers_to_actions(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    expected_actions = {
        "accept": "allow_once",
        "接收": "allow_once",
        "接受": "allow_once",
        "allow_once": "allow_once",
        "本次允许": "allow_once",
        "allow_always": "allow_always",
        "总是允许": "allow_always",
        "reject": "reject",
        "拒绝": "reject",
    }
    for selected_option, expected_action in expected_actions.items():
        request = AgentRequest(
            request_id="req-answer",
            channel_id="web",
            session_id="web_session",
            params={
                "query": "",
                "request_id": "call_123",
                "answers": [{"selected_options": [selected_option], "custom_input": ""}],
                "source": "skill_evolution_approval",
            },
        )

        inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)
        interactive_input = inputs["query"]

        assert isinstance(interactive_input, InteractiveInput)
        assert interactive_input is not None
        assert interactive_input.user_inputs["call_123"] == {"action": expected_action}
        assert "approved" not in interactive_input.user_inputs["call_123"]


@pytest.mark.parametrize(
    ("selected_option", "expected_payload"),
    [
        (
            "本次允许",
            {"approved": True, "auto_confirm": False, "feedback": ""},
        ),
        (
            "会话内记住",
            {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": False,
                "feedback": "",
            },
        ),
        (
            "永久记住",
            {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": True,
                "feedback": "",
            },
        ),
        (
            "拒绝",
            {"approved": False, "auto_confirm": False, "feedback": "用户拒绝"},
        ),
    ],
)
def test_build_inputs_maps_paired_develop_permission_scopes(
    monkeypatch,
    selected_option: str,
    expected_payload: dict[str, object],
) -> None:
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    request = AgentRequest(
        request_id="req-permission-answer",
        channel_id="shared-transport",
        session_id="permission-session",
        params={
            "query": "",
            "request_id": "tool-call-17",
            "answers": [
                {
                    "selected_options": [selected_option],
                    "custom_input": "",
                    "card_id": "tool-call-17",
                }
            ],
            "source": "permission_interrupt",
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-call-17": expected_payload
    }


@pytest.mark.parametrize(
    "params",
    [
        {
            "query": "",
            "request_id": "call_123",
            "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
            "source": "evolution_interrupt",
            "approval_kind": "evolve",
        },
        {
            "query": "",
            "request_id": "call_123",
            "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
            "source": "skill_evolution_approval",
            "approval_schema": "openjiuwen.skill_evolution_approval.v1",
            "evolution_meta": {
                "event_kind": "approval",
                "rail_kind": "regular",
                "approval_kind": "evolve",
                "approval_transport": "interrupt",
            },
        },
    ],
)
def test_agent_ws_resuming_tool_interrupt_recognizes_evolution_interrupt_approval(params):
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        is_interrupt_resume_payload,
    )

    passive_params = {
        "query": "",
        "request_id": "regular_123",
        "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
        "source": "skill_evolution_approval",
        "approval_schema": "openjiuwen.skill_evolution_approval.v1",
        "evolution_meta": {
            "event_kind": "approval",
            "rail_kind": "regular",
            "approval_kind": "evolve",
        },
    }

    assert is_interrupt_resume_payload(params)
    assert not is_interrupt_resume_payload(passive_params)


@pytest.fixture(
    params=[
        pytest.param(
            ("Approve", "", {"approved": True, "auto_confirm": False, "feedback": ""}),
            id="tui-approve",
        ),
        pytest.param(
            (
                "plan_execute",
                "",
                {"approved": True, "auto_confirm": False, "feedback": "", "plan_execute": True},
            ),
            id="execute",
        ),
        pytest.param(
            (
                "plan_skip",
                "",
                {
                    "approved": False,
                    "auto_confirm": False,
                    "feedback": "用户选择跳过本次计划审批，暂不执行，也未提出修改意见。",
                    "plan_skip": True,
                },
            ),
            id="skip",
        ),
        pytest.param(
            (
                "plan_revise",
                "把任务拆得再细一点",
                {
                    "approved": False,
                    "auto_confirm": False,
                    "feedback": "把任务拆得再细一点",
                    "plan_revise": True,
                },
            ),
            id="revise",
        ),
    ],
)
def team_plan_approval_answer(request):
    """Cover Web plan actions while retaining the TUI approval contract."""
    return request.param


@pytest.mark.parametrize("mode", ["team.work.plan", "team.code.plan"])
def test_build_inputs_maps_team_plan_confirm_interrupt_answers_to_interactive_input(
    monkeypatch,
    mode,
    team_plan_approval_answer,
):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    selected_option, custom_input, expected_payload = team_plan_approval_answer
    answers = [{"selected_options": [selected_option], "custom_input": custom_input}]
    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": mode,
            "request_id": "exit_plan_mode_call_1",
            "answers": answers,
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# 团队计划",
            "plan_language": "cn",
        },
    )

    inputs, _, raw_query = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "exit_plan_mode_call_1": expected_payload,
    }
    assert raw_query.text is inputs["query"]


@pytest.mark.parametrize("mode", ["team.plan", "team.work.plan", "team.code.plan"])
def test_build_inputs_maps_team_plan_reject_answers_to_interactive_input(monkeypatch, mode):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": mode,
            "request_id": "exit_plan_mode_call_1",
            "answers": [{"selected_options": ["Reject"], "custom_input": "把任务拆得再细一点"}],
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# 团队计划",
            "plan_language": "cn",
        },
    )

    inputs, _, raw_query = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "exit_plan_mode_call_1": {
            "approved": False,
            "auto_confirm": False,
            "feedback": "把任务拆得再细一点",
        }
    }
    assert raw_query.text is inputs["query"]


def test_build_inputs_keeps_ask_user_answers_on_the_exact_tool_call(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
            "request_id": "tool-ask-1",
            "source": "ask_user_interrupt",
            "original_request": "做一个斗地主游戏",
            "answers": [
                {
                    "question": "你希望用什么技术实现？",
                    "selected_options": ["浏览器（HTML/CSS/JS）"],
                }
            ],
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-1": {
            "answers": {"你希望用什么技术实现？": "浏览器（HTML/CSS/JS）"},
        }
    }


def test_build_inputs_merges_multi_select_custom_input(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
            "request_id": "tool-ask-1",
            "source": "ask_user_interrupt",
            "answers": [
                {
                    "question": "启用哪些模块？",
                    "selected_options": ["auth", "Other"],
                    "custom_input": "metrics",
                },
                {
                    "question": "还有其他需求吗？",
                    "selected_options": ["Other"],
                    "custom_input": "tracing",
                },
            ],
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-1": {
            "answers": {
                "启用哪些模块？": ["auth", "metrics"],
                "还有其他需求吗？": "tracing",
            }
        }
    }


def test_build_inputs_drops_bare_other_without_custom_input(monkeypatch):
    """Regression for #2330: empty Other must not become answer value \"Other\"."""
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
            "request_id": "tool-ask-1",
            "source": "ask_user_interrupt",
            "answers": [
                {
                    "question": "选择技术栈？",
                    "selected_options": ["Other"],
                    "custom_input": "",
                },
                {
                    "question": "多选模块？",
                    "selected_options": ["Other"],
                    "custom_input": "   ",
                },
            ],
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-1": {
            "answers": {},
        }
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["team.work.plan", "team.code.plan"])
async def test_chat_answer_routes_team_plan_confirm_interrupt_to_adapter(
    monkeypatch,
    mode,
    team_plan_approval_answer,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeAdapter:
        requests = []

        async def handle_user_answer(self, request):
            self.requests.append(request)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"routed": "adapter"},
            )

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    fake_adapter = FakeAdapter()
    monkeypatch.setattr(interface_module, "create_adapter", lambda _sdk, mode="agent": fake_adapter)

    selected_option, custom_input, _expected_payload = team_plan_approval_answer
    request = AgentRequest(
        request_id="req-answer",
        req_method=ReqMethod.CHAT_ANSWER,
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": mode,
            "request_id": "exit_plan_mode_call_1",
            "answers": [{"selected_options": [selected_option], "custom_input": custom_input}],
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# Team Plan",
            "plan_language": "en",
        },
    )

    response = await interface_module.JiuWenSwarm().process_message(request)

    assert response.ok is True
    assert response.payload == {"routed": "adapter"}
    assert fake_adapter.requests == [request]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["team.work.plan", "team.code.plan"])
async def test_process_message_stream_routes_team_plan_confirm_interrupt_as_team_follow_up(
    monkeypatch,
    mode,
    team_plan_approval_answer,
):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSessionManager:
        submit_task_calls = []

        @staticmethod
        def get_session_id(session_id=None):
            return session_id or "default"

        @classmethod
        async def submit_task(cls, session_id, task_factory):
            cls.submit_task_calls.append(session_id)
            await task_factory()

    class FakeAdapter:
        seen_inputs = None

        @staticmethod
        async def process_message_stream_impl(*_args, **_kwargs):
            _request, inputs = _args
            FakeAdapter.seen_inputs = inputs
            yield AgentResponseChunk(
                request_id="req-stream-answer",
                channel_id="tui",
                payload={"event_type": "chat.done"},
                is_complete=True,
            )

    class FakeTeamManager:
        interact_calls = []

        @staticmethod
        async def session_has_runtime(session_id: str) -> bool:
            assert session_id == "team-session"
            return True

        @classmethod
        async def interact(cls, session_id, query):
            cls.interact_calls.append((session_id, query))
            return True, None

    fake_adapter = FakeAdapter()

    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(
        interface_module.JiuWenSwarm,
        "_ensure_adapter",
        lambda self, mode="agent": fake_adapter,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: FakeTeamManager(),
    )

    selected_option, custom_input, expected_payload = team_plan_approval_answer
    request = AgentRequest(
        request_id="req-stream-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": mode,
            "request_id": "exit_plan_mode_call_1",
            "answers": [{"selected_options": [selected_option], "custom_input": custom_input}],
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# Team Plan",
            "plan_language": "en",
        },
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = await collect_chunks()

    assert FakeSessionManager.submit_task_calls == []
    assert len(FakeTeamManager.interact_calls) == 0
    assert isinstance(fake_adapter.seen_inputs["query"], InteractiveInput)
    assert fake_adapter.seen_inputs["query"].user_inputs == {"exit_plan_mode_call_1": expected_payload}
    assert request.params["mode"] == mode
    assert chunks[0].payload == {"event_type": "chat.done"}
    assert chunks[0].is_complete is False
    assert chunks[-1].is_complete is True
    assert sum(chunk.is_complete for chunk in chunks) == 1


def test_deliver_control_input_uses_existing_adapter_without_opening_work_turn(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSessionManager:
        @staticmethod
        def get_session_id(session_id=None):
            return session_id or "default"

    class FakeAdapter:
        seen_inputs = None

        @staticmethod
        async def process_message_stream_impl(_request, inputs):
            FakeAdapter.seen_inputs = inputs
            yield AgentResponseChunk(
                request_id="answer",
                channel_id="web",
                payload={"event_type": "runtime.accepted"},
                is_complete=True,
            )

    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(
        interface_module.JiuWenSwarm,
        "_ensure_adapter",
        lambda self, mode="agent": FakeAdapter(),
    )
    swarm = interface_module.JiuWenSwarm()
    monkeypatch.setattr(swarm, "_build_inputs", lambda _request: ({"query": "answer"}, "disabled", None))

    async def reconcile(*_args, **_kwargs):
        return None

    monkeypatch.setattr(swarm, "reconcile_session_mcp", reconcile)
    request = AgentRequest(
        request_id="answer",
        channel_id="web",
        session_id="session",
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "",
            "mode": "agent",
            "request_id": "ask-call",
            "answers": [{"selected_options": ["A"]}],
            "source": "ask_user_interrupt",
        },
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in swarm.deliver_control_input(request)]

    chunks = asyncio.run(collect_chunks())
    assert FakeAdapter.seen_inputs == {"query": "answer"}
    assert chunks[0].payload == {"event_type": "runtime.accepted"}


@pytest.mark.asyncio
async def test_process_message_stream_persists_team_ask_user_answer_with_original_request_id(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSessionManager:
        @staticmethod
        def get_session_id(session_id=None):
            return session_id or "default"

    class FakeAdapter:
        @staticmethod
        async def process_message_stream_impl(_request, _inputs):
            yield AgentResponseChunk(
                request_id="req-resume-new",
                channel_id="web",
                payload={"event_type": "chat.final", "content": "已选择开放中"},
                is_complete=True,
            )

    history_records = []
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(
        interface_module.JiuWenSwarm,
        "_ensure_adapter",
        lambda self, mode="agent": FakeAdapter(),
    )
    monkeypatch.setattr(
        interface_module,
        "append_history_record",
        lambda **kwargs: history_records.append(kwargs),
    )

    request = AgentRequest(
        request_id="req-resume-new",
        channel_id="web",
        session_id="team-session",
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "",
            "mode": "team.work.normal",
            "request_id": "call-original-question",
            "answers": [{"question": "查询哪些 PR？", "selected_options": ["开放中"]}],
            "source": "ask_user_interrupt",
        },
        is_stream=True,
    )

    chunks = [
        chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)
    ]

    answer_records = [
        record for record in history_records
        if record["event_type"] == "chat.ask_user_answer"
    ]
    assert len(answer_records) == 1
    answer = answer_records[0]
    assert answer["session_id"] == "team-session"
    assert answer["request_id"] == "call-original-question"
    assert answer["extra"] == {
        "request_id": "call-original-question",
        "source": "ask_user_interrupt",
        "answers": [{"question": "查询哪些 PR？", "selected_options": ["开放中"]}],
    }
    assert answer["mode"] == "team.work.normal"
    assert not any(record["role"] == "user" for record in history_records)
    assert any(
        record["event_type"] == "chat.final"
        and record["request_id"] == "req-resume-new"
        for record in history_records
    )
    assert any(chunk.payload.get("event_type") == "chat.final" for chunk in chunks)


@pytest.mark.parametrize(
    ("params", "expected_user_inputs", "expected_first_payload", "expects_user_history"),
    [
        pytest.param(
            {
                "query": "",
                "mode": "agent.plan",
                "request_id": "call_evolve_1",
                "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
                "source": "evolution_interrupt",
                "approval_kind": "evolve",
            },
            {"call_evolve_1": {"action": "allow_always"}},
            {"event_type": "chat.done"},
            False,
            id="interrupt_resume",
        ),
        pytest.param(
            {
                "query": "",
                "mode": "agent.plan",
                "request_id": "regular_evolve_1",
                "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
                "source": "skill_evolution_approval",
                "approval_schema": "openjiuwen.skill_evolution_approval.v1",
                "evolution_meta": {
                    "event_kind": "approval",
                    "rail_kind": "regular",
                    "approval_kind": "evolve",
                },
            },
            None,
            None,
            True,
            id="passive_approval",
        ),
    ],
)
@pytest.mark.asyncio
async def test_process_message_stream_routes_evolution_approval_answers_by_source(
    monkeypatch,
    params,
    expected_user_inputs,
    expected_first_payload,
    expects_user_history,
):
    """Route evolution approval answers by source.

    Interrupt-resume answers reach the adapter without user history, while
    passive skill evolution approvals are persisted as user history.
    """
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSessionManager:
        @staticmethod
        def get_session_id(session_id=None):
            return session_id or "default"

        @staticmethod
        async def submit_task(_session_id, task_factory):
            await task_factory()

    class FakeAdapter:
        seen_inputs = None

        @staticmethod
        async def process_message_stream_impl(*_args, **_kwargs):
            _request, inputs = _args
            FakeAdapter.seen_inputs = inputs
            yield AgentResponseChunk(
                request_id="req-stream-answer",
                channel_id="web",
                payload={"event_type": "chat.done"},
                is_complete=True,
            )

    history_records = []

    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(
        interface_module.JiuWenSwarm,
        "_ensure_adapter",
        lambda self, mode="agent": FakeAdapter(),
    )
    monkeypatch.setattr(
        interface_module,
        "append_history_record",
        lambda **kwargs: history_records.append(kwargs),
    )

    request = AgentRequest(
        request_id="req-stream-answer",
        channel_id="web",
        session_id="web-session",
        params=params,
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = await collect_chunks()

    assert isinstance(FakeAdapter.seen_inputs["query"], InteractiveInput)
    if expected_user_inputs is not None:
        assert FakeAdapter.seen_inputs["query"].user_inputs == expected_user_inputs
    user_history = [record for record in history_records if record["role"] == "user"]
    if expects_user_history:
        assert user_history
    else:
        assert user_history == []
    if expected_first_payload is not None:
        assert chunks[0].payload == expected_first_payload
    assert chunks[-1].is_complete is True


@pytest.mark.asyncio
async def test_process_message_stream_rejects_malformed_team_plan_approval_payload(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(
        interface_module.JiuWenSwarm,
        "_ensure_adapter",
        lambda *_args, **_kwargs: object(),
    )

    request = AgentRequest(
        request_id="req-answer",
        req_method=ReqMethod.CHAT_SEND,
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
            "request_id": "call_00_cg5pXlsxHMqNgdRgW6Yr8458",
            "answers": [
                {
                    "question": "**计划审批**\n\nAgent 已完成计划制定，等待你审批：\n\n# 团队计划",
                    "selected_options": ["批准"],
                    "custom_input": "",
                }
            ],
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
        },
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = await collect_chunks()

    assert chunks[0].payload == {
        "event_type": "chat.error",
        "error": "Malformed team.plan approval answer: expected structured "
        "`confirm_interrupt` payload with `plan_approval_kind`, "
        "`plan_content`, and `plan_language`.",
    }
    assert chunks[-1].is_complete is True


@pytest.mark.asyncio
async def test_process_message_stream_treats_team_plan_confirm_resume_as_team_follow_up(
    monkeypatch,
):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSkillManager:
        def __init__(self, workspace_dir=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        submit_task_calls = []

        @staticmethod
        def get_session_id(session_id=None):
            return session_id or "default"

        @classmethod
        async def submit_task(cls, session_id, task_factory):
            cls.submit_task_calls.append(session_id)
            await task_factory()

    class FakeAdapter:
        seen_inputs = None

        @staticmethod
        async def process_message_stream_impl(request, inputs):
            _ = request
            FakeAdapter.seen_inputs = inputs
            yield AgentResponseChunk(
                request_id="req-resume",
                channel_id="tui",
                payload={"event_type": "chat.done"},
                is_complete=True,
            )

    class FakeTeamManager:
        interact_calls = []

        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "team-session"
            return False

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "team-session"
            return False

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "team-session"
            return False

        @staticmethod
        async def session_has_runtime(session_id: str) -> bool:
            assert session_id == "team-session"
            return True

        @classmethod
        async def interact(cls, session_id: str, query):
            cls.interact_calls.append((session_id, query))
            return False, "not_active"

    fake_adapter = FakeAdapter()

    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    monkeypatch.setattr(
        interface_module.JiuWenSwarm,
        "_ensure_adapter",
        lambda self, mode="agent": fake_adapter,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: FakeTeamManager(),
    )

    request = AgentRequest(
        request_id="req-resume",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
            "request_id": "exit_plan_mode_call_1",
            "answers": [{"selected_options": ["Approve"], "custom_input": ""}],
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# 团队计划",
            "plan_language": "cn",
        },
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = await collect_chunks()

    assert isinstance(fake_adapter.seen_inputs["query"], InteractiveInput)
    assert fake_adapter.seen_inputs["query"].user_inputs == {
        "exit_plan_mode_call_1": {
            "approved": True,
            "auto_confirm": False,
            "feedback": "",
        }
    }
    assert FakeSessionManager.submit_task_calls == []
    assert len(FakeTeamManager.interact_calls) == 0
    assert chunks[0].payload == {"event_type": "chat.done"}
    assert chunks[0].is_complete is False
    assert chunks[-1].payload == {"is_complete": True}
    assert chunks[-1].is_complete is True
    assert sum(chunk.is_complete for chunk in chunks) == 1


@pytest.mark.asyncio
async def test_process_message_stream_treats_plain_team_query_as_first_request_after_round_end(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSessionManager:
        submit_task_calls = []

        @staticmethod
        def get_session_id(session_id=None):
            return session_id or "default"

        @classmethod
        async def submit_task(cls, session_id, task_factory):
            cls.submit_task_calls.append(session_id)
            await task_factory()

    class FakeAdapter:
        seen_inputs = None

        @staticmethod
        async def process_message_stream_impl(request, inputs):
            _ = request
            FakeAdapter.seen_inputs = inputs
            yield AgentResponseChunk(
                request_id="req-team-fresh-round",
                channel_id="web",
                payload={"event_type": "chat.done"},
                is_complete=True,
            )

    class FakeTeamManager:
        @staticmethod
        def is_runtime_active(session_id: str) -> bool:
            assert session_id == "team-session"
            return False

        @staticmethod
        def is_runtime_pending(session_id: str) -> bool:
            assert session_id == "team-session"
            return False

        @staticmethod
        def has_stream_task(session_id: str) -> bool:
            assert session_id == "team-session"
            return False

        @staticmethod
        async def session_has_runtime(session_id: str) -> bool:
            assert session_id == "team-session"
            return True

    fake_adapter = FakeAdapter()

    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(
        interface_module.JiuWenSwarm,
        "_ensure_adapter",
        lambda self, mode="agent": fake_adapter,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: FakeTeamManager(),
    )

    request = AgentRequest(
        request_id="req-team-fresh-round",
        channel_id="web",
        session_id="team-session",
        params={
            "query": "你好",
            "mode": "team",
        },
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = await collect_chunks()

    # Ordinary chat (including team first request) is scheduled by the facade
    # task itself; DeepAgent interaction owns session concurrency, so
    # SessionManager.submit_task is no longer used on this path.
    assert FakeSessionManager.submit_task_calls == []
    delivered = fake_adapter.seen_inputs["query"]
    assert json.loads(delivered[delivered.index("{"):])["content"] == "你好"
    assert chunks[0].payload == {"event_type": "chat.done"}
    assert chunks[-1].is_complete is True


@pytest.mark.parametrize(
    "params",
    [
        {
            "query": "",
            "mode": "team.plan",
            "request_id": "call_00_question",
            "source": "ask_user_interrupt",
            "answers": [{"question": "目标平台和交互方式是什么？", "selected_options": ["浏览器"]}],
        },
        {
            "query": "",
            "mode": "team.plan",
            "request_id": "team_plan_approval_plan_rev1",
            "source": "team_plan_approval",
            "answers": [{"question": "**计划审批**", "selected_options": ["批准"]}],
        },
    ],
)
@pytest.mark.asyncio
async def test_team_plan_answer_routing(monkeypatch, params):
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeAdapter:
        async def handle_user_answer(self, request):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"routed": "adapter"},
            )

    class FakeTeamManager:
        async def interact(self, _session_id, _query):
            pytest.fail("unrelated team.plan answers should not resume the team manager")

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: FakeTeamManager(),
    )
    monkeypatch.setattr(interface_module, "create_adapter", lambda _sdk, mode="agent": FakeAdapter())

    request = AgentRequest(
        request_id="req-answer",
        req_method=ReqMethod.CHAT_ANSWER,
        channel_id="tui",
        session_id="team-session",
        params=params,
    )

    response = await interface_module.JiuWenSwarm().process_message(request)

    assert response.ok is True
    assert response.payload == {"routed": "adapter"}


@pytest.mark.asyncio
async def test_deep_adapter_registers_evolution_interrupt_rail_before_skill_evolution(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeUnifiedEvolutionRail:
        pass

    class FakeEvolutionInterruptRail:
        pass

    class FakeSubagentRail:
        pass

    class FakeAbilityManager:
        @staticmethod
        def list():
            return []

    class FakeInstance:
        def __init__(self):
            self.registered = []
            self.ability_manager = FakeAbilityManager()

        def add_rail(self, rail):
            self.registered.append(rail)
            return self

        async def register_rail(self, rail):
            self.registered.append(rail)

        async def unregister_rail(self, _rail):
            pass

        def find_rails_by_type(self, rail_types):
            return [rail for rail in self.registered if isinstance(rail, rail_types)]

    class FakeSkillManager:
        @staticmethod
        def list_execution_disabled_skills():
            return []

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._config_cache = {
        "react": {"evolution": {"skill_evolution": True}},
        "context_engineering": {"enabled": False},
    }
    adapter._skill_manager = FakeSkillManager()

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(adapter, "_build_task_planning_rail", lambda: None)
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(interface_deep_module, "UnifiedEvolutionRail", FakeUnifiedEvolutionRail)
    monkeypatch.setattr(interface_deep_module, "EvolutionInterruptRail", FakeEvolutionInterruptRail)
    monkeypatch.setattr(interface_deep_module, "SubagentRail", FakeSubagentRail)

    async def _fake_configure(agent, **_kwargs):
        await agent.register_rail(FakeEvolutionInterruptRail())
        await agent.register_rail(FakeUnifiedEvolutionRail())

    monkeypatch.setattr(
        interface_deep_module,
        "configure_unified_evolution_runtime",
        _fake_configure,
    )

    await adapter._update_rails_for_mode("agent.plan")

    registered = adapter._instance.registered
    interrupt_index = next(
        index for index, rail in enumerate(registered) if isinstance(rail, FakeEvolutionInterruptRail)
    )
    unified_evolution_index = next(
        index for index, rail in enumerate(registered) if isinstance(rail, FakeUnifiedEvolutionRail)
    )
    assert interrupt_index < unified_evolution_index


def test_deep_adapter_build_agent_rails_adds_ask_user_for_agent_modes(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
        RootPermissionQueueRail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context_rail import (
        RootContextRail,
    )

    class FakeHooksConfig:
        events = {}

    adapter = JiuWenSwarmDeepAdapter()
    adapter.set_heartbeat_service(object())
    adapter._sys_operation = object()
    ask_user_rail = object()
    orchestration_rail = object()
    permission_build_calls = []

    monkeypatch.setattr(adapter, "_filesystem_rail_enabled_for_profile", lambda: False)
    monkeypatch.setattr(adapter, "_build_runtime_prompt_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_response_prompt_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_task_planning_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_security_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_circuit_breaker_rail", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_build_avatar_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_subagent_rail", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_build_skill_rail", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_build_skill_retrieval_prompt_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_symphony_orchestration_rail", lambda *, compact=False: orchestration_rail)
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: ask_user_rail)
    monkeypatch.setattr(
        interface_deep_module,
        "build_permission_rail",
        lambda **kwargs: permission_build_calls.append(kwargs),
    )
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda **_kwargs: None)
    monkeypatch.setattr(interface_deep_module, "load_hooks_config", lambda _config: FakeHooksConfig())

    plan_rails = adapter._build_agent_rails(
        {}, {"models": {}}, mode="agent.plan", composition_scope="single_agent"
    )
    fast_rails = adapter._build_agent_rails(
        {}, {"models": {}}, mode="agent.fast", composition_scope="single_agent"
    )
    code_rails = adapter._build_agent_rails(
        {}, {"models": {}}, mode="code.normal", composition_scope="single_agent"
    )

    from jiuwenswarm.agents.harness.code.rails.heartbeat_rail import HeartbeatRail

    assert orchestration_rail in plan_rails
    assert orchestration_rail in fast_rails
    assert ask_user_rail in plan_rails
    assert ask_user_rail in fast_rails
    assert any(isinstance(rail, HeartbeatRail) for rail in plan_rails)
    assert any(isinstance(rail, HeartbeatRail) for rail in code_rails)
    # These configs are manual; only an enabled Smart group owns root rails.
    # Real Smart assembly is covered by test_permission_cold_build.py.
    for rails in (plan_rails, fast_rails, code_rails):
        assert not any(isinstance(rail, RootPermissionQueueRail) for rail in rails)
        assert not any(isinstance(rail, RootContextRail) for rail in rails)
    assert RootPermissionQueueRail.priority > RootContextRail.priority
    assert len(permission_build_calls) == 3
    assert all(
        kwargs["enable_auto_permission"] is False
        for kwargs in permission_build_calls
    )

    def fail_permission_build(**_kwargs):
        raise RuntimeError("permission_build_failed")

    monkeypatch.setattr(interface_deep_module, "build_permission_rail", fail_permission_build)
    with pytest.raises(RuntimeError, match="permission_build_failed"):
        adapter._build_agent_rails(
            {},
            {"permissions": {"enabled": True}},
            mode="agent.fast",
            composition_scope="single_agent",
        )


@pytest.mark.asyncio
async def test_deep_adapter_unregisters_evolution_runtime_rails_when_leaving_plan(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeAbilityManager:
        @staticmethod
        def list():
            return []

    class FakeInstance:
        def __init__(self):
            self.unregistered = []
            self.registered = []
            self.ability_manager = FakeAbilityManager()

        async def register_rail(self, rail):
            self.registered.append(rail)

        async def unregister_rail(self, rail):
            self.unregistered.append(rail)

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._task_planning_rail = "task-planning-rail"
    adapter._subagent_rail = "subagent-rail"
    adapter._evolution_interrupt_rail = "evolution-interrupt-rail"
    adapter._skill_evolution_rail = "skill-evolution-rail"
    adapter._context_assemble_rail = "agent-context-assemble-rail"
    adapter._context_assemble_mode = "agent"
    adapter._config_cache = {"react": {"evolution": {"skill_evolution": True}}}

    ask_user_rail = object()
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: ask_user_rail)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)

    await adapter._update_rails_for_mode("agent.fast")

    # agent.fast is now a legacy token for the merged agent mode. It should no
    # longer unload the former plan-mode rails.
    assert adapter._instance.unregistered == []
    assert adapter._skill_evolution_rail == "skill-evolution-rail"
    assert adapter._evolution_interrupt_rail == "evolution-interrupt-rail"
    assert adapter._subagent_rail == "subagent-rail"
    assert adapter._ask_user_rail is ask_user_rail


@pytest.mark.asyncio
async def test_deep_adapter_registers_ask_user_rail_when_entering_plan_mode(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeAbilityManager:
        @staticmethod
        def list():
            return []

    class FakeInstance:
        def __init__(self):
            self.registered = []
            self.ability_manager = FakeAbilityManager()

        async def register_rail(self, rail):
            self.registered.append(rail)

        async def unregister_rail(self, _rail):
            return None

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._config_cache = {"evolution": {"enabled": False}}
    adapter._context_assemble_rail = "existing-context-assemble-rail"
    adapter._context_assemble_mode = "agent.plan"

    ask_user_rail = object()
    monkeypatch.setattr(adapter, "_build_task_planning_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: ask_user_rail)
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)

    await adapter._update_rails_for_mode("agent.plan")

    assert ask_user_rail in adapter._instance.registered
    assert adapter._ask_user_rail is ask_user_rail


@pytest.mark.asyncio
async def test_deep_adapter_registers_ask_user_rail_when_entering_fast_mode(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeAbilityManager:
        @staticmethod
        def list():
            return []

    class FakeInstance:
        def __init__(self):
            self.registered = []
            self.ability_manager = FakeAbilityManager()

        async def register_rail(self, rail):
            self.registered.append(rail)

        async def unregister_rail(self, _rail):
            return None

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._context_assemble_rail = "existing-context-assemble-rail"
    adapter._context_assemble_mode = "agent.fast"

    ask_user_rail = object()
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: ask_user_rail)
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)

    await adapter._update_rails_for_mode("agent.fast")

    assert ask_user_rail in adapter._instance.registered
    assert adapter._ask_user_rail is ask_user_rail


def test_deep_adapter_disables_and_restores_ask_user_for_request_capability(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeInstance:
        def __init__(self):
            self.registered = []
            self.unregistered = []

        async def register_rail(self, rail):
            self.registered.append(rail)

        async def unregister_rail(self, rail):
            self.unregistered.append(rail)

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    existing_rail = object()
    restored_rail = object()
    adapter._ask_user_rail = existing_rail
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: restored_rail)

    asyncio.run(adapter._set_user_interaction_enabled(False))

    assert adapter._instance.unregistered == [existing_rail]
    assert adapter._ask_user_rail is None

    asyncio.run(adapter._set_user_interaction_enabled(True))

    assert adapter._instance.registered == [restored_rail]
    assert adapter._ask_user_rail is restored_rail


@pytest.mark.asyncio
async def test_deep_adapter_reconfigures_plan_evolution_rails_idempotently(
    monkeypatch,
    tmp_path,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.delenv("EVOLUTION_AUTO_SCAN", raising=False)
    monkeypatch.delenv("EVOLUTION_SIGNAL_TRIGGER", raising=False)
    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)

    class FakeAbilityManager:
        @staticmethod
        def list():
            return []

    class FakeInstance:
        def __init__(self):
            self._pending_rails = []
            self._registered_rails = []
            self.ability_manager = FakeAbilityManager()

        def add_rail(self, rail):
            self._pending_rails.append(rail)
            return self

        async def register_rail(self, rail):
            self._registered_rails.append(rail)
            self._pending_rails = [queued for queued in self._pending_rails if queued is not rail]
            return self

        def find_rails_by_type(self, rail_types):
            return [
                rail
                for rail in (*self._pending_rails, *self._registered_rails)
                if isinstance(rail, rail_types)
            ]

        def strip_rails_by_type(self, rail_types):
            removed = 0
            kept_pending = []
            for rail in self._pending_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                else:
                    kept_pending.append(rail)
            kept_registered = []
            for rail in self._registered_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                else:
                    kept_registered.append(rail)
            self._pending_rails = kept_pending
            self._registered_rails = kept_registered
            return removed

    class FakeSkillManager:
        @staticmethod
        def list_execution_disabled_skills():
            return []

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._config_cache = {
        "react": {"evolution": {"skill_evolution": True}},
        "model_name": "configured-model",
    }
    adapter._skill_manager = FakeSkillManager()
    adapter._model = Mock()

    monkeypatch.setattr(interface_deep_module, "get_agent_skills_dir", lambda: tmp_path)

    await adapter._ensure_active_evolution_rails_registered()
    await adapter._ensure_active_evolution_rails_registered()

    registered = adapter._instance._registered_rails
    assert (
        sum(
            isinstance(rail, interface_deep_module.EvolutionInterruptRail)
            for rail in registered
        )
        == 1
    )
    assert (
        sum(
            isinstance(rail, interface_deep_module.UnifiedEvolutionRail)
            for rail in registered
        )
        == 1
    )
    assert adapter.evolution_manager is not None
    assert (
        adapter.evolution_manager.get_module(interface_deep_module.SKILL_EVOLUTION_MODULE_ID)
        is not None
    )
    assert (
        adapter.evolution_manager.get_module(interface_deep_module.SKILL_CREATE_MODULE_ID)
        is not None
    )


@pytest.mark.asyncio
async def test_deep_adapter_rebuilds_plan_evolution_rails_when_language_changes(
    monkeypatch,
    tmp_path,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.delenv("EVOLUTION_AUTO_SCAN", raising=False)

    class FakeAbilityManager:
        @staticmethod
        def list():
            return []

    class FakeInstance:
        def __init__(self):
            self._pending_rails = []
            self._registered_rails = []
            self._stale_rails = []
            self.unregistered = []
            self.ability_manager = FakeAbilityManager()

        def add_rail(self, rail):
            self._pending_rails.append(rail)
            return self

        async def register_rail(self, rail):
            self._registered_rails.append(rail)
            self._pending_rails = [queued for queued in self._pending_rails if queued is not rail]
            return self

        async def unregister_rail(self, rail):
            self.unregistered.append(rail)
            self._pending_rails = [queued for queued in self._pending_rails if queued is not rail]
            self._registered_rails = [
                registered for registered in self._registered_rails if registered is not rail
            ]
            return self

        def find_rails_by_type(self, rail_types):
            return [
                rail
                for rail in (*self._pending_rails, *self._registered_rails)
                if isinstance(rail, rail_types)
            ]

        def strip_rails_by_type(self, rail_types):
            removed = 0
            kept_pending = []
            for rail in self._pending_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                else:
                    kept_pending.append(rail)
            kept_registered = []
            for rail in self._registered_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                    self._stale_rails.append(rail)
                else:
                    kept_registered.append(rail)
            self._pending_rails = kept_pending
            self._registered_rails = kept_registered
            return removed

    class FakeSkillManager:
        @staticmethod
        def list_execution_disabled_skills():
            return []

    language = "cn"
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._config_cache = {
        "react": {"evolution": {"skill_evolution": True}},
        "model_name": "configured-model",
    }
    adapter._skill_manager = FakeSkillManager()
    adapter._model = Mock()

    monkeypatch.setattr(interface_deep_module, "get_agent_skills_dir", lambda: tmp_path)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: language)

    await adapter._ensure_active_evolution_rails_registered()
    first_rail = adapter._unified_evolution_rail
    first_manager = adapter.evolution_manager
    assert first_rail is not None
    assert first_manager is not None
    assert first_manager.language == "cn"
    assert adapter._evolution_interrupt_rail is not None
    assert adapter._evolution_interrupt_rail.language == "cn"

    language = "en"
    await adapter._ensure_active_evolution_rails_registered()

    registered = adapter._instance._registered_rails
    unified_rails = [
        rail
        for rail in registered
        if isinstance(rail, interface_deep_module.UnifiedEvolutionRail)
    ]
    interrupt_rails = [
        rail
        for rail in registered
        if isinstance(rail, interface_deep_module.EvolutionInterruptRail)
    ]
    assert len(unified_rails) == 1
    assert len(interrupt_rails) == 1
    assert unified_rails[0] is first_rail
    assert adapter.evolution_manager is first_manager
    assert first_manager.language == "en"
    assert interrupt_rails[0].language == "en"
    assert adapter._unified_evolution_rail is unified_rails[0]
    assert adapter._evolution_interrupt_rail is interrupt_rails[0]


@pytest.mark.asyncio
async def test_deep_adapter_handle_user_answer_ignores_team_plan_approval_compat(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: pytest.fail("team_plan_approval should not route via interact"),
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._is_session_scoped_adapter = True
    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "request_id": "team_plan_approval_plan_rev1",
            "answers": [{"selected_options": ["Approve"], "custom_input": ""}],
            "source": "team_plan_approval",
        },
    )

    response = await adapter.handle_user_answer(request)

    assert response.payload["resolved"] is False


@pytest.mark.asyncio
async def test_deep_adapter_routes_team_simplify_answer_by_evolution_meta(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    calls: list[tuple[str, str]] = []

    class FakeTeamRail:
        async def on_approve_simplify(self, request_id: str) -> dict[str, int]:
            calls.append(("approve_simplify", request_id))
            return {"applied": 1}

        async def on_reject_simplify(self, request_id: str) -> None:
            calls.append(("reject_simplify", request_id))

    class FailingRegularRail:
        async def on_approve_simplify(self, request_id: str) -> None:
            pytest.fail("team simplify approval must not use regular SkillEvolutionRail")

        async def on_reject_simplify(self, request_id: str) -> None:
            pytest.fail("team simplify approval must not use regular SkillEvolutionRail")

    adapter = JiuWenSwarmDeepAdapter()
    adapter._is_session_scoped_adapter = True
    adapter._skill_evolution_rail = FailingRegularRail()
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "find_team_skill_rail",
        staticmethod(lambda request_id, channel_id=None: FakeTeamRail()),
    )

    request = AgentRequest(
        request_id="req-answer",
        channel_id="web",
        session_id="team-session",
        params={
            "request_id": "evolve_simplify_team123",
            "answers": [{"selected_options": ["执行"], "custom_input": ""}],
            "evolution_meta": {
                "event_kind": "approval",
                "rail_kind": "team",
                "request_id": "evolve_simplify_team123",
            },
        },
    )

    response = await adapter.handle_user_answer(request)

    assert response.payload["resolved"] is True
    assert calls == [("approve_simplify", "evolve_simplify_team123")]


@pytest.mark.asyncio
async def test_build_inputs_threads_workspace_dir_into_cwd(monkeypatch, tmp_path):
    """``params.workspace_dir`` scopes a single prompt's cwd AND workspace to
    the supplied directory and creates it on demand. Threaded into BOTH
    ``inputs["cwd"]`` (so tools that read ``get_cwd()`` resolve relative paths
    against it) and ``inputs["workspace_dir"]`` (so the deep adapter forwards
    it as the workspace override on ``init_cwd``, which controls
    ``fs_operation``'s sandbox enforcement for absolute-path writes). Used by
    external drivers (IDE plugins, headless evaluators) that allocate a
    per-invocation scratch dir.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSkillManager:
        def __init__(self, workspace_dir=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        @staticmethod
        def get_session_id(session_id):
            return session_id or "default"

        async def submit_and_wait(self, _session_id, task_func):
            return await task_func()

    class FakeAdapter:
        def __init__(self):
            self.seen_inputs = None
            self.skill_manager = None

        def set_skill_manager(self, skill_manager):
            self.skill_manager = skill_manager

        async def handle_heartbeat(self, _request):
            return None

        async def process_message_impl(self, request, inputs):
            self.seen_inputs = inputs
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"content": "ok"},
            )

    fake_adapter = FakeAdapter()

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", lambda _sdk, mode="agent": fake_adapter)

    scratch = tmp_path / "scoped-run-001"  # does NOT exist yet
    assert not scratch.exists()

    request = AgentRequest(
        request_id="req-ws",
        channel_id="acp",
        session_id="acp_session",
        params={"query": "hello", "workspace_dir": str(scratch)},
    )

    await interface_module.JiuWenSwarm().process_message(request)

    inputs = fake_adapter.seen_inputs
    # Path is resolved (symlinks followed, absolute form) before threading.
    resolved = str(scratch.resolve())
    assert inputs["cwd"] == resolved, "workspace_dir must thread into inputs.cwd"
    assert inputs["workspace_dir"] == resolved, (
        "workspace_dir must also thread into inputs.workspace_dir so the deep "
        "adapter forwards it as the workspace override on init_cwd"
    )
    assert scratch.is_dir(), "_build_inputs must mkdir the scratch dir"


@pytest.mark.asyncio
async def test_build_inputs_omits_cwd_when_workspace_dir_unset(monkeypatch):
    """When ``params.workspace_dir`` is absent or empty, ``_build_inputs``
    does not overwrite ``inputs.cwd`` -- letting the explicit ``params.cwd``
    (or the downstream default) win.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSkillManager:
        def __init__(self, workspace_dir=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        @staticmethod
        def get_session_id(session_id):
            return session_id or "default"

        async def submit_and_wait(self, _session_id, task_func):
            return await task_func()

    class FakeAdapter:
        def __init__(self):
            self.seen_inputs = None
            self.skill_manager = None

        def set_skill_manager(self, skill_manager):
            self.skill_manager = skill_manager

        async def handle_heartbeat(self, _request):
            return None

        async def process_message_impl(self, request, inputs):
            self.seen_inputs = inputs
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"content": "ok"},
            )

    fake_adapter = FakeAdapter()

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", lambda _sdk, mode="agent": fake_adapter)

    request = AgentRequest(
        request_id="req-nows",
        channel_id="acp",
        session_id="acp_session",
        params={"query": "hello", "cwd": "/tmp/explicit-cwd"},  # no workspace_dir
    )

    await interface_module.JiuWenSwarm().process_message(request)

    inputs = fake_adapter.seen_inputs
    # params.cwd is preserved untouched
    assert inputs["cwd"] == "/tmp/explicit-cwd"


@pytest.mark.asyncio
async def test_handle_stream_accepts_team_mode_without_sub_mode(monkeypatch):
    class FakeAgent:
        def get_instance(self):
            return self

        async def process_message_stream(self, request):
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id,
                payload={"event_type": "chat.done"}, is_complete=True,
            )

    calls = []
    async def get_agent(channel_id, mode, project_dir=None, sub_mode=None, *, request=None):
        calls.append((channel_id, mode, sub_mode))
        return FakeAgent()

    server = AgentWebSocketServerHarness()
    monkeypatch.setattr(server.get_agent_manager(), "get_agent", get_agent)
    fake_ws = FakeWebSocket()
    request = AgentRequest(
        request_id="req-team", channel_id='feishu',
        params={"mode": 'team', "query": "hello"}, is_stream=True,
    )
    await server.handle_stream_for_test(fake_ws, request, asyncio.Lock())

    assert calls == [('feishu', 'team', None)], fake_ws.sent
    assert request.params["mode"] == 'team'
    from e2a.wire_codec import parse_agent_server_wire_chunk

    assert len(fake_ws.sent) == 1
    wire = fake_ws.sent[0]
    assert wire["response_id"] == "req-team"
    chunk = parse_agent_server_wire_chunk(wire)
    assert chunk.request_id == "req-team"
    assert chunk.payload == {"event_type": "chat.done"}
    assert chunk.is_complete is True

@pytest.mark.asyncio
async def test_handle_stream_accepts_code_team_sub_mode(monkeypatch):
    class FakeAgent:
        def get_instance(self):
            return self

        async def process_message_stream(self, request):
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id,
                payload={"event_type": "chat.done"}, is_complete=True,
            )

    calls = []
    async def get_agent(channel_id, mode, project_dir=None, sub_mode=None, *, request=None):
        calls.append((channel_id, mode, sub_mode))
        return FakeAgent()

    server = AgentWebSocketServerHarness()
    monkeypatch.setattr(server.get_agent_manager(), "get_agent", get_agent)
    fake_ws = FakeWebSocket()
    request = AgentRequest(
        request_id="req-team", channel_id='tui',
        params={"mode": 'code.team', "query": "hello"}, is_stream=True,
    )
    await server.handle_stream_for_test(fake_ws, request, asyncio.Lock())

    assert calls == [('tui', 'code', 'team')], fake_ws.sent
    assert request.params["mode"] == 'code.team'
    from e2a.wire_codec import parse_agent_server_wire_chunk

    assert len(fake_ws.sent) == 1
    wire = fake_ws.sent[0]
    assert wire["response_id"] == "req-team"
    chunk = parse_agent_server_wire_chunk(wire)
    assert chunk.request_id == "req-team"
    assert chunk.payload == {"event_type": "chat.done"}
    assert chunk.is_complete is True

@pytest.mark.asyncio
async def test_agent_manager_creates_code_adapter_for_code_team(monkeypatch):
    from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    calls = []

    class FakeSkillManager:
        def __init__(self, workspace_dir=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        pass

    class FakeAdapter:
        async def create_instance(self, config=None, *, mode="agent", sub_mode=None):
            calls.append(
                {
                    "create_instance_mode": mode,
                    "sub_mode": sub_mode,
                    "config": config,
                }
            )

    def fake_create_adapter(sdk=None, *, mode="agent"):
        calls.append({"adapter_mode": mode})
        return FakeAdapter()

    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_agent_workspace_dir", lambda: "workspace")
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", fake_create_adapter)

    async def run_case():
        manager = agent_manager_module.AgentManager()
        await manager.get_agent(channel_id="tui", mode="code", sub_mode="team")

    await run_case()

    assert {"adapter_mode": "code"} in calls
    assert {
        "create_instance_mode": "code",
        "sub_mode": "team",
        "config": {"channel_id": "tui"},
    } in calls


@pytest.mark.asyncio
async def test_agent_manager_creates_deep_adapter_for_team_plan_alias(monkeypatch):
    from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    calls = []

    class FakeSkillManager:
        def __init__(self, workspace_dir=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        pass

    class FakeAdapter:
        async def create_instance(self, config=None, *, mode="agent", sub_mode=None):
            calls.append(
                {
                    "create_instance_mode": mode,
                    "sub_mode": sub_mode,
                    "config": config,
                }
            )

    def fake_create_adapter(sdk=None, *, mode="agent"):
        calls.append({"adapter_mode": mode})
        return FakeAdapter()

    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_agent_workspace_dir", lambda: "workspace")
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", fake_create_adapter)

    async def run_case():
        manager = agent_manager_module.AgentManager()
        mode, sub_mode, canonical_mode = agent_ws_server_module.resolve_agent_request_mode("team.plan")
        await manager.get_agent(channel_id="tui", mode=mode, sub_mode=sub_mode)
        return canonical_mode

    canonical_mode = await run_case()

    assert canonical_mode == "team.plan.normal"
    assert {"adapter_mode": "team"} in calls
    assert {
        "create_instance_mode": "team",
        "sub_mode": "plan",
        "config": {"channel_id": "tui"},
    } in calls


@pytest.mark.asyncio
async def test_agent_manager_uses_project_dir_in_cache_identity(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    created = []

    class FakeSkillManager:
        def __init__(self, workspace_dir=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        pass

    class FakeAdapter:
        def __init__(self):
            self.config = {}
            self.mode = "agent"
            self.sub_mode = None

        async def create_instance(self, config=None, *, mode="agent", sub_mode=None):
            self.config = config or {}
            self.mode = mode
            self.sub_mode = sub_mode
            created.append(self)

    def fake_create_adapter(sdk=None, *, mode="agent"):
        return FakeAdapter()

    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_agent_workspace_dir", lambda: "workspace")
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", fake_create_adapter)

    project_a = tmp_path / "a"
    project_b = tmp_path / "b"
    project_a.mkdir()
    project_b.mkdir()

    async def run_case():
        manager = agent_manager_module.AgentManager()
        first = await manager.get_agent(channel_id="tui", mode="agent", project_dir=str(project_a))
        second = await manager.get_agent(channel_id="tui", mode="agent", project_dir=str(project_b))
        first_again = await manager.get_agent(channel_id="tui", mode="agent", project_dir=str(project_a))
        return first, second, first_again

    first, second, first_again = await run_case()

    assert first is first_again
    assert first is not second
    assert len(created) == 2

def _fake_ttse_agent_instance():
    class FakeAbilityManager:
        @staticmethod
        def list():
            return []

    class FakeInstance:
        def __init__(self):
            self.registered = []
            self.unregistered = []
            self.ability_manager = FakeAbilityManager()

        async def register_rail(self, rail):
            self.registered.append(rail)

        async def unregister_rail(self, rail):
            self.unregistered.append(rail)

    return FakeInstance()


def test_mark_ttse_commit_tool_stays_direct_when_evolve_enabled(monkeypatch):
    consult = SimpleNamespace(name="ttse_consult", exposure="deferred", declared=None)
    commit = SimpleNamespace(name="commit_ttse_induction", exposure="deferred", declared=None)

    def _declare(card):
        def set_declared(value, _card=card):
            _card.declared = value
        return set_declared

    consult.set_exposure_declared = _declare(consult)
    commit.set_exposure_declared = _declare(commit)

    class _Manager:
        @staticmethod
        def list():
            return [consult, commit]

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(ability_manager=_Manager())
    adapter._ttse_rail = object()
    adapter._config_cache = {
        "ttse": {"enabled": True, "evolve_enabled": True, "inject_enabled": False},
    }
    adapter._config_base_cache = adapter._config_cache
    monkeypatch.setattr(interface_deep_module, "get_progressive_tool_enabled", lambda _cfg: True)
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})

    adapter._mark_ttse_consult_direct_exposure()

    assert consult.exposure == "deferred"
    assert commit.exposure is interface_deep_module.ToolExposure.DIRECT
    assert commit.declared is True


def test_ttse_consult_eager_helper_inserts_when_enabled():
    tools = ["tools_search", "invoke_tool", "skill_acceleration_exec"]
    out = interface_deep_module._ensure_ttse_consult_eager_tool(
        list(tools),
        {"ttse": {"enabled": True, "inject_enabled": True}},
    )
    assert out.index("ttse_consult") < out.index("skill_acceleration_exec")


def test_ttse_consult_eager_helper_strips_when_disabled():
    tools = ["tools_search", "ttse_consult", "invoke_tool"]
    out = interface_deep_module._ensure_ttse_consult_eager_tool(
        list(tools),
        {"ttse": {"enabled": False, "inject_enabled": True}},
    )
    assert "ttse_consult" not in out


def test_ttse_consult_should_be_eager_requires_inject(monkeypatch):
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    assert (
        interface_deep_module._ttse_consult_should_be_eager(
            {"ttse": {"enabled": True, "inject_enabled": False}}
        )
        is False
    )
    assert (
        interface_deep_module._ttse_consult_should_be_eager(
            {"ttse": {"enabled": True, "inject_enabled": True}}
        )
        is True
    )


@pytest.mark.asyncio
async def test_deep_adapter_registers_ttse_rail_when_enabled(monkeypatch):
    async def _noop(*_args, **_kwargs):
        return None

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_ttse_agent_instance()
    adapter._config_cache = {
        "ttse": {"enabled": True},
        "context_engine_config": {"enabled": False},
    }
    adapter._config_base_cache = {"react": {"evolution": {"skill_evolution": False}}}
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"

    ensure_calls: list[dict[str, object]] = []
    unconfigure_calls: list[str] = []

    async def _record_ensure(**kwargs):
        ensure_calls.append(kwargs)

    async def _record_unconfigure():
        unconfigure_calls.append("unconfigure")

    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _record_ensure)
    monkeypatch.setattr(adapter, "_unconfigure_active_evolution_rails", _record_unconfigure)
    monkeypatch.setattr(
        interface_deep_module, "_build_context_processor_rail", lambda _config: None
    )
    monkeypatch.setattr(
        interface_deep_module,
        "get_config",
        lambda: {"react": {"ttse": {"enabled": True}}},
    )
    monkeypatch.setattr(
        interface_deep_module,
        "get_skill_evolution_enabled",
        lambda _config=None: False,
    )

    await adapter._update_agent_rails()

    assert ensure_calls == [{"include_skill": False, "include_ttse": True}]
    assert unconfigure_calls == []


@pytest.mark.asyncio
async def test_deep_adapter_skips_ttse_rail_when_disabled(monkeypatch):
    async def _noop(*_args, **_kwargs):
        return None

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_ttse_agent_instance()
    adapter._config_cache = {
        "ttse": {"enabled": False},
        "context_engine_config": {"enabled": False},
    }
    adapter._config_base_cache = {"react": {"evolution": {"skill_evolution": False}}}
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"

    built = []
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(adapter, "_unconfigure_active_evolution_rails", _noop)
    monkeypatch.setattr(
        adapter,
        "_build_ttse_rail",
        lambda _config: built.append("built") or object(),
    )
    monkeypatch.setattr(
        interface_deep_module, "_build_context_processor_rail", lambda _config: None
    )
    monkeypatch.setattr(
        interface_deep_module,
        "get_config",
        lambda: {"react": {"ttse": {"enabled": False}}},
    )
    monkeypatch.setattr(
        interface_deep_module,
        "get_skill_evolution_enabled",
        lambda _config=None: False,
    )

    await adapter._update_agent_rails()

    assert adapter._ttse_rail is None
    assert built == []


@pytest.mark.asyncio
async def test_deep_adapter_unregisters_ttse_rail_when_disabled(monkeypatch):
    async def _noop(*_args, **_kwargs):
        return None

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_ttse_agent_instance()
    adapter._config_cache = {"ttse": {"enabled": True}}
    adapter._config_base_cache = {"react": {"evolution": {"skill_evolution": False}}}
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"
    adapter._context_processor_rail = None

    legacy_ttse_rail = object()
    ensure_calls: list[dict[str, object]] = []
    unconfigure_calls: list[str] = []

    async def _record_ensure(**kwargs):
        ensure_calls.append(kwargs)

    async def _record_unconfigure():
        unconfigure_calls.append("unconfigure")

    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _record_ensure)
    monkeypatch.setattr(adapter, "_unconfigure_active_evolution_rails", _record_unconfigure)
    monkeypatch.setattr(
        interface_deep_module, "_build_context_processor_rail", lambda _config: None
    )
    monkeypatch.setattr(
        interface_deep_module,
        "get_config",
        lambda: {"react": {"ttse": {"enabled": True}}},
    )
    monkeypatch.setattr(
        interface_deep_module,
        "get_skill_evolution_enabled",
        lambda _config=None: False,
    )

    await adapter._update_agent_rails()
    assert ensure_calls == [{"include_skill": False, "include_ttse": True}]
    assert unconfigure_calls == []

    adapter._ttse_rail = legacy_ttse_rail
    adapter._config_cache["ttse"] = {"enabled": False}
    monkeypatch.setattr(
        interface_deep_module,
        "get_config",
        lambda: {"react": {"ttse": {"enabled": False}}},
    )
    await adapter._update_agent_rails()

    assert unconfigure_calls == ["unconfigure"]
    assert adapter._ttse_rail is None
    assert adapter._instance.unregistered == [legacy_ttse_rail]


@pytest.mark.parametrize("model_available", [True, False])
def test_build_ttse_rail_uses_workspace_bank_path_and_fixed_dream(monkeypatch, tmp_path, model_available):
    captured: dict[str, object] = {}
    fake_processor = object()
    tenant_ws = tmp_path / "tenant_ws"
    tenant_ws.mkdir()
    shared_ws = tmp_path / "shared_default"
    shared_ws.mkdir()

    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

    class FakeTTSERail:
        def __init__(self, **kwargs):
            captured["rail"] = kwargs

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_agent_workspace_dir", lambda: shared_ws)
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: fake_processor,
    )

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tenant_ws)
    adapter._model = Mock(model_config=None) if model_available else None
    adapter._model_request_config = Mock(model_name="test-model")
    adapter._default_model_name = "model:mdl_internal"

    rail = adapter._build_ttse_rail(
        {
            "ttse": {
                "evolve_enabled": False,
                "dream_enabled": False,
                # yaml dream knobs must be ignored
                "dream_interval": 5,
                "dream_min_hours": 12,
                "dream_ttl_days": 30,
            }
        }
    )

    assert isinstance(rail, FakeTTSERail)
    assert captured["config"]["store_path"] == str(tenant_ws / ".ttse" / "work" / "bank.json")
    assert captured["config"]["store_path"] != str(shared_ws / ".ttse" / "work" / "bank.json")
    assert captured["config"]["evolve_enabled"] is False
    assert captured["config"]["inject_enabled"] is True
    assert "trajectory_export_enabled" not in captured["config"]
    assert captured["config"]["embedding"] is None
    assert captured["config"]["dream_enabled"] is False
    assert captured["config"]["dream_interval"] == 50
    assert captured["config"]["dream_min_hours"] == 24.0
    assert captured["config"]["dream_ttl_days"] == 90
    induce_policy = captured["config"]["induce_llm_policy"]
    assert induce_policy.attempt_timeout_secs == 300.0
    assert induce_policy.total_budget_secs == 300.0
    assert captured["rail"]["model"] == "test-model"
    assert captured["rail"]["review_trigger"] is True
    assert captured["rail"]["review_interval"] == 5
    assert captured["rail"]["trajectory_span_processor"] is fake_processor

    adapter._build_ttse_rail({"ttse": {"review_interval": 3}})
    assert captured["rail"]["review_interval"] == 3
    adapter._build_ttse_rail({"ttse": {"review_interval": 0}})
    assert captured["rail"]["review_interval"] == 5
    adapter._build_ttse_rail({"ttse": {"review_interval": "nope"}})
    assert captured["rail"]["review_interval"] == 5


@pytest.mark.parametrize("model_available", [True, False])
def test_ttse_hot_reload_uses_current_client_model_name(monkeypatch, model_available):
    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._ttse_rail = Mock()
    adapter._skill_evolution_rail = None
    adapter._skill_rail = None
    adapter._heartbeat_rail = Mock()
    adapter._permission_state.permission_update_in_progress = True
    monkeypatch.setattr(adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    monkeypatch.setattr(adapter, "_filesystem_rail_enabled_for_profile", lambda: False)

    for reference, api_model in (
        ("model:mdl_first", "pool_0024"),
        ("model:mdl_second", "pool_0025"),
        ("model:mdl_missing_config", "unknown"),
    ):
        adapter._default_model_name = reference
        adapter._model = Mock(model_config=None) if model_available else None
        adapter._model_request_config = Mock(model_name=api_model) if api_model != "unknown" else None

        adapter._get_current_agent_rails({"model_name": "stale-model"})

        adapter._ttse_rail.update_llm.assert_called_with(adapter._model, api_model)


def test_build_ttse_rail_skips_when_trajectory_processor_unavailable(monkeypatch, tmp_path):
    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            pass

    class FakeTTSERail:
        def __init__(self, **kwargs):
            raise AssertionError("should not build")

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: None,
    )

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    assert adapter._build_ttse_rail({"ttse": {"enabled": True}}) is None


def test_sync_ttse_rail_config_does_not_pass_trajectory_export(monkeypatch, tmp_path):
    applied = {}

    class FakeCfg:
        dream_enabled = True
        dream_interval = 0
        dream_min_hours = 0.0
        dream_ttl_days = 0

    class FakeRail:
        """Matches the pinned TTSERail: the cadence is a field, with no setter."""

        def __init__(self):
            self._ttse_config = FakeCfg()
            self._review_interval = 9

        def apply_runtime_config(self, **kwargs):
            applied.update(kwargs)

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._ttse_rail = FakeRail()
    adapter._config_cache = {
        "ttse": {
            "evolve_enabled": False,
            "inject_enabled": True,
            "dream_enabled": False,
            "trajectory_export_enabled": True,
            "review_interval": 5,
        }
    }
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})

    adapter._sync_ttse_rail_config()

    assert set(applied) == {"store_path", "evolve_enabled", "inject_enabled"}
    assert applied["evolve_enabled"] is False
    assert applied["inject_enabled"] is True
    assert adapter._ttse_rail._ttse_config.dream_interval == 50
    assert adapter._ttse_rail._ttse_config.dream_min_hours == 24.0
    assert adapter._ttse_rail._ttse_config.dream_ttl_days == 90
    assert adapter._ttse_rail._ttse_config.dream_enabled is False
    assert adapter._ttse_rail._review_interval == 5


def test_sync_ttse_review_interval_prefers_a_public_setter(monkeypatch, tmp_path):
    seen: list[int] = []

    class FakeCfg:
        dream_enabled = True

    class FakeRail:
        def __init__(self):
            self._ttse_config = FakeCfg()
            self._review_interval = 9

        def set_review_interval(self, review_interval: int) -> None:
            seen.append(review_interval)

        def apply_runtime_config(self, **_kwargs):
            return None

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._ttse_rail = FakeRail()
    adapter._config_cache = {"ttse": {"review_interval": 3}}
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})

    adapter._sync_ttse_rail_config()

    assert seen == [3]
    assert adapter._ttse_rail._review_interval == 9


def test_build_ttse_rail_wires_embedding_when_complete(monkeypatch, tmp_path):
    captured: dict[str, object] = {}
    fake_processor = object()

    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

    class FakeTTSERail:
        def __init__(self, **kwargs):
            captured["rail"] = kwargs

    class FakeEmbedding:
        def __init__(self, **kwargs):
            captured["embedding"] = kwargs

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: fake_processor,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.memory.embeddings.OpenAICompatibleEmbeddingProvider",
        FakeEmbedding,
    )

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    rail = adapter._build_ttse_rail(
        {
            "ttse": {
                "embedding": {
                    "api_key": "k",
                    "base_url": "https://example.invalid/v1",
                    "model": "m",
                }
            }
        }
    )

    assert isinstance(rail, FakeTTSERail)
    assert isinstance(captured["config"]["embedding"], FakeEmbedding)
    assert captured["embedding"] == {
        "api_key": "k",
        "base_url": "https://example.invalid/v1",
        "model": "m",
    }


def test_build_ttse_rail_skips_embedding_when_vector_model_disabled(monkeypatch, tmp_path):
    captured: dict[str, object] = {}
    fake_processor = object()

    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

    class FakeTTSERail:
        def __init__(self, **kwargs):
            captured["rail"] = kwargs

    class FakeEmbedding:
        def __init__(self, **kwargs):
            raise AssertionError(f"embedding provider must not be built: {kwargs}")

    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: fake_processor,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.memory.embeddings.OpenAICompatibleEmbeddingProvider",
        FakeEmbedding,
    )

    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    rail = adapter._build_ttse_rail(
        {
            "embed": {"embed_enabled": "false"},
            "ttse": {
                "embedding": {
                    "api_key": "k",
                    "base_url": "https://example.invalid/v1",
                    "model": "m",
                }
            },
        }
    )

    assert isinstance(rail, FakeTTSERail)
    assert captured["config"]["embedding"] is None


def test_ttse_module_payload_omits_embedding_when_vector_model_disabled(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._config_base_cache = {
        "embed": {"embed_enabled": "false"},
        "react": {"ttse": {}},
    }

    payload = adapter._build_ttse_module_update_payload(
        {
            "ttse": {
                "embedding": {
                    "api_key": "k",
                    "base_url": "https://example.invalid/v1",
                    "model": "m",
                }
            }
        }
    )

    assert "embedding" not in payload


def test_runtime_disable_detaches_embedding_from_ttse_rail(monkeypatch, tmp_path):
    old_provider = object()

    class FakeRail:
        def __init__(self):
            self._ttse_config = SimpleNamespace(
                embedding=old_provider,
                dream_enabled=True,
                dream_interval=0,
                dream_min_hours=0.0,
                dream_ttl_days=0,
            )
            self._ttse_store = SimpleNamespace(
                _embedding=old_provider,
                _emb_cache={"cached": [1.0, 2.0]},
                _embedding_probe=True,
                _embedding_probe_at=123.0,
            )
            self._review_interval = 9

        def apply_runtime_config(self, **_kwargs):
            return None

    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: {})
    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._ttse_rail = FakeRail()
    adapter._config_base_cache = {
        "embed": {"embed_enabled": "false"},
        "react": {"ttse": {}},
    }
    adapter._config_cache = {
        "ttse": {
            "embedding": {
                "api_key": "k",
                "base_url": "https://example.invalid/v1",
                "model": "m",
            }
        }
    }

    adapter._sync_ttse_rail_config()

    assert adapter._ttse_rail._ttse_config.embedding is None
    assert adapter._ttse_rail._ttse_store._embedding is None
    assert adapter._ttse_rail._ttse_store._emb_cache == {}
    assert adapter._ttse_rail._ttse_store._embedding_probe is None
    assert adapter._ttse_rail._ttse_store._embedding_probe_at == 0.0


def test_runtime_disable_detaches_embedding_from_ttse_module(tmp_path):
    old_provider = object()
    store = SimpleNamespace(
        _embedding=old_provider,
        _emb_cache={"cached": [1.0, 2.0]},
        _embedding_probe=True,
        _embedding_probe_at=123.0,
    )
    cfg = SimpleNamespace(embedding=old_provider)
    module = SimpleNamespace(_ttse_config=cfg, _ttse_store=store)
    adapter = interface_deep_module.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)

    adapter._detach_ttse_embedding(module)

    assert cfg.embedding is None
    assert store._embedding is None
    assert store._emb_cache == {}
    assert store._embedding_probe is None
    assert store._embedding_probe_at == 0.0
