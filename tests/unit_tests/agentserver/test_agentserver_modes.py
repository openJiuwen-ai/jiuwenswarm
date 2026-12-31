import asyncio
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from jiuwenswarm.server import agent_ws_server as agent_ws_server_module
from jiuwenswarm.common.config import get_ttse_enabled
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_deep_module
from jiuwenswarm.server.runtime.agent_adapter.deep import progressive_tools as progressive_tools_module


def _patch_interface_deep_get_config(monkeypatch, config):
    """Patch get_config on both facade and progressive_tools binding site.

    ``_merge_ttse_config`` lives in progressive_tools and closes over that
    module's ``get_config``; patching only ``interface_deep`` is not enough.
    """
    getter = (lambda: config) if not callable(config) else config
    monkeypatch.setattr(interface_deep_module, "get_config", getter)
    monkeypatch.setattr(progressive_tools_module, "get_config", getter)


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(json.loads(payload))


class AgentWebSocketServerHarness(agent_ws_server_module.AgentWebSocketServer):
    async def handle_stream_for_test(self, ws, request, send_lock):
        from jiuwenswarm.server.context import AgentServerServices, RequestContext
        from jiuwenswarm.server.handlers import _default
        from jiuwenswarm.server.transports.sink import WSSink

        ctx = RequestContext(
            request=request,
            sink=WSSink(ws, send_lock),
            connection_id=str(id(ws)),
            services=AgentServerServices(self),
        )
        await _default._handle_stream(ctx, request)


def fake_encode_agent_chunk_for_wire(chunk, response_id, sequence):
    return {
        "response_id": response_id,
        "sequence": sequence,
        "payload": chunk.payload,
        "is_complete": chunk.is_complete,
    }


def _is_regular_skill_evolution_rail(rail):
    return isinstance(
        rail,
        interface_deep_module.SkillEvolutionRail,
    ) and not isinstance(
        rail,
        interface_deep_module.EvolutionInterruptRail,
    )


def test_progressive_defaults_expose_registered_ask_user_tool():
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {"enabled": True},
            "ttse": {"enabled": False},
        },
        language="zh",
    )

    assert rail is not None
    assert "ask_user" in rail.eager_tools
    assert "deepresearch_execute" not in rail.eager_tools
    assert "ask_user_question" not in rail.eager_tools
    assert "ttse_consult" not in rail.eager_tools


def test_progressive_defaults_expose_plan_mode_tools():
    """企业配置省略 eager_tools 键时代码回退到 _DEFAULT_PROGRESSIVE_EAGER_TOOLS，
    该默认列表也必须常驻 plan 两件套（BUG20261105402443），否则同类部署在 plan 态
    下仍会被懒加载剔除触发熔断（CR-1 检视意见）。"""
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {"enabled": True},
            "ttse": {"enabled": False},
        },
        language="zh",
    )

    assert rail is not None
    assert "enter_plan_mode" in rail.eager_tools
    assert "exit_plan_mode" in rail.eager_tools


def test_progressive_runtime_config_exposes_registered_ask_user_tool():
    config_path = Path(__file__).parents[3] / "jiuwenswarm/resources/config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    eager_tools = config["react"]["tool_lazy_load"]["eager_tools"]

    assert "ask_user" in eager_tools
    assert "ask_user_question" not in eager_tools
    # Default-off: the shipped eager list must not advertise ttse_consult.
    # After react.ttse.enabled=true, runtime inserts it for first-turn consult.
    assert "ttse_consult" not in eager_tools


def test_progressive_runtime_config_keeps_plan_mode_tools_eager():
    """Plan 态 reminder 指示模型调 enter_plan_mode（BUG20261105402443）：
    两工具若被 ProgressiveToolRail 懒加载剔除出 schema，模型会反复探测无进展，
    触发 agent_ras 熔断（OA.05000060）。必须常驻 eager_tools。"""
    config_path = Path(__file__).parents[3] / "jiuwenswarm/resources/config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    eager_tools = config["react"]["tool_lazy_load"]["eager_tools"]

    assert "enter_plan_mode" in eager_tools
    assert "exit_plan_mode" in eager_tools


def test_progressive_legacy_eager_config_exposes_registered_ask_user_tool():
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {
                "enabled": True,
                "eager_tools": [
                    "read_file",
                    "ask_user_question",
                    "ask_user",
                ],
            },
            "ttse": {"enabled": False},
        },
        language="zh",
    )

    assert rail is not None
    assert rail.eager_tools == [
        "tools_search",
        "invoke_tool",
        "read_file",
        "ask_user",
    ]


def test_progressive_eager_tools_keep_ttse_consult_when_inject_enabled():
    """After TTSE is configured on, first-turn schema includes ttse_consult."""
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {
                "enabled": True,
                "eager_tools": [
                    "read_file",
                    "skill_acceleration_exec",
                ],
            },
            "ttse": {"enabled": True, "inject_enabled": True},
        },
        language="zh",
    )

    assert rail is not None
    assert rail.eager_tools == [
        "tools_search",
        "invoke_tool",
        "read_file",
        "ttse_consult",
        "skill_acceleration_exec",
    ]


def test_progressive_eager_tools_skip_ttse_consult_when_inject_disabled():
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {
                "enabled": True,
                "eager_tools": ["read_file"],
            },
            "ttse": {"enabled": True, "inject_enabled": False},
        },
        language="zh",
    )

    assert rail is not None
    assert "ttse_consult" not in rail.eager_tools


def test_progressive_eager_tools_skip_ttse_consult_when_master_disabled():
    """Default-off: yaml listing ttse_consult must not put it in schema."""
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {
                "enabled": True,
                "eager_tools": [
                    "read_file",
                    "ttse_consult",
                    "skill_acceleration_exec",
                ],
            },
            "ttse": {"enabled": False, "inject_enabled": True},
        },
        language="zh",
    )

    assert rail is not None
    assert "ttse_consult" not in rail.eager_tools


def test_progressive_eager_tools_skip_ttse_consult_when_enabled_unset(monkeypatch):
    _patch_interface_deep_get_config(monkeypatch, {})
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {
                "enabled": True,
                "eager_tools": ["read_file", "ttse_consult"],
            },
            "ttse": {"inject_enabled": True},
        },
        language="zh",
    )

    assert rail is not None
    assert "ttse_consult" not in rail.eager_tools


@pytest.mark.parametrize(
    ("ttse", "expect_mounted", "expect_eager"),
    [
        ({}, False, False),
        ({"dream_interval": 5}, False, False),
        ({"inject_enabled": True}, False, False),
        ({"inject_enabled": True, "evolve_enabled": True}, False, False),
        ({"enabled": False}, False, False),
        ({"enabled": False, "inject_enabled": True}, False, False),
        ({"enabled": True}, True, True),
        ({"enabled": True, "inject_enabled": True}, True, True),
        ({"enabled": True, "inject_enabled": False}, True, False),
    ],
)
def test_ttse_eager_and_mount_agree_on_enabled_default(
    ttse, expect_mounted, expect_eager, monkeypatch
):
    """With empty yaml, eager consult matches get_ttse_enabled on missing/false enabled."""
    _patch_interface_deep_get_config(monkeypatch, {})
    react = {"ttse": ttse}
    assert get_ttse_enabled({"react": react}) is expect_mounted
    assert get_ttse_enabled(react) is expect_mounted
    assert interface_deep_module._ttse_consult_should_be_eager(react) is expect_eager
    if not expect_mounted:
        assert expect_eager is False

    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        {
            "tool_lazy_load": {
                "enabled": True,
                "eager_tools": ["read_file", "ttse_consult"],
            },
            "ttse": ttse,
        },
        language="zh",
    )
    assert rail is not None
    assert ("ttse_consult" in rail.eager_tools) is expect_eager


def test_ttse_eager_inherits_yaml_when_runtime_omits_key(monkeypatch):
    """Sparse OfficeAce cache must not strip first-turn consult while the rail mounts."""
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"enabled": True, "inject_enabled": True}}},
    )
    react = {"tool_lazy_load": {"enabled": True, "eager_tools": ["read_file"]}}
    merged = interface_deep_module._merge_ttse_config(react)
    assert get_ttse_enabled({"react": {"ttse": merged}}) is True
    assert interface_deep_module._ttse_consult_should_be_eager(react) is True

    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        react,
        language="zh",
    )
    assert rail is not None
    assert "ttse_consult" in rail.eager_tools


def test_ttse_runtime_disabled_overrides_yaml_for_eager(monkeypatch):
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"enabled": True, "inject_enabled": True}}},
    )
    react = {
        "tool_lazy_load": {"enabled": True, "eager_tools": ["read_file", "ttse_consult"]},
        "ttse": {"enabled": False, "inject_enabled": True},
    }
    assert interface_deep_module._ttse_consult_should_be_eager(react) is False
    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        react,
        language="zh",
    )
    assert rail is not None
    assert "ttse_consult" not in rail.eager_tools


def test_shipped_config_puts_ttse_consult_in_first_turn_schema():
    config_path = Path(__file__).parents[3] / "jiuwenswarm/resources/config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))

    rail = interface_deep_module.build_progressive_tool_rail_from_config(
        config["react"],
        language="zh",
    )

    assert rail is not None
    assert config["react"]["ttse"]["enabled"] is True
    assert "ttse_consult" in rail.eager_tools


def test_deep_adapter_builds_usage_reporting_task_planning_rail():
    from jiuwenswarm.agents.harness.common.rails.concurrent_safe_rails import (
        ConcurrentSafeTaskPlanningRail,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    rail = adapter._build_task_planning_rail({})  # pylint: disable=protected-access

    assert isinstance(rail, ConcurrentSafeTaskPlanningRail)


@pytest.mark.asyncio
async def test_invalid_deepresearch_report_type_fails_before_session_child_spawn():
    adapter = object.__new__(interface_deep_module.JiuWenSwarmDeepAdapter)
    adapter._is_session_scoped_adapter = False
    adapter._get_or_create_session_adapter = AsyncMock(
        side_effect=AssertionError("session child must not be spawned")
    )
    request = AgentRequest(
        request_id="request-invalid-report-type",
        channel_id="officeclaw",
        session_id="session-invalid-report-type",
        params={
            "query": "research topic",
            "mode": "agent",
            "report_type": "Brief",
        },
    )

    chunks = [
        chunk
        async for chunk in adapter.process_message_stream_impl(
            request,
            {"query": "research topic"},
        )
    ]

    assert len(chunks) == 1
    assert chunks[0].payload == {
        "event_type": "chat.error",
        "code": "invalid_request",
        "error_code": "invalid_request",
        "error": "params.report_type must be one of: professional, brief",
    }
    assert chunks[0].is_complete is True
    adapter._get_or_create_session_adapter.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_task_planning_rail_uses_session_api_and_preserves_terminal_todos(tmp_path):
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
    from openjiuwen.harness.schema.task import TaskPlan, TodoItem, TodoStatus
    from openjiuwen.harness.tools.todo import TodoModifyTool
    from jiuwenswarm.agents.harness.common.rails.concurrent_safe_rails import (
        ConcurrentSafeTaskPlanningRail,
    )

    persisted_todos = [
        TodoItem(id="complete-me", content="Complete me", status=TodoStatus.IN_PROGRESS),
        TodoItem(id="cancelled", content="Stay cancelled", status=TodoStatus.CANCELLED),
    ]
    raw = json.dumps([todo.to_dict() for todo in persisted_todos])
    fs = SimpleNamespace(
        read_file=AsyncMock(return_value=SimpleNamespace(code=0, data=SimpleNamespace(
            content=raw, exists=True, content_sha256=hashlib.sha256(raw.encode()).hexdigest(),
        ))),
        write_file=AsyncMock(return_value=SimpleNamespace(
            code=0, data=SimpleNamespace(conflict=False, atomic_replace=True),
        )),
    )
    tool = TodoModifyTool(SimpleNamespace(fs=lambda: fs), str(tmp_path))
    tool.read_todos = AsyncMock(wraps=tool.read_todos)
    tool.write_todos = AsyncMock(wraps=tool.write_todos)

    rail = ConcurrentSafeTaskPlanningRail()
    rail._find_todo_tool = Mock(return_value=tool)  # pylint: disable=protected-access

    state = Mock(
        task_plan=TaskPlan(
            tasks=[
                TodoItem(id="complete-me", content="Complete me", status=TodoStatus.COMPLETED),
                TodoItem(id="cancelled", content="Stay cancelled", status=TodoStatus.IN_PROGRESS),
            ]
        )
    )
    session = Mock()
    session.get_session_id.return_value = "session-1"
    agent = Mock()
    agent.load_state.return_value = state
    ctx = AgentCallbackContext(agent=agent, session=session)

    await rail._sync_todos_from_plan(ctx)  # pylint: disable=protected-access

    tool.read_todos.assert_awaited_once_with("session-1")
    tool.write_todos.assert_awaited_once()
    assert tool.write_todos.await_args.args[0] == "session-1"
    fs.write_file.assert_awaited_once()
    saved = json.loads(fs.write_file.await_args.args[1])
    assert [todo["status"] for todo in saved["todos"]] == ["completed", "cancelled"]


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
        ("team.plan", ("code", "team", "team.plan")),
        (None, ("agent", None, "agent")),
    ],
)
def test_resolve_agent_request_mode_accepts_primary_and_dotted_modes(
    raw_mode, expected, monkeypatch
):
    # Isolate mode normalization from the flash.enabled config switch: the
    # user's ~/.jiuwenswarm config may have flash.enabled=true (which rewrites
    # agent→flash). These cases assert pure normalization (plan→agent etc.),
    # independent of that switch, so force it off.
    import jiuwenswarm.server.handlers._shared as _shared

    monkeypatch.setattr(
        _shared, "get_config", lambda: {"flash": {"enabled": False}}
    )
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
    raw_mode, work_mode, expected, monkeypatch
):
    # Same flash-switch isolation as above (work_mode=work hits the
    # agent-or-flash exit, which must resolve to "agent" with the switch off).
    import jiuwenswarm.server.handlers._shared as _shared

    monkeypatch.setattr(
        _shared, "get_config", lambda: {"flash": {"enabled": False}}
    )
    assert agent_ws_server_module.resolve_agent_request_mode(
        raw_mode,
        work_mode=work_mode,
    ) == expected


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


def test_team_mode_does_not_enable_team_plan():
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    spec = TeamAgentSpec.model_construct(
        team_name="demo_team",
        agents={},
        enable_team_plan=False,
    )

    TeamManager.apply_team_plan_mode(spec, request_metadata={"mode": "team"})

    assert spec.enable_team_plan is False


def test_code_team_mode_does_not_enable_team_plan():
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    spec = TeamAgentSpec.model_construct(
        team_name="demo_team",
        agents={},
        enable_team_plan=False,
    )

    TeamManager.apply_team_plan_mode(spec, request_metadata={"mode": "code.team"})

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


def test_resolve_request_project_dir_falls_back_to_workspace_dir() -> None:
    request = AgentRequest(
        request_id="req-e2a",
        channel_id="officeclaw",
        params={"workspace_dir": "E:/workspace/demo-project"},
    )

    assert agent_ws_server_module.resolve_request_project_dir(request) == (
        "E:/workspace/demo-project"
    )


def test_resolve_request_project_dir_falls_back_to_cwd_for_legacy_clients() -> None:
    request = AgentRequest(
        request_id="req-chat",
        channel_id="tui",
        params={"cwd": "/tmp/params", "trusted_dirs": ["/tmp/trusted"]},
        metadata={"cwd": "/tmp/metadata"},
    )

    assert agent_ws_server_module.resolve_request_project_dir(request) == "/tmp/params"


def test_build_inputs_keeps_stable_project_dir_and_dynamic_cwd(monkeypatch):
    interface_module, fake_adapter = _prepare_build_inputs_trusted_dirs_test(monkeypatch)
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
    asyncio.run(interface_module.JiuWenSwarm().process_message(request))
    inputs = fake_adapter.seen_inputs
    assert inputs["project_dir"] == "/tmp/project"
    assert inputs["cwd"] == "/tmp/project-worktree"
    assert inputs["trusted_dirs"] == ["/tmp/project"]


_SCHEDULER_METADATA = {
    "officeace_scen": "chat",
    "officeace_scheduler": {"source": "scheduler", "task_id": "task-1", "template_id": "reminder"},
}


def _run_kind_for(monkeypatch, params, metadata=None):
    interface_module, fake_adapter = _prepare_build_inputs_trusted_dirs_test(monkeypatch)
    request = AgentRequest(
        request_id="req-run-kind",
        channel_id="officeclaw",
        session_id="officeclaw_1a1e6dfa414_3b2e209a-3a1",
        params=params,
        metadata=metadata,
    )
    asyncio.run(interface_module.JiuWenSwarm().process_message(request))
    return (fake_adapter.seen_inputs.get("run") or {}).get("kind")


@pytest.mark.parametrize(
    "query",
    ["[定时任务] 提醒我关注体检预约时间和准备事项。 [防重复] 今天是 2026-11-17。", ""],
)
def test_build_inputs_marks_relay_scheduler_metadata_as_cron(monkeypatch, query):
    assert _run_kind_for(monkeypatch, {"query": query}, _SCHEDULER_METADATA) == "cron"


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        {"officeace_scen": "chat", "officeace_client": "pc"},
        {"officeace_scheduler": {"source": "user"}},
        {"officeace_scheduler": "scheduler"},
    ],
)
def test_build_inputs_leaves_requests_without_scheduler_marker_normal(monkeypatch, metadata):
    params = {"query": "[定时任务] 提醒我关注体检预约时间"}
    assert _run_kind_for(monkeypatch, params, metadata) is None


def test_build_inputs_explicit_run_wins_over_scheduler_metadata(monkeypatch):
    params = {"query": "[定时任务] 喝水", "run": {"kind": "normal"}}
    assert _run_kind_for(monkeypatch, params, _SCHEDULER_METADATA) == "normal"


def _prepare_build_inputs_trusted_dirs_test(monkeypatch):
    """Shared fakes + monkeypatch harness for _build_inputs trusted_dirs fallback tests."""
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSkillManager:
        def __init__(self, workspace_dir=None, service_id=None, agent_id=None):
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
    monkeypatch.setattr(
        interface_module,
        "create_adapter",
        lambda _sdk, mode="agent", **_kwargs: fake_adapter,
    )
    return interface_module, fake_adapter


def test_build_inputs_injects_project_dir_as_trusted_when_workspace_read_allow(monkeypatch):
    interface_module, fake_adapter = _prepare_build_inputs_trusted_dirs_test(monkeypatch)
    monkeypatch.setattr(
        interface_module,
        "get_permissions_file_guard_workspace_access",
        lambda: {"read": "allow", "write": "allow", "exec": "allow"},
    )
    request = AgentRequest(
        request_id="req-inject",
        channel_id="officeclaw",
        session_id="officeclaw_session",
        params={"query": "hello", "project_dir": "/tmp/project"},
    )
    asyncio.run(interface_module.JiuWenSwarm().process_message(request))
    assert fake_adapter.seen_inputs["trusted_dirs"] == [os.path.abspath("/tmp/project")]
    assert '"trusted_dirs"' not in fake_adapter.seen_inputs["query"]


def test_build_inputs_skips_injection_when_workspace_read_ask(monkeypatch):
    interface_module, fake_adapter = _prepare_build_inputs_trusted_dirs_test(monkeypatch)
    monkeypatch.setattr(
        interface_module,
        "get_permissions_file_guard_workspace_access",
        lambda: {"read": "ask", "write": "ask", "exec": "ask"},
    )
    request = AgentRequest(
        request_id="req-skip",
        channel_id="officeclaw",
        session_id="officeclaw_session",
        params={"query": "hello", "project_dir": "/tmp/project"},
    )
    asyncio.run(interface_module.JiuWenSwarm().process_message(request))
    assert "trusted_dirs" not in fake_adapter.seen_inputs


def test_build_inputs_preserves_explicit_trusted_dirs_even_when_read_ask(monkeypatch):
    interface_module, fake_adapter = _prepare_build_inputs_trusted_dirs_test(monkeypatch)
    monkeypatch.setattr(
        interface_module,
        "get_permissions_file_guard_workspace_access",
        lambda: {"read": "ask", "write": "ask", "exec": "ask"},
    )
    request = AgentRequest(
        request_id="req-preserve",
        channel_id="tui",
        session_id="tui_session",
        params={"query": "hello", "project_dir": "/tmp/project", "trusted_dirs": ["/tmp/explicit"]},
    )
    asyncio.run(interface_module.JiuWenSwarm().process_message(request))
    assert fake_adapter.seen_inputs["trusted_dirs"] == ["/tmp/explicit"]
    assert '"trusted_dirs"' in fake_adapter.seen_inputs["query"]


def test_build_inputs_skips_injection_when_workspace_access_raises(monkeypatch):
    interface_module, fake_adapter = _prepare_build_inputs_trusted_dirs_test(monkeypatch)

    def _boom():
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(interface_module, "get_permissions_file_guard_workspace_access", _boom)
    request = AgentRequest(
        request_id="req-boom",
        channel_id="officeclaw",
        session_id="officeclaw_session",
        params={"query": "hello", "project_dir": "/tmp/project"},
    )
    asyncio.run(interface_module.JiuWenSwarm().process_message(request))
    assert "trusted_dirs" not in fake_adapter.seen_inputs


def test_build_inputs_explicit_trusted_dirs_still_in_user_message_when_read_allow(monkeypatch):
    interface_module, fake_adapter = _prepare_build_inputs_trusted_dirs_test(monkeypatch)
    monkeypatch.setattr(
        interface_module,
        "get_permissions_file_guard_workspace_access",
        lambda: {"read": "allow", "write": "allow", "exec": "allow"},
    )
    request = AgentRequest(
        request_id="req-explicit-allow",
        channel_id="tui",
        session_id="tui_session",
        params={
            "query": "hello",
            "project_dir": "/tmp/project",
            "trusted_dirs": ["/tmp/explicit"],
        },
    )
    asyncio.run(interface_module.JiuWenSwarm().process_message(request))
    assert fake_adapter.seen_inputs["trusted_dirs"] == ["/tmp/explicit"]
    assert '"trusted_dirs"' in fake_adapter.seen_inputs["query"]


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


def test_build_inputs_maps_team_plan_confirm_interrupt_answers_to_interactive_input(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    answers = [{"selected_options": ["Approve"], "custom_input": ""}]
    request = AgentRequest(
        request_id="req-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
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
        "exit_plan_mode_call_1": {
            "approved": True,
            "auto_confirm": False,
            "feedback": "",
        }
    }
    assert raw_query == ""


def test_build_inputs_maps_team_plan_reject_answers_to_interactive_input(monkeypatch):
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
    assert raw_query == ""


def test_build_inputs_preserves_original_request_on_ask_user_answers(monkeypatch):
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
            "status": "answered",
            "answers": [
                {
                    "question": "你希望用什么技术实现？",
                    "selected_options": ["浏览器（HTML/CSS/JS）"],
                    "custom_input": None,
                }
            ],
            "original_request": "做一个斗地主游戏",
        }
    }


def test_build_inputs_preserves_explicit_skipped_ask_user_envelope(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    answers = [
        {
            "question": "是否继续？",
            "selected_options": [],
            "custom_input": None,
        }
    ]
    request = AgentRequest(
        request_id="req-skipped-answer",
        channel_id="web",
        session_id="web-session",
        params={
            "query": "",
            "request_id": "tool-ask-skipped-1",
            "source": "ask_user_interrupt",
            "status": "skipped",
            "answers": answers,
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-skipped-1": {
            "status": "skipped",
            "answers": [],
        }
    }


def test_build_inputs_preserves_answered_ask_user_envelope_for_opt_in_consumers(
    monkeypatch,
):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    answers = [
        {
            "question": "研究重点是什么？",
            "selected_options": ["技术实现"],
            "custom_input": None,
        }
    ]
    request = AgentRequest(
        request_id="req-answered",
        channel_id="web",
        session_id="web-session",
        params={
            "query": "",
            "request_id": "tool-ask-answered-1",
            "source": "ask_user_interrupt",
            "status": "answered",
            "answers": answers,
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-answered-1": {
            "status": "answered",
            "answers": answers,
        }
    }

def test_build_inputs_maps_explicit_skipped_with_empty_answers_to_interactive_input(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    request = AgentRequest(
        request_id="req-skipped-answer",
        channel_id="web",
        session_id="web-session",
        params={
            "query": "",
            "request_id": "tool-ask-skipped-1",
            "source": "ask_user_interrupt",
            "status": "skipped",
            "answers": [],
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-skipped-1": {
            "status": "skipped",
            "answers": [],
        }
    }


def test_build_inputs_preserves_explicit_empty_answered(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")

    request = AgentRequest(
        request_id="req-empty-answered",
        channel_id="web",
        session_id="web-session",
        params={
            "query": "",
            "request_id": "tool-ask-empty-answered-1",
            "source": "ask_user_interrupt",
            "status": "answered",
            "answers": [],
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-empty-answered-1": {
            "status": "answered",
            "answers": [],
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
                    "selected_options": ["auth", "其他"],
                    "custom_input": "metrics",
                },
                {
                    "question": "还有其他需求吗？",
                    "selected_options": ["其他"],
                    "custom_input": "tracing",
                },
            ],
        },
    )

    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)

    assert isinstance(inputs["query"], InteractiveInput)
    assert inputs["query"].user_inputs == {
        "tool-ask-1": {
            "status": "answered",
            "answers": [
                {
                    "question": "启用哪些模块？",
                    "selected_options": ["auth"],
                    "custom_input": "metrics",
                },
                {
                    "question": "还有其他需求吗？",
                    "selected_options": [],
                    "custom_input": "tracing",
                },
            ],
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
            "status": "answered",
            "answers": [],
        }
    }


def test_chat_answer_routes_team_plan_confirm_interrupt_to_adapter(monkeypatch):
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
    monkeypatch.setattr(
        interface_module,
        "create_adapter",
        lambda _sdk, mode="agent", **_kwargs: fake_adapter,
    )

    request = AgentRequest(
        request_id="req-answer",
        req_method=ReqMethod.CHAT_ANSWER,
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
            "request_id": "exit_plan_mode_call_1",
            "answers": [{"selected_options": ["Approve"], "custom_input": ""}],
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# Team Plan",
            "plan_language": "en",
        },
    )

    response = asyncio.run(interface_module.JiuWenSwarm().process_message(request))

    assert response.ok is True
    assert response.payload == {"routed": "adapter"}
    assert fake_adapter.requests == [request]


def test_process_message_stream_routes_team_plan_confirm_interrupt_as_team_follow_up(monkeypatch):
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
                payload={"event_type": "chat.delta", "content": "<a2ui-json>\n"},
                is_complete=False,
            )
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

    request = AgentRequest(
        request_id="req-stream-answer",
        channel_id="tui",
        session_id="team-session",
        params={
            "query": "",
            "mode": "team.plan",
            "request_id": "exit_plan_mode_call_1",
            "answers": [{"selected_options": ["Approve"], "custom_input": ""}],
            "source": "confirm_interrupt",
            "plan_approval_kind": "plan_approval",
            "plan_content": "# Team Plan",
            "plan_language": "en",
        },
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = asyncio.run(collect_chunks())

    assert FakeSessionManager.submit_task_calls == []
    assert len(FakeTeamManager.interact_calls) == 0
    assert isinstance(fake_adapter.seen_inputs["query"], InteractiveInput)
    assert fake_adapter.seen_inputs["query"].user_inputs["exit_plan_mode_call_1"]["approved"] is True
    assert any(chunk.payload == {"event_type": "chat.done"} for chunk in chunks)
    assert sum(chunk.is_complete for chunk in chunks) == 1


def test_process_message_stream_routes_web_evolution_interrupt_without_user_history(monkeypatch):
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
        params={
            "query": "",
            "mode": "agent.plan",
            "request_id": "call_evolve_1",
            "answers": [{"selected_options": ["allow_always"], "custom_input": ""}],
            "source": "evolution_interrupt",
            "approval_kind": "evolve",
        },
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = asyncio.run(collect_chunks())

    assert isinstance(FakeAdapter.seen_inputs["query"], InteractiveInput)
    assert FakeAdapter.seen_inputs["query"].user_inputs == {
        "call_evolve_1": {"action": "allow_always"}
    }
    assert [record for record in history_records if record["role"] == "user"] == []
    assert chunks[0].payload == {"event_type": "chat.done"}
    assert chunks[-1].is_complete is True


def test_process_message_stream_keeps_passive_evolution_approval_as_user_history(monkeypatch):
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
        params={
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
        is_stream=True,
    )

    async def collect_chunks():
        return [chunk async for chunk in interface_module.JiuWenSwarm().process_message_stream(request)]

    chunks = asyncio.run(collect_chunks())

    assert isinstance(FakeAdapter.seen_inputs["query"], InteractiveInput)
    assert [record for record in history_records if record["role"] == "user"]
    assert chunks[-1].is_complete is True


def test_process_message_stream_rejects_malformed_team_plan_approval_payload(monkeypatch):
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

    chunks = asyncio.run(collect_chunks())

    assert chunks[0].payload == {
        "event_type": "chat.error",
        "code": "team_plan_approval_invalid",
        "error": "Malformed team.plan approval answer: expected structured "
        "`confirm_interrupt` payload with `plan_approval_kind`, "
        "`plan_content`, and `plan_language`.",
    }
    assert chunks[-1].is_complete is True


def test_process_message_stream_treats_team_plan_confirm_resume_as_team_follow_up(monkeypatch):
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSkillManager:
        def __init__(self, workspace_dir=None, service_id=None, agent_id=None):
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

    chunks = asyncio.run(collect_chunks())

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
    assert chunks[0].is_complete is True
    assert sum(chunk.is_complete for chunk in chunks) == 1


def test_process_message_stream_treats_plain_team_query_as_first_request_after_round_end(monkeypatch):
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

    chunks = asyncio.run(collect_chunks())

    # Ordinary chat (including team first request) is scheduled by the facade
    # task itself; DeepAgent interaction owns session concurrency, so
    # SessionManager.submit_task is no longer used on this path.
    assert FakeSessionManager.submit_task_calls == []
    assert fake_adapter.seen_inputs["query"] == "你好"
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
def test_team_plan_answer_routing(monkeypatch, params):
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
    monkeypatch.setattr(
        interface_module,
        "create_adapter",
        lambda _sdk, mode="agent", **_kwargs: FakeAdapter(),
    )

    request = AgentRequest(
        request_id="req-answer",
        req_method=ReqMethod.CHAT_ANSWER,
        channel_id="tui",
        session_id="team-session",
        params=params,
    )

    response = asyncio.run(interface_module.JiuWenSwarm().process_message(request))

    assert response.ok is True
    assert response.payload == {"routed": "adapter"}


def test_deep_adapter_registers_evolution_interrupt_rail_before_skill_evolution(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeSkillEvolutionRail:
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
        "evolution": {"enabled": True},
        "context_engineering": {"enabled": False},
    }
    adapter._skill_manager = FakeSkillManager()

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(adapter, "_build_task_planning_rail", lambda *a, **k: None)
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(interface_deep_module, "SkillEvolutionRail", FakeSkillEvolutionRail)
    monkeypatch.setattr(interface_deep_module, "EvolutionInterruptRail", FakeEvolutionInterruptRail)
    monkeypatch.setattr(interface_deep_module, "SubagentRail", FakeSubagentRail)

    async def _fake_configure(agent, **_kwargs):
        await agent.register_rail(FakeEvolutionInterruptRail())
        await agent.register_rail(FakeSkillEvolutionRail())

    monkeypatch.setattr(
        interface_deep_module,
        "configure_skill_evolution_runtime",
        _fake_configure,
    )

    asyncio.run(adapter._update_rails_for_mode("agent.plan"))

    registered = adapter._instance.registered
    interrupt_index = next(
        index for index, rail in enumerate(registered) if isinstance(rail, FakeEvolutionInterruptRail)
    )
    skill_evolution_index = next(
        index for index, rail in enumerate(registered) if isinstance(rail, FakeSkillEvolutionRail)
    )
    assert interrupt_index < skill_evolution_index


def test_deep_adapter_build_agent_rails_adds_ask_user_for_agent_modes(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeHooksConfig:
        events = {}

    adapter = JiuWenSwarmDeepAdapter()
    ask_user_rail = object()
    orchestration_rail = object()

    monkeypatch.setattr(adapter, "_filesystem_rail_enabled_for_profile", lambda: False)
    monkeypatch.setattr(adapter, "_build_runtime_prompt_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_response_prompt_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_stream_event_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_task_planning_rail", lambda *a, **k: None)
    monkeypatch.setattr(adapter, "_build_security_rail", lambda: None)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep._build_heartbeat_rail", lambda: None)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep._build_avatar_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_subagent_rail", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_build_skill_rail", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_build_skill_retrieval_prompt_rail", lambda: None)
    monkeypatch.setattr(adapter, "_build_symphony_orchestration_rail", lambda: orchestration_rail)
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: ask_user_rail)
    monkeypatch.setattr(interface_deep_module, "build_permission_rail", lambda **_kwargs: None)
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda **_kwargs: None)
    monkeypatch.setattr(interface_deep_module, "load_hooks_config", lambda _config: FakeHooksConfig())

    plan_rails = adapter._build_agent_rails({}, {"models": {}}, mode="agent.plan")
    fast_rails = adapter._build_agent_rails({}, {"models": {}}, mode="agent.fast")

    assert orchestration_rail in plan_rails
    assert orchestration_rail in fast_rails
    assert ask_user_rail in plan_rails
    assert ask_user_rail in fast_rails


def test_deep_adapter_unregisters_evolution_runtime_rails_when_leaving_plan(monkeypatch):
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
    adapter._config_cache = {"evolution": {"enabled": True}}

    ask_user_rail = object()
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: ask_user_rail)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)

    asyncio.run(adapter._update_rails_for_mode("agent.fast"))

    # agent.fast is now a legacy token for the merged agent mode. It should no
    # longer unload the former plan-mode rails.
    assert adapter._instance.unregistered == []
    assert adapter._skill_evolution_rail == "skill-evolution-rail"
    assert adapter._evolution_interrupt_rail == "evolution-interrupt-rail"
    assert adapter._subagent_rail == "subagent-rail"
    assert adapter._ask_user_rail is ask_user_rail


def test_deep_adapter_registers_ask_user_rail_when_entering_plan_mode(monkeypatch):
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
    monkeypatch.setattr(adapter, "_build_task_planning_rail", lambda *a, **k: None)
    monkeypatch.setattr(adapter, "_build_structured_ask_user_rail", lambda: ask_user_rail)
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)

    asyncio.run(adapter._update_rails_for_mode("agent.plan"))

    assert ask_user_rail in adapter._instance.registered
    assert adapter._ask_user_rail is ask_user_rail


def test_deep_adapter_registers_ask_user_rail_when_entering_fast_mode(monkeypatch):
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

    asyncio.run(adapter._update_rails_for_mode("agent.fast"))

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


def test_deep_adapter_reconfigures_plan_evolution_rails_idempotently(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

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
        "evolution": {"enabled": True, "review_trigger": False},
        "model_name": "configured-model",
    }
    adapter._skill_manager = FakeSkillManager()
    adapter._model = Mock()

    monkeypatch.setattr(adapter, "_resolve_skill_dirs", lambda extra_skill_dir=None: [str(tmp_path)])

    asyncio.run(adapter._ensure_active_evolution_rails_registered())
    asyncio.run(adapter._ensure_active_evolution_rails_registered())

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
            _is_regular_skill_evolution_rail(rail)
            for rail in registered
        )
        == 1
    )
    skill_evolution_rail = next(
        rail
        for rail in registered
        if _is_regular_skill_evolution_rail(rail)
    )
    assert skill_evolution_rail.review_trigger is False


def test_deep_adapter_rebuilds_plan_evolution_rails_when_language_changes(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)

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
        "evolution": {"enabled": True, "review_trigger": False},
        "model_name": "configured-model",
    }
    adapter._skill_manager = FakeSkillManager()
    adapter._model = Mock()

    monkeypatch.setattr(adapter, "_resolve_skill_dirs", lambda extra_skill_dir=None: [str(tmp_path)])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: language)

    asyncio.run(adapter._ensure_active_evolution_rails_registered())
    first_rail = adapter._skill_evolution_rail
    assert first_rail is not None
    assert getattr(first_rail, "_language") == "cn"

    language = "en"
    asyncio.run(adapter._ensure_active_evolution_rails_registered())

    registered = adapter._instance._registered_rails
    skill_rails = [
        rail
        for rail in registered
        if _is_regular_skill_evolution_rail(rail)
    ]
    interrupt_rails = [
        rail
        for rail in registered
        if isinstance(rail, interface_deep_module.EvolutionInterruptRail)
    ]
    assert len(skill_rails) == 1
    assert len(interrupt_rails) == 1
    assert skill_rails[0] is not first_rail
    assert getattr(skill_rails[0], "_language") == "en"
    assert first_rail in adapter._instance.unregistered
    assert first_rail not in adapter._instance._stale_rails
    assert adapter._skill_evolution_rail is skill_rails[0]
    assert adapter._evolution_interrupt_rail is interrupt_rails[0]


@pytest.mark.parametrize(
    ("initial_signal_trigger", "target_signal_trigger"),
    # 双向漂移都必须自动重建（B_08 / relay 回归诉求）：False 预热→True 请求
    # （1.9.0 现场形态）与 True 预热→False 请求（开关收紧）均不得中断会话。
    [(False, True), (True, False)],
)
def test_deep_adapter_rebuilds_evolution_rails_when_signal_trigger_changes(
    monkeypatch, tmp_path, initial_signal_trigger, target_signal_trigger
):
    """session.prepare vs first chat may disagree on signal_trigger (OA.05000090).

    openjiuwen rejects in-place trigger changes; the adapter must unconfigure
    and rebuild so every request does not fail before the model runs.
    """
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)
    monkeypatch.delenv("EVOLUTION_SIGNAL_TRIGGER", raising=False)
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
            # 对齐真实 DeepAgent.strip_rails_by_type（openjiuwen
            # harness/deep_agent.py）：pending 真删；registered 只挪
            # _stale_rails 且仍对 find_rails_by_type 可见，直到下一次
            # initialize()。此前这里"真删 _registered_rails"，掩盖了
            # unconfigure 残留缺口（B_08）。
            removed = 0
            kept_pending = []
            for rail in self._pending_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                else:
                    kept_pending.append(rail)
            self._pending_rails = kept_pending
            for rail in self._registered_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                    self._stale_rails.append(rail)
            return removed

    class FakeSkillManager:
        @staticmethod
        def list_execution_disabled_skills():
            return []

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._config_cache = {
        "evolution": {
            "enabled": True,
            "review_trigger": False,
            "signal_trigger": initial_signal_trigger,
        },
        "model_name": "configured-model",
    }
    adapter._skill_manager = FakeSkillManager()
    adapter._model = Mock()

    monkeypatch.setattr(adapter, "_resolve_skill_dirs", lambda extra_skill_dir=None: [str(tmp_path)])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")

    asyncio.run(adapter._ensure_active_evolution_rails_registered())
    first_rail = adapter._skill_evolution_rail
    assert first_rail is not None
    assert first_rail.signal_trigger is initial_signal_trigger

    adapter._config_cache["evolution"]["signal_trigger"] = target_signal_trigger
    asyncio.run(adapter._ensure_active_evolution_rails_registered())

    registered = adapter._instance._registered_rails
    skill_rails = [
        rail for rail in registered if _is_regular_skill_evolution_rail(rail)
    ]
    assert len(skill_rails) == 1
    assert skill_rails[0] is not first_rail
    assert skill_rails[0].signal_trigger is target_signal_trigger
    assert first_rail in adapter._instance.unregistered
    assert adapter._skill_evolution_rail is skill_rails[0]


def test_deep_adapter_retries_evolution_configure_after_cached_ref_mismatch(
    monkeypatch, tmp_path
):
    """Stale ``_skill_evolution_rail`` cache must still recover via mismatch retry.

    When the adapter cache is cleared (``None``) but the agent instance still
    holds a rail with a different trigger, proactive rebuild is skipped and
    ``configure_skill_evolution_runtime`` raises ``Evolution rail config
    mismatch``. The except path must unconfigure once and retry successfully.
    """
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)
    monkeypatch.delenv("EVOLUTION_SIGNAL_TRIGGER", raising=False)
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
            # 对齐真实 DeepAgent.strip_rails_by_type：registered 只挪
            # _stale_rails、仍对 find_rails_by_type 可见（B_08）。
            removed = 0
            kept_pending = []
            for rail in self._pending_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                else:
                    kept_pending.append(rail)
            self._pending_rails = kept_pending
            for rail in self._registered_rails:
                if isinstance(rail, rail_types):
                    removed += 1
                    self._stale_rails.append(rail)
            return removed

    class FakeSkillManager:
        @staticmethod
        def list_execution_disabled_skills():
            return []

    class FakeSkillEvolutionRail:
        def __init__(self, *, signal_trigger, review_trigger=False, language="cn"):
            self.signal_trigger = signal_trigger
            self.review_trigger = review_trigger
            self._language = language

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = FakeInstance()
    adapter._config_cache = {
        "evolution": {
            "enabled": True,
            "review_trigger": False,
            "signal_trigger": False,
        },
        "model_name": "configured-model",
    }
    adapter._skill_manager = FakeSkillManager()
    adapter._model = Mock()

    monkeypatch.setattr(adapter, "_resolve_skill_dirs", lambda extra_skill_dir=None: [str(tmp_path)])
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")
    monkeypatch.setattr(interface_deep_module, "SkillEvolutionRail", FakeSkillEvolutionRail)
    monkeypatch.setattr(
        interface_deep_module,
        "sync_evolution_disabled_skills",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        interface_deep_module,
        "_set_skill_evolution_triggers",
        lambda rail, *, review_trigger, signal_trigger: (
            setattr(rail, "review_trigger", review_trigger),
            setattr(rail, "signal_trigger", signal_trigger),
        ),
    )

    configure_calls: list[dict] = []

    async def _fake_configure(agent, **kwargs):
        configure_calls.append(dict(kwargs))
        existing = [
            rail
            for rail in agent.find_rails_by_type((FakeSkillEvolutionRail,))
            if not isinstance(rail, interface_deep_module.EvolutionInterruptRail)
        ]
        wanted_signal = kwargs.get("signal_trigger")
        if existing and getattr(existing[0], "signal_trigger", None) != wanted_signal:
            raise RuntimeError("Evolution rail config mismatch: signal_trigger")
        for rail in list(existing):
            await agent.unregister_rail(rail)
        rail = FakeSkillEvolutionRail(
            signal_trigger=bool(wanted_signal),
            review_trigger=bool(kwargs.get("review_trigger")),
            language=str(kwargs.get("language") or "cn"),
        )
        await agent.register_rail(rail)
        return agent

    def _fake_unconfigure(agent, *, team=False):
        agent.strip_rails_by_type((FakeSkillEvolutionRail,))

    monkeypatch.setattr(
        interface_deep_module,
        "configure_skill_evolution_runtime",
        _fake_configure,
    )
    monkeypatch.setattr(
        interface_deep_module,
        "unconfigure_skill_evolution",
        _fake_unconfigure,
    )

    asyncio.run(adapter._ensure_active_evolution_rails_registered())
    first_rail = adapter._skill_evolution_rail
    assert first_rail is not None
    assert first_rail.signal_trigger is False
    assert len(configure_calls) == 1

    # Simulate cache drift: adapter forgot the rail, instance still holds it.
    adapter._skill_evolution_rail = None
    adapter._config_cache["evolution"]["signal_trigger"] = True
    asyncio.run(adapter._ensure_active_evolution_rails_registered())

    assert len(configure_calls) == 3  # initial + mismatch attempt + retry
    assert configure_calls[1]["signal_trigger"] is True
    assert configure_calls[2]["signal_trigger"] is True

    registered = adapter._instance._registered_rails
    skill_rails = [rail for rail in registered if isinstance(rail, FakeSkillEvolutionRail)]
    assert len(skill_rails) == 1
    assert skill_rails[0].signal_trigger is True
    assert adapter._skill_evolution_rail is skill_rails[0]
    # B_08 残留硬注销证据：旧 rail 被显式 unregister（而非仅挪 stale），
    # 可见列表与 stale 列表均无残留，重试 configure 才能干净重建。
    assert first_rail in adapter._instance.unregistered
    assert first_rail not in adapter._instance._registered_rails
    assert first_rail not in adapter._instance._stale_rails


def test_deep_adapter_handle_user_answer_ignores_team_plan_approval_compat(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: pytest.fail("team_plan_approval should not route via interact"),
    )

    adapter = JiuWenSwarmDeepAdapter()
    # Exercise answer-routing on a session-scoped adapter; facade path would
    # create_instance and require real model credentials.
    adapter.mark_as_session_scoped("team-session")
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

    response = asyncio.run(adapter.handle_user_answer(request))

    assert response.payload["resolved"] is False


def test_deep_adapter_routes_team_simplify_answer_by_evolution_meta(monkeypatch):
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
    adapter.mark_as_session_scoped("team-session")
    adapter._skill_evolution_rail = FailingRegularRail()
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.find_team_skill_rail",
        lambda request_id, channel_id=None: FakeTeamRail(),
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

    response = asyncio.run(adapter.handle_user_answer(request))

    assert response.payload["resolved"] is True
    assert calls == [("approve_simplify", "evolve_simplify_team123")]


def test_build_inputs_threads_workspace_dir_into_cwd(monkeypatch, tmp_path):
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
        def __init__(self, workspace_dir=None, service_id=None, agent_id=None):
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
    monkeypatch.setattr(
        interface_module,
        "create_adapter",
        lambda _sdk, mode="agent", **_kwargs: fake_adapter,
    )

    scratch = tmp_path / "scoped-run-001"  # does NOT exist yet
    assert not scratch.exists()

    request = AgentRequest(
        request_id="req-ws",
        channel_id="acp",
        session_id="acp_session",
        params={"query": "hello", "workspace_dir": str(scratch)},
    )

    asyncio.run(interface_module.JiuWenSwarm().process_message(request))

    inputs = fake_adapter.seen_inputs
    # Path is resolved (symlinks followed, absolute form) before threading.
    resolved = str(scratch.resolve())
    assert inputs["cwd"] == resolved, "workspace_dir must thread into inputs.cwd"
    assert inputs["workspace_dir"] == resolved, (
        "workspace_dir must also thread into inputs.workspace_dir so the deep "
        "adapter forwards it as the workspace override on init_cwd"
    )
    assert scratch.is_dir(), "_build_inputs must mkdir the scratch dir"


def test_build_inputs_omits_cwd_when_workspace_dir_unset(monkeypatch):
    """When ``params.workspace_dir`` is absent or empty, ``_build_inputs``
    does not overwrite ``inputs.cwd`` -- letting the explicit ``params.cwd``
    (or the downstream default) win.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    class FakeSkillManager:
        def __init__(self, workspace_dir=None, service_id=None, agent_id=None):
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
    monkeypatch.setattr(
        interface_module,
        "create_adapter",
        lambda _sdk, mode="agent", **_kwargs: fake_adapter,
    )

    request = AgentRequest(
        request_id="req-nows",
        channel_id="acp",
        session_id="acp_session",
        params={"query": "hello", "cwd": "/tmp/explicit-cwd"},  # no workspace_dir
    )

    asyncio.run(interface_module.JiuWenSwarm().process_message(request))

    inputs = fake_adapter.seen_inputs
    # params.cwd is preserved untouched
    assert inputs["cwd"] == "/tmp/explicit-cwd"


def test_handle_stream_accepts_team_mode_without_sub_mode(monkeypatch):
    class FakeAgent:
        def __init__(self):
            self.seen_request = None

        def get_instance(self):
            return self

        async def process_message_stream(self, request):
            self.seen_request = request
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.done"},
                is_complete=True,
            )

    class FakeAgentManager:
        def __init__(self):
            self.agent = FakeAgent()
            self.calls = []

        async def get_agent(self, channel_id, mode, project_dir=None, sub_mode=None):
            self.calls.append(
                {
                    "channel_id": channel_id,
                    "mode": mode,
                    "project_dir": project_dir,
                    "sub_mode": sub_mode,
                }
            )
            return self.agent

    monkeypatch.setattr(
        "jiuwenswarm.server.transports.sink.encode_agent_chunk_for_wire",
        fake_encode_agent_chunk_for_wire,
    )

    async def run_case():
        server = AgentWebSocketServerHarness()
        fake_manager = FakeAgentManager()
        monkeypatch.setattr(server.get_agent_manager(), "get_agent", fake_manager.get_agent)
        fake_ws = FakeWebSocket()
        request = AgentRequest(
            request_id="req-team",
            channel_id="feishu",
            params={"mode": "team", "query": "hello"},
            is_stream=True,
        )

        await server.handle_stream_for_test(fake_ws, request, asyncio.Lock())
        return fake_manager, fake_ws, request

    fake_manager, fake_ws, request = asyncio.run(run_case())

    assert fake_manager.calls == [
        {
            "channel_id": "feishu",
            "mode": "team",
            "project_dir": None,
            "sub_mode": None,
        }
    ]
    assert fake_manager.agent.seen_request is request
    assert request.params["mode"] == "team"
    assert fake_ws.sent == [
        {
            "response_id": "req-team",
            "sequence": 0,
            "payload": {"event_type": "chat.done"},
            "is_complete": True,
        }
    ]


def test_handle_stream_accepts_code_team_sub_mode(monkeypatch):
    class FakeAgent:
        def __init__(self):
            self.seen_request = None

        def get_instance(self):
            return self

        async def process_message_stream(self, request):
            self.seen_request = request
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.done"},
                is_complete=True,
            )

    class FakeAgentManager:
        def __init__(self):
            self.agent = FakeAgent()
            self.calls = []

        async def get_agent(self, channel_id, mode, project_dir=None, sub_mode=None):
            self.calls.append(
                {
                    "channel_id": channel_id,
                    "mode": mode,
                    "project_dir": project_dir,
                    "sub_mode": sub_mode,
                }
            )
            return self.agent

    monkeypatch.setattr(
        "jiuwenswarm.server.transports.sink.encode_agent_chunk_for_wire",
        fake_encode_agent_chunk_for_wire,
    )

    async def run_case():
        server = AgentWebSocketServerHarness()
        fake_manager = FakeAgentManager()
        monkeypatch.setattr(server.get_agent_manager(), "get_agent", fake_manager.get_agent)
        fake_ws = FakeWebSocket()
        request = AgentRequest(
            request_id="req-code-team",
            channel_id="tui",
            params={"mode": "code.team", "query": "hello"},
            is_stream=True,
        )

        await server.handle_stream_for_test(fake_ws, request, asyncio.Lock())
        return fake_manager, fake_ws, request

    fake_manager, fake_ws, request = asyncio.run(run_case())

    assert fake_manager.calls == [
        {
            "channel_id": "tui",
            "mode": "code",
            "project_dir": None,
            "sub_mode": "team",
        }
    ]
    assert fake_manager.agent.seen_request is request
    assert request.params["mode"] == "code.team"
    assert fake_ws.sent == [
        {
            "response_id": "req-code-team",
            "sequence": 0,
            "payload": {"event_type": "chat.done"},
            "is_complete": True,
        }
    ]


def test_agent_manager_creates_code_adapter_with_tenant_config_for_code_team(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    calls = []

    class FakeSkillManager:
        def __init__(self, workspace_dir=None, service_id=None, agent_id=None):
            self.workspace_dir = workspace_dir
            self.hook = None

        def set_skillnet_install_complete_hook(self, hook):
            self.hook = hook

    class FakeSessionManager:
        pass

    class FakeAdapter:
        async def create_instance(
            self,
            config=None,
            *,
            mode="agent",
            sub_mode=None,
            config_base=None,
        ):
            calls.append(
                {
                    "create_instance_mode": mode,
                    "sub_mode": sub_mode,
                    "config": config,
                    "config_base": config_base,
                }
            )

    def fake_create_adapter(sdk=None, *, mode="agent", **_kwargs):
        calls.append({"adapter_mode": mode})
        return FakeAdapter()

    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_agent_workspace_dir", lambda: str(tmp_path / "workspace"))
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", fake_create_adapter)

    async def run_case():
        manager = agent_manager_module.AgentManager(
            config_base={"models": {"defaults": [{"model": "tenant-model"}]}},
        )
        await manager.get_agent(channel_id="tui", mode="code", sub_mode="team")

    asyncio.run(run_case())

    assert {"adapter_mode": "code"} in calls
    assert {
        "create_instance_mode": "code",
        "sub_mode": "team",
        "config": {},
        "config_base": {"models": {"defaults": [{"model": "tenant-model"}]}},
    } in calls


def test_agent_manager_creates_code_adapter_for_team_plan(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    calls = []

    class FakeSkillManager:
        def __init__(self, workspace_dir=None, service_id=None, agent_id=None):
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

    def fake_create_adapter(sdk=None, *, mode="agent", **_kwargs):
        calls.append({"adapter_mode": mode})
        return FakeAdapter()

    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_agent_workspace_dir", lambda: str(tmp_path / "workspace"))
    monkeypatch.setattr(interface_module, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(interface_module, "create_adapter", fake_create_adapter)

    async def run_case():
        manager = agent_manager_module.AgentManager()
        mode, sub_mode, canonical_mode = agent_ws_server_module.resolve_agent_request_mode("team.plan")
        await manager.get_agent(channel_id="tui", mode=mode, sub_mode=sub_mode)
        return canonical_mode

    canonical_mode = asyncio.run(run_case())

    assert canonical_mode == "team.plan"
    assert {"adapter_mode": "code"} in calls
    assert {
        "create_instance_mode": "code",
        "sub_mode": "team",
        "config": {},
    } in calls


def test_agent_manager_uses_project_dir_in_cache_identity(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime import agent_manager as agent_manager_module
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    created = []

    class FakeSkillManager:
        def __init__(self, workspace_dir=None, service_id=None, agent_id=None):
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

    def fake_create_adapter(sdk=None, *, mode="agent", **_kwargs):
        return FakeAdapter()

    monkeypatch.setattr(interface_module, "SkillManager", FakeSkillManager)
    monkeypatch.setattr(interface_module, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(interface_module, "get_agent_workspace_dir", lambda: str(tmp_path / "workspace"))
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

    first, second, first_again = asyncio.run(run_case())

    assert first is first_again
    assert first is not second
    assert len(created) == 2


def _fake_agent_instance():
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


def test_deep_adapter_registers_ttse_rail_when_enabled(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_agent_instance()
    adapter._config_cache = {
        "evolution": {"enabled": False},
        "ttse": {"enabled": True},
        "context_engine_config": {"enabled": False},
    }
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"

    ttse_rail = object()
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(adapter, "_build_ttse_rail", lambda _config: ttse_rail)
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"enabled": True}}},
    )

    asyncio.run(adapter._update_rails_for_mode("agent"))
    asyncio.run(adapter._reconcile_evolution_rails())

    assert adapter._ttse_rail is ttse_rail
    assert adapter._instance.registered.count(ttse_rail) == 1


def test_deep_adapter_skips_ttse_rail_when_enabled_unset(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_agent_instance()
    adapter._config_cache = {
        "evolution": {"enabled": False},
        "ttse": {"inject_enabled": True, "evolve_enabled": True},
        "context_engine_config": {"enabled": False},
    }
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"

    built = []
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(
        adapter,
        "_build_ttse_rail",
        lambda _config: built.append("built") or object(),
    )
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)
    _patch_interface_deep_get_config(monkeypatch, {})

    asyncio.run(adapter._update_rails_for_mode("agent"))

    assert adapter._ttse_rail is None
    assert built == []


def test_deep_adapter_skips_ttse_rail_when_disabled(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_agent_instance()
    adapter._config_cache = {
        "evolution": {"enabled": False},
        "ttse": {"enabled": False},
        "context_engine_config": {"enabled": False},
    }
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"

    built = []
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(
        adapter,
        "_build_ttse_rail",
        lambda _config: built.append("built") or object(),
    )
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"enabled": False}}},
    )

    asyncio.run(adapter._update_rails_for_mode("agent"))

    assert adapter._ttse_rail is None
    assert built == []


def test_deep_adapter_skips_ttse_rail_when_runtime_disabled_overrides_yaml(monkeypatch):
    """Runtime cache enabled:false must win over on-disk yaml enabled:true."""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_agent_instance()
    adapter._config_cache = {
        "evolution": {"enabled": False},
        "ttse": {"enabled": False},
        "context_engine_config": {"enabled": False},
    }
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"

    built = []
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(
        adapter,
        "_build_ttse_rail",
        lambda _config: built.append("built") or object(),
    )
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"enabled": True}}},
    )

    asyncio.run(adapter._update_rails_for_mode("agent"))

    assert adapter._ttse_rail is None
    assert built == []


def test_deep_adapter_unregisters_ttse_rail_when_disabled(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_agent_instance()
    adapter._config_cache = {
        "evolution": {"enabled": False},
        "ttse": {"enabled": True},
    }

    ttse_rail = object()
    yaml_enabled = {"value": True}
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(adapter, "_build_ttse_rail", lambda _config: ttse_rail)
    _patch_interface_deep_get_config(
        monkeypatch,
        lambda: {"react": {"ttse": {"enabled": yaml_enabled["value"]}}},
    )

    asyncio.run(adapter._reconcile_evolution_rails())
    assert adapter._ttse_rail is ttse_rail

    adapter._config_cache["ttse"] = {"enabled": False}
    yaml_enabled["value"] = False
    asyncio.run(adapter._reconcile_evolution_rails())

    assert adapter._ttse_rail is None
    assert adapter._instance.unregistered == [ttse_rail]


def test_deep_adapter_mounts_and_exposes_consult_when_cache_omits_ttse(monkeypatch):
    """Yaml enabled:true + sparse runtime cache must not half-open TTSE."""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    async def _noop(*_args, **_kwargs):
        return None

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = _fake_agent_instance()
    adapter._config_cache = {
        "evolution": {"enabled": False},
        "tool_lazy_load": {
            "enabled": True,
            "eager_tools": ["read_file", "skill_acceleration_exec"],
        },
        "context_engine_config": {"enabled": False},
    }
    adapter._task_planning_rail = "task-planning-rail"
    adapter._ask_user_rail = "ask-user-rail"
    adapter._context_assemble_rail = "context-assemble-rail"
    adapter._context_assemble_mode = "agent"

    ttse_rail = object()
    monkeypatch.setattr(adapter, "_handle_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_handle_external_memory_rail_by_config", _noop)
    monkeypatch.setattr(adapter, "_ensure_active_evolution_rails_registered", _noop)
    monkeypatch.setattr(adapter, "_build_ttse_rail", lambda _config: ttse_rail)
    monkeypatch.setattr(interface_deep_module, "_build_context_processor_rail", lambda _config: None)
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"enabled": True, "inject_enabled": True}}},
    )

    asyncio.run(adapter._reconcile_evolution_rails())
    rail = adapter._build_progressive_tool_rail(adapter._config_cache)

    assert adapter._ttse_rail is ttse_rail
    assert rail is not None
    assert "ttse_consult" in rail.eager_tools
    assert interface_deep_module._ttse_consult_should_be_eager(adapter._config_cache) is True


def test_resolve_instance_config_base_fills_ttse_on_sparse_snapshot():
    sparse = {"react": {"agent_name": "office-agent"}}
    resolved = interface_deep_module._resolve_instance_config_base(sparse)
    assert resolved["react"]["agent_name"] == "office-agent"
    assert resolved["react"]["ttse"]["enabled"] is True


def test_apply_reload_config_snapshot_fills_ttse_on_sparse_snapshot(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = JiuWenSwarmDeepAdapter()
    monkeypatch.setattr(adapter, "_refresh_enterprise_config_for_reload", AsyncMock())
    monkeypatch.setattr(adapter, "_refresh_multimodal_configs", lambda _cfg: None)
    monkeypatch.setattr(adapter, "_merge_enterprise_models_into_config", lambda cfg: cfg)

    sparse = {"react": {"agent_name": "office-agent"}}
    result = asyncio.run(adapter._apply_reload_config_snapshot(sparse, None))

    assert result["react"]["agent_name"] == "office-agent"
    assert result["react"]["ttse"]["enabled"] is True
    assert adapter._config_cache["agent_name"] == "office-agent"
    assert adapter._config_cache["ttse"]["enabled"] is True
    assert interface_deep_module._ttse_consult_should_be_eager(adapter._config_cache) is True


def test_build_ttse_rail_uses_workspace_bank_path(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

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
    _patch_interface_deep_get_config(monkeypatch, {})
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: fake_processor,
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tenant_ws)
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    rail = adapter._build_ttse_rail(
        {
            "ttse": {
                "evolve_enabled": False,
                "dream_enabled": False,
                "dream_interval": 5,
                "dream_min_hours": 12,
                "dream_ttl_days": 30,
            }
        }
    )

    assert isinstance(rail, FakeTTSERail)
    assert captured["config"]["store_path"] == str(tenant_ws / ".ttse" / "bank.json")
    assert captured["config"]["store_path"] != str(shared_ws / ".ttse" / "bank.json")
    assert captured["config"]["evolve_enabled"] is False
    assert captured["config"]["inject_enabled"] is True
    assert captured["config"]["trajectory_export_enabled"] is False
    assert captured["config"]["trajectory_export_path"] == ""
    assert captured["config"]["embedding"] is None
    assert captured["config"]["dream_enabled"] is False
    assert captured["config"]["dream_interval"] == 5
    assert captured["config"]["dream_min_hours"] == 12.0
    assert captured["config"]["dream_ttl_days"] == 30
    assert captured["rail"]["model"] == "test-model"
    assert captured["rail"]["trajectory_span_processor"] is fake_processor


def test_build_ttse_rail_skips_when_trajectory_processor_unavailable(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    class FakeTTSERail:
        def __init__(self, **kwargs):
            raise AssertionError("TTSERail must not be constructed without a processor")

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", lambda **kwargs: kwargs)
    monkeypatch.setattr(interface_deep_module, "get_agent_workspace_dir", lambda: tmp_path)
    _patch_interface_deep_get_config(monkeypatch, {})
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: None,
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    assert adapter._build_ttse_rail({"ttse": {}}) is None


def test_build_ttse_rail_ignores_configured_store_path(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    captured: dict[str, object] = {}

    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

    class FakeTTSERail:
        def __init__(self, **kwargs):
            captured["rail"] = kwargs

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_agent_workspace_dir", lambda: tmp_path)
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"store_path": str(tmp_path / "yaml-bank.json")}}},
    )
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: object(),
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    rail = adapter._build_ttse_rail(
        {"ttse": {"store_path": str(tmp_path / "cache-bank.json")}}
    )

    assert isinstance(rail, FakeTTSERail)
    assert captured["config"]["store_path"] == str(tmp_path / ".ttse" / "bank.json")


def test_build_ttse_rail_ignores_configured_inject_mode(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    captured: dict[str, object] = {}

    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

    class FakeTTSERail:
        def __init__(self, **kwargs):
            captured["rail"] = kwargs

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_agent_workspace_dir", lambda: tmp_path)
    _patch_interface_deep_get_config(
        monkeypatch,
        {"react": {"ttse": {"inject_mode": "legacy_system"}}},
    )
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: object(),
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    rail = adapter._build_ttse_rail({"ttse": {"inject_mode": "trailing_attach"}})

    assert isinstance(rail, FakeTTSERail)
    assert "inject_mode" not in captured["config"]


def test_build_ttse_rail_wires_embedding_when_complete(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    captured: dict[str, object] = {}

    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

    class FakeTTSERail:
        def __init__(self, **kwargs):
            captured["rail"] = kwargs

    class FakeProvider:
        def __init__(self, **kwargs):
            captured["provider"] = kwargs

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_agent_workspace_dir", lambda: tmp_path)
    _patch_interface_deep_get_config(monkeypatch, {})
    monkeypatch.setattr(
        "openjiuwen.core.memory.lite.embeddings.OpenAICompatibleEmbeddingProvider",
        FakeProvider,
    )
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: object(),
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    rail = adapter._build_ttse_rail(
        {
            "ttse": {
                "embedding": {
                    "api_key": "secret",
                    "base_url": "https://api.modelarts-maas.com/v1",
                    "model": "bge-m3",
                }
            }
        }
    )

    assert isinstance(rail, FakeTTSERail)
    assert captured["config"]["embedding"] is not None
    assert isinstance(captured["config"]["embedding"], FakeProvider)
    assert captured["provider"] == {
        "api_key": "secret",
        "base_url": "https://api.modelarts-maas.com/v1",
        "model": "bge-m3",
    }


def test_build_ttse_rail_skips_embedding_when_incomplete(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    captured: dict[str, object] = {}

    class FakeTTSEConfig:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

    class FakeTTSERail:
        def __init__(self, **kwargs):
            captured["rail"] = kwargs

    monkeypatch.setattr(interface_deep_module, "TTSERail", FakeTTSERail)
    monkeypatch.setattr(interface_deep_module, "TTSEConfig", FakeTTSEConfig)
    monkeypatch.setattr(interface_deep_module, "get_agent_workspace_dir", lambda: tmp_path)
    _patch_interface_deep_get_config(monkeypatch, {})
    monkeypatch.setattr(
        "openjiuwen.extensions.observability.demand.get_trajectory_span_processor",
        lambda: object(),
    )

    adapter = JiuWenSwarmDeepAdapter()
    adapter._model = Mock()
    adapter._default_model_name = "test-model"

    rail = adapter._build_ttse_rail(
        {"ttse": {"embedding": {"api_key": "only-key", "base_url": "", "model": "bge-m3"}}}
    )

    assert isinstance(rail, FakeTTSERail)
    assert captured["config"]["embedding"] is None
