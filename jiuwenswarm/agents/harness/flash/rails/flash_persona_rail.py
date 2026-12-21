# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging
import re
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.flash.prompt.content.persona import (
    PersonaIntroSection,
    PersonaFallbackIdentity,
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

# 与原始 identity 异名的派生段。回滚或重新拆分前需要清理这些段。
_PERSONA_DERIVED_NAMES: tuple[str, ...] = (
    "execution_priority",    # 020
    "path_permission",       # 210
    "workspace_model",       # 200
    "output_placement",      # 220
    "execution_principles",  # 400
    "artifact_presentation",  # 530（420 + 460 合并）
    "runtime_environment",   # 1001（Python 库与权限）
)


# H1/H2 标题行（块边界）：同级（##）或更高层级（#）。
_HEADER_LINE_RE = re.compile(r"(?m)^#{1,2}\s")


def _strip_merged_artifact_blocks(content: str, language: str) -> str:
    """剥掉 raw identity 里已并入 530 的 420/460 块（按各自块边界，不误删其它段）。

    ``_split_identity`` 命中守卫（标题缺失/乱序）时走回退，raw identity 可能仍带
    420/460 旧正文（含与 530 冲突的旧 target_channels 默认描述）。这里分别剥除
    420（## 产物格式偏好）与 460（## 文件发送）两块：每块从自身块头到下一个
    H1/H2 标题行（不看是否登记，含未登记的同级标题），乱序时也不连带删掉其它段。
    """
    if not content:
        return content
    artifact = "## 产物格式偏好" if language == "cn" else "## Artifact Format Preference"
    file_delivery = "## 文件发送" if language == "cn" else "## Sending Files"
    ranges: list[tuple[int, int]] = []
    for target in (artifact, file_delivery):
        start = content.find(target)
        if start < 0:
            continue
        # 边界 = 下一个 H1/H2 标题行，否则到文末。
        m = _HEADER_LINE_RE.search(content, start + len(target))
        end = m.start() if m else len(content)
        ranges.append((start, end))
    if not ranges:
        return content
    result = content
    for start, end in sorted(ranges, reverse=True):
        result = result[:start] + result[end:]
    return result.rstrip() + "\n"


class FlashPersonaRail(DeepAgentRail):
    """拆分 identity 巨石段为 000/200/210/220/400/420/460（零内容损失）。"""

    # SDK 每次 invoke 重写 identity，同一 invoke 的模型调用可复用拆分结果。
    # 放在 RuntimePromptRail(5) 之后、audit(2) 之前。
    priority = 4
    inherit_to_subagents = False

    def __init__(self) -> None:
        super().__init__()
        self._system_prompt_builder: Any = None
        # 产物与快照绑定实际 builder，热重载时不会覆盖新 builder 的 identity。
        self._applied_builder: Any | None = None
        # 本次拆分前的源 identity 段快照（name, priority, content），供关闭 Persona 时恢复。
        self._original_identity: tuple[str, int, Any] | None = None
        self._fallback_language: str | None = None

    def init(self, agent: Any) -> None:
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        self._system_prompt_builder = None
        # 评审 P2-2：释放 builder 引用与拆分快照，避免热重载后旧 builder/正文被强引用钉住。
        self._applied_builder = None
        self._original_identity = None
        self._fallback_language = None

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
        """复用当前拆分结果，SDK 写回原始 identity 后按新内容拆分。"""
        section = self._get_section(builder, _SECTION_IDENTITY)
        if section is None:
            return
        if self._applied_builder is builder and isinstance(section, PersonaIntroSection):
            return

        content = self._extract_content(section, builder)
        language = self._resolve_language(builder)
        blocks = _IDENTITY_BLOCKS_CN if language == "cn" else _IDENTITY_BLOCKS_EN
        split = _split_identity(content, blocks)
        if split is None:
            self._apply_fallback(builder, language)
            return

        # 新段可拆分后再替换，避免先清理静态规则再因守卫退出。
        self.restore(builder)
        # 保存当前源 identity 段，包括 SDK 写回的最新内容。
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
            section_type = PersonaIntroSection if name == _INTRO_NAME else PromptSection
            builder.add_section(section_type(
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
        self._applied_builder = builder

    def _apply_fallback(self, builder: Any, language: str) -> None:
        """保留最新原文和独立静态规则，清掉依赖旧正文的派生段。"""
        if self._applied_builder is builder and self._fallback_language == language:
            # 仅当当前 identity 仍是上一轮生成的回退段时复用；SDK 重写新原文（普通
            # PromptSection）时须继续重新剥除，避免旧 460 与新注入的 530 并存。
            section = self._get_section(builder, _SECTION_IDENTITY)
            if isinstance(section, PersonaFallbackIdentity):
                return
        self.restore(builder)
        # 420/460 已并入 530：回退时仍注入 530（意见一/意见二修正对回退路径同样生效），
        # 并剥掉 raw identity 里的 420/460 块，避免旧正文（如 target_channels 默认描述）
        # 与 530 冲突。原文快照存 _original_identity，关闭 Persona 时可恢复。
        identity_section = self._get_section(builder, _SECTION_IDENTITY)
        if identity_section is not None:
            self._original_identity = (
                _SECTION_IDENTITY,
                int(getattr(identity_section, "priority", 0) or 0),
                getattr(identity_section, "content", None),
            )
            stripped = _strip_merged_artifact_blocks(
                self._extract_content(identity_section, builder), language
            )
            builder.remove_section(_SECTION_IDENTITY)
            builder.add_section(PersonaFallbackIdentity(
                name=_SECTION_IDENTITY,
                content={language: stripped},
                priority=int(getattr(identity_section, "priority", 0) or 0),
            ))
        for section in _render_persona(PromptRenderContext(lang=language)):
            builder.add_section(section)
        builder.add_section(PromptSection(
            name=_NAME_ARTIFACT_PRESENTATION,
            content={
                language: _ARTIFACT_PRESENTATION_CN if language == "cn" else _ARTIFACT_PRESENTATION_EN,
            },
            priority=_PRIO_ARTIFACT_PRESENTATION,
        ))
        self._applied_builder = builder
        self._fallback_language = language
        logger.warning(
            "[FlashPersonaRail] identity 拆分命中守卫（标题缺失/乱序），保留原文与静态 Persona 规则"
        )

    def restore(self, builder: Any) -> None:
        """清掉当前 builder 的派生段，已写回的新 identity 优先于旧快照。"""
        if builder is None:
            return
        if self._applied_builder is builder:
            for name in _PERSONA_DERIVED_NAMES:
                if self._get_section(builder, name) is not None:
                    builder.remove_section(name)
            section = self._get_section(builder, _SECTION_IDENTITY)
            if self._original_identity is not None and (
                section is None
                or isinstance(section, (PersonaIntroSection, PersonaFallbackIdentity))
            ):
                name, priority, content = self._original_identity
                builder.add_section(PromptSection(name=name, content=content, priority=priority))
        self._applied_builder = None
        self._original_identity = None
        self._fallback_language = None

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
