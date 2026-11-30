# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash 静态提示词声明式注册表（Flash 静态段的唯一声明式组装入口）。

把「哪些 Deep 段要撤、哪些 Flash 段要补」从散落的各转换 Rail 收敛为**数据**。每个
Flash 自有静态域登记为一个 :class:`FlashPromptBlock`：

- ``owner`` / ``carrier`` / ``supersedes`` —— 声明替换关系（接管哪些 Deep 旧段、以
  何种载体补上）；
- ``enabled_when`` —— 声明门控（todo / subagent 依赖对应工具在位）；
- ``render`` —— 声明「由 :class:`PromptRenderContext` 生成该域全部段」的纯函数。

:func:`reconcile` 按注册表声明式产出 Flash 自有静态段（``PromptSection`` 列表，按段号
升序），是**运行时与离线快照组装的同一实现**——保证运行时与 golden 快照零漂移。

与 ``flash.sections.FLASH_SECTION_REGISTRY``（priority → SectionSpec 领号表，供 snapshot
做归属/载体校验）互补：本注册表回答「怎么生成/替换」，领号表回答「段号归属谁、载体是什么」。

设计说明（对应 ``FlashAgent设计/1.md`` 隐患 2 修正版）：注册表以**域**为单位登记——一个
block 可产多段（safety 一拆四），段名/段号由 ``render`` 产出的
``PromptSection`` 携带，不在此重复声明；``render`` 产 ``tuple[PromptSection, ...]``
而非单个 ``str``，避免「一段一 render 却要共享同一 Deep 源」的割裂。

``supersedes`` 语义为「本域接管/替换的 Deep 旧段名」——不严格等于「全撤」：safety
是撤巨石换多段；response / todo / subagent 是同名迁号改写（``add_section`` 按名
覆盖，无需显式 remove）；tools 是部分剥离（去重规则 / 工具结果末条移入 3xx，源段本体保留）。
具体撤/写动作在 Step 4 各域接管时落地，本表只声明责任归属。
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
    _DIRECTORY_MODEL_CN,
    _DIRECTORY_MODEL_EN,
    _EXEC_PRINCIPLES_CN,
    _EXEC_PRINCIPLES_EN,
    _EXEC_PRIORITY_CN,
    _EXEC_PRIORITY_EN,
    _NAME_EXEC_PRIORITY,
    _NAME_PATH_PERMISSION,
    _PATH_PERMISSION_CN,
    _PATH_PERMISSION_EN,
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

# 440 子代理委派段目标段号（content.subagent 未导出优先级常量，rail 内联 440）。
_PRIO_SUBAGENT = 440
# skill_protocol 段段号（PromptPriority.SKILL_PROTOCOL = 45）。
_PRIO_SKILL_PROTOCOL = 45


@dataclass(frozen=True)
class PromptRenderContext:
    """轻量只读渲染上下文（对应 1.md 隐患 2 修正版）。

    ``lang`` 恒为规范化后的 ``cn`` / ``en``；``enabled_tools`` 是当前工具面的冻结集合，
    供 ``enabled_when`` 门控；``subagent_types`` 是当前可用的子代理类型集合（供 340
    浏览器路由等按类型门控）；``skill_catalog`` / ``persona_override`` 为 7xx/010 动态域
    预留（Step 4 后填充），``extra`` 承载平台注入（供 persona 域未来纳入快照）。
    """

    lang: Literal["cn", "en"] = "cn"
    enabled_tools: frozenset[str] = frozenset()
    subagent_types: frozenset[str] = frozenset()
    skill_catalog: str | None = None
    persona_override: str | None = None
    todo_disabled: bool = False
    # 通用源文本表（段名 → 正文）：动态域的运行时源文本，rail 在调 reconcile 前从
    # builder 取出放入；离线/默认用空表，各 render 从表里取源文本（意见稿影响点四）。
    source_texts: Mapping[str, str] = field(default_factory=dict)
    # relay 域：本轮是否已生成等价的 120 删除规范（决定是否剥 relay 记忆规则 6）。
    deletion_rule_present: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_cn(self) -> bool:
        return self.lang == "cn"


@dataclass(frozen=True)
class FlashPromptBlock:
    """一个 Flash 自有静态域的声明式登记（一域可产多段）。"""

    key: str
    owner: Literal["deep", "flash"] = "flash"
    carrier: Literal["system", "durable", "attachment"] = "system"
    supersedes: tuple[str, ...] = ()
    # 该 block 正常会产出的段名；render 守卫命中（回退保留源段）时按此清理上一轮
    # 已生成、但本轮不再产出的 stale 段，避免新旧指令同时进模型输入（评审 #2）。
    produces: tuple[str, ...] = ()
    enabled_when: Callable[[PromptRenderContext], bool] | None = None
    render: Callable[[PromptRenderContext], tuple[PromptSection, ...]] | None = None


def _resolve_language(language: str) -> str:
    """与 flash rail 的 _resolve_language 语义一致（cn/zh → cn，否则 en）。"""
    return "cn" if language in ("cn", "zh") else "en"


def _section_text(section, language: str) -> str:
    """从 PromptSection 取指定语言正文；键存在但值为空时返回空，不跨语言回退。"""
    content = getattr(section, "content", None)
    if isinstance(content, dict):
        if language in content:
            return str(content[language] or "")
        return str(next((v for v in content.values() if v), ""))
    return str(content or "")


def _tool_enabled(tool: str) -> Callable[[PromptRenderContext], bool]:
    return lambda ctx: tool in ctx.enabled_tools


# ── 各域 render（与 flash 转换 rail / offline 组装同构，输出逐字节一致）──────────────
def _render_safety(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    # 运行时接管：基于当前 builder 上的 safety 段正文转换（保留上游/租户追加的自定义规则，
    # 见 FlashAgent设计/PR1/评审意见.md #6）；离线 reconcile 无 builder，回退 SDK 标准模板。
    if "safety" in ctx.source_texts:
        content = ctx.source_texts["safety"]
    else:
        src = build_safety_section(ctx.lang)
        if src is None:
            raise AssertionError(
                "build_safety_section returned None — upstream safety source missing"
            )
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
    # 410：三矛盾修正正文（修复.md ①-⑤），迁号 + 改写为 06 目标正文。
    cn = ctx.is_cn
    thinking = _THINKING_CN if cn else _THINKING_EN
    targets = (
        (_NAME_THINKING, _PRIO_THINKING, thinking),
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
    """300/330/340 三段 + 独立动态段 browser_routing@345 的 06 目标正文。

    340 只含静态 base；「浏览器任务强制路由」拆为独立动态段（评审 C1）——它依赖
    task_tool 在启用工具面 且 browser_agent 在可用子代理类型里，子代理/工具面一变正文
    就变，若并入静态 340 会被误判静态漂移。任一条件缺失即不注入该动态段。
    """
    cn = ctx.is_cn
    targets = [
        (_NAME_SELECTION, _PRIO_SELECTION, _SELECTION_CN if cn else _SELECTION_EN),
        (_NAME_BASH, _PRIO_BASH, _BASH_CN if cn else _BASH_EN),
        (_NAME_RESULT, _PRIO_RESULT, _RESULT_BASE_CN if cn else _RESULT_BASE_EN),
    ]
    if "task_tool" in ctx.enabled_tools and "browser_agent" in ctx.subagent_types:
        targets.append(
            (
                _NAME_BROWSER_ROUTING,
                _PRIO_BROWSER_ROUTING,
                _BROWSER_ROUTING_CN if cn else _BROWSER_ROUTING_EN,
            )
        )
    return tuple(
        PromptSection(name=name, content={ctx.lang: text}, priority=priority)
        for name, priority, text in targets
    )


def _render_todo(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    """430 todo 纪律段：三段合一正文 + SDK 模型选择说明。

    与运行时 FlashTodoRail._inject_todo_section 使用同一对常量（_TODO_DISCIPLINE_* +
    NO_MODEL_SELECTION_PROMPT），故离线 golden 与运行时逐字节一致。不经过 SDK
    build_todo_section：该路径会叠加 _TODO_NAME_REPLACEMENTS 盲替换，与 flash 已统一
    好的 todo(action=…) 正文重复、且段名/段号与运行时 rail 不一致，故刻意弃用。
    """
    discipline = _TODO_DISCIPLINE_CN if ctx.is_cn else _TODO_DISCIPLINE_EN
    model_note = NO_MODEL_SELECTION_PROMPT.get(ctx.lang, NO_MODEL_SELECTION_PROMPT["cn"])
    text = discipline + model_note
    return (
        PromptSection(
            name=SectionName.TODO,
            content={ctx.lang: text},
            priority=_TODO_SECTION_PRIORITY,
        ),
    )


def _render_subagent(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    """440 子代理委派段（sync 分支正文，与 FlashSubagentRail 同构）。"""
    text = FLASH_TASK_SECTION.get(ctx.lang, FLASH_TASK_SECTION["cn"])
    return (
        PromptSection(
            name=SectionName.TASK_TOOL,
            content={ctx.lang: text},
            priority=_PRIO_SUBAGENT,
        ),
    )


def _render_skill_protocol(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    """skill_protocol 段：todo 纪律消歧 + 旧工具名改写（todo 禁用时删「必须使用 todo」）。

    源正文由 SkillProtocolPromptRail（common）每轮注入（单语言），rail 传入
    ``ctx.source_texts["skill_protocol"]``；守卫命中（锚点缺失）返回空，保留源段。
    """
    if "skill_protocol" not in ctx.source_texts:
        return ()
    source = ctx.source_texts["skill_protocol"]
    if ctx.todo_disabled:
        new_text = _strip_todo_rules(source, ctx.lang)
    else:
        # 消歧（批量更新句删除 + 例外句扩展）→ 工具名改写。
        fixed_text, _ = _fix_todo_status_discipline(source, ctx.lang)
        rewritten = _rewrite_todo_names(fixed_text)
        if rewritten is not None:
            new_text = rewritten
        elif fixed_text != source:
            # 工具名守卫命中但消歧有改动：保留消歧结果（PR 11000 changed 语义）。
            new_text = fixed_text
        else:
            # 工具名守卫命中且消歧无改动：返回空，保留源段。
            new_text = None
    if new_text is None:
        return ()
    return (
        PromptSection(
            name="skill_protocol",
            content={ctx.lang: new_text},
            priority=_PRIO_SKILL_PROTOCOL,
        ),
    )


def _render_relay(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    """relay 尾部包 request_system_prompt：剥重复块 + 记忆块改写，收口到 999。

    源文本由 RuntimePromptRail 每轮以 110 注入（rail 传 ctx.source_texts["relay"]）；
    三步去重：剥 [文件输出约束]（守卫命中整体回退）→ 条件剥记忆规则 6（120 删除规范
    存在时）→ 改旧记忆工具名。content 双语同内容（与 rail 原逻辑一致）。
    """
    if "relay" not in ctx.source_texts:
        return ()
    stripped = _strip_relay_duplicates(ctx.source_texts["relay"])
    if stripped is None:
        # 守卫命中（锚点缺失/布局漂移）——整体回退，后续记忆块改写一并跳过。
        stripped = ctx.source_texts["relay"]
    else:
        # 删除=回收站：仅当本轮已生成等价的 120 删除规范时才删 relay 简版。
        if ctx.deletion_rule_present:
            stripped, _ = _strip_memory_rule6(stripped)
        # 旧记忆工具名 → 统一入口。
        stripped, _ = _rewrite_memory_tool_names(stripped, MEMORY_NAME_REPLACEMENTS)
    return (
        PromptSection(
            name=_SECTION_REQUEST,
            content={"cn": stripped, "en": stripped},
            priority=_PRIO_REQUEST,
        ),
    )


def _render_persona(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    """persona 域的无条件段（020/210）：不依赖 identity 拆分，reconcile 恒产出。

    020/210 是 identity 拆分之外的新段（执行优先级 / 路径权限），无条件注入。
    200/220/400 是 `_rewrite_workspace` 的替换目标（依赖 identity 拆分，源段存在才
    改写），见 `_render_persona_rewrites`——不放进本函数，避免 reconcile 恒产出
    「运行时未拆分 identity 时并不存在」的段，破坏快照 == 运行时（评审意见）。
    """
    cn = ctx.is_cn
    return (
        PromptSection(name=_NAME_EXEC_PRIORITY, content={ctx.lang: _EXEC_PRIORITY_CN if cn else _EXEC_PRIORITY_EN}, priority=_PRIO_EXEC_PRIORITY),
        PromptSection(name=_NAME_PATH_PERMISSION, content={ctx.lang: _PATH_PERMISSION_CN if cn else _PATH_PERMISSION_EN}, priority=_PRIO_PATH_PERMISSION),
    )


def _render_persona_rewrites(ctx: PromptRenderContext) -> tuple[PromptSection, ...]:
    """persona 域的条件段（200/220/400）：依赖 identity 拆分，源段存在才 add。

    这三个是 `_rewrite_workspace` 的替换目标——identity 拆分成功产出同名源段后，rail
    才用本函数的结果覆盖；未拆分（persona 域禁用 / 拆分守卫命中）时源段不存在，
    rail 层跳过 add。不放进 `_render_persona`，避免 reconcile 恒产出运行时不会出现的段。
    """
    cn = ctx.is_cn
    return (
        PromptSection(name="workspace_model", content={ctx.lang: _DIRECTORY_MODEL_CN if cn else _DIRECTORY_MODEL_EN}, priority=200),
        PromptSection(name="output_placement", content={ctx.lang: _WRITE_LOCATION_CN if cn else _WRITE_LOCATION_EN}, priority=220),
        PromptSection(name="execution_principles", content={ctx.lang: _EXEC_PRINCIPLES_CN if cn else _EXEC_PRINCIPLES_EN}, priority=400),
    )


# ── 注册表（顺序即域接管顺序；段内/跨域最终按段号排序）────────────────────────────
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
    FlashPromptBlock(
        key="persona",
        supersedes=("identity",),
        render=_render_persona,
    ),
)


def build_default_context(language: str = "cn") -> PromptRenderContext:
    """构建离线/默认渲染上下文：两工具域（todo/subagent）全开，语言规范化。

    ``subagent_types`` 默认含 general-purpose + browser_agent（flash 默认子代理面）。
    """
    return PromptRenderContext(
        lang=_resolve_language(language),
        enabled_tools=frozenset({"todo", "task_tool"}),
        subagent_types=frozenset({"general-purpose", "browser_agent"}),
    )


def reconcile(ctx: PromptRenderContext) -> list[PromptSection]:
    """按注册表声明式生成 Flash 自有静态段，返回按段号（priority）升序的列表。

    门控域（``enabled_when`` 为 False）跳过；``render`` 为 None 的域跳过（占位登记）。

    每个产出段在返回前都要经过领号表校验：段号必须已在
    ``sections.FLASH_SECTION_REGISTRY`` 登记（``get_section_order`` 未登记即抛
    ``KeyError``），杜绝「注册表产出野号段」——段号单一真相源 = 领号表。
    """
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
