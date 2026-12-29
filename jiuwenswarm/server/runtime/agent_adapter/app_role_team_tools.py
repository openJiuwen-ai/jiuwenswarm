# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Expose the session's selected role tools through native in-process Team providers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from functools import partial
from typing import Any

from openjiuwen.agent_teams.rails.team_tool_rail import declare_team_tool_direct
from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
from openjiuwen.core.foundation.tool import Tool, ToolCard, ToolOutput
from openjiuwen.harness.schema.build_context import BuildContext
from openjiuwen.harness.schema.deep_agent_spec import BuiltinToolSpec, register_tool_provider

from jiuwenswarm.common.i18n import resolved_runtime_language
from jiuwenswarm.runtime.app_role import ROLE_FILE_TOOLS

from .app_role_files import role_file_tools
from .interface_app_role import RoleInvoker, RoleTool, RoleToolError, _selected_tools, invoke_role_tool

_PROVIDER = "jiuwenswarm.app_role.tools"


class _TeamRoleTool(Tool):
    """Each member owns a separate card bound to the same checked session dispatch."""

    def __init__(self, function: dict[str, Any], dispatch: RoleInvoker) -> None:
        super().__init__(ToolCard(
            id=f"app_role.{function['name']}",
            name=function["name"],
            description=function["description"],
            input_params=function["parameters"],
            parallel_safe=False,
        ))
        declare_team_tool_direct(self.card)
        self._dispatch = dispatch

    async def invoke(self, inputs: dict[str, Any], **kwargs: Any) -> ToolOutput:
        try:
            result = await self._dispatch(inputs)
        except RoleToolError:
            message = {
                "cn": "所选工具不可用或调用被拒绝。",
                "en": "The selected tool is unavailable or the call was denied.",
            }[resolved_runtime_language()]
            return ToolOutput(success=False, error=message)
        return ToolOutput(success=True, data=result)

    async def stream(self, inputs: dict[str, Any], **kwargs: Any) -> AsyncIterator[ToolOutput]:
        yield await self.invoke(inputs)


def _member_tools(_params: dict[str, Any], context: BuildContext) -> list[Tool]:
    return context.extras[_PROVIDER]()


register_tool_provider(_PROVIDER, _member_tools)


async def attach_role_team_tools(
    spec: TeamAgentSpec, metadata: dict[str, Any], config: dict[str, Any], session_id: str,
    current_round: Callable[[], str | None],
) -> None:
    """Resolve once per team build. Never serialize credentials or live invokers into the spec."""
    try:
        definitions, invokers = await _selected_tools(metadata, config)
    except Exception as exc:
        raise RoleToolError("Selected tools are unavailable") from exc
    if not definitions:
        return
    file_names = ROLE_FILE_TOOLS.intersection(invokers)

    def build_member_tools() -> list[Tool]:
        # The selection is shared, but a teammate's read must never authorize another member's edit.
        round_id = None
        member_invokers = invokers.copy()

        async def dispatch(name: str, arguments: dict[str, Any]) -> Any:
            nonlocal round_id
            if name in file_names:
                active = current_round()
                if not active:
                    raise RoleToolError("No active Team round")
                if active != round_id:
                    files = role_file_tools(set(file_names), resolved_runtime_language())
                    for key, (_, _, invoke) in files.items():
                        member_invokers[key] = RoleTool(key, invoke)
                    round_id = active
            return await invoke_role_tool(name, member_invokers[name], arguments, config, session_id)

        return [
            _TeamRoleTool(item["function"], partial(dispatch, item["function"]["name"]))
            for item in definitions
        ]

    spec.build_context = BuildContext(extras={_PROVIDER: build_member_tools})
    for agent in spec.agents.values():
        agent.tools = [BuiltinToolSpec(type=_PROVIDER)]
