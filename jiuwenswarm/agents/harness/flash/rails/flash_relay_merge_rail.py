# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashRelayMergeRail —— relay 注入内容的 flash 侧去重归并 + 静态末位收口（§七 relay 涉点）。

relay TS 层（RelayClawAgentService.ts buildRequest）把产品内容包经 ``system_prompt``
字段注入引擎，RuntimePromptRail 以 priority 110 装进 ``request_system_prompt`` 段。
本 rail 每轮**无条件**把该段 remove + 重加到静态末位 **999**（`_PRIO_REQUEST`），
一石二鸟：

- **撞号解除**：110 段位回归 refusal_behavior 独占（request_system_prompt 从 110
  挪走），消除此前两个段同号拼进最终提示词的问题；
- **位置收口**：relay 产品包恒在静态段（0xx–7xx）之后、动态段（1000+）之前渲染。

同时剥除段内与 flash 域 rail 重复的 ``[文件输出约束]``（220 已接管）一块；``[记忆纠正规则]``
（六条）由 registry._render_relay 处理：120 已生成等价删除规范时条件剥除规则 6
（删除=回收站归并），其余五条保留；旧记忆工具名（read_memory / edit_memory /
write_memory）改写为统一 ``memory(mode=…)`` 入口——FlashMemoryRail 仍挂载、统一入口
工具仍在，记忆域**未**回退 deep 原样。

剥除机制：按锚点 ``[文件输出约束]`` 定位；其后若紧跟 ``[记忆纠正规则]``，只剥中间的
``[文件输出约束]`` 块、保留 ``[记忆纠正规则]`` 及其后内容；``[文件输出约束]`` 锚点缺失
即**整体回退**（用原内容重加），不盲切——上游改文案后静默丢内容（带守卫原则）。

安全性说明：RuntimePromptRail 每轮 ``before_model_call`` 都重新注入
``request_system_prompt``（``add_section`` 按名覆盖于 110），故本 rail **不设幂等
flag**，每轮重新收口偏移到 999——与 FlashSafetyRail 每轮重拆同构。

**本期不做**：``[Personality Override]``（人格）段——010 人格需 flash.persona.override
槽位 + 1030 动态填充，延期；本 rail 只剥文件输出约束一块，不碰人格段。
"""

from __future__ import annotations

import logging
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.flash.prompt.content.relay import (
    _PRIO_REQUEST,
    _SECTION_REQUEST,
    _strip_relay_duplicates,
)
from jiuwenswarm.agents.harness.flash.prompt.registry import (
    PromptRenderContext,
    _render_relay,
)

logger = logging.getLogger(__name__)

_DELETION_SECTION = "deletion_protocol"
# 120 删除规范中「删除=回收站 / 不得改判为归档」的两条约束（中英各一组）。
# 「回收站默认」已由 120 第 2 步覆盖（flash deletion_merge 只保留「不得改判」纠偏），
# 故回收站标记用第 2 步的通用词「回收站 / Recycle Bin」，而非「移入系统回收站」。
_DELETION_RULE_MARKERS: tuple[tuple[str, ...], ...] = (
    ("回收站", "已处理文件夹"),
    ("Recycle Bin", "processed folder"),
)


class FlashRelayMergeRail(DeepAgentRail):
    """剥除 relay 注入的 [文件输出约束] 重复块（220 归并的 relay 侧收口）。"""

    # request_system_prompt 由 RuntimePromptRail（priority 5）每轮注入；本 rail 需在
    # 其后每轮重新剥除，故取 < 5 的优先级。与 FlashToolGuideRail / FlashPressureRail
    # 同取 3（域 rail=4 之后、audit=2 之前），不依赖任何域 rail 的输出。
    priority = 3
    inherit_to_subagents = False

    def __init__(self, config_provider: Any = None) -> None:
        super().__init__()
        self._config_provider = config_provider
        self._system_prompt_builder: Any = None
        self._warned_guard_miss = False

    def _enabled_by_config(self) -> bool:
        """每轮现读 flash.relay_merge.enabled（热重载同步）。provider 缺省时默认启用。"""
        provider = self._config_provider
        if provider is None:
            return True
        try:
            config = provider()
        except Exception:
            return True
        return bool(config.get("enabled", True)) if isinstance(config, dict) else True

    def init(self, agent: Any) -> None:
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        self._system_prompt_builder = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        builder = (
            getattr(ctx.agent, "system_prompt_builder", None)
            or self._system_prompt_builder
        )
        if builder is None:
            return
        self._system_prompt_builder = builder
        if not self._enabled_by_config():
            # 禁用：不再把 request_system_prompt 从 110 挪到 999，保留原生 110 段。
            return
        self._maybe_strip_duplicates(builder)

    def _maybe_strip_duplicates(self, builder: Any) -> None:
        """每轮收口 request_system_prompt -> 静态末位（999），段内容由 registry._render_relay 统一产出。

        RuntimePromptRail 每轮以 110 重新注入 request_system_prompt，本方法每轮
        **无条件** remove + 重加到 999。守卫检测保留在 rail（打 warning 一次）：
        `_render_relay` 内部再剥一次（纯函数，parity 一致），rail 只负责告警可观测性。
        """
        section = self._get_section(builder, _SECTION_REQUEST)
        if section is None:
            return

        content = self._extract_content(section, builder)
        # 守卫检测（保留 warning 可观测性）：命中时原内容重加、不盲切。
        if _strip_relay_duplicates(content) is None and not self._warned_guard_miss:
            self._warned_guard_miss = True
            logger.warning(
                "[FlashRelayMergeRail] relay 去重剥除命中守卫（锚点缺失），原样重加到段号 %s",
                _PRIO_REQUEST,
            )

        ctx = PromptRenderContext(
            lang="cn",
            source_texts={"relay": content},
            deletion_rule_present=self._deletion_rule_present(builder),
        )
        builder.remove_section(_SECTION_REQUEST)
        for rendered in _render_relay(ctx):
            builder.add_section(rendered)

    def _deletion_rule_present(self, builder: Any) -> bool:
        """本轮提示词是否已含等价的 120 删除规范（relay 第 6 条可删的前提）。

        ``deletion_protocol`` 由 FlashSafetyRail（priority 4，先于本 rail）生成；
        ``flash.safety.enabled=false`` 或 safety 拆分守卫回退时该段不存在，此时 relay
        第 6 条是「删除=回收站 / 不得改判为归档」的唯一来源，不能删。
        """
        section = self._get_section(builder, _DELETION_SECTION)
        if section is None:
            return False
        text = self._extract_content(section, builder)
        return any(
            all(marker in text for marker in markers)
            for markers in _DELETION_RULE_MARKERS
        )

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


__all__ = ["FlashRelayMergeRail", "_strip_relay_duplicates"]
