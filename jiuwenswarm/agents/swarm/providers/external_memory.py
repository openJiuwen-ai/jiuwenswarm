# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team member rail provider for external memory (方案 A / 路线 ①).

Mounts openjiuwen's ``ExternalMemoryRail`` on every team member (leader +
teammates) through the declarative swarm RAIL channel, with role-scoped
behaviour folded at the provider facade (``TeamScopedProviderFacade``) —
agent-core is untouched:

- ``external_memory_search`` tool: every member (demand-driven recall).
- prefetch recall: config-gated (leader_prefetch / member_prefetch, default off);
  teammates only when ``memory.external.team.member_prefetch`` is true.
- ``sync_turn`` conversation reporting: **leader only**
  (``memory.external.team.leader_sync``). A team round reports exactly one
  (user turn, team answer) pair — same volume as a single-agent round.
  Members never report: they see leader-dispatched task prompts, which would
  pollute the user's memory cloud and duplicate the upload N times.

Gates (any miss → ``None``, zero residue, team runs unchanged):

1. ``is_external_memory_enabled`` — engine ∈ {external, both} + provider set
   (the same global switch the single-agent adapters read);
2. ``is_team_external_memory_enabled`` — ``memory.external.team.enabled``;
3. provider construction success (credentials etc.), via the shared
   ``build_memory_provider`` single source of truth.

Identity keys mirror the single-agent builder policy: ``user_id`` /
``scope_id`` from ``memory.external``; ``session_id`` / ``thread_id`` are only
forwarded for the ``officeace_cloud`` provider (PC reporting key
``pc-threads/{thread_id}/messages``); other providers keep the
``"__default__"`` session semantics so their tagging/scoping cannot drift.
``thread_id`` arrives through ``SwarmBuildContext.request_metadata`` (written
by ``team_helpers`` per round, carried by the build-context seed so the
distributed teammate processes see it too).
"""

from __future__ import annotations

import logging
from typing import Any

from openjiuwen.agent_teams.harness.manifest import (
    ElementKind,
    harness_element,
)

from jiuwenswarm.agents.swarm.context import SwarmBuildContext

logger = logging.getLogger(__name__)

TEAM_EXTERNAL_MEMORY = "swarm.team_external_memory"

_DEFAULT_ID = "__default__"


@harness_element(
    kind=ElementKind.RAIL,
    name=TEAM_EXTERNAL_MEMORY,
    description=(
        "OfficeAce external memory for team members: leader-only conversation "
        "sync, all-member external_memory_search, role-gated prefetch."
    ),
)
def _build_team_external_memory_rail(
    params: dict[str, Any],
    ctx: SwarmBuildContext,
) -> Any | None:
    """Build the member's ExternalMemoryRail, or None when gated off.

    Config is read directly (no RailSpec params), same contract as
    ``swarm.office_ace_user_profile``.
    """
    del params

    from jiuwenswarm.agents.harness.common.memory.external_memory_builder import (
        build_memory_provider,
        memory_recorder_kwargs,
    )
    from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
        get_external_memory_config,
        is_external_memory_enabled,
        is_team_external_memory_enabled,
        team_leader_prefetch_enabled,
        team_leader_sync_enabled,
        team_member_prefetch_enabled,
    )
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )
    from jiuwenswarm.common.config import get_config

    config = ctx.config or get_config()

    if not is_external_memory_enabled(config):
        return None
    if not is_team_external_memory_enabled(config):
        return None

    ext_cfg = get_external_memory_config(config)
    provider = build_memory_provider(config, session_id=ctx.session_id)
    if provider is None:
        return None

    # Role policy: every member goes through the facade. Teammates get
    # sync=False; the leader gets sync=leader_sync. Prefetch for both roles
    # is config-gated and default-off (leader_prefetch / member_prefetch) —
    # the external_memory_search tool stays available for everyone regardless.
    role = str(getattr(ctx, "role", "") or "").strip()
    is_leader = role == "leader"
    allow_sync = is_leader and team_leader_sync_enabled(config)
    if is_leader:
        allow_prefetch = team_leader_prefetch_enabled(config)
    else:
        allow_prefetch = team_member_prefetch_enabled(config)

    try:
        from openjiuwen.harness.rails import ExternalMemoryRail
    except Exception as exc:
        logger.warning(
            "[TeamExternalMemory] ExternalMemoryRail import failed: %s", exc
        )
        return None

    # Identity keys mirror the single-agent builder: only officeace_cloud
    # consumes per-session session_id / business thread_id.
    provider_name = str(ext_cfg.get("provider") or "").strip()
    is_officeace = provider_name == "officeace_cloud"
    rail_session_id = str(ctx.session_id or "").strip() if is_officeace else None
    rail_thread_id = None
    if is_officeace:
        rail_thread_id = (
            str((ctx.request_metadata or {}).get("thread_id") or "").strip() or None
        )

    try:
        recorder_kwargs = memory_recorder_kwargs(ExternalMemoryRail)
        provider = TeamScopedProviderFacade(
            provider, allow_prefetch=allow_prefetch, allow_sync=allow_sync, **recorder_kwargs
        )
        rail = ExternalMemoryRail(
            provider,
            user_id=ext_cfg.get("user_id", _DEFAULT_ID),
            scope_id=ext_cfg.get("scope_id", _DEFAULT_ID),
            session_id=rail_session_id or _DEFAULT_ID,
            thread_id=rail_thread_id,
            **recorder_kwargs,
        )
    except Exception as exc:
        logger.warning(
            "[TeamExternalMemory] rail construction failed: %s", exc
        )
        return None

    logger.info(
        "[TeamExternalMemory] ExternalMemoryRail mounted "
        "(team=%s member=%s role=%s provider=%s sync=%s prefetch=%s thread_id=%s)",
        getattr(ctx, "team_id", "") or "?",
        getattr(ctx, "member_name", None) or "?",
        role or "?",
        provider_name,
        allow_sync,
        allow_prefetch,
        rail_thread_id or "(none)",
    )
    return rail


__all__ = ["TEAM_EXTERNAL_MEMORY"]
