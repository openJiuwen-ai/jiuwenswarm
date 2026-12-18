# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Attach dev-stable delegated authorization to the SDK child-agent factory."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from copy import deepcopy
from functools import wraps
from typing import Any

from openjiuwen.harness.security.skill_authorization import (
    get_subagent_approval_registry,
)

from jiuwenswarm.agents.harness.common.rails.leader_exclusive_tools import (
    EXCLUDED_TOOLS_SPAWN,
)
from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
    bind_session_file_context,
)
from jiuwenswarm.common.permission_tools import normalize_permission_tool_name
from jiuwenswarm.enterprise import is_enterprise

logger = logging.getLogger(__name__)

_TOOL_LEVELS = frozenset({"allow", "ask", "deny"})


def _extract_member_tool_levels(child: Any) -> dict[str, str]:
    """Read per-member tool levels from team smart-permission rails if present.

    Team smart-permission stores per-member capability overrides (``cap``) on
    ``_MemberScope``; the gate needs them for the skill_tool deny pre-check
    (issue #8372).  Non-team modes or rails without ``scope.cap`` return ``{}``.
    Tool names are normalized with ``normalize_permission_tool_name`` to match
    the team-side ``_MemberScope.level()`` lookup (NT-002).
    """
    try:
        rails = child.configured_rails()
    except Exception:
        logger.warning(
            "[skill_auth] failed to read configured_rails for member cap extraction",
            exc_info=True,
        )
        return {}
    for rail in rails:
        scope = getattr(rail, "scope", None)
        cap = getattr(scope, "cap", None)
        if isinstance(cap, dict) and cap:
            levels: dict[str, str] = {}
            for k, v in cap.items():
                if str(v) not in _TOOL_LEVELS:
                    continue
                name = normalize_permission_tool_name(k)
                if name:
                    levels[name] = str(v)
            return levels
    return {}


def compose_member_config_provider(
    base_provider: Callable[[], Any],
    member_tool_levels: Mapping[str, str],
) -> Callable[[], dict[str, Any]]:
    """Wrap a base config provider to overlay per-member tool levels.

    Only-tighten semantics: member ``allow`` does NOT remove a tool from the
    parent's ``deny_tools`` or ``ask_tools`` — it can only relax an unset tool
    to ``allow``.  Member ``deny`` / ``ask`` always override the parent level.
    """

    def config_provider() -> dict[str, Any]:
        try:
            base = base_provider()
        except Exception:
            logger.warning(
                "[skill_auth] base config_provider raised; "
                "member overlay applied to empty config",
                exc_info=True,
            )
            base = {}
        if not isinstance(base, dict):
            base = {}
        if not member_tool_levels:
            return base
        config = deepcopy(base)
        tools = dict(config.get("tools", {}))
        deny_tools = list(config.get("deny_tools", []))
        ask_tools = list(config.get("ask_tools", []))
        allow_tools = list(config.get("allow_tools", []))
        for name, level in member_tool_levels.items():
            name = str(name).strip()
            if not name:
                continue
            parent_level = tools.get(name)
            # Only-tighten: member allow cannot override parent deny/ask.
            if level == "allow" and parent_level in ("deny", "ask"):
                continue
            tools[name] = level
            for lst in (deny_tools, ask_tools, allow_tools):
                while name in lst:
                    lst.remove(name)
            if level == "deny":
                deny_tools.append(name)
            elif level == "ask":
                ask_tools.append(name)
            elif level == "allow":
                allow_tools.append(name)
        config["tools"] = tools
        config["deny_tools"] = deny_tools
        config["ask_tools"] = ask_tools
        config["allow_tools"] = allow_tools
        return config

    return config_provider


def install_subagent_authorization(parent, get_gate):
    """Wrap only the owning parent; each invocation gets a fresh child scope."""
    if not is_enterprise():
        return
    original = parent.create_subagent
    if getattr(original, "skill_authorization_wrapped", False):
        return

    @wraps(original)
    def create(subagent_type, subsession_id, *args, **kwargs):
        child = original(subagent_type, subsession_id, *args, **kwargs)
        gate = get_gate()
        if gate is None or not gate.feature_enabled():
            return child
        if getattr(child.invoke, "skill_authorization_scope", None) is not None:
            raise ValueError("Skill authorization requires a separate child instance per invocation")
        session_id, scope = gate.session_id, str(subsession_id)
        if not session_id or not scope or scope == "main":
            raise ValueError("Child authorization requires an explicit parent session and child scope")
        root = gate.sessions_root
        workspace = getattr(child.deep_config.workspace, "root_path", child.deep_config.workspace)
        registry = get_subagent_approval_registry()
        member_tool_levels = _extract_member_tool_levels(child)
        child_gate, permission = gate.build_child_rails(
            scope, workspace, registry,
            member_tool_levels=member_tool_levels if member_tool_levels else None,
        )
        child.add_rail(child_gate).add_rail(permission)
        # Filter at construction and also enforce at execution in the child rail.
        child.deep_config.tools = [
            tool for tool in (child.deep_config.tools or [])
            if getattr(getattr(tool, "card", tool), "name", "") not in EXCLUDED_TOOLS_SPAWN
        ]

        def cleanup():
            bind_session_file_context(session_id, root)
            registry.cancel_scope(session_id, scope)
            gate.store.clear_scope(session_id, scope)

        invoke, stream = child.invoke, child.stream

        @wraps(invoke)
        async def invoke_with_cleanup(*call_args, **call_kwargs):
            try:
                return await invoke(*call_args, **call_kwargs)
            finally:
                cleanup()

        @wraps(stream)
        async def stream_with_cleanup(*call_args, **call_kwargs):
            try:
                async for chunk in stream(*call_args, **call_kwargs):
                    yield chunk
            finally:
                cleanup()

        invoke_with_cleanup.skill_authorization_scope = scope
        child.invoke, child.stream = invoke_with_cleanup, stream_with_cleanup
        return child

    create.skill_authorization_wrapped = True
    parent.create_subagent = create


def resolve_subagent_approval(*, session_id, request_id, params, channel_id=""):
    """Resolve one pending request only within the authenticated parent session."""
    params = params if isinstance(params, dict) else {}
    registry = get_subagent_approval_registry()
    for pending in registry.pending_requests():
        if pending.approval_id != request_id or pending.session_id != session_id:
            continue
        if pending.payload.get("channel_id") == "web" and channel_id != "web":
            return False
        source = f"subagent_{pending.kind.value}"
        if params.get("source", source) != source:
            return False
        scope = params.get("agent_scope_id", pending.agent_scope_id)
        return registry.resolve(
            session_id=session_id, approval_id=request_id, kind=pending.kind,
            agent_scope_id=scope, answer=params.get("answers", []),
        )
    return False
