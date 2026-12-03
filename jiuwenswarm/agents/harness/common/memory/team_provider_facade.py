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

from typing import Any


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
        if not self._allow_prefetch:
            return ""
        return await self._inner.prefetch(query, **kwargs)

    async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> None:
        if not self._allow_sync:
            return
        await self._inner.sync_turn(user_msg, assistant_msg, **kwargs)


__all__ = ["TeamScopedProviderFacade"]
