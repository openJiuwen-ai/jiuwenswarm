# coding: utf-8
"""Translate the react timeout settings into validated DeepAgent configuration."""

from typing import Any

from openjiuwen.core.foundation.tool.timeout import SubagentTimeouts, ToolCallTimeouts


def deep_agent_timeout_kwargs(react: dict[str, Any]) -> dict[str, Any]:
    """Read only explicit overrides; do not materialize default tool entries."""
    tool_timeouts = ToolCallTimeouts.model_validate(react.get("tool_call_timeouts", {}))
    subagents_cfg = react.get("subagents")
    if not isinstance(subagents_cfg, dict):
        subagents_cfg = {}
    subagent_timeouts = {}
    for name, settings in subagents_cfg.items():
        if not isinstance(settings, dict):
            continue
        values = {key: settings[key] for key in ("task_timeout_s", "turn_timeout_s") if key in settings}
        if values:
            runtime_name = "general-purpose" if name == "general_agent" else name
            subagent_timeouts[runtime_name] = SubagentTimeouts.model_validate(values)
    return {"tool_call_timeouts": tool_timeouts, "subagent_timeouts": subagent_timeouts}
