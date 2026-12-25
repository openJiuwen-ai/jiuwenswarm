import json
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import ANY, patch

import pytest

from openjiuwen.core.foundation.llm import Model, ToolCall
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    ToolCallInputs,
)
from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail
from openjiuwen.harness.prompts.prompt_attachment_manager import (
    PromptAttachmentManager,
)
from openjiuwen.harness.prompts import PromptSection, SystemPromptBuilder

from jiuwenswarm.common import utils as _utils_mod
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import (
    build_agent_identity_prompt,
)
from jiuwenswarm.agents.harness.common.rails import skill_retrieval_prompt_rail as _skill_retrieval_prompt_mod
from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import RuntimePromptRail
from jiuwenswarm.agents.harness.common.rails.skill_retrieval_prompt_rail import SkillRetrievalPromptRail
from jiuwenswarm.agents.harness.common.rails.symphony import (
    SymphonyOrchestrationRail,
)
from jiuwenswarm.agents.harness.common.tools.harness_named_web_tools import (
    JiuwenHarnessFetchWebpageTool,
    JiuwenHarnessImageSearchTool,
)
from jiuwenswarm.agents.harness.common.tools.web_search.harness import (
    JiuwenHarnessWebSearchTool,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.pure_helpers import _resolve_enable_task_loop


class _TestableJiuWenSwarmDeepAdapter(JiuWenSwarmDeepAdapter):
    def set_workspace_dir(self, workspace_dir: str) -> None:
        self._workspace_dir = workspace_dir

    def build_configured_subagents(
        self,
        model: Model,
        config: dict,
        config_base: dict | None = None,
    ):
        return self._build_configured_subagents(model, config, config_base)


class _FakeSession:
    def get_session_id(self) -> str:
        return "sess1"


class _FakeAgent:
    def __init__(self, builder: SystemPromptBuilder) -> None:
        self.system_prompt_builder = builder
        self.prompt_attachment_manager = PromptAttachmentManager()


class _FakeLiveModeAgent(_FakeAgent):
    def __init__(self, builder: SystemPromptBuilder, mode: str) -> None:
        super().__init__(builder)
        self.mode = mode

    def load_state(self, session):
        return SimpleNamespace(
            plan_mode=SimpleNamespace(mode=self.mode),
        )


class _FakeAbilityManager:
    def __init__(self) -> None:
        self._items = {
            "list_skill": SimpleNamespace(name="list_skill"),
            "search_skill": SimpleNamespace(name="search_skill"),
        }
        self.added: list[str] = []
        self.removed: list[str] = []

    def add_ability(self, card, tool=None):
        self._items[card.name] = card
        return SimpleNamespace(added=True)

    def remove_ability(self, name: str):
        return self._items.pop(name, None)

    def get(self, name: str):
        return self._items.get(name)

    def remove(self, name: str):
        self.removed.append(name)
        return self._items.pop(name, None)

    def add(self, ability):
        self.added.append(ability.name)
        self._items[ability.name] = ability


class _FakeToolAgent(_FakeAgent):
    def __init__(self, builder: SystemPromptBuilder) -> None:
        super().__init__(builder)
        self.ability_manager = _FakeAbilityManager()


class _FakeResourceManager:
    def __init__(self) -> None:
        self.added: list[str] = []
        self.removed: list[str] = []
        self.tools: dict[str, SimpleNamespace] = {}

    def add_tool(
        self,
        tool: SimpleNamespace,
        *,
        tag: object | None = None,
        refresh: bool = False,
        skip_if_exists: bool = False,
    ) -> None:
        self.added.append(tool.card.name)
        if skip_if_exists and tool.card.id in self.tools:
            return
        self.tools[tool.card.id] = tool

    def get_tool(self, tool_id: str) -> SimpleNamespace | None:
        return self.tools.get(tool_id)

    def remove_tool(self, tool_id: str) -> None:
        self.removed.append(tool_id)
        self.tools.pop(tool_id, None)


class _FakeRuntimeInstance:
    def __init__(self) -> None:
        self.card = SimpleNamespace(id="jiuwenswarm")
        self.ability_manager = _FakeAbilityManager()


def _tool_call_ctx(
    tool_name: str,
    args: dict,
    *,
    extra: dict | None = None,
    result: object | None = None,
):
    tool_call = SimpleNamespace(
        id=f"{tool_name}-call",
        name=tool_name,
        arguments=json.dumps(args, ensure_ascii=False),
    )
    return SimpleNamespace(
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name=tool_name,
            tool_args=json.dumps(args, ensure_ascii=False),
            tool_result={"success": True} if result is None else result,
        ),
        extra={} if extra is None else extra,
        exception=None,
    )


def test_build_agent_identity_prompt_contains_identity_section_only():
    prompt = build_agent_identity_prompt(language="zh")

    assert "# JiuwenSwarm 内部数据" in prompt
    assert "## Symphony Orchestration" not in prompt
    assert "`symphony_compose_graph`" not in prompt
    assert "# 消息说明" not in prompt
    # Agent-internal dirs must stay logical; absolute tenant paths belong in runtime context.
    assert "Agent 内部数据目录/skills" in prompt
    assert "workspace_default" not in prompt
    assert "运行时目录上下文" in prompt
    assert "绝对路径" in prompt
    assert "若运行时提供加载目录，则以其为准" in prompt


@pytest.mark.parametrize(
    ("language", "direct", "retry"),
    [
        ("cn", "直接调用 `send_file_to_user`", "在本轮用原参数"),
        ("en", "call `send_file_to_user` directly", "in the same turn with the original arguments"),
    ],
    ids=["cn", "en"],
)
def test_agent_prompt_requires_direct_file_delivery(language, direct, retry):
    prompt = build_agent_identity_prompt(language=language)
    assert direct in prompt
    assert "`abs_file_path_list`" in prompt
    assert "`tools_search`" in prompt and "`invoke_tool`" in prompt
    assert retry in prompt


def test_build_agent_identity_prompt_english_uses_logical_paths():
    prompt = build_agent_identity_prompt(language="en")

    assert "# JiuwenSwarm Internal Data" in prompt
    assert "Agent internal data directory/skills" in prompt
    assert "workspace_default" not in prompt
    assert "runtime directory context" in prompt
    assert "Use runtime skill loading directories when provided" in prompt


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_respects_config_snapshot():
    enabled_builder = SystemPromptBuilder(language="cn")
    enabled_agent = _FakeAgent(enabled_builder)
    enabled_ctx = AgentCallbackContext(
        agent=enabled_agent,
        inputs=SimpleNamespace(
            tools=[SimpleNamespace(name="symphony_compose_graph")],
        ),
        session=_FakeSession(),
        extra={},
    )
    enabled_rail = SymphonyOrchestrationRail(
        config_base={"symphony": {"enabled": True}},
    )
    enabled_rail.init(enabled_agent)
    await enabled_rail.before_model_call(enabled_ctx)

    disabled_builder = SystemPromptBuilder(language="cn")
    disabled_agent = _FakeAgent(disabled_builder)
    disabled_ctx = AgentCallbackContext(
        agent=disabled_agent,
        inputs=SimpleNamespace(
            tools=[SimpleNamespace(name="symphony_compose_graph")],
        ),
        session=_FakeSession(),
        extra={},
    )
    disabled_rail = SymphonyOrchestrationRail(
        config_base={"symphony": {"enabled": False}},
    )
    disabled_rail.init(disabled_agent)
    await disabled_rail.before_model_call(disabled_ctx)

    enabled_prompt = enabled_builder.build()
    disabled_prompt = disabled_builder.build()
    assert "## Symphony Orchestration" in enabled_prompt
    assert "`symphony_compose_graph`" in enabled_prompt
    assert "## Symphony Orchestration" not in disabled_prompt
    assert "`symphony_compose_graph`" not in disabled_prompt


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_injects_when_tool_visible(
    monkeypatch,
):
    monkeypatch.setattr(
        "jiuwenswarm.symphony.config.load_symphony_config",
        lambda: SimpleNamespace(enabled=True),
    )
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(
            tools=[SimpleNamespace(name="symphony_compose_graph")],
        ),
        session=_FakeSession(),
        extra={},
    )

    rail = SymphonyOrchestrationRail()
    rail.init(agent)
    await rail.before_model_call(ctx)

    prompt = builder.build()
    assert "## Symphony Orchestration" in prompt
    assert "`symphony_compose_graph`" in prompt
    assert "exact identifiers or names" in prompt
    assert "Do not omit this field" in prompt
    assert "skill_branch_explore" not in prompt


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_backfills_viewed_skills():
    rail = SymphonyOrchestrationRail()
    invocation_extra: dict = {}

    for skill_name in (
        "creating-financial-models",
        "xlsx",
        "creating-financial-models",
    ):
        await rail.after_tool_call(
            _tool_call_ctx(
                "skill_tool",
                {"skill_name": skill_name},
                extra=invocation_extra,
            )
        )

    compose_ctx = _tool_call_ctx(
        "symphony_compose_graph",
        {"query": "build a financial model"},
        extra=invocation_extra,
    )
    await rail.before_tool_call(compose_ctx)

    expected = ["creating-financial-models", "xlsx"]
    assert json.loads(compose_ctx.inputs.tool_args)["candidate_skill_ids"] == expected
    assert json.loads(compose_ctx.inputs.tool_call.arguments)[
        "candidate_skill_ids"
    ] == expected


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_preserves_explicit_candidates():
    rail = SymphonyOrchestrationRail()
    invocation_extra: dict = {}
    await rail.after_tool_call(
        _tool_call_ctx(
            "skill_tool",
            {"skill_name": "viewed-skill"},
            extra=invocation_extra,
        )
    )
    compose_ctx = _tool_call_ctx(
        "symphony_compose_graph",
        {"query": "task", "candidate_skill_ids": ["explicit-skill"]},
        extra=invocation_extra,
    )

    await rail.before_tool_call(compose_ctx)

    assert json.loads(compose_ctx.inputs.tool_args)["candidate_skill_ids"] == [
        "explicit-skill"
    ]


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_preserves_query_with_json_string_args():
    # 生产链路参数是 JSON 字符串：注入候选时必须保留 query，并把结果写回字符串。
    rail = SymphonyOrchestrationRail()
    invocation_extra: dict = {}
    await rail.after_tool_call(
        _tool_call_ctx(
            "skill_tool",
            {"skill_name": "viewed-skill"},
            extra=invocation_extra,
        )
    )
    compose_ctx = _tool_call_ctx(
        "symphony_compose_graph",
        {"query": "build a financial model"},
        extra=invocation_extra,
    )

    await rail.before_tool_call(compose_ctx)

    assert isinstance(compose_ctx.inputs.tool_args, str)
    parsed = json.loads(compose_ctx.inputs.tool_args)
    assert parsed["query"] == "build a financial model"
    assert parsed["candidate_skill_ids"] == ["viewed-skill"]
    ToolCall(
        id="compose-call",
        type="function",
        name="symphony_compose_graph",
        arguments=compose_ctx.inputs.tool_args,
    )


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_does_not_reuse_other_invocation():
    rail = SymphonyOrchestrationRail()
    await rail.after_tool_call(
        _tool_call_ctx(
            "skill_tool",
            {"skill_name": "previous-skill"},
            extra={},
        )
    )
    compose_ctx = _tool_call_ctx(
        "symphony_compose_graph",
        {"query": "new task"},
        extra={},
    )

    await rail.before_tool_call(compose_ctx)

    assert "candidate_skill_ids" not in json.loads(compose_ctx.inputs.tool_args)


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_ignores_disclosure_and_failed_views():
    rail = SymphonyOrchestrationRail()
    invocation_extra: dict = {}
    await rail.after_tool_call(
        _tool_call_ctx(
            "skill_branch_explore",
            {"node_ids": ["FinanceBusiness"]},
            extra=invocation_extra,
        )
    )
    await rail.after_tool_call(
        _tool_call_ctx(
            "skill_tool",
            {"skill_name": "failed-skill"},
            extra=invocation_extra,
            result={"success": False},
        )
    )
    compose_ctx = _tool_call_ctx(
        "symphony_compose_graph",
        {"query": "task"},
        extra=invocation_extra,
    )

    await rail.before_tool_call(compose_ctx)

    assert "candidate_skill_ids" not in json.loads(compose_ctx.inputs.tool_args)


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_clears_when_unavailable(
    monkeypatch,
):
    monkeypatch.setattr(
        "jiuwenswarm.symphony.config.load_symphony_config",
        lambda: SimpleNamespace(enabled=True),
    )
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(
        PromptSection(
            name="symphony_orchestration",
            content={"cn": "stale orchestration prompt"},
            priority=42,
        )
    )
    agent = _FakeAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(tools=[SimpleNamespace(name="other_tool")]),
        session=_FakeSession(),
        extra={},
    )

    rail = SymphonyOrchestrationRail()
    rail.init(agent)
    await rail.before_model_call(ctx)

    assert "stale orchestration prompt" not in builder.build()


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_clears_when_disabled(
    monkeypatch,
):
    monkeypatch.setattr(
        "jiuwenswarm.symphony.config.load_symphony_config",
        lambda: SimpleNamespace(enabled=False),
    )
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(
            tools=[SimpleNamespace(name="symphony_compose_graph")],
        ),
        session=_FakeSession(),
        extra={},
    )

    rail = SymphonyOrchestrationRail()
    rail.init(agent)
    await rail.before_model_call(ctx)

    assert "## Symphony Orchestration" not in builder.build()


def test_deep_adapter_syncs_symphony_tools_from_config_snapshot(monkeypatch):
    fake_resource = _FakeResourceManager()
    fake_instance = _FakeRuntimeInstance()
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = fake_instance
    adapter._is_session_scoped_adapter = False
    adapter._tool_cards = []
    adapter._symphony_tools = []
    adapter._symphony_tools_registered = False
    seen_configs: list[dict] = []

    tools = [
        SimpleNamespace(card=SimpleNamespace(id=name, name=name))
        for name in (
            "symphony_read_graph",
            "symphony_refresh_graph",
            "symphony_compose_graph",
        )
    ]

    class FakeSymphonyToolkit:
        def get_tools(self, config_base=None):
            seen_configs.append(config_base)
            return tools

    monkeypatch.setattr(interface_module.Runner, "resource_mgr", fake_resource)
    monkeypatch.setattr(interface_module, "SymphonyToolkit", FakeSymphonyToolkit)

    adapter._sync_symphony_tools_for_runtime({"symphony": {"enabled": True}})

    assert seen_configs == [{"symphony": {"enabled": True}}]
    assert adapter._symphony_tools_registered is True
    assert [card.name for card in adapter._tool_cards] == [
        "symphony_read_graph",
        "symphony_refresh_graph",
        "symphony_compose_graph",
    ]
    assert fake_resource.added == [
        "symphony_read_graph",
        "symphony_refresh_graph",
        "symphony_compose_graph",
    ]
    assert fake_instance.ability_manager.added == fake_resource.added

    adapter._sync_symphony_tools_for_runtime({"symphony": {"enabled": False}})

    assert adapter._symphony_tools == []
    assert adapter._symphony_tools_registered is False
    assert adapter._tool_cards == []
    # Symphony tools are shared across adapters, so disabling them here detaches
    # them from this agent only; the process-global registration stays for any
    # sibling adapter still running on it.
    assert fake_resource.removed == []
    assert fake_instance.ability_manager.removed == [
        "symphony_read_graph",
        "symphony_refresh_graph",
        "symphony_compose_graph",
    ]


@pytest.mark.asyncio
async def test_runtime_time_section_participates_in_priority_order():
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(PromptSection(name="identity", content={"cn": "identity"}, priority=10))
    builder.add_section(PromptSection(name="tools", content={"cn": "# 可用工具"}, priority=30))
    builder.add_section(PromptSection(name="workspace", content={"cn": "# 工作空间"}, priority=70))

    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(
        language="cn",
        channel="web"
    )
    runtime_rail.init(agent)

    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )
    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    ordered_markers = [
        "identity",
        "# 可用工具",
        "# 工作空间",
        "# 时间说明",
    ]
    positions = [prompt.index(marker) for marker in ordered_markers]
    assert positions == sorted(positions)
    assert builder.has_section("runtime.model_answer_policy")
    assert not builder.has_section("runtime")
    assert "# 运行时状态" not in prompt


@pytest.mark.asyncio
async def test_runtime_dynamic_sections_go_to_prompt_attachment_when_manager_available(tmp_path, monkeypatch):
    monkeypatch.setattr(_utils_mod, "get_config_dir", lambda: tmp_path)
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(language="en", channel="web")
    runtime_rail.init(agent)
    runtime_rail.set_model_name("model-x")
    runtime_rail.set_mode("agent.plan")

    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )
    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    assert "# Time Description" in prompt
    assert "# Runtime State" not in prompt
    assert "# Language" in prompt
    assert "# Browser Tool Policy" in prompt
    assert "browser_preflight_submit" not in prompt
    assert "hotel_option_select" not in prompt
    assert "gmail_email_select" not in prompt
    assert "social_post_draft_select" not in prompt
    assert "Mandatory Web A2UI account-action gate" not in prompt
    assert 'subagent_type` set to `"browser_agent"`' in prompt
    assert "# Environment" in prompt

    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    assert [item.id for item in items] == ["session.sess1.runtime.setting"]
    rendered = agent.prompt_attachment_manager.render(items)
    assert "model-x" in rendered
    assert "Always respond in English" in prompt
    assert "# Browser Tool Policy" in prompt


@pytest.mark.asyncio
async def test_runtime_attachment_tracks_live_code_agent_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(_utils_mod, "get_config_dir", lambda: tmp_path)
    runtime_state = tmp_path / "runtime_state" / "default.yaml"
    runtime_state.parent.mkdir(parents=True, exist_ok=True)
    runtime_state.write_text(
        "model: model-x\n"
        "available_models:\n"
        "  - model-x\n"
        "mode: code.normal\n",
        encoding="utf-8",
    )
    builder = SystemPromptBuilder(language="en")
    agent = _FakeLiveModeAgent(builder, mode="plan")
    runtime_rail = RuntimePromptRail(language="en", channel="tui")
    runtime_rail.init(agent)
    ctx = AgentCallbackContext(
        # Inner ReactAgent callbacks do not expose DeepAgent.load_state().
        agent=SimpleNamespace(),
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    rendered = agent.prompt_attachment_manager.render(items)
    assert "Current mode: code.plan" in rendered
    assert "Current mode: code.normal" not in rendered

    agent.mode = "normal"
    await runtime_rail.before_model_call(ctx)
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    rendered = agent.prompt_attachment_manager.render(items)
    assert "Current mode: code.normal" in rendered
    assert "Current mode: code.plan" not in rendered


@pytest.mark.asyncio
async def test_runtime_git_status_attachment_clears_when_git_context_disappears(tmp_path, monkeypatch):
    monkeypatch.setattr(_utils_mod, "get_config_dir", lambda: tmp_path)
    runtime_state = tmp_path / "runtime_state" / "default.yaml"
    runtime_state.parent.mkdir(parents=True, exist_ok=True)
    runtime_state.write_text(
        "git_branch: feature/test\n"
        "git_status: M file.py\n"
        "git_recent_commits: abc init\n",
        encoding="utf-8",
    )
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(language="en", channel="web")
    runtime_rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)
    session_items = await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    assert [item.id for item in session_items if item.id.endswith(".git_status")] == ["session.sess1.git_status"]

    runtime_state.write_text("git_branch: ''\n", encoding="utf-8")
    await runtime_rail.before_model_call(ctx)
    session_items = await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    assert [item.id for item in session_items if item.id.endswith(".git_status")] == []


@pytest.mark.asyncio
async def test_runtime_prompt_uses_runtime_cwd_over_stale_trusted_dir(tmp_path, monkeypatch):
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    stale_dir = tmp_path / "missing-worktree"
    project_dir = tmp_path / "project"
    current_dir = project_dir / "current"
    extra_dir = tmp_path / "extra"
    agent_data_dir = tmp_path / "agent-data"
    current_dir.mkdir(parents=True)
    extra_dir.mkdir()
    agent_data_dir.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: agent_data_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_user_workspace_dir",
        lambda: tmp_path / "jiuwenswarm-data",
    )

    runtime_rail = RuntimePromptRail(language="en", channel="tui")
    runtime_rail.init(agent)
    runtime_rail.set_trusted_dirs([str(stale_dir), str(current_dir), str(extra_dir)])
    runtime_rail.set_runtime_paths(cwd=str(current_dir), project_dir=str(project_dir))

    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )
    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    assert "# Runtime Directory Context" in prompt
    assert "Current project directory (project root and workspace boundary)" in prompt
    assert "Current working directory (cwd and Bash default directory)" in prompt
    assert "Agent internal data directory" in prompt
    assert "# Working Directory Policy" in prompt
    assert str(project_dir) in prompt
    assert str(current_dir) in prompt
    assert str(stale_dir) not in prompt
    assert str(extra_dir) in prompt
    assert "System directory" not in prompt

    items = await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    assert [item.id for item in items if item.id.endswith(".trusted_dirs_policy")] == []


@pytest.mark.asyncio
async def test_runtime_prompt_describes_external_cwd_without_project(tmp_path, monkeypatch):
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    agent_data_dir = tmp_path / "agent-data"
    task_dir = tmp_path / "standalone-task"
    agent_data_dir.mkdir()
    task_dir.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: agent_data_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_user_workspace_dir",
        lambda: tmp_path / "jiuwenswarm-data",
    )

    runtime_rail = RuntimePromptRail(language="en", channel="web")
    runtime_rail.init(agent)
    runtime_rail.set_runtime_paths(cwd=str(task_dir), project_dir=None)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    assert "Current project directory: not set" in prompt
    assert str(task_dir) in prompt
    assert "No user project is currently bound" in prompt
    assert "it is not a project directory" in prompt
    assert "fallen back to the Agent internal data directory" not in prompt


@pytest.mark.asyncio
async def test_runtime_prompt_describes_agent_data_cwd_fallback(tmp_path, monkeypatch):
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    agent_data_dir = tmp_path / "agent-data"
    agent_data_dir.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: agent_data_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_user_workspace_dir",
        lambda: tmp_path / "jiuwenswarm-data",
    )

    runtime_rail = RuntimePromptRail(language="cn", channel="web")
    runtime_rail.init(agent)
    runtime_rail.set_runtime_paths(cwd=None, project_dir=None)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    assert "当前项目目录：未设置" in prompt
    assert str(agent_data_dir) in prompt
    assert "当前工作目录暂时回退到 Agent 内部数据目录" in prompt
    assert "它仍然是 Agent 内部数据目录，不是用户项目" in prompt


@pytest.mark.asyncio
async def test_runtime_prompt_language_output_prefers_rail_language_over_runtime_state(
    monkeypatch,
    tmp_path,
):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    state_dir = config_dir / "runtime_state"
    state_dir.mkdir()
    (state_dir / "default.yaml").write_text(
        "model: test-model\nmode: team.plan\nlanguage: en\nchannel: tui\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(_utils_mod, "get_config_dir", lambda: config_dir)

    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(language="cn", channel="tui")
    runtime_rail.init(agent)

    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )
    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    assert "Always respond in Chinese (Simplified)" in prompt
    rendered = agent.prompt_attachment_manager.render(
        await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    )
    assert "Always respond in Chinese (Simplified)" not in rendered
    assert "Always respond in English." not in rendered
    assert "Always respond in English." not in prompt
    assert "当前语言：cn" in rendered


@pytest.mark.asyncio
async def test_skill_retrieval_prompt_hides_legacy_list_skill(monkeypatch):
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "is_agentic_retrieval_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "render_skill_retrieval_prompt_for_visible_skills",
        lambda manager, language, visible_skill_names=None: "# Agentic 技能检索\n使用 skill_branch_explore。",
    )
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(PromptSection(name="skills", content={"cn": "旧 list_skill 提示"}, priority=40))
    agent = _FakeToolAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(
            tools=[
                SimpleNamespace(name="list_skill"),
                SimpleNamespace(name="list_skills"),
                SimpleNamespace(name="skill_branch_explore"),
            ],
        ),
        session=_FakeSession(),
        extra={},
    )

    rail = SkillRetrievalPromptRail()
    rail.init(agent)
    await rail.before_model_call(ctx)

    assert [tool.name for tool in ctx.inputs.tools] == ["skill_branch_explore"]
    assert agent.ability_manager.get("list_skill") is None
    prompt = builder.build()
    assert "旧 list_skill 提示" not in prompt
    assert "Agentic 技能检索" in prompt

    await rail.after_model_call(ctx)

    assert agent.ability_manager.get("list_skill") is not None
    assert "旧 list_skill 提示" in builder.build()


@pytest.mark.asyncio
async def test_skill_retrieval_prompt_hides_native_skill_prompt_after_skill_use_rail(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "is_agentic_retrieval_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "render_skill_retrieval_prompt_for_visible_skills",
        lambda manager, language, visible_skill_names=None: "# Agentic 技能检索\n使用 skill_branch_explore。",
    )
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeToolAgent(builder)
    agent.card = SimpleNamespace(id="test-agent")
    agent.deep_config = SimpleNamespace(enable_read_image_multimodal=False)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(
            tools=[
                SimpleNamespace(name="list_skill"),
                SimpleNamespace(name="skill_branch_explore"),
            ],
        ),
        session=_FakeSession(),
        extra={},
    )
    skill_rail = SkillUseRail(
        str(tmp_path),
        skill_mode=SkillUseRail.SKILL_MODE_AUTO_LIST,
        include_tools=False,
    )
    retrieval_rail = SkillRetrievalPromptRail()
    skill_rail.init(agent)
    retrieval_rail.init(agent)

    rails = sorted([skill_rail, retrieval_rail], key=lambda rail: rail.priority, reverse=True)
    await rails[0].before_model_call(ctx)
    await rails[1].before_model_call(ctx)

    prompt = builder.build()
    assert "需要时先调用 list_skill 查看可用技能" not in prompt
    assert "# 技能" not in prompt
    assert "Agentic 技能检索" in prompt
    assert [tool.name for tool in ctx.inputs.tools] == ["skill_branch_explore"]


@pytest.mark.asyncio
async def test_skill_retrieval_prompt_clears_section_when_disabled(monkeypatch):
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "is_agentic_retrieval_enabled",
        lambda: False,
    )
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(PromptSection(name="skill_retrieval", content={"cn": "残留 Agentic 技能检索"}, priority=41))
    agent = _FakeToolAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(tools=[SimpleNamespace(name="list_skill")]),
        session=_FakeSession(),
        extra={},
    )

    rail = SkillRetrievalPromptRail()
    rail.init(agent)
    await rail.before_model_call(ctx)

    assert [tool.name for tool in ctx.inputs.tools] == ["list_skill"]
    assert "残留 Agentic 技能检索" not in builder.build()
    assert agent.ability_manager.get("list_skill") is not None


@pytest.mark.asyncio
async def test_skill_retrieval_prompt_disabled_restores_hidden_skills_section(monkeypatch):
    enabled = True
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "is_agentic_retrieval_enabled",
        lambda: enabled,
    )
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "render_skill_retrieval_prompt_for_visible_skills",
        lambda manager, language, visible_skill_names=None: "# Agentic 技能检索\n使用 skill_branch_explore。",
    )
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(PromptSection(name="skills", content={"cn": "原生技能提示"}, priority=40))
    agent = _FakeToolAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(tools=[SimpleNamespace(name="skill_branch_explore")]),
        session=_FakeSession(),
        extra={},
    )

    rail = SkillRetrievalPromptRail()
    rail.init(agent)
    await rail.before_model_call(ctx)
    assert "原生技能提示" not in builder.build()

    enabled = False
    await rail.before_model_call(ctx)

    prompt = builder.build()
    assert "Agentic 技能检索" not in prompt
    assert "原生技能提示" in prompt


@pytest.mark.asyncio
async def test_skill_retrieval_prompt_render_empty_restores_native_skills(monkeypatch):
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "is_agentic_retrieval_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "render_skill_retrieval_prompt_for_visible_skills",
        lambda manager, language, visible_skill_names=None: "",
    )
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(PromptSection(name="skills", content={"cn": "原生技能提示"}, priority=40))
    agent = _FakeToolAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(tools=[SimpleNamespace(name="list_skill")]),
        session=_FakeSession(),
        extra={},
    )

    rail = SkillRetrievalPromptRail()
    rail.init(agent)
    await rail.before_model_call(ctx)

    assert "原生技能提示" in builder.build()
    assert agent.ability_manager.get("list_skill") is not None
    assert [tool.name for tool in ctx.inputs.tools] == ["list_skill"]


def test_resolve_skill_mode_accepts_all_and_auto_list(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_skill_retrieval_enabled",
        lambda: False,
    )
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "all"}) == "all"
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "auto_list"}) == "auto_list"
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "invalid"}) == "all"

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_skill_retrieval_enabled",
        lambda: True,
    )
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "all"}) == "auto_list"


def test_deep_adapter_visible_skill_names_match_list_skill(monkeypatch, tmp_path):
    for name in ("alpha", "beta", "_internal", ".hidden"):
        skill_dir = tmp_path / name
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
    (tmp_path / "not-a-skill").mkdir()

    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter.set_skill_manager(
        SimpleNamespace(list_execution_disabled_skills=lambda: ["beta"])
    )
    # `_visible_skill_names_for_list_skill` scans `_resolve_skill_dirs()`, which
    # prefers shared tip dirs (`JIUWEN*_SHARED_SKILLS_DIRS`) over workspace.
    # Isolate both the resolver and the env whitelist so CI shared roots
    # (skill-creator / swarmskill-creator) cannot leak into this unit test.
    monkeypatch.delenv("JIUWENSWARM_SHARED_SKILLS_DIRS", raising=False)
    monkeypatch.delenv("JIUWENCLAW_SHARED_SKILLS_DIRS", raising=False)
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.resolve_agent_registered_skill_dirs",
        lambda: [tmp_path],
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.get_agent_skills_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.get_agent_skills_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.enabled_skills_from_environ",
        lambda: None,
    )

    assert adapter._visible_skill_names_for_list_skill() == {"alpha"}


def test_deep_adapter_skill_retrieval_prompt_uses_visible_skill_provider(monkeypatch):
    captured: dict[str, object] = {}

    class FakeRail:
        def __init__(self, *, manager, visible_skill_names):
            captured["manager"] = manager
            captured["visible_skill_names"] = visible_skill_names

    manager = SimpleNamespace(list_execution_disabled_skills=lambda: [])
    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter.set_skill_manager(manager)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_skill_retrieval_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.SkillRetrievalPromptRail",
        FakeRail,
    )

    rail = adapter._build_skill_retrieval_prompt_rail()

    assert isinstance(rail, FakeRail)
    assert captured["manager"] is manager
    assert captured["visible_skill_names"] == adapter._visible_skill_names_for_list_skill


@pytest.mark.asyncio
async def test_deep_adapter_skill_retrieval_prompt_rail_sync_hot_toggles(monkeypatch):
    registered: list[object] = []
    unregistered: list[object] = []

    class FakeDeepAgent:
        async def register_rail(self, rail):
            registered.append(rail)

        async def unregister_rail(self, rail):
            unregistered.append(rail)

    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter._instance = FakeDeepAgent()
    rail = SimpleNamespace(name="skill_retrieval_prompt")
    monkeypatch.setattr(adapter, "_build_skill_retrieval_prompt_rail", lambda: rail)
    monkeypatch.setattr(
        adapter,
        "_skill_retrieval_tools_enabled_for_runtime",
        lambda config_base=None: True,
    )

    await adapter._sync_skill_retrieval_prompt_rail_for_runtime()
    await adapter._sync_skill_retrieval_prompt_rail_for_runtime()

    assert adapter._skill_retrieval_prompt_rail is rail
    assert registered == [rail]
    assert unregistered == []

    monkeypatch.setattr(
        adapter,
        "_skill_retrieval_tools_enabled_for_runtime",
        lambda config_base=None: False,
    )

    await adapter._sync_skill_retrieval_prompt_rail_for_runtime()

    assert adapter._skill_retrieval_prompt_rail is None
    assert unregistered == [rail]


def test_code_adapter_skill_retrieval_sync_respects_configured_tools(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter

    adapter = JiuwenSwarmCodeAdapter()
    monkeypatch.setattr(
        interface_module,
        "is_skill_retrieval_enabled",
        lambda: True,
    )

    assert (
        adapter._skill_retrieval_tools_enabled_for_runtime(
            {"modes": {"code": {"tools": ["skill_toolkit"]}}}
        )
        is False
    )
    assert (
        adapter._skill_retrieval_tools_enabled_for_runtime(
            {"modes": {"code": {"tools": ["skill_toolkit", "skill_retrieval"]}}}
        )
        is True
    )


def test_resolve_enable_task_loop_forces_true_when_skill_create_enabled(monkeypatch):
    monkeypatch.delenv("SKILL_CREATE", raising=False)
    assert (
        _resolve_enable_task_loop(
            {"enable_task_loop": False},
            {"evolution": {"skill_create": True}},
        )
        is True
    )


def test_resolve_enable_task_loop_forces_true_when_review_trigger_enabled(monkeypatch):
    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)
    assert (
        _resolve_enable_task_loop(
            {"enable_task_loop": False},
            {"evolution": {"review_trigger": True}},
        )
        is True
    )


def test_resolve_enable_task_loop_preserves_false_when_only_evolution_enabled(monkeypatch):
    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)
    monkeypatch.delenv("SKILL_CREATE", raising=False)
    assert (
        _resolve_enable_task_loop(
            {"enable_task_loop": False},
            {
                "evolution": {
                    "enabled": True,
                    "review_trigger": False,
                    "skill_create": False,
                }
            },
        )
        is False
    )


def test_resolve_enable_task_loop_preserves_false_without_enforcers(monkeypatch):
    monkeypatch.delenv("EVOLUTION_REVIEW_TRIGGER", raising=False)
    monkeypatch.delenv("SKILL_CREATE", raising=False)
    assert (
        _resolve_enable_task_loop(
            {"enable_task_loop": False},
            {"evolution": {"enabled": False, "skill_create": False}},
        )
        is False
    )


# DeepAdapter only builds research_agent + browser_agent (agent mode).
# code_agent / explore_agent belong to CodeAdapter.

def test_deep_adapter_subagents_includes_optional_browser_and_configured_research():
    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter.set_workspace_dir("/tmp/jiuwenswarm-workspace")
    model = object()
    config = {
        "max_iterations": 9,
        "subagents": {
            "research_agent": {"enabled": True},
            "browser_agent": {"max_iterations": 7},
            "statusline-setup": {"enabled": False},
        },
    }

    with (
        patch.object(adapter, "_resolve_runtime_language", return_value="cn"),
        patch.object(adapter, "_browser_runtime_enabled", return_value=True),
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_deep.build_research_agent_config",
            return_value="research_spec",
        ) as mock_research,
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_deep.build_browser_agent_config",
            return_value="browser_spec",
        ) as mock_browser,
    ):
        subagents, _ = adapter.build_configured_subagents(model, config)

    assert subagents == ["research_spec", "browser_spec"]
    mock_research.assert_called_once_with(
        model,
        workspace="/tmp/jiuwenswarm-workspace",
        sys_operation=adapter._sys_operation,
        language="cn",
        max_iterations=9,
        rails=None,
        tools=ANY,
    )
    research_tools = mock_research.call_args.kwargs["tools"]
    assert len(research_tools) == 3
    assert isinstance(research_tools[0], JiuwenHarnessWebSearchTool)
    assert isinstance(research_tools[1], JiuwenHarnessFetchWebpageTool)
    assert isinstance(research_tools[2], JiuwenHarnessImageSearchTool)
    mock_browser.assert_called_once_with(
        model,
        workspace="/tmp/jiuwenswarm-workspace",
        sys_operation=adapter._sys_operation,
        language="cn",
        max_iterations=7,
        rails=None,
    )


def test_deep_adapter_subagents_omits_research_without_explicit_enable():
    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter.set_workspace_dir("/tmp/jiuwenswarm-workspace")
    model = object()
    config = {
        "max_iterations": 9,
        "subagents": {"statusline-setup": {"enabled": False}},
    }

    with (
        patch.object(adapter, "_resolve_runtime_language", return_value="cn"),
        patch.object(adapter, "_browser_runtime_enabled", return_value=True),
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_deep.build_research_agent_config",
            return_value="research_spec",
        ) as mock_research,
        patch(
            "jiuwenswarm.server.runtime.agent_adapter.interface_deep.build_browser_agent_config",
            return_value="browser_spec",
        ) as mock_browser,
    ):
        subagents, _ = adapter.build_configured_subagents(model, config)

    # DeepAdapter: no research_agent configured, browser enabled
    assert subagents == ["browser_spec"]
    mock_research.assert_not_called()
    mock_browser.assert_called_once()


@pytest.mark.asyncio
async def test_runtime_rail_multi_tenant_workspace_dirs(monkeypatch):
    """workspace_dir 驱动租户内部数据路径；启动配置仍用全局 ~/.jiuwenswarm/config。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")

    builder = SystemPromptBuilder(language="cn")
    workspace_root = Path("/tmp/test_jiuwenswarm/workspace_abc/agent/jiuwenclaw_workspace")
    global_root = Path("/tmp/test_jiuwenswarm_home")
    runtime_rail = RuntimePromptRail(
        language="cn",
        channel="web",
        agent_id="test_agent_001",
        service_id="test_service_001",
    )
    runtime_rail.set_runtime_paths(workspace_dir=str(workspace_root))
    runtime_rail.init(SimpleNamespace(system_prompt_builder=builder))

    with patch(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_user_workspace_dir",
        return_value=global_root,
    ):
        ctx = AgentCallbackContext(agent=None, inputs=None, session=None)
        await runtime_rail.before_model_call(ctx)

    prompt = builder.build()

    assert "config" in prompt
    assert "workspace" in prompt
    assert "workspace_abc" in prompt
    assert "Agent 内部数据目录" in prompt
    assert "JiuwenSwarm 内部技能存储目录" in prompt

    expected_config = str(global_root / "config")
    expected_workspace = str(workspace_root)
    expected_skills = str(workspace_root / "skills")
    expected_tenant_config = str(workspace_root.parent.parent / "config")
    expected_config_win = expected_config.replace("/", "\\")
    expected_workspace_win = expected_workspace.replace("/", "\\")
    expected_skills_win = expected_skills.replace("/", "\\")
    expected_tenant_config_win = expected_tenant_config.replace("/", "\\")
    assert (
        expected_config in prompt or expected_config_win in prompt
    ), f"Config path not found: {expected_config}"
    assert (
        expected_workspace in prompt or expected_workspace_win in prompt
    ), f"Workspace path not found: {expected_workspace}"
    assert (
        expected_skills in prompt or expected_skills_win in prompt
    ), f"Skills path not found: {expected_skills}"
    assert (
        expected_tenant_config not in prompt
        and expected_tenant_config_win not in prompt
    ), f"Tenant-scoped config must not appear: {expected_tenant_config}"


@pytest.mark.asyncio
async def test_runtime_rail_single_tenant_workspace_dirs():
    """社区版：未设置租户 ID 时回退到默认 workspace/config 路径。"""
    builder = SystemPromptBuilder(language="cn")
    runtime_rail = RuntimePromptRail(
        language="cn",
        channel="web",
        # 不传 agent_id 和 service_id，触发单租户模式
    )
    runtime_rail.init(SimpleNamespace(system_prompt_builder=builder))

    with (
        patch(
            "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_user_workspace_dir"
        ) as mock_user_ws,
        patch(
            "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir"
        ) as mock_agent_ws,
    ):
        mock_user_ws.return_value = Path("/home/user/.jiuwenswarm")
        mock_agent_ws.return_value = Path("/home/user/.jiuwenswarm/agent/jiuwenclaw_workspace")

        ctx = AgentCallbackContext(agent=None, inputs=None, session=None)
        await runtime_rail.before_model_call(ctx)

    prompt = builder.build()

    assert "config" in prompt
    assert "workspace" in prompt
    assert ".jiuwenswarm" in prompt
    assert "Agent 内部数据目录" in prompt

    # 验证完整绝对路径（兼容 Windows/Linux 分隔符）
    expected_config = "/home/user/.jiuwenswarm/config"
    expected_workspace = "/home/user/.jiuwenswarm/agent/jiuwenclaw_workspace"
    expected_config_win = expected_config.replace("/", "\\")
    expected_workspace_win = expected_workspace.replace("/", "\\")
    assert (
        expected_config in prompt or expected_config_win in prompt
    ), f"Config path not found: {expected_config}"
    assert (
        expected_workspace in prompt or expected_workspace_win in prompt
    ), f"Workspace path not found: {expected_workspace}"


@pytest.mark.asyncio
async def test_runtime_rail_path_provider_memory_override(tmp_path):
    """Bound workspace 下 memory 走 PathProvider，不得硬拼 workspace/memory。"""
    from jiuwenswarm.common import path_provider as providers

    providers.reset_path_provider()
    custom_memory = tmp_path / "shared" / "memory"
    custom_memory.mkdir(parents=True)
    bound_ws = tmp_path / "agent" / "jiuwenclaw_workspace"
    bound_ws.mkdir(parents=True)

    class MemoryProvider(providers.PathProvider):
        name = "memory-override"

        def resolve_path(self, category, ctx, **kwargs):
            if category == providers.PathCategory.MEMORY:
                return custom_memory
            return None

    providers.register_path_provider(MemoryProvider())
    try:
        builder = SystemPromptBuilder(language="cn")
        runtime_rail = RuntimePromptRail(language="cn", channel="web")
        # Match bound workspace so PathProvider-aware getters are used.
        runtime_rail.set_runtime_paths(workspace_dir=str(bound_ws))
        runtime_rail.init(SimpleNamespace(system_prompt_builder=builder))

        with (
            patch(
                "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
                return_value=bound_ws,
            ),
            patch(
                "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_user_workspace_dir",
                return_value=tmp_path,
            ),
            # get_agent_memory_dir() reads workspace via utils; keep fallback root
            # aligned so only MEMORY is remapped by the registered provider.
            patch.object(_utils_mod, "get_agent_workspace_dir", return_value=bound_ws),
        ):
            ctx = AgentCallbackContext(agent=None, inputs=None, session=None)
            await runtime_rail.before_model_call(ctx)

        prompt = builder.build()
        expected_memory = str(custom_memory)
        expected_memory_win = expected_memory.replace("/", "\\")
        hard_joined = str(bound_ws / "memory")
        hard_joined_win = hard_joined.replace("/", "\\")
        assert (
            expected_memory in prompt or expected_memory_win in prompt
        ), f"Provider memory path not found: {expected_memory}"
        assert (
            hard_joined not in prompt and hard_joined_win not in prompt
        ), f"Hard-joined memory must not appear when PathProvider overrides: {hard_joined}"
    finally:
        providers.reset_path_provider()


def test_interface_deep_skill_rail_uses_multi_tenant_paths():
    """测试 get_multi_tenant_skill_dirs 按 workspace_key 解析路径。"""
    from jiuwenswarm.common.utils import get_multi_tenant_skill_dirs

    with patch(
        "jiuwenswarm.common.utils.get_multi_tenant_user_workspace_dir",
    ) as mock_workspace:
        mock_workspace.return_value = Path("/tmp/test/workspace_key123")
        skill_dirs = get_multi_tenant_skill_dirs(workspace_key="key123")

    assert len(skill_dirs) == 1
    assert "workspace_key123" in str(skill_dirs[0])
    assert "skills" in str(skill_dirs[0])
    assert "workspace" in str(skill_dirs[0])

    with patch(
        "jiuwenswarm.common.utils.get_agent_skills_dir",
    ) as mock_single:
        mock_single.return_value = Path("/home/user/.jiuwenswarm/skills")
        skill_dirs_single = get_multi_tenant_skill_dirs()

    assert len(skill_dirs_single) == 1
    assert skill_dirs_single[0].as_posix() == "/home/user/.jiuwenswarm/skills"


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
@pytest.mark.parametrize("skill_source", ["workspace", "shared", "prebuilt"])
async def test_runtime_prompt_skill_dirs_match_active_loader(
    monkeypatch, tmp_path, language, skill_source,
):
    workspace = tmp_path / "internal"
    workspace.mkdir()
    residual = workspace / "skills" / "ppt-master"
    residual.mkdir(parents=True)
    (residual / "SKILL.md").write_text("old skill", encoding="utf-8")
    shared_roots = [tmp_path / "official", tmp_path / "user"]
    extra_root = tmp_path / "extension"
    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter.set_workspace_dir(str(workspace))
    roots = shared_roots if skill_source == "shared" else [workspace / "skills"]
    registered_roots = [workspace / "skills"] if skill_source == "workspace" else shared_roots
    monkeypatch.setattr(
        interface_module, "is_skill_prebuilt_tenant", lambda *args: skill_source == "prebuilt",
    )
    monkeypatch.setattr(interface_module, "resolve_agent_registered_skill_dirs", lambda: registered_roots)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: language)
    monkeypatch.setattr(adapter, "_resolve_prompt_channel", lambda: "officeclaw")
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.enabled_skills_from_environ",
        lambda: None,
    )
    adapter._skill_rail = adapter._build_skill_rail({}, extra_skill_dir=str(extra_root))
    assert adapter._skill_rail is not None
    expected_roots = [str(root) for root in roots] + [str(extra_root)]
    assert adapter._skill_rail.skills_dir == expected_roots

    runtime_rail = adapter._build_runtime_prompt_rail()
    assert runtime_rail is not None
    builder = SystemPromptBuilder(language=language)
    runtime_rail.init(_FakeAgent(builder))
    runtime_rail.set_runtime_paths(workspace_dir=str(workspace))
    await runtime_rail.before_model_call(AgentCallbackContext(agent=None, inputs=None, session=None))

    prompt = builder.build()
    storage_label = (
        "JiuwenSwarm 内部技能存储目录"
        if language == "cn" else "JiuwenSwarm internal skill storage directory"
    )
    loading_label = (
        "当前会话技能加载目录"
        if language == "cn" else "Current session skill loading directories"
    )
    assert f"{storage_label}:" in prompt or f"{storage_label}：" in prompt
    loading_paths = prompt.split(loading_label, 1)[1].split("\n\n", 1)[0]
    assert loading_paths.splitlines()[1:] == [f"  - {root}" for root in expected_roots]
    discovery_label = (
        "当前技能发现根目录"
        if language == "cn" else "Current skill-discovery roots"
    )
    assert prompt.count(loading_label) + prompt.count(discovery_label) == 1
    evidence_guidance = (
        "- 注意：内部技能存储目录中存在技能文件，不代表该技能已安装或当前可用；"
        "请通过安装管理查询工具核实。"
        if language == "cn" else
        "- Note: Skill files in the internal skill storage directory do not establish "
        "that the skill is installed or currently available; "
        "verify through the installation-management query tool."
    )
    storage_lines = prompt.split(storage_label, 1)[1].splitlines()
    assert storage_lines[1] == evidence_guidance
    install_guidance = (
        "由安装工具选择目标目录并完成注册"
        if language == "cn" else "The installation tool selects the destination and registers the skill"
    )
    assert install_guidance in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_runtime_prompt_tracks_replaced_and_disabled_skill_loader(
    monkeypatch, tmp_path, language,
):
    adapter = _TestableJiuWenSwarmDeepAdapter()
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: language)
    monkeypatch.setattr(adapter, "_resolve_prompt_channel", lambda: "officeclaw")
    first_root = str(tmp_path / "first")
    second_root = str(tmp_path / "second")
    adapter._skill_rail = SkillUseRail(skills_dir=[first_root])
    runtime_rail = adapter._build_runtime_prompt_rail()
    assert runtime_rail is not None
    builder = SystemPromptBuilder(language=language)
    runtime_rail.init(_FakeAgent(builder))
    ctx = AgentCallbackContext(agent=None, inputs=None, session=None)

    await runtime_rail.before_model_call(ctx)
    assert first_root in builder.build()

    adapter._skill_rail = SkillUseRail(skills_dir=second_root)
    await runtime_rail.before_model_call(ctx)
    assert second_root in builder.build()
    assert first_root not in builder.build()

    adapter._skill_rail = None
    await runtime_rail.before_model_call(ctx)
    prompt = builder.build()
    assert second_root not in prompt
    expected = (
        "当前会话技能加载目录：暂无可用目录"
        if language == "cn" else "Current session skill loading directories: none available"
    )
    assert expected in prompt
