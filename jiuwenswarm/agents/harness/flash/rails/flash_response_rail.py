# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.flash.prompt.registry import (
    PromptRenderContext,
    _render_response,
)

logger = logging.getLogger(__name__)


class FlashResponseRail(DeepAgentRail):
    """响应/交互/输出域迁号 + 改写（§七 落地）。"""

    # 源 rail（ResponsePromptRail=5 / RuntimePromptRail=5）每轮注入输出段；本 rail 需在其
    # 之后每轮重迁号/重写，故取 < 5 的优先级。与 FlashPersonaRail 同取 4。
    priority = 4
    inherit_to_subagents = False

    def __init__(self) -> None:
        super().__init__()
        self._system_prompt_builder: Any = None

    def init(self, agent: Any) -> None:
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        self._system_prompt_builder = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        builder = (
            getattr(ctx.agent, "system_prompt_builder", None)
            or self._system_prompt_builder
        )
        self.apply(builder)

    def apply(self, builder: Any) -> None:
        """Apply response renumbering and rewrites without a Rail callback."""
        if builder is None:
            return
        self._system_prompt_builder = builder
        self._migrate(builder)

    def _migrate(self, builder: Any) -> None:
        """迁号 + 改写：段内容由 registry._render_response 统一产出（快照 == 运行时）。

        源段缺失则跳过（不凭空新增段）——与原 _rewrite 语义一致。
        """
        language = self._resolve_language(builder)
        ctx = PromptRenderContext(lang=language)
        for section in _render_response(ctx):
            if self._get_section(builder, section.name) is None:
                continue
            builder.add_section(section)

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
    def _resolve_language(builder: Any) -> str:
        language = getattr(builder, "language", None) or "cn"
        return "cn" if language in ("cn", "zh") else "en"


__all__ = ["FlashResponseRail"]
