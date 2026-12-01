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

from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
    _fix_todo_status_discipline,
)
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
        self._warned_discipline_miss = False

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
        # 取 builder.language 归一化后的正文；回退时记录命中的原始语言键，写回用该键
        # 保证 builder 实际取到的键是改写后的正文（zh 等别名键不残留旧文）。
        lang = getattr(builder, "language", None) or "cn"
        lang = "cn" if lang in ("cn", "zh") else "en"
        text = content.get(lang)
        lang_key = lang
        if not text:
            lang_key = next((k for k, v in content.items() if v), lang)
            text = content.get(lang_key, "")
        if not isinstance(text, str):
            return
        ctx = PromptRenderContext(
            lang=lang,
            todo_disabled=self._todo_disabled(),
            source_texts={"skill_protocol": text},
        )
        if not ctx.todo_disabled and not self._warned_discipline_miss:
            _, complete = _fix_todo_status_discipline(text, lang)
            if not complete:
                self._warned_discipline_miss = True
                logger.warning(
                    "[FlashSkillProtocolRail] todo 消歧锚点缺失（批量更新句/唯一例外），保留旧句"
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
            # 写回命中的原始语言键（lang_key），其余语言键原样保留。
            new_content = dict(content)
            new_content[lang_key] = next(iter(rendered.content.values()))
            builder.add_section(PromptSection(
                name=rendered.name,
                content=new_content,
                priority=rendered.priority,
                category=category,
            ))


__all__ = ["FlashSkillProtocolRail"]
