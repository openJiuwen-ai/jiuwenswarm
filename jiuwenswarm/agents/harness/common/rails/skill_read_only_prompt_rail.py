# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""RemoteSkillReadOnlyPromptRail — 提示只读的沙箱技能目录（F_07）。

脑手分离部署下，沙箱技能目录可能以只读方式挂载。只读与否取决于启动器的挂载方式，
由了解挂载情况的扩展通过 ``SkillMeta.read_only`` 声明；提示词文案归平台所有，统一维护、
中英文一致，扩展不编写提示词。

每次模型调用前，本 rail 把声明为只读的技能目录汇总成一段提示词（``remote_skill_read_only``
段，紧随技能执行规范之后）：列出这些目录，说明不要在其中新增、修改或删除内容，需要变更
时告知用户。没有只读的沙箱技能时，rail 空转并移除已有的段落，提示词与没有这项能力时
完全一致。

rail 只依赖一个返回只读条目的回调（由装配层提供），不直接读取注册表，避免 harness 层
在模块级依赖 server 层。子代理经继承拿到同一个 rail 对象，因此同样生效。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.prompt.prompt_builder import PromptPriority

logger = logging.getLogger(__name__)

_SECTION_NAME = "remote_skill_read_only"


def build_read_only_notice(entries: list[Any], language: str) -> str:
    """把只读的技能目录渲染成提示词。

    ``entries`` 中的每一项需要提供 ``name`` 和 ``sandbox_path``。
    """
    if language == "cn":
        lines = "\n".join(
            f"- **{entry.name}**（`{entry.sandbox_path}`）" for entry in entries
        )
        return (
            "## 只读的技能目录\n\n"
            "以下技能位于沙箱内的只读目录。**不得**在其中新增、修改或删除任何文件，"
            "写入会失败：\n\n"
            f"{lines}\n\n"
            "需要调整这些技能时，告知用户，由平台或业务侧维护；不要尝试绕过只读限制，"
            "也不要把修改后的副本写回这些目录。技能目录之外的工作区文件不受此限制。\n"
        )
    lines = "\n".join(
        f"- **{entry.name}** (`{entry.sandbox_path}`)" for entry in entries
    )
    return (
        "## Read-only skill directories\n\n"
        "The skills below live in read-only directories inside the sandbox. "
        "**Never** add, modify, or delete anything inside them; writes fail:\n\n"
        f"{lines}\n\n"
        "If one of these skills needs to change, tell the user and leave the change to the "
        "platform or business side. Do not work around the read-only restriction and do not "
        "write modified copies back into these directories. Workspace files outside the skill "
        "directories are not affected.\n"
    )


class RemoteSkillReadOnlyPromptRail(DeepAgentRail):
    """每次模型调用前，刷新「只读的技能目录」提示词段。"""

    # 与 SkillProtocolPromptRail(8) 相邻：两者是相互独立的段，钩子执行顺序不影响结果；
    # 段在提示词内的位置由 PromptSection.priority 决定。
    priority = 7

    def __init__(
        self,
        read_only_entries_provider: Callable[[], list[Any]] | None = None,
    ) -> None:
        super().__init__()
        self._read_only_entries_provider = read_only_entries_provider
        self.system_prompt_builder: Any = None

    def init(self, agent: Any) -> None:
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        # 热重载后 agent.system_prompt_builder 可能已是新引用；退休清理前先同步缓存，
        # 确保 remove_section 落到当前生效的 builder 上。
        builder = getattr(agent, "system_prompt_builder", None)
        if builder is not None:
            self.system_prompt_builder = builder
        self._remove_section()
        self.system_prompt_builder = None

    def _remove_section(self) -> None:
        remove = getattr(self.system_prompt_builder, "remove_section", None)
        if callable(remove):
            try:
                remove(_SECTION_NAME)
            except Exception:  # noqa: BLE001 — 清理失败不阻断
                pass

    def _resolve_language(self) -> str:
        language = getattr(self.system_prompt_builder, "language", None) or "cn"
        return "cn" if language in ("cn", "zh") else "en"

    def _current_entries(self) -> list[Any]:
        provider = self._read_only_entries_provider
        if provider is None:
            return []
        try:
            return list(provider() or [])
        except Exception:  # noqa: BLE001 — 只读清单读取失败不得影响模型调用
            logger.warning(
                "[RemoteSkillReadOnlyPromptRail] read-only skill entries read failed",
                exc_info=True,
            )
            return []

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        # 热重载会新建 SystemPromptBuilder 并替换 agent.system_prompt_builder，但保留型
        # rail 不会重新 init()；每次从 ctx.agent 现取最新 builder 并刷新缓存。
        builder = getattr(getattr(ctx, "agent", None), "system_prompt_builder", None)
        if builder is not None:
            self.system_prompt_builder = builder
        if self.system_prompt_builder is None:
            return

        language = self._resolve_language()
        try:
            entries = self._current_entries()
            if not entries:
                # 不再有只读的沙箱技能（例如清单变化后热重载）：移除上一轮的段落。
                self._remove_section()
                return
            self.system_prompt_builder.add_section(
                PromptSection(
                    name=_SECTION_NAME,
                    content={language: build_read_only_notice(entries, language)},
                    priority=PromptPriority.SKILL_READ_ONLY_NOTICE,
                )
            )
        except Exception:  # noqa: BLE001 — fail-open：提示词是旁路，不拦模型调用
            logger.warning(
                "[RemoteSkillReadOnlyPromptRail] build read-only notice failed",
                exc_info=True,
            )


__all__ = ["RemoteSkillReadOnlyPromptRail", "build_read_only_notice"]
