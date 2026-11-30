# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashSkillProtocolRail —— 技能执行规范正文的 flash 侧修正（旧 todo 工具名 → 统一 todo）。

``SkillProtocolPromptRail``（common 层，Deep 与 flash 共用）注入 ``skill_protocol``
段时用的是 Deep 的旧 todo 工具名 ``todo_create`` / ``todo_modify(action="update", …)``；
flash 已把 todo 统一为 ``todo(action=create/list/get/modify)``（``modify`` 下用
``modify_action`` 选 update/delete/cancel/…，见 ``flash/tools/flash_todo.py``），故该段
在 flash 下会与 430「todo 纪律」段冲突（同一操作两套工具名）。

flash 技能域接管成功后，执行规范正文被拆成 730 ``skill_execution_rules``（FlashSkillRail
从 shared 协议段抽取），而 shared ``skill_protocol`` 段由 FlashSectionOrderRail 剥除；
回退原生技能域时则只剩 ``skill_protocol``。两条路径都带旧 todo 工具名，因此本 rail
同时改写这两个段名，确保任一装配路径都不漏。

本 rail 在 common rail 注入之后、审计之前，对上述段正文做**带守卫的定向改写**：
只替换 todo 工具名，不动其余规范（技能加载 / 步骤声明 / 闸门 / 忠实 / 错误处理 /
用户打断等规则逐字保留）。改写带守卫——旧工具名缺失即放弃改写、保留原段，避免上游
改文案时静默失效。不设幂等 flag（源段每轮重注入，须每轮重写）。

优先级：只改正文、不动 priority，与 FlashSectionOrderRail（迁号/剥除）正交。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.flash.prompt.registry import (
    PromptRenderContext,
    _render_skill_protocol,
)

logger = logging.getLogger(__name__)

_SKILL_PROTOCOL_SECTION_NAME = "skill_protocol"


class FlashSkillProtocolRail(DeepAgentRail):
    """flash 侧修正技能执行规范正文里的旧 todo 工具名（不改 priority、不改其它规则）。"""

    # SkillProtocolPromptRail=8 注入之后、审计（FlashPromptAuditRail=2）之前。
    priority = 3
    inherit_to_subagents = False

    def __init__(self, disabled_tools_provider: Any = None) -> None:
        super().__init__()
        self._system_prompt_builder: Any = None
        self._disabled_tools_provider = disabled_tools_provider
        self._warned_guard_miss = False

    def _todo_disabled(self) -> bool:
        """每轮现读禁用工具集，判断 todo 是否被禁（provider 缺省时 false，保持旧行为）。"""
        provider = self._disabled_tools_provider
        if provider is None:
            return False
        try:
            return "todo" in set(provider() or ())
        except Exception:
            return False

    def init(self, agent: Any) -> None:
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        self._system_prompt_builder = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        builder = getattr(ctx.agent, "system_prompt_builder", None) or self._system_prompt_builder
        if builder is None:
            return
        self._system_prompt_builder = builder
        # skill_protocol 段：从 registry 拿（730 段的 todo 工具名改写已移到 FlashSkillRail）。
        self._apply_skill_protocol_section(builder)

    def _apply_skill_protocol_section(self, builder: Any) -> None:
        """skill_protocol 段：由 registry._render_skill_protocol 统一产出（快照 == 运行时）。

        源正文由 SkillProtocolPromptRail（common）每轮注入（单语言），传
        ``ctx.source_texts["skill_protocol"]``；守卫命中（上游已改/锚点缺失）返回空，保留源段。
        """
        section = builder.get_section(_SKILL_PROTOCOL_SECTION_NAME)
        if section is None:
            return
        content = getattr(section, "content", None)
        if not isinstance(content, dict) or not content:
            return
        # 按目标语言取值（builder.language 归一化），取不到再回退任意非空语言键，
        # 不依赖 dict 插入顺序（评审意见：单语言键不应靠 next(iter(...)) 猜测）。
        lang = getattr(builder, "language", None) or "cn"
        lang = "cn" if lang in ("cn", "zh") else "en"
        text = content.get(lang)
        if not text:
            text = next((v for v in content.values() if v), "")
        if not isinstance(text, str):
            return
        norm_lang = lang
        ctx = PromptRenderContext(
            lang=norm_lang,
            todo_disabled=self._todo_disabled(),
            source_texts={"skill_protocol": text},
        )
        category = getattr(section, "category", None)
        rendered_sections = _render_skill_protocol(ctx)
        if not rendered_sections and not self._warned_guard_miss:
            # 守卫命中（锚点缺失/上游改文案）时告警一次，避免静默回退（F5 检视意见）。
            self._warned_guard_miss = True
            logger.warning(
                "[FlashSkillProtocolRail] skill_protocol 改写守卫命中（锚点缺失/上游改文案），"
                "保留原段不盲改"
            )
        for rendered in rendered_sections:
            # 保留源段其余语言键（F3 检视意见）：common rail 注入的可能是多语言段，
            # 只改写目标语言、其余语言原样保留，避免静默丢弃另一语言内容。
            new_content = dict(content)
            new_content.update(rendered.content)
            builder.add_section(PromptSection(
                name=rendered.name,
                content=new_content,
                priority=rendered.priority,
                category=category,
            ))


__all__ = ["FlashSkillProtocolRail"]
