import asyncio
import builtins
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, patch

import pytest
import yaml

from openjiuwen.core.foundation.llm import AssistantMessage, Model, ToolMessage
from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    ModelCallInputs,
    ToolCallInputs,
)
from openjiuwen.core.single_agent.ability_manager import AbilityExecutionError
from openjiuwen.harness.schema.config import SubAgentConfig
from openjiuwen.harness.prompts.prompt_attachment_manager import (
    PromptAttachmentManager,
)
from openjiuwen.harness.prompts import PromptSection, SystemPromptBuilder
from openjiuwen.symphony.discovery import SkillPromptBranch, SkillPromptSnapshot

from jiuwenswarm.agents.harness.common.browser_defaults import (
    DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
)
from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
    AuthorizationExecutionContext,
    AuthorizerRoute,
)
from jiuwenswarm.agents.harness.common.a4p.runtime import (
    bind_session_a4p_config,
    unbind_session_a4p_config,
)
from jiuwenswarm.agents.harness.common.rails.browser_task_prompt_rail import (
    BrowserTaskPromptRail,
)
from jiuwenswarm.common import paths as swarm_paths
from jiuwenswarm.common import utils as _utils_mod
from jiuwenswarm.server.runtime.agent_adapter import interface_code
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import (
    build_agent_identity_prompt,
)
from jiuwenswarm.agents.harness.common.prompt.browser_task_prompt import (
    build_browser_task_prompt,
)
from jiuwenswarm.agents.harness.common.rails import skill_retrieval_prompt_rail as _skill_retrieval_prompt_mod
from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import RuntimePromptRail
from jiuwenswarm.agents.harness.common.rails.response_prompt_rail import ResponsePromptRail
from jiuwenswarm.agents.harness.common.rails.skill_retrieval_prompt_rail import SkillRetrievalPromptRail
from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import SkillRetrievalToolkit
from jiuwenswarm.agents.harness.common.rails.symphony import (
    SymphonyOrchestrationRail,
)
from jiuwenswarm.agents.harness.common.tools.symphony_toolkits import (
    SymphonyToolkit,
)
from jiuwenswarm.runtime.symphony.llm import SYMPHONY_LLM_CONFIG_REF_KEY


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
    def __init__(self) -> None:
        self._state: dict[str, object] = {}

    def get_session_id(self) -> str:
        return "sess1"

    def get_state(self, key: str) -> object | None:
        return self._state.get(key)

    def update_state(self, data: dict[str, object]) -> None:
        self._state.update(data)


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
            name: ToolCard(
                id=name,
                name=name,
                description=name,
                input_params={"type": "object", "properties": {}},
            )
            for name in ("list_skill", "search_skill")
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

    def add_tool(
        self,
        tool: SimpleNamespace,
        *,
        tag: object | None = None,
        refresh: bool = False,
        skip_if_exists: bool = False,
    ) -> None:
        self.added.append(tool.card.name)

    def remove_tool(self, tool_id: str) -> None:
        self.removed.append(tool_id)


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
        arguments=dict(args),
    )
    ctx = SimpleNamespace(
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name=tool_name,
            tool_args=dict(args),
            tool_result={"success": True} if result is None else result,
        ),
        extra={} if extra is None else extra,
        exception=None,
    )
    ctx.force_finished = []
    ctx.request_force_finish = ctx.force_finished.append
    return ctx


@pytest.mark.asyncio
async def test_main_agent_memory_filter_uses_own_policy_section(monkeypatch):
    from jiuwenswarm.agents.harness.common.rails import memory_forbidden_rail

    monkeypatch.setattr(memory_forbidden_rail, "get_forbidden_memory_prompt", lambda language: "")
    monkeypatch.setattr(memory_forbidden_rail, "get_disabled_memory_filter_prompt", lambda language: "Filtering off")
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    agent.load_state = lambda session: SimpleNamespace(plan_mode=SimpleNamespace(mode="normal"))
    rail = memory_forbidden_rail.MemoryForbiddenRail()
    rail.init(agent)
    await rail.before_model_call(AgentCallbackContext(agent=agent, session=_FakeSession(), inputs=ModelCallInputs()))
    assert builder.has_section("sensitive_memory_policy")
    assert not builder.has_section("memory_forbidden")
    assert "Filtering off" in builder.build()


@pytest.mark.asyncio
async def test_main_agent_delegation_uses_one_section_with_visible_tools():
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    agent.load_state = lambda session: SimpleNamespace(plan_mode=SimpleNamespace(mode="normal"))
    agent.deep_config = SimpleNamespace(subagents=[])
    rail = BrowserTaskPromptRail(enable_subagent_runtime=True)
    rail._deep_agent = agent
    rail.system_prompt_builder = builder
    rail.tools = [SimpleNamespace(card=SimpleNamespace(name="subagent_spawn"))]
    ctx = AgentCallbackContext(
        agent=agent, session=_FakeSession(),
        inputs=ModelCallInputs(tools=[SimpleNamespace(name="subagent_spawn")]),
    )

    await rail.before_model_call(ctx)
    assert builder.has_section("subagent_delegation")
    assert not builder.has_section("task_tool")
    assert not builder.has_section("subagent_tools")

    ctx.inputs.tools = []
    await rail.before_model_call(ctx)
    assert not builder.has_section("subagent_delegation")


@pytest.mark.asyncio
async def test_main_agent_safety_uses_compact_name():
    from openjiuwen.harness.rails import SecurityRail

    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    agent.load_state = lambda session: SimpleNamespace(plan_mode=SimpleNamespace(mode="normal"))
    rail = SecurityRail()
    rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent, session=SimpleNamespace(get_state=lambda key: None), inputs=ModelCallInputs(),
    )

    await rail.before_model_call(ctx)

    assert builder.has_section("privacy_and_authorization")
    assert not builder.has_section("safety")
    assert "authorization" in builder.build()


def test_build_agent_identity_prompt_contains_stable_identity_and_task_strategy():
    prompt = build_agent_identity_prompt(language="zh")

    assert "# 身份" in prompt
    assert "# 任务执行\n" in prompt
    assert "# JiuwenSwarm 内部数据" not in prompt
    assert "## 输出文件放置规范" not in prompt
    assert "## 文件发送" not in prompt
    assert "## Capability Orchestration Contract" not in prompt
    assert "`symphony_compose_graph`" not in prompt
    assert "# 消息说明" not in prompt


@pytest.mark.asyncio
async def test_response_prompt_rail_splits_input_and_output_rules():
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    rail = ResponsePromptRail()
    rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await rail.before_model_call(ctx)

    prompt = builder.build()
    assert "# 输入\n" in prompt
    assert "# 输出\n" in prompt
    assert "runtime.setting" in prompt
    assert "# 消息说明" not in prompt
    assert builder.has_section("message_sources_and_authority")
    assert builder.has_section("response_delivery")
    assert not builder.has_section("input")
    assert not builder.has_section("output")
    assert not builder.has_section("response")


@pytest.mark.asyncio
@pytest.mark.parametrize("language, heading", [("cn", "# 输入"), ("en", "# Input")])
async def test_response_prompt_uses_one_body_across_modes(language, heading):
    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    state = SimpleNamespace(plan_mode=SimpleNamespace(mode="normal"))
    agent.load_state = lambda session: state
    rail = ResponsePromptRail()
    rail.init(agent)
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})

    await rail.before_model_call(ctx)

    assert builder.get_section("message_sources_and_authority").render(language).startswith(heading + "\n")
    output = builder.get_section("response_delivery").render(language)
    delivery_rule = (
        "历史中出现旧回复，也可能尚未交付给用户。"
        if language == "cn" else "A prior reply in the conversation may still be undelivered."
    )
    assert delivery_rule in output
    assert not builder.has_section("input")
    assert not builder.has_section("output")
    assert "```json" not in builder.build()

    markdown_hint = "Text you output outside of tool use is displayed to the user as Github-flavored markdown in a terminal."
    assert markdown_hint not in builder.build()
    builder.add_section(PromptSection(name="agent_role", content={language: "Code role"}))
    agent.find_rail_by_name = lambda name: object() if name == "CodeAgentModeRail" else None
    await rail.before_model_call(ctx)
    assert builder.get_section("response_delivery").render(language).count(markdown_hint) == 1

    state.plan_mode.mode = "plan"
    await rail.before_model_call(ctx)

    assert builder.has_section("message_sources_and_authority")
    assert builder.has_section("response_delivery")
    assert not builder.has_section("input")
    assert not builder.has_section("output")


@pytest.mark.asyncio
async def test_response_prompt_rail_omits_send_file_for_xiaoyi(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"channels": {"xiaoyi": {"send_file_allowed": True}}},
    )
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    rail = ResponsePromptRail()
    rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs={"channel": "xiaoyi"},
        session=_FakeSession(),
        extra={},
    )

    await rail.before_model_call(ctx)

    prompt = builder.build()
    assert "send_file_to_user" not in prompt
    assert "当前无法回传附件" in prompt
    assert "生成并投递文件" not in prompt


@pytest.mark.asyncio
async def test_response_prompt_rail_fails_closed_without_config(monkeypatch):
    def unavailable_config():
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        unavailable_config,
    )
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    rail = ResponsePromptRail()
    rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs={"channel": "xiaoyi"},
        session=_FakeSession(),
        extra={},
    )

    await rail.before_model_call(ctx)

    prompt = builder.build()
    assert "send_file_to_user" not in prompt
    assert "当前无法回传附件" in prompt


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_respects_config_snapshot(monkeypatch):
    monkeypatch.setenv("SYMPHONY_EXPERT_DOMAIN_HINTS", "financial forecasting")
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
        config_base={"symphony": {"orchestration": {"enabled": True}}},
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
        config_base={"symphony": {"orchestration": {"enabled": False}}},
    )
    disabled_rail.init(disabled_agent)
    await disabled_rail.before_model_call(disabled_ctx)

    enabled_prompt = enabled_builder.build()
    disabled_prompt = disabled_builder.build()
    assert "## Capability Orchestration Contract" in enabled_prompt
    assert "`symphony_compose_graph`" in enabled_prompt
    assert "Examples of specialist domains include financial forecasting." in enabled_prompt
    assert "## Capability Orchestration Contract" not in disabled_prompt
    assert "`symphony_compose_graph`" not in disabled_prompt
    assert "financial forecasting" not in disabled_prompt


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (None, ""),
        ("   ", ""),
        ("财务预测， 论文解读、software architecture", "财务预测, 论文解读, software architecture"),
        ("研" * 156 + ", 架构, extra", "研" * 156 + ", 架构"),
        ("研" * 157 + ", 架构", "研" * 157),
        ("研" * 161, ""),
    ],
    ids=["unset", "blank", "domain-separators", "exact-limit", "omit-last-domain", "oversized-first-domain"],
)
def test_symphony_prompt_limits_complete_domain_examples(monkeypatch, configured, expected):
    if configured is None:
        monkeypatch.delenv("SYMPHONY_EXPERT_DOMAIN_HINTS", raising=False)
    else:
        monkeypatch.setenv("SYMPHONY_EXPERT_DOMAIN_HINTS", configured)

    prompt = SymphonyOrchestrationRail._build_orchestration_guidance()
    prefix = "Examples of specialist domains include "
    examples = [line.strip() for line in prompt.splitlines() if line.strip().startswith(prefix)]
    assert examples == ([f"{prefix}{expected}."] if expected else [])
    assert "Omit `type` for automatic planning." in prompt
    assert "On success without a `planned_graph`" in prompt


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_injects_when_tool_visible(
    monkeypatch,
):
    monkeypatch.setattr(
        "jiuwenswarm.common.symphony_config.load_symphony_config",
        lambda: SimpleNamespace(orchestration=SimpleNamespace(enabled=True)),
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
    normalized_prompt = " ".join(prompt.split())
    assert "## Capability Orchestration Contract" in prompt
    assert "`symphony_compose_graph`" in prompt
    assert "multiple selected Skills" in normalized_prompt
    assert "an ordered or dependent workflow" in normalized_prompt
    assert "selected exact Skill IDs as `candidate_ids`" in normalized_prompt
    assert "only these candidates can be selected" in normalized_prompt
    assert (
        "Capability discovery alone does not trigger composition."
        in normalized_prompt
    )
    assert "never pass all retrieval results" in normalized_prompt
    assert "Do not call `symphony_compose_graph`" in prompt
    assert "skill_branch_explore" not in prompt
    assert "do not call `skill_tool`" in prompt
    assert "SKILL.md" in prompt
    assert "read its status, nodes, and edges" in prompt
    assert "continue without requesting plan confirmation" in normalized_prompt
    assert (
        "call `symphony_compose_graph` with the original user task and omit `type`"
        in normalized_prompt
    )
    assert "Omit `mode` to use the session configuration for planning." in normalized_prompt
    assert "handle the uncovered work through the normal task flow" in normalized_prompt
    assert "search_skill" not in prompt
    assert "install_skill" not in prompt
    assert "returned\n`content` directly" not in prompt
    assert "Symphony" not in prompt


@pytest.mark.asyncio
async def test_main_agent_symphony_guidance_is_scoped_to_skillpack_attachment():
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    agent.load_state = lambda session: SimpleNamespace(plan_mode=SimpleNamespace(mode="normal"))
    rail = SymphonyOrchestrationRail(
        config_base={"symphony": {"orchestration": {"enabled": True}}}, compact=True,
    )
    rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent, session=_FakeSession(), extra={},
        inputs=ModelCallInputs(tools=[SimpleNamespace(name="symphony_compose_graph")]),
    )

    await rail.before_model_call(ctx)

    (item,) = await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    assert item.section == "skills.skillpack_status"
    assert "symphony_compose_graph" in item.content
    assert not builder.has_section("symphony_orchestration")

    ctx.inputs.tools = []
    await rail.before_model_call(ctx)
    assert not await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")


def test_symphony_orchestration_guidance_has_precise_compose_boundaries():
    prompt = SymphonyOrchestrationRail._build_orchestration_guidance()
    normalized_prompt = " ".join(prompt.split())

    for positive in (
        "explicitly requests combining or orchestrating multiple Skills",
        "task needs multiple selected Skills",
        "ordered or dependent workflow",
        "Omit `type` for automatic planning",
    ):
        assert positive in normalized_prompt

    assert (
        "Do not call `symphony_compose_graph` for single Skill use, inspection, "
        "or question, a simple single-Skill command, pure search, listing, "
        "comparison, or recommendation, or when the user merely mentions a "
        "Skill or 技能."
    ) in normalized_prompt

    assert "Capability discovery alone does not trigger composition." in normalized_prompt
    assert "skill_branch_explore" not in prompt
    assert "only the selected exact capability IDs" in prompt
    assert "do not call `skill_tool`" in prompt
    assert "read any SKILL.md" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "operation", "language", "expected_content"),
    [
        (
            "symphony_compose_graph",
            "plan",
            "cn",
            "技能较多时，技能图谱构建时间可能较长，本次会话内构建已超时。请前往「我的技能」>「技能图谱」，点击「增量构建」并等待构建完成；完成后请重新发送任务。为避免再次超时，本轮不会重复调用图谱构建。",
        ),
        (
            "symphony_refresh_graph",
            "refresh_graph",
            "en",
            "With many skills, building the Skill Graph can take a while",
        ),
    ],
)
async def test_symphony_timeout_is_terminal_manual_build_result(
    tool_name,
    operation,
    language,
    expected_content,
    monkeypatch,
):
    async def blocking_handler(*args, **kwargs):
        del args, kwargs
        await asyncio.Event().wait()

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.symphony_toolkits.load_symphony_config",
        lambda config=None: SimpleNamespace(orchestration=SimpleNamespace(enabled=True)),
    )
    monkeypatch.setattr(
        SymphonyToolkit,
        "_resolve_timeout_s",
        staticmethod(lambda default_s=1800.0: 0.01),
    )
    toolkit = SymphonyToolkit(
        SimpleNamespace(plan=blocking_handler, refresh_graph=blocking_handler)
    )
    raw_timeout_result = (
        await toolkit.plan("compose")
        if tool_name == "symphony_compose_graph"
        else await toolkit.refresh_graph()
    )
    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    rail = SymphonyOrchestrationRail()
    rail.init(agent)
    ctx = _tool_call_ctx(
        tool_name,
        {"query": "compose"},
        result=raw_timeout_result,
    )

    await rail.after_tool_call(ctx)

    result = ctx.inputs.tool_result
    assert result["direct_display"] is True
    assert result["continue_after_display"] is False
    assert result["followup_action"] == "manual_graph_build"
    assert result["content"] == expected_content or expected_content in result["content"]
    assert result["operation"] == operation
    assert result["timeout_s"] == 0.01
    assert ctx.extra["symphony_graph_build_timeout"] is True
    assert ctx.force_finished == [
        {"output": result["content"], "result_type": "answer"}
    ]


@pytest.mark.asyncio
async def test_symphony_graph_preparing_is_terminal_for_current_round():
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    rail = SymphonyOrchestrationRail(
        config_base={"symphony": {"orchestration": {"enabled": True}}},
    )
    rail.init(agent)
    invocation_extra: dict = {}
    tool_ctx = _tool_call_ctx(
        "symphony_compose_graph",
        {"query": "compose"},
        extra=invocation_extra,
        result={
            "success": False,
            "reason": "graph_preparing",
            "retryable": False,
            "build_status": "running",
            "operation": "plan",
        },
    )

    await rail.after_tool_call(tool_ctx)

    result = tool_ctx.inputs.tool_result
    assert result["direct_display"] is True
    assert result["continue_after_display"] is False
    assert result["followup_action"] == "wait_graph_build"
    assert "正在构建" in result["content"]
    assert tool_ctx.force_finished == [
        {"output": result["content"], "result_type": "answer"}
    ]

    model_ctx = AgentCallbackContext(
        agent=agent,
        inputs=ModelCallInputs(
            tools=[
                SimpleNamespace(name="symphony_compose_graph"),
                SimpleNamespace(name="symphony_refresh_graph"),
                SimpleNamespace(name="other_tool"),
            ]
        ),
        session=_FakeSession(),
        extra=invocation_extra,
    )
    await rail.before_model_call(model_ctx)

    assert [rail._model_tool_name(tool) for tool in model_ctx.inputs.tools] == [
        "other_tool"
    ]

    next_model_ctx = AgentCallbackContext(
        agent=agent,
        inputs=ModelCallInputs(
            tools=[
                SimpleNamespace(name="symphony_compose_graph"),
                SimpleNamespace(name="symphony_refresh_graph"),
            ]
        ),
        session=_FakeSession(),
        extra={},
    )
    await rail.before_model_call(next_model_ctx)

    assert [rail._model_tool_name(tool) for tool in next_model_ctx.inputs.tools] == [
        "symphony_compose_graph",
        "symphony_refresh_graph",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "operation", "timeout_s"),
    [
        ("symphony_compose_graph", "plan", 3600.0),
        ("symphony_refresh_graph", "refresh_graph", 3600.0),
    ],
)
async def test_symphony_outer_timeout_forces_manual_build(
    tool_name,
    operation,
    timeout_s,
):
    rail = SymphonyOrchestrationRail()
    ctx = _tool_call_ctx(tool_name, {})
    timeout = TimeoutError("hard timeout")
    ctx.exception = AbilityExecutionError(
        status=StatusCode.AGENT_TOOL_EXECUTION_ERROR,
        msg=f"Tool '{tool_name}' timed out after {timeout_s}s",
        cause=timeout,
        tool_message=ToolMessage(
            content=f"Tool '{tool_name}' timed out after {timeout_s}s",
            tool_call_id="timeout-call",
        ),
    )

    await rail.on_tool_exception(ctx)

    result = ctx.inputs.tool_result
    assert result["operation"] == operation
    assert result["timeout_s"] == timeout_s
    assert result["followup_action"] == "manual_graph_build"
    assert result["continue_after_display"] is False
    assert ctx.force_finished
    assert isinstance(ctx.exception, AbilityExecutionError)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exception",
    [
        TimeoutError("raw timeout"),
        AbilityExecutionError(
            status=StatusCode.AGENT_TOOL_EXECUTION_ERROR,
            msg="Tool execution error: current failure",
            cause=RuntimeError("wrapper"),
            tool_message=ToolMessage(
                content="Tool 'symphony_compose_graph' timed out after 3600.0s",
                tool_call_id="timeout-call",
            ),
        ),
        AbilityExecutionError(
            status=StatusCode.AGENT_TOOL_EXECUTION_ERROR,
            msg="wrong tool timeout",
            cause=TimeoutError("hard timeout"),
            tool_message=ToolMessage(
                content="Tool 'symphony_refresh_graph' timed out after 3600.0s",
                tool_call_id="timeout-call",
            ),
        ),
    ],
)
async def test_symphony_outer_timeout_rejects_non_ability_manager_shapes(exception):
    if isinstance(exception, AbilityExecutionError) and isinstance(
        exception.__cause__, RuntimeError
    ):
        exception.__cause__.__cause__ = TimeoutError("nested timeout")
    rail = SymphonyOrchestrationRail()
    ctx = _tool_call_ctx("symphony_compose_graph", {})
    ctx.exception = exception

    await rail.on_tool_exception(ctx)

    assert ctx.inputs.tool_result["success"] is True
    assert ctx.force_finished == []


@pytest.mark.asyncio
async def test_symphony_timeout_removes_graph_tools_and_orchestration_prompt():
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    rail = SymphonyOrchestrationRail(
        config_base={"symphony": {"orchestration": {"enabled": True}}},
    )
    rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=ModelCallInputs(
            tools=[
                {"function": {"name": "symphony_compose_graph"}},
                SimpleNamespace(name="symphony_refresh_graph"),
                SimpleNamespace(name="other_tool"),
            ]
        ),
        session=_FakeSession(),
        extra={},
    )

    timed_out_tool_ctx = _tool_call_ctx(
        "symphony_compose_graph",
        {"query": "compose"},
        extra=ctx.extra,
        result={"success": False, "reason": "graph_build_timeout"},
    )
    await rail.after_tool_call(timed_out_tool_ctx)

    await rail.before_model_call(ctx)

    assert [rail._model_tool_name(tool) for tool in ctx.inputs.tools] == ["other_tool"]
    assert "## Capability Orchestration Contract" not in builder.build()

    next_invoke_ctx = AgentCallbackContext(
        agent=agent,
        inputs=ModelCallInputs(
            tools=[
                SimpleNamespace(name="symphony_compose_graph"),
                SimpleNamespace(name="symphony_refresh_graph"),
            ]
        ),
        session=_FakeSession(),
        extra={},
    )
    await rail.before_model_call(next_invoke_ctx)

    assert [rail._model_tool_name(tool) for tool in next_invoke_ctx.inputs.tools] == [
        "symphony_compose_graph",
        "symphony_refresh_graph",
    ]
    assert "## Capability Orchestration Contract" in builder.build()


@pytest.mark.asyncio
async def test_symphony_non_timeout_failure_does_not_force_finish():
    rail = SymphonyOrchestrationRail()
    ctx = _tool_call_ctx("symphony_compose_graph", {})
    ctx.exception = AbilityExecutionError(
        status=StatusCode.AGENT_TOOL_EXECUTION_ERROR,
        msg="service unavailable",
    )

    await rail.on_tool_exception(ctx)

    assert ctx.inputs.tool_result["success"] is True
    assert ctx.force_finished == []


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
        {"query": "build a financial model", "type": "skill"},
        extra=invocation_extra,
    )
    await rail.before_tool_call(compose_ctx)

    expected = ["creating-financial-models", "xlsx"]
    assert compose_ctx.inputs.tool_args["candidate_ids"] == expected
    assert compose_ctx.inputs.tool_call.arguments["candidate_ids"] == expected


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
        {"query": "task", "type": "skill", "candidate_skill_ids": ["explicit-skill"]},
        extra=invocation_extra,
    )

    await rail.before_tool_call(compose_ctx)

    assert compose_ctx.inputs.tool_args["candidate_skill_ids"] == [
        "explicit-skill"
    ]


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
        {"query": "new task", "type": "skill"},
        extra={},
    )

    await rail.before_tool_call(compose_ctx)

    assert "candidate_ids" not in compose_ctx.inputs.tool_args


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
        {"query": "task", "type": "skill"},
        extra=invocation_extra,
    )

    await rail.before_tool_call(compose_ctx)

    assert "candidate_ids" not in compose_ctx.inputs.tool_args


@pytest.mark.asyncio
async def test_symphony_orchestration_rail_clears_when_unavailable(
    monkeypatch,
):
    monkeypatch.setattr(
        "jiuwenswarm.common.symphony_config.load_symphony_config",
        lambda: SimpleNamespace(orchestration=SimpleNamespace(enabled=True)),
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
        "jiuwenswarm.common.symphony_config.load_symphony_config",
        lambda: SimpleNamespace(orchestration=SimpleNamespace(enabled=False)),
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

    assert "## Capability Orchestration Contract" not in builder.build()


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

    tool_names = ("symphony_read_graph", "symphony_refresh_graph", "symphony_compose_graph")
    tools = [SimpleNamespace(card=SimpleNamespace(id=name, name=name)) for name in tool_names]

    class FakeSymphonyToolkit:
        def get_tools(self, config_base=None):
            seen_configs.append(config_base)
            return [SimpleNamespace(card=SimpleNamespace(id=tool.card.id, name=tool.card.name)) for tool in tools]

    monkeypatch.setattr(interface_module.Runner, "resource_mgr", fake_resource)
    monkeypatch.setattr(interface_module, "SymphonyToolkit", FakeSymphonyToolkit)

    adapter._sync_symphony_tools_for_runtime({"symphony": {"orchestration": {"enabled": True}}})

    assert seen_configs == [{"symphony": {"orchestration": {"enabled": True}}}]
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
    registered_tools = list(adapter._symphony_tools)

    # Re-applying the same enabled snapshot is idempotent. Code cold start and
    # reload both use this path, so neither cards nor registrations may grow.
    adapter._sync_symphony_tools_for_runtime({"symphony": {"orchestration": {"enabled": True}}})

    assert seen_configs == [{"symphony": {"orchestration": {"enabled": True}}}] * 2
    assert all(current is previous for current, previous in zip(adapter._symphony_tools, registered_tools))
    assert len(adapter._tool_cards) == 3
    assert fake_resource.added == [
        "symphony_read_graph",
        "symphony_refresh_graph",
        "symphony_compose_graph",
    ]
    assert fake_instance.ability_manager.added == fake_resource.added

    adapter._sync_symphony_tools_for_runtime({"symphony": {"orchestration": {"enabled": False}}})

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


def test_host_deadline_preserves_other_run_context_without_mutating_input():
    inputs = {"query": "test", "run": {"context": {"extra": {"existing": "kept"}}}}
    request = SimpleNamespace(metadata={"execution_deadline_at": 123456.0})
    updated = JiuWenSwarmDeepAdapter._with_execution_deadline(inputs, request)
    assert updated["run"]["context"]["extra"] == {"existing": "kept", "execution_deadline_at": 123456.0}
    assert inputs["run"]["context"]["extra"] == {"existing": "kept"}
    ordinary = SimpleNamespace(metadata={})
    assert JiuWenSwarmDeepAdapter._with_execution_deadline(inputs, ordinary) is inputs


@pytest.mark.asyncio
async def test_symphony_tool_model_is_isolated_from_interleaved_adapter_requests(
    monkeypatch,
):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.symphony_toolkits.load_symphony_config",
        lambda config=None: SimpleNamespace(orchestration=SimpleNamespace(enabled=True)),
    )
    adapter = object.__new__(JiuWenSwarmDeepAdapter)

    def runtime_model(name: str, api_key: str):
        return SimpleNamespace(
            model_client_config={
                "api_base": "https://selected.example/v1",
                "api_key": api_key,
                "client_provider": "OpenAI",
                "model_name": name,
            },
            model_config={"model": name},
        )

    model_a = runtime_model("model-a", "key-a")
    model_b = runtime_model("model-b", "key-b")
    inputs_a = adapter._with_symphony_request_model({"query": "a"}, model_a)
    inputs_b = adapter._with_symphony_request_model({"query": "b"}, model_b)

    # Only opaque references cross the interaction queue; credentials stay in
    # the process-local registry.
    assert "key-a" not in repr(inputs_a)
    assert "key-b" not in repr(inputs_b)

    seen: dict[str, str] = {}

    async def plan(query, *, llm_config, **kwargs):
        del kwargs
        seen[query] = llm_config.model
        return {
            "success": True,
            "planned_graph": {
                "graph": {
                    "metadata": {"status": "no_plan"},
                    "nodes": {},
                    "edges": [],
                }
            },
        }

    toolkit = SymphonyToolkit(SimpleNamespace(plan=plan))
    rail = SymphonyOrchestrationRail()
    a_bound = asyncio.Event()
    b_bound = asyncio.Event()

    def tool_context(inputs):
        reference = inputs["run"]["context"]["extra"][
            SYMPHONY_LLM_CONFIG_REF_KEY
        ]
        return AgentCallbackContext(
            agent=SimpleNamespace(),
            inputs=ToolCallInputs(
                tool_call=SimpleNamespace(
                    id=f"call-{reference[:8]}",
                    name="symphony_compose_graph",
                    arguments={},
                ),
                tool_name="symphony_compose_graph",
                tool_args={},
            ),
            extra={"run_context": SimpleNamespace(extra={
                SYMPHONY_LLM_CONFIG_REF_KEY: reference,
            })},
        )

    async def invoke_a():
        ctx = tool_context(inputs_a)
        await rail.before_tool_call(ctx)
        a_bound.set()
        await b_bound.wait()
        adapter._active_request_model = model_b
        try:
            return await toolkit.plan("a")
        finally:
            await rail.after_tool_call(ctx)

    async def invoke_b():
        await a_bound.wait()
        ctx = tool_context(inputs_b)
        await rail.before_tool_call(ctx)
        b_bound.set()
        try:
            return await toolkit.plan("b")
        finally:
            await rail.after_tool_call(ctx)

    results = await asyncio.gather(invoke_a(), invoke_b())

    assert all(result["success"] is True for result in results)
    assert seen == {"a": "model-a", "b": "model-b"}


@pytest.mark.asyncio
async def test_runtime_environment_section_participates_in_priority_order():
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
        "# 运行环境",
    ]
    positions = [prompt.index(marker) for marker in ordered_markers]
    assert positions == sorted(positions)
    assert builder.has_section("shell_and_encoding")
    assert not builder.has_section("time")
    assert not builder.has_section("runtime.model_answer_policy")
    assert not builder.has_section("language_output")
    assert not builder.has_section("runtime")
    assert "# 运行时状态" not in prompt


@pytest.mark.parametrize("language", ["cn", "en"])
def test_runtime_prompt_leaves_extension_package_query_to_the_builtin_skill(language):
    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(language=language, channel="web")

    runtime_rail.init(agent)

    assert not builder.has_section("extension_package_management")
    assert "jiuwenswarm extension query --json" not in builder.build()


@pytest.mark.asyncio
async def test_runtime_dynamic_sections_go_to_prompt_attachment_when_manager_available(tmp_path, monkeypatch):
    monkeypatch.setattr(swarm_paths, "get_config_dir", lambda: tmp_path)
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
    assert "# Runtime Environment" in prompt
    assert "# Runtime State" not in prompt
    assert "# Time Description" not in prompt
    assert "# Language" not in prompt
    assert "# Model Name Answer Policy" not in prompt
    assert "# Browser Tool Policy" not in prompt
    assert "## Browser Agent Routing Rules" not in prompt
    assert "browser_preflight_submit" not in prompt
    assert "hotel_option_select" not in prompt
    assert "gmail_email_select" not in prompt
    assert "social_post_draft_select" not in prompt
    assert "Mandatory Web A2UI account-action gate" not in prompt
    assert 'subagent_type` set to `"browser_agent"`' not in prompt
    assert "## Platform and Shell" not in prompt
    assert "## Time-sensitive Queries" not in prompt
    assert "## Current Channel" not in prompt

    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    assert [item.id for item in items] == [
        "session.sess1.runtime.paths",
        "session.sess1.runtime.current_media",
        "session.sess1.runtime.setting",
    ]
    rendered = agent.prompt_attachment_manager.render(items)
    assert "No current screen/camera image attached; say you cannot see it." in rendered
    assert "model-x" in rendered
    assert "Current channel: web" in rendered
    assert "Always respond in English" not in prompt
    assert "# Browser Tool Policy" not in prompt
    assert "## Browser Agent Routing Rules" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "timestamp_label"),
    [("en", "Current request time: "), ("cn", "当前请求时间：")],
)
@pytest.mark.parametrize("grouped", [False, True])
async def test_runtime_setting_attachment_carries_current_external_user_timestamp(
    language,
    timestamp_label,
    grouped,
    tmp_path,
    monkeypatch,
):
    import json

    from openjiuwen.core.foundation.llm.schema.message import UserMessage

    from jiuwenswarm.server.runtime.a2ui import integration as a2ui_integration
    from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn

    monkeypatch.setattr(swarm_paths, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        a2ui_integration,
        "_get_runtime_a2ui_config",
        lambda: SimpleNamespace(enabled=False),
    )
    turn = UserTurn(
        text="What time is it?",
        channel="web",
        language=language,
        files={},
        origin_kind="external_user_authored",
    )
    query = turn.render()
    envelope = json.loads(query[query.index("{"):])
    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    agent.prompt_attachment_manager.group_after_user_message = grouped
    runtime_rail = RuntimePromptRail(language=language, channel="web")
    runtime_rail.init(agent)
    context = SimpleNamespace(get_messages=lambda with_history=False: [UserMessage(content=query)])
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        context=context,
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    runtime = await _runtime_attachment_content(agent, "runtime.setting")
    assert f"{timestamp_label}{envelope['timestamp']}" in runtime

    sections = {
        item.section: item.content
        for item in await agent.prompt_attachment_manager.collect_for_session("sess1")
    }
    platform = "Platform:" if language == "en" else "当前平台:"
    if grouped:
        assert platform in sections["runtime.environment"]
        assert timestamp_label not in sections["runtime.environment"]
        assert platform not in runtime
    else:
        assert "runtime.environment" not in sections
        assert platform in runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "cn"])
async def test_user_origin_attachment_reuses_equal_metadata_and_updates_after_query(language):
    from openjiuwen.core.context_engine import ContextEngine
    from openjiuwen.core.context_engine.schema.config import ContextEngineConfig
    from openjiuwen.core.foundation.llm.schema.message import UserMessage

    from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn

    turn = UserTurn(
        text="first question", channel="web", language=language, files={},
        origin_kind="external_user_authored",
    )
    agent = _FakeAgent(SystemPromptBuilder(language=language))
    agent.context_engine = ContextEngine(ContextEngineConfig(enable_openrouter_model_context_window_tokens=False))
    manager = agent.prompt_attachment_manager
    manager.group_after_user_message = True
    context = await agent.context_engine.create_context("sess1")
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), context=context, extra={})
    rail = RuntimePromptRail(language=language, channel="web")
    rail.init(agent)
    rail._refresh_dynamic_attachments = AsyncMock(return_value={})

    async def send(rendered):
        await context.add_messages(UserMessage(content=rendered))
        await rail.before_model_call(ctx)
        return await manager.sync_to_context(context, "sess1")

    initial = await send(turn.render())
    assert initial is not None
    assert ("# User Request Origin" if language == "en" else "# 用户请求来源") in initial.content
    assert "type: user input" in initial.content
    assert "origin_kind: external_user_authored" in initial.content
    window = await context.get_context_window(run_processors=False)
    question, attachment = window.context_messages
    assert question.content == "first question"
    assert "origin_kind: external_user_authored" in attachment.content
    assert context.get_messages()[0].content != question.content

    assert await send(turn.with_text("second question").render()) is None
    window = await context.get_context_window(run_processors=False)
    assert window.context_messages[-1].content == "second question"

    automated = UserTurn(text="cron task", channel="cron", language=language, files={}).render()
    delta = await send(automated)
    assert delta is not None
    assert "`runtime.user_origin`" in delta.content
    window = await context.get_context_window(run_processors=False)
    assert window.context_messages[-2].content == automated
    assert window.context_messages[0].content == question.content

    added = await send(turn.with_text("third question").render())
    assert added is not None and "origin_kind: external_user_authored" in added.content
    window = await context.get_context_window(run_processors=False)
    assert window.context_messages[-2].content == "third question"


@pytest.mark.parametrize(
    ("language", "heading", "required", "forbidden"),
    [
        (
            "en",
            "# A4P Intent Authorization",
            (
                'call `request_a4p_intent_authorization`',
                'Read-only operations also require this preparation',
                'Only tools outside this list may be',
                'Submit only listed tools to A4P',
                'call unlisted tools such as `cron_create_job` and `cron_toggle_job` directly under normal permission checks',
                '`ask` still requires approval',
                'A4P_ACTION_SCOPE_UNSUPPORTED means the tool is outside A4P and no approval decision was made',
                'Never bypass rejection, failure or scope mismatch for a listed tool via ordinary approval',
                'Submit multiple actions together',
                'Ordinary parameters need not be known',
                'complete exact commands',
                'must not absorb whitespace, Shell operators, redirections, or extra arguments',
                'a filename glob under a fixed directory',
                'The current directory is `runtime.paths.cwd`',
                'submit list_files and read_file together',
                'without expanding to parents or siblings',
                '`/dir/*`, one level',
                'In ordinary sessions use `/dir/**` only on request',
                'For existing jobs across sessions, find the ID via `cron_list_jobs`',
                'then call `cron_get_job(job_id)`',
                'build the write_file/edit_file scope from `runtime.paths.projectless_tasks_root`',
                '`/projects/**/1.txt`',
                '`mode`',
                '`project_id`',
                'Never infer it from this session',
                'read_file/write_file/edit_file (files at every level',
                '`/dir/**/*.md`',
                'a fixed absolute base below the filesystem root',
                'Reuse approved scopes directly with concrete values',
                'never a bare *',
                'Use dedicated file tools for writes',
                'Choose a feasible plan once and proceed',
                'revise only for new facts',
                'execute with resolved values, never placeholders',
                'Do not broaden scopes or guess missing information',
                'Reuse approved scopes',
                'Cron authorization cannot be staged',
                'every planned action is permitted',
                'put execution/preparation in the future plan',
                'actions from the same plan',
                'system-designated default creation tool',
                'create disabled',
                'complete future scope using the returned cronJobId',
                'enable after ok=true',
                'Keep the job disabled',
                'partial approval, insufficient scope or any unlisted future `ask` call',
                'or rely on interactive approval during execution',
                'Do not repeat rejected or failed requests unchanged',
                'Execute only permittedActions',
                'unapprovedActions still lack approval',
                'actual calls still recheck permissions',
            ),
            (
                "submit just `1.txt`",
                "workspace.tasks_root",
                "workspace.project_root",
                "determine and freeze the most direct future call list",
                "use only one clearly defined read-only source for the same dynamic value",
                "Never guess or use placeholders",
                "ad hoc protected operation may use normal permission approval",
                "estimate the total calls",
                "maxExecutions",
                "uptime",
                "df -h",
                "mkdir -p",
                "系统巡检报告",
            ),
        ),
        (
            "cn",
            "# A4P 意图授权",
            (
                '必须先调用 `request_a4p_intent_authorization`',
                '只读操作也必须先提交',
                '只有列表外的工具',
                '仅向 A4P 提交列表内工具',
                '交互会话中直接调用列表外工具（如 `cron_create_job`、`cron_toggle_job`）',
                '遵守宿主普通权限护栏，`ask` 仍需审批',
                'A4P_ACTION_SCOPE_UNSUPPORTED 表示工具超出支持范围，尚未作出审批决定',
                '列表内工具授权被拒绝、失败或范围不匹配时，不得改走普通审批绕过限制',
                '合并提交多个 actions',
                '无需提前确定普通参数',
                '默认授权完整精确命令',
                '不得覆盖空白、Shell 运算符、重定向或额外参数',
                '固定目录下的文件名 glob',
                '当前目录以 `runtime.paths.cwd` 为准',
                '合并申请 list_files 和 read_file',
                '不自行扩大到父目录或兄弟目录',
                '`/dir/*` 仅限同层',
                '仅当用户要求包含子目录时申请 `/dir/**`',
                '若不知 ID，先用 `cron_list_jobs` 定位',
                '即使在新会话中，也用 `cron_get_job(job_id)` 查询目标任务',
                '按 `runtime.paths.projectless_tasks_root` 构造 write_file/edit_file 范围',
                '`/projects/**/1.txt`',
                '`mode`',
                '`project_id`',
                '不从当前会话推测',
                'list_files 覆盖该目录及所有子目录',
                'read_file/write_file/edit_file 覆盖各层文件',
                '`/dir/**/*.md`',
                '文件系统根目录之下的固定绝对路径',
                '复用已批准范围，直接用具体参数执行',
                '不得使用裸 *',
                '使用专用文件工具写入',
                '选定可行计划后执行',
                '仅因新事实、需求变化或实际错误调整',
                '动态参数用有界范围表达',
                '实际执行使用真实值而非占位符',
                '不扩大范围或猜测缺失信息',
                '复用已批准范围',
                'Cron 不能分阶段授权',
                '部分批准或范围不足时保持禁用',
                '未来执行需要列表外的 `ask` 工具时也保持禁用',
                '不能分阶段授权或依赖执行时交互审批',
                '准备和执行放入未来计划',
                '同一计划生成 description 和 actions',
                '使用系统指定的默认创建工具',
                'create disabled',
                'cronJobId 一次性授权完整未来范围',
                'ok=true 且计划内全部操作获准后 enable',
                '拒绝或失败后不要原样重复请求',
                '只能执行 permittedActions 中的操作',
                'unapprovedActions 仍缺授权',
                '实际调用仍重新校验权限',
            ),
            (
                "只提交 `1.txt`",
                "workspace.tasks_root",
                "workspace.project_root",
                "确定并冻结一份最直接的未来调用清单",
                "同一动态值只使用一个明确的只读来源",
                "不得猜测或使用占位符",
                "临时、非工作流型的受保护操作可使用普通权限审批",
                "调用工具前先估计",
                "maxExecutions",
                "uptime",
                "df -h",
                "mkdir -p",
                "系统巡检报告",
            ),
        ),
    ],
)
@pytest.mark.asyncio
async def test_a4p_guidance_is_a_runtime_attachment_not_cached_system_prompt(
    monkeypatch,
    language,
    heading,
    required,
    forbidden,
):
    from jiuwenswarm.agents.harness.common.tools.a4p_tools import get_a4p_supported_action_names

    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"a4p": {"enabled": True}},
    )
    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    rail = RuntimePromptRail(language=language, channel="web")
    rail.init(agent)
    rail.set_a4p_authorizer_available(True)
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})

    await rail._sync_a4p_intent_authorization_attachment(ctx)

    assert "A4P Intent Authorization" not in builder.build()
    rendered = agent.prompt_attachment_manager.render(
        await agent.prompt_attachment_manager.collect_for_session("sess1")
    )
    assert heading in rendered
    scope_line = next(line for line in rendered.splitlines() if "`request_a4p_intent_authorization`" in line)
    listed = re.findall(r"`(\w+)`", scope_line.split("`request_a4p_intent_authorization`", 1)[0])
    assert tuple(listed) == get_a4p_supported_action_names()
    assert {"cron_create_job", "cron_toggle_job"}.isdisjoint(listed)
    for text in required:
        assert text in rendered
    for text in forbidden:
        assert text not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("permissions", [
    None,
    "cron",
    {"enabled": True, "mode": "auto"},
    {"enabled": False, "mode": "manual"},
])
async def test_a4p_guidance_is_cleared_without_interactive_authorizer(monkeypatch, permissions):
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"a4p": {"enabled": True}},
    )
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    rail = RuntimePromptRail(language="en", channel="web")
    rail.init(agent)
    rail.set_a4p_authorizer_available(True)
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})
    await rail._sync_a4p_intent_authorization_attachment(ctx)

    if permissions == "cron":
        rail.set_request_metadata({"cron": {"job_id": "job-1"}})
    elif permissions is None:
        rail.set_a4p_authorizer_available(False)
    else:
        monkeypatch.setattr(
            "jiuwenswarm.common.config.get_config",
            lambda: {"a4p": {"enabled": True}, "permissions": permissions},
        )
    await rail._sync_a4p_intent_authorization_attachment(ctx)

    rendered = agent.prompt_attachment_manager.render(
        await agent.prompt_attachment_manager.collect_for_session("sess1")
    )
    assert "A4P Intent Authorization" not in rendered
    if permissions == "cron":
        rail.set_request_metadata({})
        await rail._sync_a4p_intent_authorization_attachment(ctx)
        restored = agent.prompt_attachment_manager.render(
            await agent.prompt_attachment_manager.collect_for_session("sess1")
        )
        assert "A4P Intent Authorization" in restored


@pytest.mark.asyncio
async def test_team_member_rail_injects_a4p_from_session_bind(monkeypatch):
    """Team member rails never receive adapter-published A4P flags."""
    session_id = "sess1"
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"a4p": {"enabled": False}},
    )
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    rail = RuntimePromptRail(language="en", channel="web")
    rail.init(agent)
    rail.set_session_id(session_id)
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})

    AUTHORIZATION_EXECUTION_CONTEXTS.clear()
    unbind_session_a4p_config(session_id)
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(
        AuthorizationExecutionContext(
            request_id="request-team",
            session_id=session_id,
            channel_id="web",
            agent_id="main_agent",
            metadata={},
            authorizer_route=AuthorizerRoute(
                session_id=session_id,
                app_id="default",
                agent_ref_mode="team",
                agent_ref_id="default",
            ),
        )
    )
    try:
        bind_session_a4p_config(
            session_id,
            {"enabled": True},
            permissions={"enabled": True, "mode": "manual"},
        )
        await rail._sync_a4p_intent_authorization_attachment(ctx)
        rendered = agent.prompt_attachment_manager.render(
            await agent.prompt_attachment_manager.collect_for_session(session_id)
        )
        assert "A4P Intent Authorization" in rendered

        rail.set_a4p_authorizer_available(False)
        await rail._sync_a4p_intent_authorization_attachment(ctx)
        cleared = agent.prompt_attachment_manager.render(
            await agent.prompt_attachment_manager.collect_for_session(session_id)
        )
        assert "A4P Intent Authorization" not in cleared

        # A later leader turn can republish the authorizer; a teammate rail
        # stays False and must not inject the leader-only A4P tool prompt.
        rail.set_a4p_authorizer_available(True)
        await rail._sync_a4p_intent_authorization_attachment(ctx)
        restored = agent.prompt_attachment_manager.render(
            await agent.prompt_attachment_manager.collect_for_session(session_id)
        )
        assert "A4P Intent Authorization" in restored
    finally:
        unbind_session_a4p_config(session_id)
        AUTHORIZATION_EXECUTION_CONTEXTS.clear()


@pytest.mark.asyncio
async def test_a4p_web_update_refreshes_existing_code_adapter(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.a4p import rpc, runtime
    from jiuwenswarm.common import config
    from jiuwenswarm.common.schema.agent import AgentRequest, ReqMethod
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter

    path = tmp_path / "config.yaml"
    path.write_text("a4p: {enabled: false}\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    monkeypatch.setattr(config, "get_config_file", lambda: path)
    monkeypatch.setattr(rpc, "is_enterprise", lambda: False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    monkeypatch.setattr(runtime, "_runtime", None)
    adapter = object.__new__(JiuwenSwarmCodeAdapter)
    adapter._config_base_cache = config.get_config()

    for enabled in (True, False):
        response = await rpc.dispatch_a4p_request(
            AgentRequest(
                request_id="settings",
                channel_id="web",
                req_method=ReqMethod.A4P_CONFIG_UPDATE,
                params={"enabled": enabled},
            )
        )
        assert response.ok, response.payload
        assert response.payload == {"enabled": enabled}
        assert adapter._a4p_runtime_config()["a4p"]["enabled"] is enabled


def test_a4p_runtime_config_keeps_enterprise_switch(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(interface_module, "get_config", lambda: {"a4p": {"enabled": False}})
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._config_base_cache = {"a4p": {"enabled": True}}
    assert adapter._a4p_runtime_config()["a4p"]["enabled"] is True


@pytest.mark.parametrize("channel,permissions", [
    ("tui", {}),
    ("web", "cron"),
    ("web", {"enabled": True, "mode": "auto"}),
    ("web", {"enabled": False, "mode": "manual"}),
])
@pytest.mark.parametrize("adapter_kind", ["deep", "code"])
def test_deep_adapter_exposes_a4p_tool_only_for_interactive_web(monkeypatch, channel, permissions, adapter_kind):
    fake_resource = _FakeResourceManager()
    fake_instance = _FakeRuntimeInstance()
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter

    adapter_type = JiuwenSwarmCodeAdapter if adapter_kind == "code" else JiuWenSwarmDeepAdapter
    adapter = object.__new__(adapter_type)
    adapter._instance = fake_instance
    adapter._tool_cards = []
    adapter._a4p_tools = []
    adapter._a4p_tools_registered = False
    adapter._is_session_scoped_adapter = True
    adapter._parent_session_id = "session-1"
    monkeypatch.setattr(interface_module.Runner, "resource_mgr", fake_resource)
    AUTHORIZATION_EXECUTION_CONTEXTS.clear()
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(
        AuthorizationExecutionContext(
            request_id="request-1",
            session_id="session-1",
            channel_id="web",
            agent_id="main_agent",
            metadata={},
            authorizer_route=AuthorizerRoute(
                session_id="session-1",
                app_id="default",
                agent_ref_mode="agent",
                agent_ref_id="default",
            ),
        )
    )
    try:
        from jiuwenswarm.agents.harness.common.a4p.runtime import is_a4p_preauthorization_active

        monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
        adapter._config_base_cache = {"a4p": {"enabled": True}, "permissions": {"enabled": True}}
        live = {"permissions": {"enabled": False}}
        monkeypatch.setattr(interface_module, "get_config", lambda: live)
        for enabled in (True, False, True):
            live["a4p"] = {"enabled": enabled}
            config = adapter._a4p_runtime_config()
            adapter._sync_a4p_tools_for_runtime(config, "web", "session-1")
            assert is_a4p_preauthorization_active(config) is enabled
            assert is_a4p_preauthorization_active(session_id="session-1") is enabled
            assert adapter._a4p_tools_registered is enabled
            assert bool(adapter._tool_cards) is enabled
            assert adapter._config_base_cache["a4p"]["enabled"] is True
        assert adapter._a4p_tools_registered is True
        assert [card.name for card in adapter._tool_cards] == [
            "request_a4p_intent_authorization"
        ]

        if permissions == "cron":
            AUTHORIZATION_EXECUTION_CONTEXTS.get("session-1").metadata["cron"] = {"job_id": "job-1"}
            permissions = {}
        adapter._sync_a4p_tools_for_runtime(
            {"a4p": {"enabled": True}, "permissions": permissions},
            channel,
            "session-1",
        )
        assert adapter._a4p_tools == []
        assert adapter._a4p_tools_registered is False
        assert adapter._tool_cards == []
        context = AUTHORIZATION_EXECUTION_CONTEXTS.get("session-1")
        if context.metadata.get("cron"):
            context.metadata.clear()
            adapter._sync_a4p_tools_for_runtime(
                {"a4p": {"enabled": True}}, "web", "session-1",
            )
            assert adapter._a4p_tools_registered
            assert [card.name for card in adapter._tool_cards] == ["request_a4p_intent_authorization"]
    finally:
        unbind_session_a4p_config("session-1")
        AUTHORIZATION_EXECUTION_CONTEXTS.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["__cron__", "web"])
@pytest.mark.parametrize(
    ("language", "heading", "path_guidance"),
    [
        ("en", "A4P Cron Authorization Scope", "Use concrete paths"),
        ("cn", "A4P 定时任务授权范围", "使用已批准模式内的具体路径"),
    ],
)
async def test_cron_a4p_scope_is_injected_as_runtime_attachment(
    monkeypatch, channel, language, heading, path_guidance,
):
    class _Runtime:
        @staticmethod
        async def cron_intent_authorization_summary(job_id):
            assert job_id == "job-1"
            return {
                "cronJobId": job_id,
                "actions": [
                    {
                        "name": "write_file",
                        "params": {"file_path": "/workspace/reports/*.md"},
                    },
                    {
                        "name": "edit_file",
                        "params": {"file_path": "/workspace/reports/**/*.md"},
                    },
                ],
                "expireAt": "2099-01-01T00:00:00Z",
            }

    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"a4p": {"enabled": True}},
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.a4p.runtime.get_a4p_runtime",
        lambda: _Runtime(),
    )
    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    rail = RuntimePromptRail(language=language, channel=channel)
    rail.init(agent)
    rail.set_runtime_paths(
        cwd="/workspace/reports/chat-30/work",
        task_outputs_dir="/workspace/reports/chat-30/outputs",
    )
    rail.set_request_metadata({"cron": {"job_id": "job-1"}})
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})

    await rail._sync_a4p_cron_authorization_scope_attachment(ctx)

    assert heading not in builder.build()
    rendered = agent.prompt_attachment_manager.render(
        await agent.prompt_attachment_manager.collect_for_session("sess1")
    )
    assert f"# {heading}" in rendered
    assert '"name": "write_file"' in rendered
    assert "/workspace/reports/*.md" in rendered
    assert '"name": "edit_file"' in rendered
    assert "/workspace/reports/**/*.md" in rendered
    assert path_guidance in rendered
    assert "/workspace/reports/chat-30/work" in rendered
    assert "/workspace/reports/chat-30/outputs" in rendered
    assert ("concrete absolute path for this run" if language == "en" else "本次运行的具体绝对路径") in rendered
    assert ("approved relative paths unchanged" if language == "en" else "相对路径精确授权的文件沿用原路径") in rendered


@pytest.mark.asyncio
async def test_child_runtime_rail_keeps_its_own_model_after_a_parent_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(swarm_paths, "get_config_dir", lambda: tmp_path)
    parent = _FakeAgent(SystemPromptBuilder(language="en"))
    child = _FakeAgent(SystemPromptBuilder(language="en"))
    parent_rail = RuntimePromptRail(language="en", channel="web")
    parent_rail.init(parent)
    parent_rail.set_model_name("model-a")

    child_rail = parent_rail.fork_for_agent()
    assert child_rail is not parent_rail
    child_rail.init(child)
    assert child_rail.attachment_manager is child.prompt_attachment_manager
    assert parent_rail.attachment_manager is parent.prompt_attachment_manager

    child_ctx = AgentCallbackContext(agent=child, inputs=None, session=_FakeSession(), extra={})
    await child_rail.before_model_call(child_ctx)

    parent_rail.set_model_name("model-b")
    parent_ctx = AgentCallbackContext(agent=parent, inputs=None, session=_FakeSession(), extra={})
    await parent_rail.before_model_call(parent_ctx)

    parent_items = await parent.prompt_attachment_manager.collect_for_session("sess1")
    child_items = await child.prompt_attachment_manager.collect_for_session("sess1")
    assert "Current model: model-b" in parent.prompt_attachment_manager.render(parent_items)
    assert "Current model: model-a" in child.prompt_attachment_manager.render(child_items)

    child_rail.set_model_name("model-c")
    await child_rail.before_model_call(child_ctx)
    await parent_rail.before_model_call(parent_ctx)
    parent_items = await parent.prompt_attachment_manager.collect_for_session("sess1")
    child_items = await child.prompt_attachment_manager.collect_for_session("sess1")
    assert "Current model: model-b" in parent.prompt_attachment_manager.render(parent_items)
    assert "Current model: model-c" in child.prompt_attachment_manager.render(child_items)


@pytest.mark.asyncio
async def test_runtime_attachment_request_mode_wins_over_localized_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(swarm_paths, "get_config_dir", lambda: tmp_path)
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(language="cn", channel="web")
    runtime_rail.init(agent)
    runtime_rail.set_mode("agent")
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    # The first refresh falls back to the request-bound canonical mode while
    # the asynchronous diagnostic snapshot does not exist yet.
    await runtime_rail.before_invoke(ctx)
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    first_rendered = agent.prompt_attachment_manager.render(items)
    assert "当前模式：agent" in first_rendered

    # Once the snapshot appears, its localized representation must not create
    # a false attachment update for the same effective mode.
    runtime_state = tmp_path / "runtime_state" / "default.yaml"
    runtime_state.parent.mkdir(parents=True, exist_ok=True)
    runtime_state.write_text("mode: 智能体模式\n", encoding="utf-8")
    await runtime_rail.before_model_call(ctx)
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    second_rendered = agent.prompt_attachment_manager.render(items)
    assert second_rendered == first_rendered


@pytest.mark.asyncio
async def test_runtime_attachment_tracks_request_mode_change(tmp_path, monkeypatch):
    monkeypatch.setattr(swarm_paths, "get_config_dir", lambda: tmp_path)
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(language="en", channel="web")
    runtime_rail.init(agent)
    runtime_rail.set_mode("agent")
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    rendered = agent.prompt_attachment_manager.render(items)
    assert "Current mode: agent" in rendered

    runtime_rail.set_mode("team")
    await runtime_rail.before_model_call(ctx)
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    rendered = agent.prompt_attachment_manager.render(items)
    assert "Current mode: team" in rendered
    assert "Current mode: agent" not in rendered


@pytest.mark.asyncio
async def test_browser_policy_is_injected_only_when_browser_agent_is_loaded():
    rail = BrowserTaskPromptRail()
    assert rail is not None
    assert rail._channel is None
    rail.set_channel(" a2a ")
    assert rail._channel == "a2a"
    rail.set_channel(None)
    assert rail._channel is None
    rail.tools = [SimpleNamespace(card=SimpleNamespace(name="task_tool"))]
    rail.system_prompt_builder = SystemPromptBuilder(language="en")

    browser_agent = SubAgentConfig(
        agent_card=AgentCard(name="browser_agent", description="browser"),
        system_prompt="browser",
    )
    agent = SimpleNamespace(
        deep_config=SimpleNamespace(subagents=[browser_agent])
    )
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )
    await rail.before_model_call(ctx)

    task_section = rail.system_prompt_builder.get_section("subagent_delegation")
    assert task_section is not None
    assert "## Browser Agent Routing Rules" in task_section.content["en"]
    assert 'task_tool(subagent_type="browser_agent")' in task_section.content["en"]
    assert "Do not preflight browser intent with search/fetch" in task_section.content["en"]
    assert "genuinely unanswered work" in task_section.content["en"]
    assert "unmapped field or partial label alone is not a reason to rerun" in task_section.content["en"]
    assert "never subagent_spawn" in task_section.content["en"]
    assert "browser automation via code/script execution, shell" in task_section.content["en"]
    assert "subprocesses or direct Chrome/Edge launches" in task_section.content["en"]
    assert "Preserve user constraints, budgets, dates, strict > comparisons, chosen object" in task_section.content["en"]
    assert "available inline knowledge/weather answers" in task_section.content["en"]
    assert "Advice/preferences must not become extra acceptance requirements" in task_section.content["en"]
    assert "Honor explicit engine/site/method/no-browser/no-network constraints" in task_section.content["en"]
    assert "strict > comparisons" in task_section.content["en"]
    assert "confuse inspecting details with approving a business button" in task_section.content["en"]
    assert "Compare actual result items, not sort/pagination ACKs" in task_section.content["en"]
    assert "Read retained source text/recall_handle before recovering" in task_section.content["en"]
    assert "within the original deadline and at most once using the same resume_task_id" in task_section.content["en"]
    assert "never replay acknowledged actions" in task_section.content["en"]
    assert not rail.system_prompt_builder.has_section("browser_tool_policy")
    assert "浏览器子智能体路由规则" in build_browser_task_prompt("cn")
    assert "不因 partial 标签或字段未结构化而重跑浏览器或交叉验证" in build_browser_task_prompt("cn")
    assert "派发描述保留原始目标、预算、时间和对象约束" in build_browser_task_prompt("cn")
    assert "用户明确限定站点、自然结果或要求进入详情时仍须遵守" in build_browser_task_prompt("cn")
    assert "高于（>）不能改成至少（>=）" in build_browser_task_prompt("cn")
    assert "候选详情页不代表已批准执行该页业务按钮" in build_browser_task_prompt("cn")
    assert "不用翻页成功或排序点击替代内容比较" in build_browser_task_prompt("cn")
    assert "先用已有原文/recall_handle" in build_browser_task_prompt("cn")
    assert "确有缺失才在原 deadline 内续跑，不重新执行已 ACK 的动作" in build_browser_task_prompt("cn")

    agent.deep_config.subagents = [
        SubAgentConfig(
            agent_card=AgentCard(name="explore_agent", description="explore"),
            system_prompt="explore",
        )
    ]
    rail.system_prompt_builder = SystemPromptBuilder(language="en")
    await rail.before_model_call(ctx)
    unloaded_task_section = rail.system_prompt_builder.get_section("subagent_delegation")
    assert unloaded_task_section is not None
    assert "## Browser Agent Routing Rules" not in unloaded_task_section.content["en"]


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
@pytest.mark.parametrize("inner_context", [False, True])
async def test_browser_uses_sync_task_tool_while_other_subagents_use_runtime(language, inner_context):
    browser_agent = SubAgentConfig(
        agent_card=AgentCard(name="browser_agent", description="browser"),
        system_prompt="browser",
    )
    research_agent = SubAgentConfig(
        agent_card=AgentCard(name="research_agent", description="research"),
        system_prompt="research",
    )
    builder = SystemPromptBuilder(language=language)
    agent = SimpleNamespace(
        card=AgentCard(name="main", description="main"),
        deep_config=SimpleNamespace(subagents=[browser_agent, research_agent]),
        system_prompt_builder=builder,
        ability_manager=Mock(),
    )
    rail = BrowserTaskPromptRail(enable_subagent_runtime=True)

    rail.init(agent)
    await rail.before_model_call(
        AgentCallbackContext(
            agent=SimpleNamespace() if inner_context else agent,
            inputs=None,
            session=_FakeSession(),
            extra={},
        )
    )

    tools_by_name = {tool.card.name: tool for tool in rail.tools}
    assert "task_tool" in tools_by_name
    assert "subagent_spawn" in tools_by_name
    assert tools_by_name["task_tool"]._allowed_subagent_types == frozenset(
        {"browser_agent"}
    )
    assert tools_by_name["subagent_spawn"]._allowed_subagent_types == frozenset(
        {"research_agent"}
    )
    section = builder.get_section("subagent_delegation")
    assert section is not None
    assert not builder.has_section("task_tool")
    assert not builder.has_section("subagent_tools")
    browser_prompt = build_browser_task_prompt(language)
    assert section.content[language].count(browser_prompt) == 1


def test_task_planning_tools_remain_enabled_without_todo_prompt_section():
    rail = JiuWenSwarmDeepAdapter._build_task_planning_rail()
    if rail is None:
        pytest.skip("TaskPlanningRail is unavailable with the installed openjiuwen API")
    assert rail.inject_prompt is False


@pytest.mark.parametrize("profile", ["work", "code"])
def test_sandbox_main_agent_registers_todo_without_conditional_write(profile):
    from openjiuwen.core.sys_operation import OperationMode, SysOperation, SysOperationCard
    from openjiuwen.core.sys_operation.config import SandboxGatewayConfig
    from openjiuwen.harness.deep_agent import DeepAgent
    from openjiuwen.harness.schema.config import DeepAgentConfig
    from openjiuwen.harness.workspace.workspace import Workspace

    from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter

    operation = SysOperation(SysOperationCard(
        id=f"todo-sandbox-{profile}",
        mode=OperationMode.SANDBOX,
        gateway_config=SandboxGatewayConfig(
            launcher_config={"launcher_type": "pre_deploy", "base_url": "http://sandbox.invalid"},
        ),
    ))
    assert operation.fs().supports_conditional_write is False
    agent = DeepAgent(AgentCard(id=f"todo-sandbox-{profile}", name=f"todo-sandbox-{profile}"))
    agent.configure(DeepAgentConfig(
        sys_operation=operation,
        workspace=Workspace(root_path="/sandbox", directories=[{"name": "todo", "path": "todos"}]),
    ))
    build_rail = (
        JiuWenSwarmDeepAdapter._build_task_planning_rail
        if profile == "work" else JiuwenSwarmCodeAdapter._build_code_task_planning_rail
    )
    rail = build_rail()
    assert rail is not None
    rail.init(agent)
    try:
        tool, = rail.tools
        assert tool.card.name == "todo_write"
        assert tool.fs is operation.fs()
    finally:
        rail.uninit(agent)


@pytest.mark.asyncio
async def test_runtime_attachment_tracks_live_code_agent_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(swarm_paths, "get_config_dir", lambda: tmp_path)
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
    runtime_rail.set_mode("code.normal")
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
@pytest.mark.parametrize("mode", ["agent.work.normal", "agent.code.normal"])
async def test_main_agent_runtime_separates_rules_from_facts(tmp_path, monkeypatch, mode):
    from openjiuwen.core.sys_operation.cwd import get_cwd, set_cwd

    runtime_state = tmp_path / "runtime.yaml"
    runtime_state.write_text("git_branch: feature/example\n", encoding="utf-8")
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_runtime_state_path",
        lambda _sid=None: runtime_state,
    )
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    state = SimpleNamespace(plan_mode=SimpleNamespace(mode="normal"))
    agent.load_state = lambda session: state
    rail = RuntimePromptRail(language="en", channel="web")
    rail.set_mode(mode)
    rail.set_runtime_paths(cwd=str(tmp_path), project_dir=str(tmp_path), workspace_dir=None)
    rail.set_execution_paths(cwd=str(tmp_path), project_root=str(tmp_path), workspace=str(tmp_path))
    rail.init(agent)
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})

    await rail.before_invoke(ctx)
    await rail.before_model_call(ctx)

    sections = {
        item.section: item.content
        for item in await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    }
    assert builder.has_section("shell_and_encoding")
    assert builder.has_section("file_access_and_placement")
    assert not builder.has_section("env")
    assert not builder.has_section("directory_boundaries")
    assert not builder.has_section("git_status")
    assert f"cwd / project_root: `{tmp_path.resolve()}`" in sections["runtime.paths"]
    assert "plugins/agent_templates/local" in sections["runtime.paths"]
    assert str(tmp_path) not in sections["runtime.setting"]
    assert str(tmp_path) not in builder.build()
    assert ("git_status" in sections) is (mode == "agent.code.normal")
    assert builder.has_section("context_compression_and_reload") is (mode == "agent.code.normal")
    assert builder.build().count("When the conversation grows long") == int(mode == "agent.code.normal")
    assert "# Context management" not in builder.build()
    assert "Platform:" in sections["runtime.setting"]

    new_cwd = tmp_path / "worktree"
    new_cwd.mkdir()
    previous_cwd = get_cwd()
    try:
        set_cwd(str(new_cwd))
        await rail.before_model_call(ctx)
    finally:
        set_cwd(previous_cwd)
    sections = {
        item.section: item.content
        for item in await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    }
    assert f"cwd: `{new_cwd.resolve()}`" in sections["runtime.paths"]
    assert f"project_root: `{tmp_path}`" in sections["runtime.paths"]


async def _runtime_attachment_content(agent, section):
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    return next((item.content for item in items if item.section == section), "")


def _a4p_runtime_context(channel: str = "web") -> tuple[RuntimePromptRail, AgentCallbackContext]:
    agent = _FakeAgent(SystemPromptBuilder(language="en"))
    rail = RuntimePromptRail(language="en", channel=channel)
    rail.set_a4p_authorizer_available(True)
    rail.set_a4p_preauthorization_active(True)
    rail.init(agent)
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})
    return rail, ctx


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", ["projectless", "project", "web_roots"])
async def test_a4p_runtime_paths_distinguish_tasks_root_from_authorizing_session(tmp_path, monkeypatch, binding):
    tasks = tmp_path.resolve() / "tasks"
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tasks))
    rail, ctx = _a4p_runtime_context()
    current = tmp_path.resolve() / "current"
    current.mkdir()
    if binding == "projectless":
        for name in ("work", "outputs"):
            (current / name).mkdir()
        rail.set_runtime_paths(
            cwd=str(current / "work"),
            task_workspace_root=str(current),
            task_work_dir=str(current / "work"),
            task_outputs_dir=str(current / "outputs"),
        )
    else:
        rail.set_runtime_paths(cwd=str(current), project_dir=str(current))
        if binding == "web_roots":
            rail.set_trusted_dirs([])

    await rail.before_model_call(ctx)

    paths = await _runtime_attachment_content(ctx.agent, "runtime.paths")
    assert f"- projectless_tasks_root: `{tasks}`" in paths
    assert paths.count(str(tasks)) == 1
    assert not tasks.exists()
    if binding == "projectless":
        assert f"- task_root: `{current}`" in paths
    elif binding == "web_roots":
        assert f"<root>{current}</root>" in paths
        assert paths.index("</environment_context>") < paths.index("projectless_tasks_root")
    else:
        assert f"cwd / project_root: `{current}`" in paths


@pytest.mark.asyncio
async def test_a4p_runtime_paths_refresh_tasks_root_per_tenant_request(monkeypatch, tmp_path):
    from jiuwenswarm.common import paths
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("JIUWENSWARM_TASKS_DIR", raising=False)
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path)
    rail, ctx = _a4p_runtime_context()
    for tenant in ("first", "second"):
        bound = TenantContext.bind(tenant)
        try:
            rail.set_request_metadata({})
            await rail.before_model_call(ctx)
            content = await _runtime_attachment_content(ctx.agent, "runtime.paths")
            expected = tmp_path.resolve() / f"profile_{tenant}" / "agent" / "workspace" / "projects"
            assert f"- projectless_tasks_root: `{expected}`" in content
            assert content.count("projectless_tasks_root") == 1
        finally:
            bound.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["disabled", "cron", "no_authorizer", "tui"])
async def test_tasks_root_is_only_resolved_for_interactive_web_a4p(monkeypatch, case):
    lookup = Mock()
    monkeypatch.setattr("jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_projectless_tasks_dir", lookup)
    rail, ctx = _a4p_runtime_context("tui" if case == "tui" else "web")
    rail.set_a4p_authorizer_available(case != "no_authorizer")
    rail.set_a4p_preauthorization_active(case != "disabled")
    if case == "cron":
        rail.set_request_metadata({"cron": {"job_id": "daily"}})
    if case == "disabled":
        monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"a4p": {"enabled": True}})
        rail = rail.fork_for_agent()
        rail.init(ctx.agent)

    await rail.before_model_call(ctx)

    assert "projectless_tasks_root" not in await _runtime_attachment_content(ctx.agent, "runtime.paths")
    lookup.assert_not_called()


@pytest.mark.asyncio
async def test_tasks_root_lookup_runs_once_per_request_and_omits_unusable_roots(tmp_path, monkeypatch):
    tasks = tmp_path.resolve() / "tasks"
    file = tmp_path / "file"
    file.touch()
    results = [tasks, OSError("unavailable"), Path(tmp_path.anchor), file, tmp_path / "glob*", tmp_path / "bad`path"]
    lookup = Mock(side_effect=results)
    monkeypatch.setattr("jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_projectless_tasks_dir", lookup)
    rail, ctx = _a4p_runtime_context()
    for count, result in enumerate(results, start=1):
        rail.set_request_metadata({})
        await rail.before_invoke(ctx)
        await rail.before_model_call(ctx)
        assert lookup.call_count == count
        paths = await _runtime_attachment_content(ctx.agent, "runtime.paths")
        assert ("projectless_tasks_root" in paths) == (result == tasks)
        assert "cwd" in paths


@pytest.mark.asyncio
async def test_runtime_git_status_is_stable_attachment_for_one_invoke(tmp_path, monkeypatch):
    # runtime_state 已收敛到工作空间根（paths.get_runtime_state_path），
    # rail 经模块内导入的 get_runtime_state_path 取值，patch 点随之更新
    runtime_state = tmp_path / "runtime_state" / "default.yaml"
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_runtime_state_path",
        lambda _sid=None: runtime_state,
    )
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

    runtime_rail.set_mode("agent.code.normal")
    await runtime_rail.before_invoke(ctx)
    snapshot = await _runtime_attachment_content(agent, "git_status")
    assert "Git snapshot at the start of the conversation." in snapshot
    assert "Current branch: feature/test" in snapshot
    assert "Status:\nM file.py" in snapshot
    assert "Recent commits:\nabc init" in snapshot
    assert "feature/test" not in builder.build()

    runtime_state.write_text("git_branch: feature/changed\n", encoding="utf-8")
    await runtime_rail.before_model_call(ctx)
    assert await _runtime_attachment_content(agent, "git_status") == snapshot
    assert "feature/changed" not in builder.build()

    runtime_state.write_text("git_branch: ''\n", encoding="utf-8")
    await runtime_rail.before_invoke(ctx)
    assert not await _runtime_attachment_content(agent, "git_status")


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["tui", "process_cli"])
async def test_runtime_prompt_distinguishes_cwd_from_project_dir(tmp_path, monkeypatch, channel):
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
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_teams_dir",
        lambda: tmp_path / "jiuwenswarm-data" / ".agent_teams",
    )

    runtime_rail = RuntimePromptRail(language="en", channel=channel)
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
    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert "Resolve relative paths from the cwd in runtime.paths" in prompt
    assert str(project_dir) not in prompt
    assert str(current_dir) not in prompt
    assert f"project_root: `{project_dir}`" in paths
    assert f"cwd: `{current_dir}`" in paths
    assert str(stale_dir) not in paths
    assert str(extra_dir) not in paths

    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        apply_permission_trusted_dirs,
        build_permission_rail,
    )

    permission_rail = build_permission_rail({"permissions": {"enabled": True}})
    assert permission_rail is not None
    agent.find_rails_by_type = lambda rail_types: [permission_rail] if isinstance(permission_rail, rail_types) else []
    apply_permission_trusted_dirs(permission_rail, trusted_dirs=[str(extra_dir)], project_dir=str(project_dir))
    runtime_rail.set_trusted_dirs([str(project_dir), str(extra_dir), str(extra_dir), str(stale_dir)])
    await runtime_rail.before_model_call(ctx)
    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert paths.count(str(project_dir) + "`") == 1
    assert paths.count(str(extra_dir)) == 1
    assert str(stale_dir) not in paths
    assert str(extra_dir) not in builder.build()

    apply_permission_trusted_dirs(permission_rail, project_dir=str(project_dir))
    await runtime_rail.before_model_call(ctx)
    assert str(extra_dir) not in await _runtime_attachment_content(agent, "runtime.paths")

    agent.find_rails_by_type = lambda _rail_types: [SimpleNamespace()]
    await runtime_rail.before_model_call(ctx)
    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert f"cwd: `{current_dir}`" in paths
    assert str(extra_dir) not in paths


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["tui", "process_cli"])
async def test_runtime_prompt_distinguishes_cwd_from_project_dir_in_chinese(
    tmp_path, monkeypatch, channel
):
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    project_dir = tmp_path / "project"
    current_dir = tmp_path / "task"
    agent_data_dir = tmp_path / "agent-data"
    project_dir.mkdir()
    current_dir.mkdir()
    agent_data_dir.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: agent_data_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_teams_dir",
        lambda: tmp_path / "jiuwenswarm-data" / ".agent_teams",
    )

    runtime_rail = RuntimePromptRail(language="cn", channel=channel)
    runtime_rail.init(agent)
    runtime_rail.set_runtime_paths(cwd=str(current_dir), project_dir=str(project_dir))
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert "按 runtime.paths 的 cwd 解析相对路径" in prompt
    assert str(project_dir) not in prompt
    assert str(current_dir) not in prompt
    assert f"project_root: `{project_dir}`" in paths
    assert f"cwd: `{current_dir}`" in paths


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "core_heading", "extensions_heading", "rules_heading"),
    [
        ("cn", "Agent 内部数据", "安装资产", "# 目录边界"),
        (
            "en",
            "Agent internal data",
            "Installed assets",
            "# Directory Boundaries",
        ),
    ],
)
async def test_runtime_prompt_lists_installed_extensions_from_global_workspace(
    tmp_path,
    monkeypatch,
    language,
    core_heading,
    extensions_heading,
    rules_heading,
):
    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    installed_workspace = tmp_path / "installed-agent-workspace"
    member_workspace = tmp_path / "member-workspace"
    project_dir = tmp_path / "project"
    for directory in (installed_workspace, member_workspace, project_dir):
        directory.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: installed_workspace,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_teams_dir",
        lambda: tmp_path / "jiuwenswarm-data" / ".agent_teams",
    )

    runtime_rail = RuntimePromptRail(language=language, channel="web")
    runtime_rail.init(agent)
    runtime_rail.set_runtime_paths(
        cwd=str(project_dir),
        project_dir=str(project_dir),
        workspace_dir=str(member_workspace),
    )
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert str(member_workspace) not in prompt
    assert str(installed_workspace) not in prompt
    assert core_heading in paths
    assert extensions_heading in paths
    assert rules_heading in prompt
    assert str(member_workspace) in paths
    assert str(installed_workspace) in paths
    assert "skills/{skill_name}" in paths
    assert "plugins/agent_templates/local" in paths
    assert "plugins/plugin_packages/local" in paths
    assert "mcp/mcp_hub" in paths
    assert str(tmp_path / "jiuwenswarm-data" / ".agent_teams" / "agent_groups" / "local") in paths


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["web", "process_cli"])
async def test_runtime_prompt_preserves_single_directory_prompt_when_paths_match(
    tmp_path, monkeypatch, channel
):
    builder = SystemPromptBuilder(language="en")
    agent = _FakeAgent(builder)
    project_dir = tmp_path / "project"
    agent_data_dir = tmp_path / "agent-data"
    project_dir.mkdir()
    agent_data_dir.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: agent_data_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_teams_dir",
        lambda: tmp_path / "jiuwenswarm-data" / ".agent_teams",
    )

    runtime_rail = RuntimePromptRail(language="en", channel=channel)
    runtime_rail.init(agent)
    runtime_rail.set_runtime_paths(cwd=str(project_dir), project_dir=str(project_dir))
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert str(project_dir) not in builder.build()
    assert f"cwd / project_root: `{project_dir}`" in paths
    assert paths.count(str(project_dir)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["web", "process_cli"])
async def test_runtime_prompt_describes_external_cwd_without_project(tmp_path, monkeypatch, channel):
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
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_teams_dir",
        lambda: tmp_path / "jiuwenswarm-data" / ".agent_teams",
    )

    runtime_rail = RuntimePromptRail(language="en", channel=channel)
    runtime_rail.init(agent)
    runtime_rail.set_runtime_paths(cwd=str(task_dir), project_dir=None)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    assert "Save outputs in the current working directory" in builder.build()
    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert f"cwd: `{task_dir}`" in paths
    assert "project_root" not in paths


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["web", "process_cli"])
async def test_runtime_prompt_describes_agent_data_cwd_fallback(tmp_path, monkeypatch, channel):
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    agent_data_dir = tmp_path / "agent-data"
    agent_data_dir.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: agent_data_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_teams_dir",
        lambda: tmp_path / "jiuwenswarm-data" / ".agent_teams",
    )

    runtime_rail = RuntimePromptRail(language="cn", channel=channel)
    runtime_rail.init(agent)
    runtime_rail.set_runtime_paths(cwd=None, project_dir=None)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    assert "先取得任务目录或向用户确认保存位置" in builder.build()
    paths = await _runtime_attachment_content(agent, "runtime.paths")
    assert f"cwd (仅内部目录): `{agent_data_dir}`" in paths
    assert "project_root" not in paths


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "cn"])
@pytest.mark.parametrize("mode", ["agent.code.normal", "agent.code.plan", "agent.work.normal", "agent.work.plan"])
async def test_process_cli_directory_prompt_refreshes_across_requests(
    tmp_path, monkeypatch, language, mode
):
    import jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail as runtime_module

    builder = SystemPromptBuilder(language=language)
    agent = _FakeAgent(builder)
    internal = tmp_path / "agent-data"
    first = tmp_path / "first-project"
    second = tmp_path / "second-project"
    current = tmp_path / "task-cwd"
    for directory in (internal, first, second, current):
        directory.mkdir()
    monkeypatch.setattr(runtime_module, "get_agent_workspace_dir", lambda: internal)
    monkeypatch.setattr(runtime_module, "get_agent_teams_dir", lambda: tmp_path / ".agent_teams")
    monkeypatch.setattr(runtime_module, "get_runtime_state_path", lambda _: tmp_path / "absent.yaml")
    monkeypatch.setattr(RuntimePromptRail, "_configured_model_names", staticmethod(lambda: []))
    rail = RuntimePromptRail(language=language, channel="process_cli")
    rail.init(agent)
    rail.set_mode(mode)
    ctx = AgentCallbackContext(agent=agent, inputs=None, session=_FakeSession(), extra={})

    for previous, project in ((None, first), (first, second)):
        rail.set_runtime_paths(cwd=str(current), project_dir=str(project), workspace_dir=str(internal))
        await rail.before_model_call(ctx)
        prompt = builder.build()
        paths = await _runtime_attachment_content(agent, "runtime.paths")
        assert all(str(item) in paths for item in (project, current, internal))
        assert all(str(item) not in prompt for item in (project, current, internal))
        if previous is not None:
            assert str(previous) not in paths
        assert "runtime.paths" in prompt
        assert rail._cwd == str(current)
        assert rail._project_dir == str(project)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["web", "process_cli"])
async def test_runtime_prompt_clears_directory_boundaries_outside_web_and_tui(
    tmp_path,
    monkeypatch,
    channel,
):
    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    agent_data_dir = tmp_path / "agent-data"
    agent_data_dir.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail.get_agent_workspace_dir",
        lambda: agent_data_dir,
    )

    runtime_rail = RuntimePromptRail(language="cn", channel=channel)
    runtime_rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)
    assert "# 目录边界" in builder.build()

    runtime_rail.set_channel("a2a")
    await runtime_rail.before_model_call(ctx)
    assert "# 目录边界" not in builder.build()
    assert not await _runtime_attachment_content(agent, "runtime.paths")


@pytest.mark.asyncio
async def test_runtime_prompt_reports_powershell_and_removes_generic_shell_rules(monkeypatch):
    import jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail as runtime_module
    from jiuwenswarm.agents.harness.common.prompt.shell_environment import ShellCapabilities

    async def get_capabilities(os_type):
        assert os_type == "win32"
        return ShellCapabilities(
            detected=True,
            powershell=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        )

    monkeypatch.setattr(runtime_module.sys, "platform", "win32")
    monkeypatch.setattr(runtime_module, "get_shell_capabilities", get_capabilities)

    builder = SystemPromptBuilder(language="cn")
    agent = _FakeAgent(builder)
    runtime_rail = RuntimePromptRail(language="cn", channel="web")
    runtime_rail.init(agent)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=None,
        session=_FakeSession(),
        extra={},
    )

    await runtime_rail.before_model_call(ctx)

    prompt = builder.build()
    runtime = await _runtime_attachment_content(agent, "runtime.setting")
    assert "PowerShell cmdlet" in prompt
    assert "GBK" in prompt
    assert "win32" in runtime
    assert "PowerShell" in runtime
    assert ".exe" not in prompt
    assert "Time-sensitive Queries" not in prompt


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
    monkeypatch.setattr(swarm_paths, "get_config_dir", lambda: config_dir)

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
    # The runtime rail now keeps the selected language in the runtime state
    # instead of emitting the legacy ``language_output`` section.
    assert "Always respond in Chinese (Simplified)" not in prompt
    rendered = agent.prompt_attachment_manager.render(
        await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    )
    assert "Always respond in Chinese (Simplified)" not in rendered
    assert "Always respond in English." not in rendered
    assert "Always respond in English." not in prompt
    # Runtime context is attached separately and rendered by the attachment
    # manager, rather than being part of the main system-prompt sections.
    assert "框架语言（仅界面与文案；回复语言以 preferred_response_language 和本轮指令为准）：cn" in rendered


@pytest.mark.parametrize("language", ["cn", "en"])
def test_skill_retrieval_prompt_counts_as_skills_without_double_counting(language: str) -> None:
    from openjiuwen.core.context_engine.base import ContextWindow
    from openjiuwen.core.context_engine.token.string_length_counter import StringLengthCounter
    from openjiuwen.core.context_engine.usage.analyzer import ContextUsageAnalyzer
    from openjiuwen.core.foundation.llm import SystemMessage
    from openjiuwen.core.single_agent.agents.react_agent import ReActAgent

    builder = SystemPromptBuilder(language=language)
    builder.add_section(PromptSection(name="identity", content={language: "Core rules."}, priority=10))
    rail = SkillRetrievalPromptRail(config_base={"symphony": {
        "retrieval": {"enabled": True, "prompt": {"context_window_tokens": 4000}},
    }})
    assert rail._prompt_snapshot().candidate_budget_tokens == 40
    rail.system_prompt_builder = builder
    rail._add_prompt_builder_section(language, "Use demo Skill.")
    sections = ReActAgent._context_usage_prompt_sections(SimpleNamespace(prompt_builder=builder))
    snapshot = ContextUsageAnalyzer(StringLengthCounter(), context_window_limit=1000).analyze(
        ContextWindow(system_messages=[SystemMessage(content=builder.build())]),
        request_id="skill-classification",
        session_id="skill-classification",
        system_prompt_sections=sections,
    )

    assert snapshot.parts["skills"].tokens == 5
    assert snapshot.parts["system_prompt"].tokens == 3
    assert snapshot.context_window.input_tokens == 8


@pytest.mark.asyncio
async def test_skill_retrieval_prompt_renders_directory_guidance(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "is_skill_retrieval_enabled",
        lambda *_args: True,
    )
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(
        PromptSection(name="skills", content={"cn": "旧 list_skill 提示"}, priority=40)
    )
    agent = _FakeToolAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(
            tools=[
                SimpleNamespace(name="list_skill"),
                SimpleNamespace(name="list_skills"),
                SimpleNamespace(name="capability_search"),
            ],
        ),
        session=_FakeSession(),
        extra={},
    )

    toolkit = SkillRetrievalToolkit(
        skill_directories=[], config_base={"symphony": {
            "retrieval": {"enabled": True}, "storage": {"artifact_root": str(tmp_path / "skillfs")},
        }}
    )
    rail = SkillRetrievalPromptRail(toolkit=toolkit)
    rail.init(agent)
    await rail.before_model_call(ctx)

    assert [tool.name for tool in ctx.inputs.tools] == ["capability_search"]
    assert agent.ability_manager.get("list_skill") is None
    assert "旧 list_skill 提示" not in builder.build()
    rendered = agent.prompt_attachment_manager.render(
        await agent.prompt_attachment_manager.list_by_filter(session_id="sess1")
    )
    assert "## 已安装 Skill" not in rendered
    assert "## 已安装 Skill" in builder.build()
    assert "当前没有可用 Skill" in builder.build()
    assert "## Skill 发现" not in rendered

    class _AttachmentContext:
        def __init__(self):
            self.messages = []

        def get_messages(self, with_history=False):
            _ = with_history
            return list(self.messages)

        async def add_messages(self, *messages):
            self.messages.extend(messages)

    history = _AttachmentContext()
    manager = agent.prompt_attachment_manager
    assert await manager.sync_to_context(history, "sess1") is None

    # before_invoke runs before the model tool list exists. It must not clear
    # and then re-add the same large snapshot on every user turn.
    await rail.before_invoke(
        AgentCallbackContext(
            agent=agent,
            inputs=SimpleNamespace(tools=[]),
            session=_FakeSession(),
            extra={},
        )
    )
    await rail.before_model_call(ctx)
    assert await manager.sync_to_context(history, "sess1") is None
    assert len(history.messages) == 0

    missing_index_ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(tools=[]),
        session=_FakeSession(),
        extra={},
    )
    await rail.before_model_call(missing_index_ctx)
    assert [tool.name for tool in missing_index_ctx.inputs.tools] == ["list_skill"]
    assert agent.ability_manager.get("list_skill") is not None
    assert "旧 list_skill 提示" in builder.build()

    indexed = SkillPromptSnapshot(
        mode="indexed",
        total_count=20,
        entries=(),
        estimated_candidate_tokens=2_000,
        candidate_budget_tokens=100,
        index_state="fresh",
        branches=(
            SkillPromptBranch(
                path="/OfficeDocs",
                label="OfficeDocs",
                description=(
                    "办公文档处理。\n\nCovers 8 descendant skills.\n\n"
                    "Representative keywords: office, docs\n"
                    "Select when: 用户要处理 Word 或 PDF。\n"
                    "Don't select when: 用户只需普通问答。"
                ),
            ),
        ),
    )
    indexed_appendix = rail._build_candidate_appendix("cn", indexed)
    assert "`OfficeDocs`: 办公文档处理。 Select when: 用户要处理 Word 或 PDF。" in indexed_appendix
    assert "Covers 8 descendant skills" not in indexed_appendix
    assert "Representative keywords" not in indexed_appendix


@pytest.mark.asyncio
async def test_skill_retrieval_prompt_clears_section_when_disabled(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(
        _skill_retrieval_prompt_mod,
        "is_skill_retrieval_enabled",
        lambda *_args: False,
    )
    builder = SystemPromptBuilder(language="cn")
    builder.add_section(
        PromptSection(
            name="skill_retrieval",
            content={"cn": "残留技能检索提示"},
            priority=41,
        )
    )
    agent = _FakeToolAgent(builder)
    ctx = AgentCallbackContext(
        agent=agent,
        inputs=SimpleNamespace(tools=[SimpleNamespace(name="list_skill")]),
        session=_FakeSession(),
        extra={},
    )
    toolkit = SkillRetrievalToolkit(
        skill_directories=[], config_base={"symphony": {
            "retrieval": {"enabled": True}, "storage": {"artifact_root": str(tmp_path / "skillfs")},
        }}
    )
    rail = SkillRetrievalPromptRail(toolkit=toolkit)
    rail.init(agent)
    await rail.before_model_call(ctx)

    assert "残留技能检索提示" not in builder.build()
    assert [tool.name for tool in ctx.inputs.tools] == ["list_skill"]

def test_resolve_skill_mode_accepts_all_and_auto_list(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_skill_retrieval_enabled",
        lambda *_args: False,
    )
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "all"}) == "all"
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "auto_list"}) == "auto_list"
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "invalid"}) == "all"

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_skill_retrieval_enabled",
        lambda *_args: True,
    )
    assert JiuWenSwarmDeepAdapter._resolve_skill_mode({"skill_mode": "all"}) == "auto_list"


def test_deep_adapter_skill_retrieval_prompt_uses_live_toolkit(monkeypatch, tmp_path):
    skill_dir = tmp_path / "alpha"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: Alpha\ndescription: alpha skill\n---\n",
        encoding="utf-8",
    )
    captured: dict[str, object] = {}

    class FakeRail:
        def __init__(self, *, toolkit, **_kwargs):
            captured["toolkit"] = toolkit

    class FakeManager:
        def __init__(self):
            self.disabled: list[str] = []
            self.persisted_disabled: list[str] = []
            self.reload_count = 0

        def reload_state(self):
            self.reload_count += 1
            self.disabled = list(self.persisted_disabled)

        def list_execution_disabled_skills(self):
            return list(self.disabled)

    manager = FakeManager()
    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter.set_skill_manager(manager)
    adapter._config_base_cache = {"symphony": {
        "capability": {"sources": [{"type": "skill", "root": str(tmp_path)}]},
        "retrieval": {"enabled": True},
        "storage": {"artifact_root": str(tmp_path / "skillfs-artifacts")},
    }}
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.is_skill_retrieval_enabled",
        lambda *_args: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.get_agent_skills_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.SkillRetrievalPromptRail",
        FakeRail,
    )

    rail = adapter._build_skill_retrieval_prompt_rail()

    assert isinstance(rail, FakeRail)
    toolkit = captured["toolkit"]
    assert isinstance(toolkit, SkillRetrievalToolkit)
    assert [record.worker_id for record in toolkit.current_records()] == ["alpha"]
    (tmp_path / "skills_state.json").write_text(
        '{"skill_configs": {"alpha": {"enabled": false}}}', encoding="utf-8",
    )
    assert toolkit.current_records() == ()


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


def test_code_adapter_skill_retrieval_sync_freezes_spec_snapshot():
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
        JiuwenSwarmCodeAdapter,
    )

    adapter = JiuwenSwarmCodeAdapter()

    assert (
        adapter._skill_retrieval_tools_enabled_for_runtime(
            {
                "modes": {"code": {"tools": ["skill_toolkit"]}},
                "symphony": {"retrieval": {"enabled": True}},
            }
        )
        is True
    )
    adapter = JiuwenSwarmCodeAdapter()
    assert (
        adapter._skill_retrieval_tools_enabled_for_runtime(
            {
                "modes": {"code": {"tools": ["skill_toolkit", "skill_retrieval"]}},
                "symphony": {"retrieval": {"enabled": True}},
            }
        )
        is True
    )
    assert (
        adapter._skill_retrieval_tools_enabled_for_runtime(
            {
                "modes": {
                    "code": {"tools": ["skill_toolkit", "skill_retrieval"]}
                },
                "symphony": {"retrieval": {"enabled": False}},
            }
        )
        is False
    )
    assert (
        adapter._skill_retrieval_tools_enabled_for_runtime(
            {
                "modes": {
                    "code": {"tools": ["skill_toolkit", "skill_retrieval"]}
                },
                "symphony": {"retrieval": {"enabled": True}},
            }
        )
        is True
    )
    adapter = JiuwenSwarmCodeAdapter()
    assert (
        adapter._skill_retrieval_tools_enabled_for_runtime(
            {
                "modes": {"code": {"tools": ["skill_retrieval"]}},
                "symphony": {"retrieval": {"enabled": False}},
            }
        )
        is False
    )


def test_resolve_enable_task_loop_forces_true_when_skill_evolution_enabled():
    assert (
        JiuWenSwarmDeepAdapter._resolve_enable_task_loop(
            {"enable_task_loop": False},
            {"react": {"evolution": {"skill_evolution": True}}},
        )
        is True
    )


def test_resolve_enable_task_loop_ignores_legacy_review_trigger():
    assert (
        JiuWenSwarmDeepAdapter._resolve_enable_task_loop(
            {"enable_task_loop": False},
            {"react": {"evolution": {"review_trigger": True}}},
        )
        is False
    )


def test_resolve_enable_task_loop_ignores_legacy_auto_scan():
    assert (
        JiuWenSwarmDeepAdapter._resolve_enable_task_loop(
            {"enable_task_loop": False},
            {"react": {"evolution": {"auto_scan": True}}},
        )
        is False
    )


def test_resolve_enable_task_loop_ignores_legacy_evolution_enabled():
    assert (
        JiuWenSwarmDeepAdapter._resolve_enable_task_loop(
            {"enable_task_loop": False},
            {
                "react": {"evolution": {
                    "enabled": True,
                    "signal_trigger": True,
                    "review_trigger": False,
                    "skill_create": False,
                }}
            },
        )
        is False
    )


def test_resolve_enable_task_loop_preserves_false_without_enforcers():
    assert (
        JiuWenSwarmDeepAdapter._resolve_enable_task_loop(
            {"enable_task_loop": False},
            {"react": {"evolution": {"skill_evolution": False}}},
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
        },
    }

    with (
        patch.object(adapter, "_resolve_runtime_language", return_value="cn"),
        patch.object(adapter, "_browser_runtime_enabled", return_value=True),
        patch.object(adapter, "_prepare_browser_runtime_security"),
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

    assert [
        item.agent_card.name if hasattr(item, "agent_card") else item
        for item in subagents
    ] == ["statusline-setup", "research_spec", "browser_spec"]
    # sys_operation is forwarded so the subagent shares the parent's filesystem
    # boundary; this bare adapter has none configured.
    mock_research.assert_called_once_with(
        model,
        workspace="/tmp/jiuwenswarm-workspace",
        sys_operation=None,
        language="cn",
        max_iterations=9,
    )
    mock_browser.assert_called_once_with(
        model,
        workspace="/tmp/jiuwenswarm-workspace",
        sys_operation=None,
        language="cn",
        max_iterations=7,
        rails=[ANY],
    )
    assert isinstance(mock_browser.call_args.kwargs["rails"][0], interface_module.SubagentToolActivityRail)


def test_deep_adapter_subagents_omits_research_without_explicit_enable():
    adapter = _TestableJiuWenSwarmDeepAdapter()
    adapter.set_workspace_dir("/tmp/jiuwenswarm-workspace")
    model = object()
    config = {"max_iterations": 9}

    with (
        patch.object(adapter, "_resolve_runtime_language", return_value="cn"),
        patch.object(adapter, "_browser_runtime_enabled", return_value=True),
        patch.object(adapter, "_prepare_browser_runtime_security"),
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

    # DeepAdapter: no research_agent configured; built-in status-line setup and
    # browser remain available.
    assert [
        item.agent_card.name if hasattr(item, "agent_card") else item
        for item in subagents
    ] == ["statusline-setup", "browser_spec"]
    mock_research.assert_not_called()
    mock_browser.assert_called_once_with(
        model,
        workspace="/tmp/jiuwenswarm-workspace",
        sys_operation=None,
        language="cn",
        max_iterations=DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
        rails=[ANY],
    )
    assert isinstance(mock_browser.call_args.kwargs["rails"][0], interface_module.SubagentToolActivityRail)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "reason", "injected"),
    [
        ("success", "attachment_registered", True),
        ("non_web", "non_web_channel", False),
        ("no_authorizer", "authorizer_unavailable", False),
        ("disabled", "a4p_disabled", False),
        ("config_error", "config_error", False),
        ("no_manager", "attachment_unavailable", False),
        ("write_error", "attachment_unavailable", False),
        ("unexpected_error", "attachment_error", False),
    ],
)
async def test_a4p_prompt_injection_observation(monkeypatch, case, reason, injected):
    import hashlib
    import json

    from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import A4P_PROMPT_VERSION

    def config():
        if case == "config_error":
            raise RuntimeError("configuration unavailable")
        return {"a4p": {"enabled": case != "disabled"}}

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", config)
    log_info = Mock()
    monkeypatch.setattr(_utils_mod.logger, "info", log_info)
    agent = _FakeAgent(SystemPromptBuilder(language="en"))
    rail = RuntimePromptRail(language="en", channel="cli" if case == "non_web" else "web")
    rail.init(agent)
    rail.set_a4p_authorizer_available(case != "no_authorizer")
    rail.set_model_name("test-model")
    if case == "no_manager":
        rail.attachment_manager = None
    elif case in {"write_error", "unexpected_error"}:
        rail.attachment_manager = SimpleNamespace(
            bind_context=Mock(side_effect=(
                ValueError("invalid attachment context") if case == "write_error"
                else RuntimeError("attachment storage failed")
            )),
        )
    ctx = AgentCallbackContext(
        agent=agent, inputs=None, session=_FakeSession(), extra={"request_id": "observation-request"},
    )

    if case == "unexpected_error":
        with pytest.raises(RuntimeError, match="attachment storage failed"):
            await rail._sync_a4p_intent_authorization_attachment(ctx)
    else:
        await rail._sync_a4p_intent_authorization_attachment(ctx)

    records = [call for call in log_info.call_args_list if call.args[0] == "[RuntimePromptRail] %s"]
    assert len(records) == 1
    event = json.loads(records[0].args[1])
    assert event["version"] == A4P_PROMPT_VERSION
    assert event["session_id"] == "sess1"
    assert event["request_id"] == "observation-request"
    assert event["model"] == "test-model"
    assert event["language"] == "en"
    assert event["injected"] is injected
    assert event["reason"] == reason
    assert "content" not in event
    items = await agent.prompt_attachment_manager.collect_for_session("sess1")
    if injected:
        attachment = next(item for item in items if item.id.endswith("a4p.intent_authorization"))
        assert event["content_chars"] == len(attachment.content)
        assert event["content_sha256"] == hashlib.sha256(attachment.content.encode("utf-8")).hexdigest()
        assert len(attachment.content) < 4000
    else:
        assert not items


_POLICY_MODULE = "jiuwenswarm.server.runtime.session.session_receipts"


@pytest.mark.parametrize("with_builder", [True, False])
def test_missing_voice_policy_clears_stale_section(monkeypatch, with_builder):
    original_import = builtins.__import__

    def import_without_policy(name, *args, **kwargs):
        if name == _POLICY_MODULE:
            raise ModuleNotFoundError(name, name=name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_policy)
    rail = RuntimePromptRail()
    builder = Mock() if with_builder else None
    rail.system_prompt_builder = builder
    rail._apply_voice_summary_policy(SimpleNamespace())
    if builder is not None:
        builder.remove_section.assert_called_once_with("video_duplex.voice_receipt")


def test_voice_policy_internal_import_failure_is_not_hidden(monkeypatch):
    original_import = builtins.__import__

    def import_broken_policy(name, *args, **kwargs):
        if name == _POLICY_MODULE:
            raise ModuleNotFoundError("missing dependency", name="receipt_dependency")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_broken_policy)
    with pytest.raises(ModuleNotFoundError, match="missing dependency"):
        RuntimePromptRail()._apply_voice_summary_policy(SimpleNamespace())


def test_installed_voice_policy_receives_runtime_context(monkeypatch):
    original_import = builtins.__import__
    policy = Mock()

    def import_with_policy(name, *args, **kwargs):
        if name == _POLICY_MODULE:
            return SimpleNamespace(apply_summary_policy=policy)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_with_policy)
    rail = RuntimePromptRail()
    rail.system_prompt_builder = Mock()
    ctx = SimpleNamespace()
    rail._apply_voice_summary_policy(ctx)
    policy.assert_called_once_with(rail.system_prompt_builder, rail._session_id, ctx)


# Changes to this inventory should be reviewed as changes to the prompt structure.
_NORMAL_SECTIONS = (
    ("agent_role", "Identity"),
    ("task_execution_and_verification", "Task execution"),
    ("privacy_and_authorization", "Privacy and Authorization"),
    ("message_sources_and_authority", "Input"),
    ("response_delivery", "Output"),
    ("tool_selection_and_discovery", "Tool Selection and Discovery"),
    ("subagent_delegation", "Subagent Usage Rules"),
    ("shell_and_encoding", "Runtime Environment"),
    ("file_access_and_placement", "Directory Boundaries"),
    ("context_compression_and_reload", "Context Compression and Reload"),
    ("sensitive_memory_policy", "Sensitive-memory filter status"),
)


@pytest.fixture
def local_agent_config(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_dir))
    monkeypatch.setattr(swarm_paths, "_workspace_base_dir", data_dir)
    config_path = Path(interface_module.__file__).resolve().parents[3] / "resources" / "config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["preferred_language"] = "en"
    config["react"].update({
        "workspace_dir": str(tmp_path / "workspace"),
        "enable_task_loop": False,
        "enable_read_image_multimodal": False,
    })
    config["permissions"] = {"enabled": False}
    config["models"] = {
        "default": {
            "model_client_config": {
                "client_provider": "OpenAI",
                "api_base": "http://test.invalid",
                "api_key": "test",
                "model_name": "gpt-4",
            },
            "model_config": {"model_name": "gpt-4"},
        }
    }
    monkeypatch.setattr(interface_module, "get_config", lambda: config)
    monkeypatch.setattr(interface_code, "get_config", lambda: config)
    return config


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["work", "code"])
@pytest.mark.parametrize("reload_enabled", [True, False], ids=["reload-enabled", "reload-disabled"])
async def test_normal_root_agent_sends_only_current_system_sections(
    profile, reload_enabled, local_agent_config, tmp_path, monkeypatch,
):
    local_agent_config["react"]["context_engine_config"]["enable_reload"] = reload_enabled
    if profile == "work":
        adapter = interface_module.JiuWenSwarmDeepAdapter()
    else:
        adapter = interface_code.JiuwenSwarmCodeAdapter()
    session_id = f"sess_{tmp_path.name}"
    adapter.mark_as_session_scoped(session_id)
    monkeypatch.setattr(adapter, "set_checkpoint", AsyncMock())
    monkeypatch.setattr(adapter, "_register_mcp_servers_from_config", AsyncMock())
    model_requests = []

    async def capture_model_request(_model, messages, **_kwargs):
        builder = adapter._instance.system_prompt_builder
        section_names = [section.name for section in builder.get_effective_sections()]
        system_messages = [message.content for message in messages if message.role == "system"]
        model_requests.append((section_names, system_messages))
        return AssistantMessage(content="Done")

    monkeypatch.setattr(Model, "invoke", capture_model_request)
    try:
        await adapter.create_instance({"channel_id": "web"}, mode=f"agent.{profile}.normal")
        for query in ("Hello", "Thanks"):
            result = await adapter._instance.invoke({"query": query, "conversation_id": session_id})
            assert result["result_type"] == "answer"
    finally:
        await adapter.cleanup()

    expected = [
        (name, heading) for name, heading in _NORMAL_SECTIONS
        if reload_enabled or profile == "code" or name != "context_compression_and_reload"
    ]
    expected_names = [name for name, _ in expected]
    # The Code role starts with prose, while the Work role has an Identity heading.
    expected_headings = [heading for name, heading in expected if profile == "work" or name != "agent_role"]
    assert len(model_requests) == 2
    for section_names, system_messages in model_requests:
        assert section_names == expected_names
        assert len(system_messages) == 1
        headings = re.findall(r"^[ ]{0,3}#[ \t]+(.+)$", system_messages[0], flags=re.MULTILINE)
        assert headings == expected_headings


@pytest.mark.asyncio
@pytest.mark.parametrize("sub_mode", ["normal", "plan"])
@pytest.mark.parametrize("reload_count", [0, 1, 2])
@pytest.mark.parametrize("reload_timing", ["before-first-request", "between-requests"])
async def test_code_reload_keeps_initial_tool_catalogue_in_attachment(
    sub_mode, reload_count, reload_timing, local_agent_config, tmp_path, monkeypatch,
):
    local_agent_config.update(progressive_tool_enabled=True, progressive_tool_optimize=False)
    adapter = interface_code.JiuwenSwarmCodeAdapter()
    session_id = f"catalogue-reload-{tmp_path.name}"
    adapter.mark_as_session_scoped(session_id)
    monkeypatch.setattr(adapter, "set_checkpoint", AsyncMock())
    monkeypatch.setattr(adapter, "_register_mcp_servers_from_config", AsyncMock())
    model_requests = []

    async def capture_model_request(_model, messages, **_kwargs):
        model_requests.append(messages)
        return AssistantMessage(content="Done")

    monkeypatch.setattr(Model, "invoke", capture_model_request)
    try:
        await adapter.create_instance({"channel_id": "web"}, mode=f"agent.code.{sub_mode}")
        live_session = reload_timing == "between-requests"
        if live_session:
            await adapter._instance.invoke({"query": "Hello", "conversation_id": session_id})
        # Cover both a fresh instance and one with an existing attachment
        # snapshot. Reload must not duplicate or move the reusable prefix.
        for _ in range(reload_count):
            await adapter.reload_agent_config(local_agent_config, {})
        query = "Thanks" if live_session else "Hello"
        result = await adapter._instance.invoke({"query": query, "conversation_id": session_id})
        assert result["result_type"] == "answer"
        assert len(model_requests) == (2 if live_session else 1)
        prefixes = []
        for messages in model_requests:
            systems = [message.content for message in messages if message.role == "system"]
            assert len(systems) == 1
            assert all("## Deferred tools available through tool_search" not in text for text in systems)
            catalogues = [message for message in messages if message.role != "system"
                          and isinstance(message.content, str)
                          and "## Deferred tools available through tool_search" in message.content]
            assert len(catalogues) == 1
            first_user = next(i for i, message in enumerate(messages)
                              if message.role == "user" and "Hello" in message.content)
            if sub_mode == "normal":
                # Only ordinary Code uses the grouped prefix layout. Plan
                # mode keeps its existing ungrouped attachment behavior.
                assert messages.index(catalogues[0]) < first_user
                assert "# Runtime Environment Facts" in catalogues[0].content
                assert sum("# Runtime Environment Facts" in message.content for message in messages) == 1
                runtime_messages = [i for i, message in enumerate(messages)
                                    if "# Runtime State" in message.content]
                assert runtime_messages and all(i > first_user for i in runtime_messages)
            prefixes.append(catalogues[0].content)
        if live_session and sub_mode == "normal":
            assert prefixes[1] == prefixes[0]
        tool_names = [card.name for card in adapter._instance.ability_manager.list()]
        assert tool_names.count("tool_search") == 1
        assert tool_names.count("tool_call") == 1
    finally:
        await adapter.cleanup()
