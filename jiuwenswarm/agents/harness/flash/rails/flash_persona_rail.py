# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.flash.prompt.content.persona import (
    _ARTIFACT_PRESENTATION_CN,
    _ARTIFACT_PRESENTATION_EN,
    _IDENTITY_BLOCKS_CN,
    _IDENTITY_BLOCKS_EN,
    _INTRO_NAME,
    _INTRO_TITLE_CN,
    _INTRO_TITLE_EN,
    _NAME_ARTIFACT_PRESENTATION,
    _PRIO_ARTIFACT_PRESENTATION,
    _PRIO_ENV_RESIDUAL,
    _SECTION_IDENTITY,
    _build_env_residual_entity,
    _split_identity,
)
from jiuwenswarm.agents.harness.flash.prompt.registry import (
    PromptRenderContext,
    _render_persona,
    _render_persona_rewrites,
)

logger = logging.getLogger(__name__)

# 本 rail 拆分产出的全部段名（回滚用，评审 #4）：restore 时移除这些派生段、恢复原始
# identity。含 intro（仍叫 identity@0）与 _inject_* 新增的三段。
_PERSONA_PRODUCED_NAMES: tuple[str, ...] = (
    "identity",              # intro @0（同名于源段，拆分后重新 add）
    "execution_priority",    # 020
    "path_permission",       # 210
    "workspace_model",       # 200
    "output_placement",      # 220
    "execution_principles",  # 400
    "artifact_presentation",  # 530（420 + 460 合并）
    "runtime_environment",   # 1001（Python 库与权限）
)


class FlashPersonaRail(DeepAgentRail):
    """拆分 identity 巨石段为 000/200/210/220/400/420/460（零内容损失）。"""

    # identity 段构造期一次性构建，本 rail 只需在任意一次 before_model_call 拆一次即可；
    # 与 FlashSkillRail（每轮重做 skills 翻牌）不同，identity 不每轮重建，故取任意优先级，
    # 只要不依赖其它 rail 对 identity 的写入。放在 RuntimePromptRail(5) 之后、audit(2) 之前。
    priority = 4
    inherit_to_subagents = False

    def __init__(self) -> None:
        super().__init__()
        self._system_prompt_builder: Any = None
        # 已拆分过的 builder 对象引用。按 builder 而非实例级 bool 判断：热重载会重建
        # system_prompt_builder 并重新带入完整 identity 巨石段，实例级 flag 会阻止对新
        # builder 再次拆分，导致闪回未拆分的巨石提示词。存引用（非 id()）防地址复用误判。
        self._split_builder_id: Any | None = None
        # 拆分前的原始 identity 段快照（name, priority, content），restore 用（评审 #4）。
        self._original_identity: tuple[str, int, Any] | None = None

    def init(self, agent: Any) -> None:
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        self._system_prompt_builder = None
        # 评审 P2-2：释放 builder 引用与拆分快照，避免热重载后旧 builder/正文被强引用钉住。
        self._split_builder_id = None
        self._original_identity = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        builder = (
            getattr(ctx.agent, "system_prompt_builder", None)
            or self._system_prompt_builder
        )
        self.apply(builder)

    def apply(self, builder: Any) -> None:
        """Apply the identity transform without owning Rail callback registration."""
        if builder is None:
            return
        self._system_prompt_builder = builder
        self._maybe_split_identity(builder)

    def _maybe_split_identity(self, builder: Any) -> None:
        """按 builder 身份幂等拆分：同一 builder 拆一次；新 builder 重新拆分。

        拆分成功后记录 builder 对象引用，避免 intro 段仍叫 ``identity``（priority 0）
        导致每轮重复命中守卫打 warning；热重载重建 builder 后对象变化，会重新
        走拆分流程（新 builder 的 identity 段是重新构造的完整巨石）。
        """
        if self._split_builder_id is builder:
            return
        section = self._get_section(builder, _SECTION_IDENTITY)
        if section is None:
            return

        content = self._extract_content(section, builder)
        language = self._resolve_language(builder)
        blocks = _IDENTITY_BLOCKS_CN if language == "cn" else _IDENTITY_BLOCKS_EN
        split = _split_identity(content, blocks)
        if split is None:
            # 拆分成功后已记录 _split_builder_id，后续调用不会走到这里；
            # 能到这里的 None 只有首轮真实守卫命中（标题缺失/乱序）——需告警并保留原生段。
            logger.warning(
                "[FlashPersonaRail] identity 拆分命中守卫（标题缺失/乱序），保留原生 identity 段原样"
            )
            return

        # 保存原始 identity 段快照（name/priority/content），供 restore 回滚（评审 #4）。
        self._original_identity = (
            str(section.name),
            int(getattr(section, "priority", 0) or 0),
            getattr(section, "content", None),
        )
        builder.remove_section(_SECTION_IDENTITY)
        intro_title = _INTRO_TITLE_CN if language == "cn" else _INTRO_TITLE_EN
        for name, priority, text in split:
            # 000 身份：intro 原以正文开头、无标题，按语言补 H1（cn「# 身份」/ en「# Identity」）。
            if name == _INTRO_NAME and text.strip() and not text.lstrip().startswith("#"):
                text = intro_title + "\n\n" + text
            # 210 运行环境残留 → 独立实体「Python 库与权限」（一次性裁剪：库清单 + 沙箱权限），
            # 迁到 1001 与 env@1000 并列；丢弃与 env 重复的平台/Shell/命令表。
            elif name == "runtime_environment":
                text = _build_env_residual_entity(text, language)
                priority = _PRIO_ENV_RESIDUAL
            # 420 产物格式偏好 / 460 文件发送 → 已并入 530 产物展示，不再单独注入。
            elif name in ("artifact_format", "file_delivery"):
                continue
            builder.add_section(PromptSection(
                name=name,
                content={language: text},
                priority=priority,
            ))
        # 530 产物展示：420 + 460 合并后的硬编码正文（独立于 identity 拆分内容）。
        builder.add_section(PromptSection(
            name=_NAME_ARTIFACT_PRESENTATION,
            content={
                language: _ARTIFACT_PRESENTATION_CN if language == "cn" else _ARTIFACT_PRESENTATION_EN,
            },
            priority=_PRIO_ARTIFACT_PRESENTATION,
        ))
        # 静态段从 registry 拿：020/210 无条件注入；200/220/400 依赖 identity 拆分，
        # 源段存在才 add（保留 _rewrite_workspace 的存在性守卫语义）。
        ctx = PromptRenderContext(lang=language)
        for section in _render_persona(ctx):
            builder.add_section(section)
        for section in _render_persona_rewrites(ctx):
            if self._get_section(builder, section.name) is None:
                continue
            builder.add_section(section)
        self._split_builder_id = builder

    def restore(self, builder: Any) -> None:
        """撤销本 rail 的拆分（评审 #4）：移除派生段、恢复原始 identity、重置幂等状态。

        幂等：原始快照为 None（从未拆分 / 守卫回退 / 已回滚）时是 no-op——尤其不能
        在「从未拆分」时把源 identity 段当成派生段误删（源段名与 intro 同名）。
        快照与 builder 绑定（评审 #1）：热重载重建 builder 后，旧快照属于旧 builder，
        不能把旧身份段写进新 builder、覆盖刚更新的身份/环境/自定义指令——此时清旧快照、
        保留新原文。
        """
        if builder is None or self._original_identity is None:
            return
        if self._split_builder_id is not None and self._split_builder_id is not builder:
            # 快照来自旧 builder（热重载重建）：保留新 builder 原样，清掉旧快照。
            self._split_builder_id = None
            self._original_identity = None
            return
        for name in _PERSONA_PRODUCED_NAMES:
            if self._get_section(builder, name) is not None:
                builder.remove_section(name)
        name, priority, content = self._original_identity
        builder.add_section(PromptSection(name=name, content=content, priority=priority))
        self._split_builder_id = None
        self._original_identity = None

    @staticmethod
    def _get_section(builder: Any, name: str) -> Any | None:
        get_section = getattr(builder, "get_section", None)
        if not callable(get_section):
            return None
        try:
            return get_section(name)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _extract_content(section: Any, builder: Any) -> str:
        content = getattr(section, "content", None)
        if isinstance(content, dict):
            language = getattr(builder, "language", None) or "cn"
            language = "cn" if language in ("cn", "zh") else "en"
            value = content.get(language)
            if not value:
                value = next((v for v in content.values() if v), "")
            return str(value)
        return str(content or "")

    @staticmethod
    def _resolve_language(builder: Any) -> str:
        language = getattr(builder, "language", None) or "cn"
        return "cn" if language in ("cn", "zh") else "en"


__all__ = ["FlashPersonaRail", "_split_identity"]
