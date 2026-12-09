# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash 静态段声明式注册表：各域登记为 FlashPromptBlock，reconcile 统一产出。

运行时与离线快照共用 reconcile，保证零漂移；段号单一真相源在 sections.FLASH_SECTION_REGISTRY。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.prompts.sections import SectionName
from openjiuwen.harness.prompts.sections.safety import build_safety_section
from openjiuwen.harness.prompts.sections.todo import NO_MODEL_SELECTION_PROMPT

from jiuwenswarm.agents.harness.flash.prompt.content.response import (
    _FINAL_CN,
    _FINAL_EN,
    _LANGUAGE_CN,
    _LANGUAGE_EN,
    _MODEL_CN,
    _MODEL_EN,
    _NAME_FINAL,
    _NAME_LANGUAGE,
    _NAME_MODEL,
    _NAME_RESPONSE,
    _NAME_THINKING,
    _PRIO_FINAL,
    _PRIO_LANGUAGE,
    _PRIO_MODEL,
    _PRIO_RESPONSE,
    _PRIO_THINKING,
    _RESPONSE_CN,
    _RESPONSE_EN,
    _THINKING_CN,
    _THINKING_EN,
)
from jiuwenswarm.agents.harness.flash.prompt.content.persona import (
    _ARTIFACT_DISPLAY_CN,
    _ARTIFACT_DISPLAY_EN,
    _DIRECTORY_MODEL_CN,
    _DIRECTORY_MODEL_EN,
    _EXEC_PRINCIPLES_CN,
    _EXEC_PRINCIPLES_EN,
    _EXEC_PRIORITY_CN,
    _EXEC_PRIORITY_EN,
    _NAME_ARTIFACT_DISPLAY,
    _NAME_EXEC_PRIORITY,
    _NAME_PATH_PERMISSION,
    _PATH_PERMISSION_CN,
    _PATH_PERMISSION_EN,
    _PRIO_ARTIFACT_DISPLAY,
    _PRIO_EXEC_PRIORITY,
    _PRIO_PATH_PERMISSION,
    _WRITE_LOCATION_CN,
    _WRITE_LOCATION_EN,
)
from jiuwenswarm.agents.harness.flash.prompt.content.memory_names import (
    MEMORY_NAME_REPLACEMENTS,
)
from jiuwenswarm.agents.harness.flash.prompt.content.relay import (
    _PRIO_REQUEST,
    _SECTION_REQUEST,
    _rewrite_memory_tool_names,
    _strip_memory_rule6,
    _strip_relay_duplicates,
)
from jiuwenswarm.agents.harness.flash.prompt.content.safety import (
    _ANCHORS_CN,
    _ANCHORS_EN,
    _SAFETY_PRODUCED_NAMES,
    _transform_safety,
)
from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
    _REFERENCE_ON_DEMAND_CN,
    _REFERENCE_ON_DEMAND_EN,
    _fix_todo_status_discipline,
    _rewrite_todo_names,
    _strip_todo_rules,
)
from jiuwenswarm.agents.harness.flash.prompt.content.subagent import FLASH_TASK_SECTION
from jiuwenswarm.agents.harness.flash.prompt.content.todo import (
    _TODO_DISCIPLINE_CN,
    _TODO_DISCIPLINE_EN,
    _TODO_SECTION_PRIORITY,
)
from jiuwenswarm.agents.harness.flash.prompt.content.tools import (
    _BASH_CN,
    _BASH_EN,
    _NAME_BASH,
    _NAME_BROWSER_ROUTING,
    _NAME_RESULT,
    _NAME_SELECTION,
    _PRIO_BASH,
    _PRIO_BROWSER_ROUTING,
    _PRIO_RESULT,
    _PRIO_SELECTION,
    _BROWSER_ROUTING_CN,
    _BROWSER_ROUTING_EN,
    _RESULT_BASE_CN,
    _RESULT_BASE_EN,
    _SELECTION_CN,
    _SELECTION_EN,
)
from jiuwenswarm.agents.harness.flash.sections import get_section_order

__all__ = [
    "FLASH_PROMPT_REGISTRY",
    "FlashPromptBlock",
    "PromptRenderContext",
    "_render_persona_rewrites",
    "build_default_context",
    "reconcile",
]

_PRIO_SUBAGENT = 440
_PRIO_SKILL_PROTOCOL = 45


@dataclass(frozen=True)
class PromptRenderContext:
    """渲染上下文：lang 恒为 cn/en；enabled_tools/subagent_types 供门控。"""

    lang: Literal["cn", "en"] = "cn"
    enabled_tools: frozenset[str] = frozenset()
    subagent_types: frozenset[str] = frozenset()
    skill_catalog: str | None = None
    persona_override: str | None = None
    todo_disabled: bool = False
    # 动态域运行时源文本（段名 → 正文）；离线/默认空表。
    source_texts: Mapping[str, str] = field(default_factory=dict)
    # 本轮是否已生成等价 120 删除规范（决定是否剥 relay 记忆规则 6）。
    deletion_rule_present: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_cn(self) -> bool:
        return self.lang == "cn"


@dataclass(frozen=True)
class FlashPromptBlock:
    """一个 Flash 自有静态域的声明式登记。"""

    key: str
    owner: Literal["deep", "flash"] = "flash"
    carrier: Literal["system", "durable", "attachment"] = "system"
    supersedes: tuple[str, ...] = ()
    # render 守卫命中时按此清理上一轮产出的 stale 段（评审 #2）。
    produces: tuple[str, ...] = ()
    enabled_when: Callable[[PromptRenderContext], bool] | None = None
    render: Callable[[PromptRenderContext], tuple[PromptSection, ...]] | None = None


def _resolve_language(language: str) -> str:
    return "cn" if language in ("cn", "zh") else "en"


def _section_text(section, language: str) -> str:
    content = getattr(section, "content", None)
    if isinstance(content, dict):
        if language in content:
            return str(content[language] or "")
        return str(next((v for v in content.values() if v), ""))
    return str(content or "")


def _tool_enabled(tool: str) -> Callable[[PromptRenderContext], bool]:
    return lambda ctx: tool in ctx.enabled_tools


def _render_safety(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    # 运行时用 builder 正文（保留租户追加）；离线回退 SDK 模板。
    if "safety" in ctx.source_texts:
        content = ctx.source_texts["safety"]
    else:
        src = build_safety_section(ctx.lang)
        if src is None:
            raise AssertionError("build_safety_section returned None — upstream safety source missing")
        content = _section_text(src, ctx.lang)
    anchors = _ANCHORS_CN if ctx.is_cn else _ANCHORS_EN
    result = _transform_safety(content, anchors)
    if result is None:
        raise AssertionError(
            "safety transform guard hit — current safety content drifted or carries "
            "unrecognized extensions; flash split/rewrite anchors no longer match"
        )
    return tuple(
        PromptSection(name=name, content={ctx.lang: text}, priority=priority)
        for name, priority, text in result
    )


def _render_response(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    cn = ctx.is_cn
    targets = (
        (_NAME_THINKING, _PRIO_THINKING, _THINKING_CN if cn else _THINKING_EN),
        (_NAME_LANGUAGE, _PRIO_LANGUAGE, _LANGUAGE_CN if cn else _LANGUAGE_EN),
        (_NAME_RESPONSE, _PRIO_RESPONSE, _RESPONSE_CN if cn else _RESPONSE_EN),
        (_NAME_FINAL, _PRIO_FINAL, _FINAL_CN if cn else _FINAL_EN),
        (_NAME_MODEL, _PRIO_MODEL, _MODEL_CN if cn else _MODEL_EN),
    )
    return tuple(
        PromptSection(name=name, content={ctx.lang: text}, priority=priority)
        for name, priority, text in targets
    )


def _render_tools(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    cn = ctx.is_cn
    targets = [
        (_NAME_SELECTION, _PRIO_SELECTION, _SELECTION_CN if cn else _SELECTION_EN),
        (_NAME_BASH, _PRIO_BASH, _BASH_CN if cn else _BASH_EN),
        (_NAME_RESULT, _PRIO_RESULT, _RESULT_BASE_CN if cn else _RESULT_BASE_EN),
    ]
    # browser_routing 是动态段：依赖 task_tool + browser_agent，条件注入。
    if "task_tool" in ctx.enabled_tools and "browser_agent" in ctx.subagent_types:
        targets.append(
            (_NAME_BROWSER_ROUTING, _PRIO_BROWSER_ROUTING,
             _BROWSER_ROUTING_CN if cn else _BROWSER_ROUTING_EN)
        )
    return tuple(
        PromptSection(name=name, content={ctx.lang: text}, priority=priority)
        for name, priority, text in targets
    )


def _render_todo(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    # 弃用 SDK build_todo_section（其 _TODO_NAME_REPLACEMENTS 盲替换与 flash 已统一的 todo(action=…) 重复）。
    discipline = _TODO_DISCIPLINE_CN if ctx.is_cn else _TODO_DISCIPLINE_EN
    model_note = NO_MODEL_SELECTION_PROMPT.get(ctx.lang, NO_MODEL_SELECTION_PROMPT["cn"])
    return (
        PromptSection(
            name=SectionName.TODO,
            content={ctx.lang: discipline + model_note},
            priority=_TODO_SECTION_PRIORITY,
        ),
    )


def _render_subagent(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    text = FLASH_TASK_SECTION.get(ctx.lang, FLASH_TASK_SECTION["cn"])
    return (
        PromptSection(
            name=SectionName.TASK_TOOL,
            content={ctx.lang: text},
            priority=_PRIO_SUBAGENT,
        ),
    )


def _render_skill_protocol(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    # 消歧（批量句删除 + 例外扩展）→ 工具名改写；todo 禁用时删「必须使用 todo」。
    # 守卫命中（new_text is None）返回空，保留源段。
    if "skill_protocol" not in ctx.source_texts:
        return ()
    source = ctx.source_texts["skill_protocol"]
    if ctx.todo_disabled:
        new_text = _strip_todo_rules(source, ctx.lang)
    else:
        fixed_text, _ = _fix_todo_status_discipline(source, ctx.lang)
        rewritten = _rewrite_todo_names(fixed_text)
        if rewritten is not None:
            new_text = rewritten
        elif fixed_text != source:
            # 工具名守卫命中但消歧有改动：保留消歧结果（PR 11000 changed 语义）。
            new_text = fixed_text
        else:
            new_text = None
    if new_text is None:
        return ()
    # 改动7：参考按需读，追加到 skill_protocol 段末尾（纯提示词，不依赖 skill 文档改动）。
    ref = _REFERENCE_ON_DEMAND_CN if ctx.is_cn else _REFERENCE_ON_DEMAND_EN
    new_text = new_text + ref
    return (
        PromptSection(
            name="skill_protocol",
            content={ctx.lang: new_text},
            priority=_PRIO_SKILL_PROTOCOL,
        ),
    )


def _render_relay(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    # 三步去重：剥 [文件输出约束] → 条件剥记忆规则 6 → 改旧记忆工具名。
    if "relay" not in ctx.source_texts:
        return ()
    stripped = _strip_relay_duplicates(ctx.source_texts["relay"])
    if stripped is None:
        # 守卫命中（锚点缺失）——整体回退。
        stripped = ctx.source_texts["relay"]
    else:
        if ctx.deletion_rule_present:
            stripped, _ = _strip_memory_rule6(stripped)
        stripped, _ = _rewrite_memory_tool_names(stripped, MEMORY_NAME_REPLACEMENTS)
    return (
        PromptSection(
            name=_SECTION_REQUEST,
            content={"cn": stripped, "en": stripped},
            priority=_PRIO_REQUEST,
        ),
    )


def _render_persona(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    # 无条件段 020/210；200/220/400 是条件段（依赖 identity 拆分），见 _render_persona_rewrites。
    cn = ctx.is_cn
    return (
        PromptSection(
            name=_NAME_EXEC_PRIORITY,
            content={ctx.lang: _EXEC_PRIORITY_CN if cn else _EXEC_PRIORITY_EN},
            priority=_PRIO_EXEC_PRIORITY,
        ),
        PromptSection(
            name=_NAME_PATH_PERMISSION,
            content={ctx.lang: _PATH_PERMISSION_CN if cn else _PATH_PERMISSION_EN},
            priority=_PRIO_PATH_PERMISSION,
        ),
    )


def _render_persona_rewrites(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    # 条件段 200/220/400/530：源段（identity 拆分后）存在才 add，reconcile 不产出。
    # 530 整段替换 identity 拆出的「产物格式偏好 + 文件发送」合并块（原 420/460）。
    cn = ctx.is_cn
    return (
        PromptSection(
            name="workspace_model",
            content={ctx.lang: _DIRECTORY_MODEL_CN if cn else _DIRECTORY_MODEL_EN},
            priority=200,
        ),
        PromptSection(
            name="output_placement",
            content={ctx.lang: _WRITE_LOCATION_CN if cn else _WRITE_LOCATION_EN},
            priority=220,
        ),
        PromptSection(
            name="execution_principles",
            content={ctx.lang: _EXEC_PRINCIPLES_CN if cn else _EXEC_PRINCIPLES_EN},
            priority=400,
        ),
        PromptSection(
            name=_NAME_ARTIFACT_DISPLAY,
            content={ctx.lang: _ARTIFACT_DISPLAY_CN if cn else _ARTIFACT_DISPLAY_EN},
            priority=_PRIO_ARTIFACT_DISPLAY,
        ),
    )


FLASH_PROMPT_REGISTRY: tuple[FlashPromptBlock, ...] = (
    FlashPromptBlock(
        key="safety",
        supersedes=("safety",),
        produces=_SAFETY_PRODUCED_NAMES,
        render=_render_safety,
    ),
    FlashPromptBlock(
        key="response",
        supersedes=(
            "thinking_discipline",
            "language_output",
            "response",
            "final_visible_reply",
            "runtime.model_answer_policy",
        ),
        render=_render_response,
    ),
    FlashPromptBlock(
        key="tools",
        supersedes=("tools", "execution_principles"),
        render=_render_tools,
    ),
    FlashPromptBlock(
        key="todo",
        supersedes=("todo",),
        enabled_when=_tool_enabled("todo"),
        render=_render_todo,
    ),
    FlashPromptBlock(
        key="subagent",
        supersedes=("task_tool",),
        enabled_when=_tool_enabled("task_tool"),
        render=_render_subagent,
    ),
    FlashPromptBlock(
        key="skill_protocol",
        supersedes=("skill_protocol",),
        render=_render_skill_protocol,
    ),
    FlashPromptBlock(
        key="relay",
        supersedes=("request_system_prompt",),
        render=_render_relay,
    ),
    # persona 不可接管：render 只产 020/210；200/220/400 由 FlashPersonaRail 装配，
    # 加入 TAKEOVERABLE_DOMAINS 会 remove identity 只补两段、人格正文消失。
    FlashPromptBlock(
        key="persona",
        supersedes=("identity",),
        render=_render_persona,
    ),
)


def build_default_context(language: str = "cn") -> PromptRenderContext:
    """离线/默认上下文：todo + task_tool 全开，subagent 含 general-purpose + browser_agent。"""
    return PromptRenderContext(
        lang=_resolve_language(language),
        enabled_tools=frozenset({"todo", "task_tool"}),
        subagent_types=frozenset({"general-purpose", "browser_agent"}),
    )


def reconcile(ctx: PromptRenderContext) -> list[PromptSection]:
    """按注册表产出静态段，按段号升序；每段须在领号表登记，否则 KeyError。"""
    sections: list[PromptSection] = []
    for block in FLASH_PROMPT_REGISTRY:
        if block.enabled_when is not None and not block.enabled_when(ctx):
            continue
        if block.render is not None:
            sections.extend(block.render(ctx))
    sections.sort(key=lambda section: section.priority)
    for section in sections:
        get_section_order(int(section.priority))
    return sections
