# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashSubagentRail 单元测试：spec 自注入 + flash 调优文案 + 机制复用。

锁定五点：
1. spec 自注入：开关开 → 注入 general-purpose spec 并注册 task_tool
   （flash 专属路径，绕过 interface_deep 的 mode 门控）；已有非 gp spec
   （research/browser/自定义 agent）时共存注入、原 spec 保留——修复
   「subagents 非空即静默不注入 gp」与 agent 模式同配置行为分叉的问题；
2. 开关关（react.subagents.general_agent.enabled 非 true）→ 跳过注册；
3. 工具卡描述与系统提示段为 flash 调优版（并行规则无条件、无强制委派条款），
   refresh_available_agents 刷新后不回退；
4. 已含 general-purpose spec（热重载路径）→ helper 按名去重，不重复注入；
5. CR-1 回归：flash 适配器 ``_build_subagent_rail`` 必须接受 rail 表注册时
   传入的 ``config_base`` 关键字参数（与 ``_build_task_planning_rail`` 同理），
   否则冷启动经 ``_instantiate_rails`` 构建时抛 TypeError。
6. 冷启动 gp 必须继承父级权限 rail（``PermissionInterruptRail``，含
   ``FlashPermissionRail``）——否则 task_tool 派发的子代理 bash 调用不进
   安全引擎（子代理 shell 命令绕过安全引擎拦截）。其余父级 rail 持有
   Agent / PromptBuilder / 工具注册状态，按引用共享会被子代理 init 重绑
   （评审 P1/P2 回归），刻意不下发；用真实 ``create_deep_agent`` +
   ``create_subagent`` + ``ensure_initialized`` 锁定。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.prompts.sections import SectionName
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
from openjiuwen.harness.schema.config import SubAgentConfig

from jiuwenswarm.agents.harness.flash import SlimSysOperationRail
from jiuwenswarm.agents.harness.flash.rails.flash_subagent_rail import (
    FlashSubagentRail,
)


class _FakeBuilder:
    def __init__(self, language: str = "cn") -> None:
        self.language = language
        self.sections: list = []

    def add_section(self, section) -> None:
        self.sections = [s for s in self.sections if s.name != section.name]
        self.sections.append(section)

    def remove_section(self, name) -> None:
        self.sections = [s for s in self.sections if s.name != name]


class _FakeAbilityManager:
    def __init__(self) -> None:
        self.cards: dict = {}

    def add_ability(self, card, tool) -> None:
        self.cards[card.name] = card


class _FakeAgent:
    def __init__(self, subagents: list) -> None:
        self.deep_config = SimpleNamespace(subagents=list(subagents))
        self.ability_manager = _FakeAbilityManager()
        self.system_prompt_builder = _FakeBuilder()


def _make_rail(
    agent: _FakeAgent, inject: bool = True, max_iterations: int | None = None
) -> FlashSubagentRail:
    """走真实构造（含父类全量属性），避免绕过 __init__ 后漏掉
    agent-core 新版 SubagentRail 增设的属性（enable_subagent_runtime 等）。"""
    rail = FlashSubagentRail(
        inject_general_purpose=inject,
        general_purpose_max_iterations=max_iterations,
    )
    rail.init(agent)
    return rail


def _gp_spec() -> SubAgentConfig:
    """已存在的 general-purpose spec（真 SubAgentConfig，helper 去重可识别）。"""
    return SubAgentConfig(
        agent_card=AgentCard(name="general-purpose", description="通用测试子代理"),
        system_prompt="",
    )


def _research_spec() -> SubAgentConfig:
    """非 gp spec：模拟冷启动产物（research/browser/自定义 agent）。"""
    return SubAgentConfig(
        agent_card=AgentCard(name="research_agent", description="研究测试子代理"),
        system_prompt="",
    )


class TestSpecSelfInjection:
    def test_injects_when_empty_and_enabled(self) -> None:
        """空 subagents + 开关开 → 注入 spec 并注册 task_tool（flash 核心路径）。"""
        agent = _FakeAgent([])
        rail = _make_rail(agent, inject=True)

        assert rail.tools, "注入后必须注册工具"
        assert "task_tool" in agent.ability_manager.cards
        # deep_config.subagents 被注入 general-purpose spec
        specs = agent.deep_config.subagents
        assert len(specs) == 1
        assert isinstance(specs[0], SubAgentConfig)
        assert specs[0].agent_card.name == "general-purpose"

    def test_injects_alongside_existing_non_gp_specs(self) -> None:
        """P1 回归：已有非 gp spec（research/browser/自定义 agent）时 gp 仍注入。

        修复前 init 只在 subagents 为空时注入——冷启动带 research/browser/
        自定义 agent 的 flash 会话静默丢失 general-purpose（general_agent
        .enabled=true 被无视），且与 agent 模式同配置行为分叉（agent 模式
        gp 会追加进现有列表）。
        """
        existing = _research_spec()
        agent = _FakeAgent([existing])
        _make_rail(agent, inject=True)

        specs = agent.deep_config.subagents
        names = [spec.agent_card.name for spec in specs]
        # gp 注入头部（helper insert(0)），原 spec 保留
        assert names[0] == "general-purpose"
        assert names.count("general-purpose") == 1
        assert "research_agent" in names
        assert any(spec is existing for spec in specs)
        # task_tool 注册成功，可用类型同时含两种
        assert "task_tool" in agent.ability_manager.cards
        card = agent.ability_manager.cards["task_tool"]
        assert "general-purpose" in card.description
        assert "research_agent" in card.description

    def test_skips_when_disabled(self) -> None:
        """开关关（config 显式非 true）→ 不注入、不注册（对齐 stock 门控语义）。"""
        agent = _FakeAgent([])
        rail = _make_rail(agent, inject=False)

        assert not rail.tools
        assert not agent.deep_config.subagents
        assert "task_tool" not in agent.ability_manager.cards

    def test_injected_spec_carries_general_purpose_max_iterations(self) -> None:
        """general_purpose_max_iterations 必须落到自注入的 gp spec 上。

        flash 的 gp 由 rail 自注入，不经过 interface_deep 的冷启动入参；
        未透传时 gp 会回落到 agent-core 默认轮次，与 react.subagents
        .general_agent.max_iterations 配置分叉。
        """
        agent = _FakeAgent([])
        _make_rail(agent, inject=True, max_iterations=100)

        specs = agent.deep_config.subagents
        assert len(specs) == 1
        assert specs[0].max_iterations == 100

    def test_no_double_injection_when_spec_exists(self) -> None:
        """已含 general-purpose spec（如热重载路径注入过）→ helper 按名去重，不重复注入。"""
        existing = _gp_spec()
        agent = _FakeAgent([existing])
        _make_rail(agent, inject=True)

        specs = agent.deep_config.subagents
        assert len(specs) == 1
        assert specs[0] is existing


class TestFlashDescriptions:
    def test_registers_and_rewrites_description(self) -> None:
        agent = _FakeAgent([_gp_spec()])
        _make_rail(agent)

        card = agent.ability_manager.cards.get("task_tool")
        assert card is not None, "task_tool 必须注册到 ability_manager"
        # flash 调优描述：并行规则无条件存在
        assert "必须在同一条消息中一次性发出全部 task_tool 调用" in card.description
        # available_agents 已格式化进描述
        assert "general-purpose" in card.description
        assert "{available_agents}" not in card.description
        # 不携带 stock 描述的标志性强制条款
        assert "永远不要委托理解" not in card.description

    def test_available_agents_lists_real_tool_face(self) -> None:
        """回归：available_agents 必须列出 rail 继承的文件/bash 工具。

        stock 构建只列 spec.tools（卡片），漏掉 rail 注册的文件工具，导致
        模型误判「子代理没有 read_file/bash」而放弃委派、全单干。
        CR-2 后文案与实际注册严格一致：不再宣称 todo/memory（对应 rail
        不在 spec 注入范围内），文件/bash 工具保留。
        """
        agent = _FakeAgent([_gp_spec()])
        _make_rail(agent)
        card = agent.ability_manager.cards["task_tool"]

        for tool_name in ("read_file", "write_file", "edit_file", "glob", "grep", "bash"):
            assert tool_name in card.description, (
                f"available_agents 必须包含 rail 继承工具 {tool_name}"
            )
        # 语义化能力声明（CLI/文件/调研）
        assert "执行 CLI 命令" in card.description
        # CR-2：不再虚报 todo / memory（对应 rail 不在 gp spec 注入范围）
        assert "todo" not in card.description
        assert "memory" not in card.description

    def test_subagent_spec_gets_flash_filesystem_rail(self) -> None:
        """CR-2 回归：gp spec 的 rails 字段必须包含 SlimSysOperationRail。

        冷启动时 cfg.rails 恒 None（rails 进 _pending_rails 不写
        deep_config），直接依赖会走 stock SysOperationRail fallback——
        gp 子代理获得 list_files/powershell 等主代理没有的工具。
        修复后 _inject_general_purpose_spec 主动构造 flash 变体传入。
        """
        from openjiuwen.harness.rails.sys_operation_rail import SysOperationRail

        from jiuwenswarm.agents.harness.flash import SlimSysOperationRail

        agent = _FakeAgent([])
        _make_rail(agent, inject=True)

        specs = agent.deep_config.subagents
        assert len(specs) == 1
        gp_spec = specs[0]
        # spec 的 rails 字段包含 SlimSysOperationRail（flash 变体）
        spec_rails = getattr(gp_spec, "rails", None) or []
        assert any(isinstance(r, SlimSysOperationRail) for r in spec_rails), (
            "gp spec rails must include SlimSysOperationRail (flash variant), "
            f"got {[type(r).__name__ for r in spec_rails]}"
        )
        # 不含 stock SysOperationRail（flash 变体已满足 isinstance 检查，
        # 工厂不会再 fallback）
        assert not any(
            type(r) is SysOperationRail for r in spec_rails
        ), "gp spec rails should not contain stock SysOperationRail"

    def test_refresh_keeps_flash_description(self) -> None:
        agent = _FakeAgent([_gp_spec()])
        rail = _make_rail(agent)
        card = agent.ability_manager.cards["task_tool"]

        # DisabledToolsRail 刷新路径：不得回退为 stock 文案
        rail.refresh_available_agents(agent)
        assert "必须在同一条消息中一次性发出全部 task_tool 调用" in card.description
        assert "永远不要委托理解" not in card.description
        assert "read_file" in card.description


class TestFlashSection:
    @pytest.mark.asyncio
    async def test_before_model_call_injects_flash_section(self) -> None:
        agent = _FakeAgent([_gp_spec()])
        rail = _make_rail(agent)

        await rail.before_model_call(SimpleNamespace())
        builder: _FakeBuilder = agent.system_prompt_builder
        assert builder.sections, "必须注入 task_tool 提示段"
        section = builder.sections[-1]
        assert section.name == SectionName.TASK_TOOL
        content = section.content["cn"]
        # flash 段标志：按上下文压力自主判断 + 需并行时一次发全 + 单干快路径 carve-out
        assert "按上下文压力自主判断" in content
        assert "在同一条消息中一次性发出全部 task_tool 调用" in content
        assert "直接执行更快" in content
        # 不携带 stock 段的强制委派条款（强模型拖慢源）
        assert "必须委派独立子代理处理，不得用 read_file 自行逐篇读取" not in content

    @pytest.mark.asyncio
    async def test_no_tools_no_section(self) -> None:
        agent = _FakeAgent([])
        rail = _make_rail(agent, inject=False)
        await rail.before_model_call(SimpleNamespace())
        assert not agent.system_prompt_builder.sections


class TestFlashCopyConstants:
    def test_bilingual_copies_present(self) -> None:
        from jiuwenswarm.agents.harness.flash.prompt.content.subagent import (
            FLASH_TASK_SECTION,
            FLASH_TASK_TOOL_DESCRIPTION,
        )

        assert set(FLASH_TASK_SECTION) >= {"cn", "en"}
        assert set(FLASH_TASK_TOOL_DESCRIPTION) >= {"cn", "en"}
        for text in FLASH_TASK_SECTION.values():
            # 用语言无关的参数名 "task_description" 作为正文正确性的标志。
            assert "task_description" in text
            # 440 是独立顶层段，段顶标题必须 H1（# ），与其余 flash 段一致。
            assert text.startswith("# ")
        for text in FLASH_TASK_TOOL_DESCRIPTION.values():
            assert "{available_agents}" in text


class TestRailTableConstruction:
    def test_build_subagent_rail_accepts_config_base_kwarg(self) -> None:
        """CR-1 回归：flash ``_build_subagent_rail`` 必须接受 ``config_base``。

        冷启动 rail 表注册带 ``{"config_base": config_base}`` params，经
        ``_instantiate_rails`` 以 ``build_func(**info.params)`` 关键字调用；
        签名不匹配会抛 ``TypeError: unexpected keyword argument``，导致
        flash 会话冷启动 100% 失败（参考 review CR-1）。
        """
        from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
            JiuwenSwarmFlashAdapter,
        )

        adapter = JiuwenSwarmFlashAdapter()
        # 直接以关键字参数调用，模拟 _instantiate_rails 的调用方式
        rail = adapter._build_subagent_rail(config_base={"react": {}})
        assert isinstance(rail, FlashSubagentRail)

        # 无参调用也应兼容（旧路径 / 测试直接构建）
        rail_no_args = adapter._build_subagent_rail()
        assert isinstance(rail_no_args, FlashSubagentRail)


class _ParentRailsFakeAgent(_FakeAgent):
    """带 ``configured_rails()`` 的父 agent 替身（agent-core DeepAgent 契约）。"""

    def __init__(self, subagents: list, rails: list) -> None:
        super().__init__(subagents)
        self._rails = list(rails)

    def configured_rails(self) -> list:
        return list(self._rails)


class _InheritableRail:
    """默认 ``inherit_to_subagents=True`` 的普通父级 rail 替身（非权限类）。"""

    inherit_to_subagents = True

    def __init__(self, tag: str) -> None:
        self.tag = tag


class _OptOutRail(_InheritableRail):
    """显式 ``inherit_to_subagents=False`` 的父级 rail（如 FlashStateRail）。"""

    inherit_to_subagents = False


class _StatefulInheritableRail(_InheritableRail):
    """init 时把 Agent / PromptBuilder 存到自身实例的父级 rail 替身。

    对应评审 P1（``RuntimePromptRail``）/ P2（``SkillSelectionRail``）：这类 rail
    被 agent-core ``create_subagent`` 按引用下发后，子代理 init 会把共享实例
    的 Agent 绑定改写成子代理。
    """

    def init(self, agent) -> None:
        self.bound_agent = agent
        self.bound_builder = getattr(agent, "system_prompt_builder", None)


class _BrokenRailsFakeAgent(_FakeAgent):
    """``configured_rails()`` 抛错的 agent 替身（降级路径）。"""

    def configured_rails(self):
        raise RuntimeError("boom")


def _gp_rails(agent: _ParentRailsFakeAgent) -> list:
    _make_rail(agent, inject=True)
    specs = agent.deep_config.subagents
    gp = next(s for s in specs if s.agent_card.name == "general-purpose")
    return list(getattr(gp, "rails", None) or [])


def _create_dummy_model() -> Model:
    return Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="test-key",
            api_base="http://test-base",
            verify_ssl=False,
        ),
        model_config=ModelRequestConfig(model="test-model"),
    )


class TestGpInheritsParentRails:
    """冷启动 gp 继承父级权限 rail（子代理绕过安全引擎的修复），且仅继承安全类。

    agent-core ``DeepAgent.create_subagent`` 对未实现 ``fork_for_agent()`` 的
    rail 按**引用**下发；``PermissionInterruptRail`` 明确支持这种共享（契约见
    agent-core ``tool_security_rail.py`` 的 docstring）。其余父级 rail 在 init 时
    持有 Agent / PromptBuilder / 工具注册状态，共享会让子代理把父级实例重绑
    到自己（评审 P1/P2），因此只下发安全类 rail。
    """

    def test_cold_start_gp_inherits_only_security_rails(self) -> None:
        """deep_config.rails 为空 → gp 拿到父级权限 rail，且不拿其它有状态 rail。"""
        from openjiuwen.harness.rails.subagent.subagent_rail import SubagentRail

        class _ParentPermissionRail(PermissionInterruptRail):
            """权限 rail 替身：只验证下发语义，不触发真实权限引擎。"""

            def init(self, agent) -> None:
                self.initialized_agents = getattr(self, "initialized_agents", [])
                self.initialized_agents.append(agent)

        permission = _ParentPermissionRail()
        stateful = _StatefulInheritableRail("runtime_prompt")
        plain = _InheritableRail("plain")
        opt_out = _OptOutRail("state")
        parent_slim = SlimSysOperationRail()
        agent = _ParentRailsFakeAgent(
            [],
            [
                FlashSubagentRail(),  # 父级自身：不得下发（防递归）
                parent_slim,
                stateful,  # 评审 P1/P2：持有 Agent/PromptBuilder，不得共享
                opt_out,
                plain,
                permission,
                permission,  # 同一实例出现两次（pending/registered）
            ],
        )

        rails = _gp_rails(agent)

        assert sum(r is permission for r in rails) == 1, "权限 rail 必须且只能下发一次（同一实例）"
        assert all(r is not stateful for r in rails), "持有 Agent/PromptBuilder 的 rail 不得按引用下发"
        assert all(r is not plain for r in rails), "非安全类 rail 不下发"
        assert all(r is not opt_out for r in rails), "显式 opt-out 的 rail 不下发"
        assert not any(isinstance(r, SubagentRail) for r in rails), "SubagentRail 不得下发（递归）"
        # 文件面 rail 必须为 gp 新建，不复用父实例（父 Slim 的 tools 会被子代理重绑）
        slims = [r for r in rails if isinstance(r, SlimSysOperationRail)]
        assert len(slims) == 1
        assert slims[0] is not parent_slim

    def test_no_parent_rails_keeps_slim_only(self) -> None:
        """旧版 agent-core / 无 ``configured_rails`` 的 agent → 行为同修复前。"""
        rails = _gp_rails(_ParentRailsFakeAgent([], []))
        assert [type(r) for r in rails] == [SlimSysOperationRail]

        # 没有 configured_rails（修复前的 _FakeAgent）
        legacy = _FakeAgent([])
        _make_rail(legacy, inject=True)
        assert [type(r) for r in legacy.deep_config.subagents[0].rails] == [SlimSysOperationRail]

        # configured_rails 读取失败 → 降级，不影响 flash 会话启动
        broken = _BrokenRailsFakeAgent([])
        _make_rail(broken, inject=True)
        assert [type(r) for r in broken.deep_config.subagents[0].rails] == [SlimSysOperationRail]

    def test_warm_config_rails_take_precedence(self) -> None:
        """热重载路径 cfg.rails 非空 → 仍用 cfg.rails，不读父 agent。"""
        cfg_rail = _InheritableRail("from_cfg")
        agent = _ParentRailsFakeAgent([], [_InheritableRail("from_agent")])
        agent.deep_config.rails = [cfg_rail]

        rails = _gp_rails(agent)

        assert cfg_rail in rails
        assert all(getattr(r, "tag", None) != "from_agent" for r in rails)

    def test_real_flash_permission_rail_is_inheritable(self) -> None:
        """真实 ``FlashPermissionRail`` 必须对子代理可继承。

        防止将来有人给它加 ``inherit_to_subagents = False`` 而不更新
        flash 冷启动路径——那会重新打开子代理绕过安全引擎的口子。
        """
        from openjiuwen.harness.rails.subagent.subagent_rail import SubagentRail

        from jiuwenswarm.agents.harness.flash.permissions.flash_permission_rail import (
            FlashPermissionRail,
        )

        assert not issubclass(FlashPermissionRail, SubagentRail)
        assert getattr(FlashPermissionRail, "inherit_to_subagents", True)
        # 收窄后的下发条件：必须是权限 rail（PermissionInterruptRail 子类）
        assert issubclass(FlashPermissionRail, PermissionInterruptRail)

    def test_real_flash_adapter_rails_give_gp_only_security_rails(self) -> None:
        """真实 flash 适配器的 rail 表 → 冷启动 gp 只拿到权限 rail + Slim。

        用 adapter 自己的 ``_build_agent_rails``（冷启动与热重载共用同一份）
        作为父级 rails，锁定"冷启动 gp 拿到 FlashPermissionRail"，并防止
        adapter 侧把权限 rail 换成 opt-out 的变体；同时锁定评审 P1/P2 涉及的
        有状态 rail 类型不被下发。
        """
        from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail

        from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import (
            RuntimePromptRail,
        )
        from jiuwenswarm.agents.harness.flash.permissions.flash_permission_rail import (
            FlashPermissionRail,
        )
        from jiuwenswarm.agents.harness.flash.skill_selection.rail import (
            SkillSelectionRail,
        )
        from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
            JiuwenSwarmFlashAdapter,
        )

        parent_rails = JiuwenSwarmFlashAdapter()._build_agent_rails({}, {}, mode="flash")
        assert any(isinstance(r, FlashPermissionRail) for r in parent_rails), (
            "前提：flash 适配器 rail 表必须含 FlashPermissionRail"
        )
        assert any(isinstance(r, RuntimePromptRail) for r in parent_rails), (
            "前提：flash 适配器 rail 表必须含 RuntimePromptRail（评审 P1 场景）"
        )
        agent = _ParentRailsFakeAgent([], parent_rails)

        rails = _gp_rails(agent)

        gp_perm = [r for r in rails if isinstance(r, FlashPermissionRail)]
        assert len(gp_perm) == 1, (
            f"cold-start gp must inherit FlashPermissionRail, got {[type(r).__name__ for r in rails]}"
        )
        assert gp_perm[0] is next(r for r in parent_rails if isinstance(r, FlashPermissionRail)), (
            "权限 rail 按 agent-core 契约以同一实例下发"
        )
        others = [type(r) for r in rails if type(r) is not FlashPermissionRail]
        assert others == [SlimSysOperationRail], (
            f"gp 只应拿到 SlimSysOperationRail + 权限 rail，got {[type(r).__name__ for r in rails]}"
        )
        # 子代理不得再拿到派发工具（递归）
        assert not any(isinstance(r, FlashSubagentRail) for r in rails)
        # 评审 P1/P2：持有 Agent / PromptBuilder / 工具注册状态的 rail 不下发
        assert not any(isinstance(r, RuntimePromptRail) for r in rails)
        assert not any(isinstance(r, SkillSelectionRail) for r in rails)
        assert not any(isinstance(r, SkillUseRail) for r in rails)

    def test_real_subagent_does_not_rebind_parent_runtime_prompt_rail(self, tmp_path) -> None:
        """评审 P1/P2 真实回归：真实 ``create_subagent`` + ``ensure_initialized`` 后，
        父级 ``RuntimePromptRail`` 仍绑定父 Agent，下一轮主代理的提示词更新
        只写进父级 builder；gp 拿不到父级的工具注册类 rail。"""

        async def _run() -> None:
            from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import (
                RuntimePromptRail,
            )
            from jiuwenswarm.agents.harness.flash.permissions.flash_permission_rail import (
                FlashPermissionRail,
            )
            from jiuwenswarm.agents.harness.flash.skill_selection.rail import (
                SkillSelectionRail,
            )

            await Runner.start()
            try:
                permission = FlashPermissionRail.create()
                runtime_rail = RuntimePromptRail()
                parent = create_deep_agent(
                    model=_create_dummy_model(),
                    card=AgentCard(name="parent", description="test"),
                    system_prompt="parent prompt A",
                    workspace=str(tmp_path),
                    rails=[FlashSubagentRail(), permission, runtime_rail],
                    add_general_purpose_agent=False,
                )
                await parent.ensure_initialized()
                parent_builder = parent.system_prompt_builder
                assert runtime_rail._agent is parent  # 前提：父级已完成初始化

                gp = parent.create_subagent("general-purpose", "sub-p1")
                await gp.ensure_initialized()

                # 评审 P1：子代理初始化不得重绑父级 RuntimePromptRail
                assert runtime_rail._agent is parent
                assert runtime_rail.system_prompt_builder is parent_builder
                assert runtime_rail.system_prompt_builder is not gp.system_prompt_builder
                gp_rails = gp.configured_rails()
                assert not any(r is runtime_rail for r in gp_rails), (
                    f"父级 RuntimePromptRail 不得下发，got {[type(r).__name__ for r in gp_rails]}"
                )
                # 安全修复不回退：gp 必须拿到父级权限 rail（同一实例）
                assert any(r is permission for r in gp_rails)
                # 评审 P2：gp 不得拿到父级工具注册类 rail（skill 检索）
                assert not any(isinstance(r, SkillSelectionRail) for r in gp_rails)

                # 下一轮：主代理的 per-request 提示词只进父级 builder
                runtime_rail.set_request_system_prompt("REQUEST-PROMPT-B")
                await runtime_rail.before_model_call(AgentCallbackContext(parent))
                parent_section = parent_builder.get_section("request_system_prompt")
                assert parent_section is not None, "主代理下一轮提示词必须更新"
                assert "REQUEST-PROMPT-B" in str(parent_section.content)
                # 最终系统提示词：主代理含新一轮提示，子代理不含
                assert "REQUEST-PROMPT-B" in parent_builder.build()
                assert "REQUEST-PROMPT-B" not in gp.system_prompt_builder.build()
                assert gp.system_prompt_builder.get_section("request_system_prompt") is None
            finally:
                await Runner.stop()

        asyncio.run(_run())
