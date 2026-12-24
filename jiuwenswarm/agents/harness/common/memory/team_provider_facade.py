# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Role-scoped facade around a ``MemoryProvider`` for team member mounts.

The swarm team rail (``swarm.team_external_memory``) mounts the same
``ExternalMemoryRail`` the single agent uses; the team role policy is folded
here instead of touching agent-core:

- ``allow_sync=False`` → ``sync_turn`` becomes a no-op. Member rails see
  leader-dispatched task prompts, not the user conversation — reporting them
  would pollute the user's memory cloud and duplicate the upload N times.
  Only the leader reports the (user turn, team answer) pair per round.
- ``allow_prefetch=False`` → ``prefetch`` returns an empty string; the rail
  skips the prompt attachment naturally. The ``external_memory_search`` tool
  stays available either way (demand-driven, cost is self-limited).

Everything else delegates verbatim so the rail's tool registration, prompt
block, breaker and timeout behaviour stay identical to the single-agent mount.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from typing import Any

from opentelemetry import trace

logger = logging.getLogger(__name__)

# agent-core 的 Rail 在调用插件方法期间临时激活对应操作的 Span（记忆追踪器）。
# 兼容旧版 agent-core 将预取 Span 命名为 search_memory 的情况。
_PREFETCH_SPANS = ("jiuwen.memory.prefetch", "search_memory")
_SYNC_SPANS = ("jiuwen.memory.sync_turn",)

# Team 平台注入的内部消息前缀：这些文本以 user 角色到达 leader，但不是用户
# 的话——上报记忆云会污染"用户↔团队"轮次语义（spec S_27 N2），拿它们当
# prefetch query 也无意义。来源（agent-core dev-stable）：
#   - ``<team-inbound ...>`` / ``<team-event kind="...">``:
#     agent_teams/inbound_render.py（成员消息 / 框架事件渲染）
#   - 收束提示 cn/en 双语: agent_teams/debate.py _finalization_prompt
# 上游 prompt 文案变更时需同步此清单；agent-core 若将来暴露消息 origin
# 标记（如 develop 血统的 raw_query_origin="human"），应切换为正向判定。
_TEAM_INTERNAL_QUERY_PREFIXES = (
    "<team-inbound",
    "<team-event",
    "本轮团队讨论已收束。请基于以下成员最终汇报",
    "The team debate has converged. Synthesize the following final reports",
)

# 收束提示专属前缀（is_team_internal_query 的子集）——匹配时不是跳过而是
# 替换 user_msg 后上报。收束 invoke 的 assistant_msg 是 leader 的最终汇总
# （本轮对话的真正回答），丢弃会丢失最有价值的记忆内容。
_DEBATE_FINALIZATION_PREFIXES = (
    "本轮团队讨论已收束。请基于以下成员最终汇报",
    "The team debate has converged. Synthesize the following final reports",
)


def is_debate_finalization(text: str | None) -> bool:
    """True when the text is the debate finalization prompt (收束提示)."""
    if not text:
        return False
    return text.startswith(_DEBATE_FINALIZATION_PREFIXES)


def is_team_internal_query(text: str | None) -> bool:
    """True when the text is a platform-injected team coordination message."""
    if not text:
        return False
    return text.startswith(_TEAM_INTERNAL_QUERY_PREFIXES)


class TeamScopedProviderFacade:
    """Delegate-all provider facade folding team role policy into two flags."""

    def __init__(self, inner: Any, *, allow_prefetch: bool, allow_sync: bool) -> None:
        self._inner = inner
        self._allow_prefetch = bool(allow_prefetch)
        self._allow_sync = bool(allow_sync)
        # 当前用户轮的真实用户文本——prefetch/sync 首次见到非内部文本时更新；
        # 收束轮 sync 时用它替换收束提示文本作为 user_msg。
        # 串扰防范：每次真实用户轮的 prefetch/sync 都会覆盖此值，
        # 收束到达时取到的永远是本轮用户消息（不会取到上一轮的）。
        # Facade 生命周期 = rail 实例生命周期 = 成员 agent 生命周期，
        # 重建时缓存自动重置为空（无跨会话残留）。
        self._last_human_query = ""

    @property
    def inner(self) -> Any:
        """The wrapped provider (tests and diagnostics)."""
        return self._inner

    # ------------------------------------------------------------------
    # Identity / lifecycle — delegated verbatim
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def is_initialized(self) -> bool:
        return bool(getattr(self._inner, "is_initialized", False))

    def is_available(self) -> bool:
        return self._inner.is_available()

    async def initialize(self, **kwargs: Any) -> None:
        await self._inner.initialize(**kwargs)

    async def shutdown(self) -> None:
        await self._inner.shutdown()

    async def on_session_end(self, *args: Any, **kwargs: Any) -> None:
        return await self._inner.on_session_end(*args, **kwargs)

    # ------------------------------------------------------------------
    # Tool face — delegated verbatim (external_memory_search for everyone)
    # ------------------------------------------------------------------

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return self._inner.get_tool_schemas()

    async def handle_tool_call(self, tool_name: str, args: dict) -> str:
        return await self._inner.handle_tool_call(tool_name, args)

    def system_prompt_block(self) -> str:
        return self._inner.system_prompt_block()

    # ------------------------------------------------------------------
    # Behaviour folding — the two role-scoped flags
    # ------------------------------------------------------------------

    @staticmethod
    def _record_skip(reason: str, span_names: tuple[str, ...]) -> None:
        # Rail 只能看到包装方法正常返回。标明策略跳过，避免误判为插件已查询或写入。
        # 旧版 SDK 没有记忆追踪器常量时只执行业务策略，不采集。
        with suppress(Exception):
            from openjiuwen.extensions.observability.span_context import (
                MEMORY_TRACER_NAME,
            )

            span = trace.get_current_span()
            scope = getattr(getattr(span, "instrumentation_scope", None), "name", None)
            if (
                not span.is_recording()
                or scope != MEMORY_TRACER_NAME
                or span.name not in span_names
            ):
                return
            span.add_event("jiuwen.memory.skipped", {f"jiuwen.memory.{reason}": True})

    async def prefetch(self, query: str, **kwargs: Any) -> str:
        if is_team_internal_query(query):
            self._record_skip("internal_message", _PREFETCH_SPANS)
            # 内部协调消息（成员汇报/任务板/收束提示）不作检索 query——省一次外呼，
            # 也避免平台提示词污染召回文本。不更新 _last_human_query（非用户消息）。
            logger.debug("[TeamExternalMemory] prefetch skipped: internal team message")
            return ""
        if not self._allow_prefetch:
            self._record_skip("prefetch_disabled", _PREFETCH_SPANS)
            return ""
        # 真实用户文本经过 prefetch：更新缓存（每轮覆盖，防串扰的关键）。
        self._last_human_query = query
        return await self._inner.prefetch(query, **kwargs)

    async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> None:
        if not self._allow_sync:
            self._record_skip("sync_disabled", _SYNC_SPANS)
            # 成员/leader_sync=false：恒不上报，debug 级留排障线索。
            logger.debug("[TeamExternalMemory] member sync_turn suppressed (not leader)")
            return
        if is_debate_finalization(user_msg):
            # 收束轮：assistant_msg 是 leader 最终汇总（本轮对话的真正回答，
            # 最有价值的记忆内容）。不丢弃——用缓存的本轮用户文本替换
            # 收束提示文本后上报，得到 (用户消息, 最终汇总) 完整配对。
            real_query = self._last_human_query
            if not real_query:
                self._record_skip("missing_user_message", _SYNC_SPANS)
                # 防御：辩论一定由用户消息发起，缓存为空说明异常——跳过
                # 而非用空串上报（宁缺勿错）。
                logger.warning(
                    "[TeamExternalMemory] finalization sync skipped: "
                    "no cached human query (unexpected state)"
                )
                return
            logger.info(
                "[TeamExternalMemory] finalization sync: replacing user_msg "
                "with cached human query (%d chars) for final answer (%d chars)",
                len(real_query), len(assistant_msg),
            )
            await self._inner.sync_turn(real_query, assistant_msg, **kwargs)
            return
        if is_team_internal_query(user_msg):
            self._record_skip("internal_message", _SYNC_SPANS)
            # 其他内部消息（team-inbound / team-event）：不上报。
            # 成员汇报的 assistant 侧也没有高价值信息（leader 的
            # "收到/已了解"类反应），整体跳过。
            logger.debug("[TeamExternalMemory] sync_turn skipped: internal team message")
            return
        # 真实用户文本的 sync：更新缓存 + 正常上报。
        self._last_human_query = user_msg
        await self._inner.sync_turn(user_msg, assistant_msg, **kwargs)


__all__ = ["TeamScopedProviderFacade"]
