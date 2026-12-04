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
from typing import Any

logger = logging.getLogger(__name__)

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

    async def prefetch(self, query: str, **kwargs: Any) -> str:
        if is_team_internal_query(query):
            # 内部协调消息（成员汇报/任务板/收束提示）不作检索 query——省一次外呼，
            # 也避免平台提示词污染召回文本。
            logger.info("[TEMP-DBG] prefetch skipped: internal team message (%d chars)", len(query))
            return ""
        if not self._allow_prefetch:
            return ""
        return await self._inner.prefetch(query, **kwargs)

    async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> None:
        if not self._allow_sync:
            # [TEMP-DBG] 联调临时日志：成员上报抑制生效证明（任务文本不进记忆云），上线前删除
            logger.info(
                "[TEMP-DBG] team member sync_turn suppressed (inner=%s, user_msg=%d chars not reported)",
                type(self._inner).__name__,
                len(user_msg or ""),
            )
            return
        if is_team_internal_query(user_msg):
            # 平台内部消息驱动的 leader invoke（成员汇报/收束提示）不是用户轮，
            # 上报会把协调文本写成"用户消息"（S_27 N2）——跳过。
            logger.info(
                "[TeamExternalMemory] sync_turn skipped: internal team message as user turn "
                "(%d chars, inner=%s)",
                len(user_msg),
                type(self._inner).__name__,
            )
            return
        await self._inner.sync_turn(user_msg, assistant_msg, **kwargs)


__all__ = ["TeamScopedProviderFacade"]
