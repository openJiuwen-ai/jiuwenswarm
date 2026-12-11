# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cron team completion helpers kept locally in JiuwenSwarm.

``agent-gateway`` removed its private ``_cron_solo_harness_end_pending``
helper, but JiuwenSwarm still needs the solo-harness grace decision. Keep a
local copy built on the gateway's public round-state predicates so the
behavior stays unchanged.
"""

from __future__ import annotations

from typing import Any

from agent_gateway.common.cron_team_completion import (
    cron_team_round_has_active_members,
    cron_team_round_has_open_tasks,
    cron_team_round_has_open_tool_calls,
    is_cron_leader_placeholder_text,
)


def cron_solo_harness_end_pending(state: dict[str, Any]) -> bool:
    """True when harness-style completion is imminent but tasks may still be delegated."""
    if state.get("workflow_started") or state.get("workflow_completed"):
        return False
    if state.get("tasks_ever_created"):
        return False
    if cron_team_round_has_open_tasks(state) or cron_team_round_has_active_members(state):
        return False
    if cron_team_round_has_open_tool_calls(state):
        return False
    leader = str(state.get("leader_text") or "").strip()
    return (
        state.get("leader_final_seen")
        and bool(leader)
        and not is_cron_leader_placeholder_text(leader)
    )
