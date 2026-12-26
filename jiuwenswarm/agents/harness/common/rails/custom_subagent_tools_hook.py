# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve custom subagent tool names against the parent's live tool cards.

Agent-mode custom agents (``.jiuwenswarm/agents/*.md``) store tool names such as
``Read`` / ``Grep`` (or ``"*"``).  ``DeepAgent.create_subagent`` now passes
``spec.tools`` straight into ``create_deep_agent`` where only ``Tool`` /
``ToolCard`` instances are accepted, so spawning failed with ``'str' object has
no attribute 'name'`` before the child could run any tool or emit activity.

The tool list is resolved at spawn time because the parent's ability manager
holds the complete live tool set (including SysOperation file/search tools that
are registered during agent initialization rather than config assembly).
Only specs carrying tool-name strings are rewritten; an empty tool list keeps
its library meaning (no explicit tools), so built-in subagents are untouched.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)
_HOOK_MARKER_ATTR = "_jiuwenswarm_custom_subagent_tools_hook"


def resolve_custom_subagent_tools(parent_agent: Any, spec: Any) -> None:
    """Replace raw tool-name strings on a SubAgentConfig with parent ToolCards.

    Empty tool lists are kept as-is: they mean no explicit tools in the SDK and
    must not be widened to the parent's full tool set (for built-in subagents
    such as statusline-setup, cua_agent and browser_agent).
    """
    from openjiuwen.core.foundation.tool import Tool, ToolCard
    from openjiuwen.harness.schema.config import SubAgentConfig

    if not isinstance(spec, SubAgentConfig):
        return
    tools = list(getattr(spec, "tools", None) or [])
    if not tools:
        return
    if all(isinstance(tool, (Tool, ToolCard)) for tool in tools):
        return
    existing = [tool for tool in tools if isinstance(tool, (Tool, ToolCard))]
    allowed = [tool for tool in tools if isinstance(tool, str)]
    if not allowed:
        return
    if "*" in allowed:
        allowed = ["*"]

    from jiuwenswarm.server.runtime.agent_adapter.code_agent_rail import (
        DISALLOWED_FOR_SUBAGENTS,
        _filter_tool_cards,
    )

    ability_manager = getattr(parent_agent, "ability_manager", None)
    abilities = ability_manager.list() if ability_manager is not None else []
    all_cards = [
        ability
        for ability in abilities
        if isinstance(ability, ToolCard) and ability.name not in DISALLOWED_FOR_SUBAGENTS
    ]
    resolved = _filter_tool_cards(all_cards, allowed_tools=allowed)
    merged: list[Any] = []
    seen_names: set[str] = set()
    for tool in [*existing, *resolved]:
        name = getattr(tool, "name", None)
        if isinstance(name, str):
            if name in seen_names:
                continue
            seen_names.add(name)
        merged.append(tool)
    spec.tools = merged


def install_custom_subagent_tools_hook() -> None:
    """Rewrite custom subagent tool names before DeepAgent.create_subagent runs."""
    try:
        from openjiuwen.harness.deep_agent import DeepAgent
    except Exception as exc:  # pragma: no cover - import cycle guard
        logger.debug("[CustomSubagentTools] hook install skipped: %s", exc)
        return

    original = getattr(DeepAgent, "create_subagent", None)
    if original is None or getattr(original, _HOOK_MARKER_ATTR, False):
        return

    def create_subagent_with_custom_tools(
        self, subagent_type, subsession_id, *args, **kwargs
    ):  # type: ignore[no-untyped-def]
        try:
            find_spec = getattr(self, "_find_subagent_spec", None)
            spec = find_spec(subagent_type) if callable(find_spec) else None
            if spec is not None:
                resolve_custom_subagent_tools(self, spec)
        except Exception as exc:  # noqa: BLE001 - resolution must never break the tool
            logger.debug("[CustomSubagentTools] tool resolution skipped: %s", exc)
        return original(self, subagent_type, subsession_id, *args, **kwargs)

    setattr(create_subagent_with_custom_tools, _HOOK_MARKER_ATTR, True)
    DeepAgent.create_subagent = create_subagent_with_custom_tools


__all__ = ["install_custom_subagent_tools_hook", "resolve_custom_subagent_tools"]
