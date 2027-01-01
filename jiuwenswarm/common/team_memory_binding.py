# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Host-owned stable Team coordinates; chat sessions and members are not keys."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from urllib.parse import quote
from uuid import uuid4

from agent_gateway.common.mode_matrix import deprecate_mode, is_team_mode
from openjiuwen.core.common.run_context import RunContext, RunContextInput

from jiuwenswarm.common.memory_config import team_memory_route

TEAM_MEMORY_TURN_ID = "team_memory_turn_id"


def supports_team_memory_binding(mode: str) -> bool:
    """Return whether the mode can have a Team memory binding."""
    normalized = deprecate_mode(mode)
    return is_team_mode(normalized) and not normalized.startswith("team.design")


def uses_jiuwen_team_memory(config: dict, mode: str) -> bool:
    """Reserve the Jiuwen path even when the selected service is unavailable."""
    return team_memory_route(config, mode) != "native"


def user_collective_key(user: str, key: str) -> str:
    """Namespace an enterprise dimension that has no user axis of its own."""
    return quote(user, safe="") + ":" + key


def team_memory_key(org: str, space: str, user: str, expert_group: str = "") -> str:
    group = expert_group.strip()
    payload = json.dumps([org, space, user, group], ensure_ascii=False)
    prefix = "team" if group else "main_team"
    return f"{prefix}_{hashlib.sha256(payload.encode()).hexdigest()[:24]}"


def expert_memory_subject(group: str | None, template: str) -> str:
    return quote(f"{group or 'expert'}:{template}", safe=":._-")


def resolve_expert_memory_subject(group, names, member, reference, role: str = "") -> str | None:
    template = reference.get("name")
    if template:
        return expert_memory_subject(reference.get("group"), template)
    if group and member in names:
        return expert_memory_subject(group, member)
    normalized_role = str(role or "").strip().lower()
    if group and normalized_role == "leader" and "leader" in names:
        return expert_memory_subject(group, "leader")
    return None


def team_memory_user_context(run_context: RunContextInput | None, text: str) -> RunContextInput:
    """Attach a user statement to the invocation context at the trusted host boundary."""
    # Bind before orchestration copies the context. The scheduler receives the original.
    fields = {"raw_query": text, "raw_query_origin": "human", TEAM_MEMORY_TURN_ID: uuid4().hex}
    if isinstance(run_context, RunContext):
        return replace(run_context, extra={**run_context.extra, **fields})
    context = dict(run_context or {})
    context["extra"] = {**(context.get("extra") or {}), **fields}
    return context
