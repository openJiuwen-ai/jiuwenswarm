"""Protect Gateway cron storage during sandboxed tool execution."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    AgentRail,
    ToolCallInputs,
)
from openjiuwen.core.sys_operation import OperationMode

# These built-ins delegate to the session SysOperation; a supported sandbox
# binds the Gateway cron directory read-only for both shell and file tools.
_SYSOP_TOOLS = frozenset({
    "bash", "cmd", "powershell", "exec_command", "mcp_exec_command", "execute_bash",
    "run_command", "shell", "write_file", "edit_file", "code", "execute_code",
})
# Client terminal and file writes are outside the session SysOperation.
_EXTERNAL_TOOLS = frozenset({
    "write_text_file", "create_terminal", "apply_patch", "extract_archive",
    "write", "search_replace",
})
# The agent's own memory tool shares the "write_" prefix but only writes inside
# the memory directory, so it is not a client file write. Session SysOperation
# tools such as write_file also share it; they are classified as SysOperation first.
_MEMORY_TOOLS = frozenset({"write_memory"})


def _matches_tool(name: str, tools: frozenset[str]) -> bool:
    return any(name == tool or name.startswith(tool + "_") for tool in tools)


class CronStorageRail(AgentRail):
    """Keep cron tools within the configured sandbox boundary."""

    priority = 96

    def __init__(
        self,
        is_cron_session: Callable[[], bool],
        get_sys_operation_card: Callable[[], Any],
    ) -> None:
        super().__init__()
        self._is_cron_session = is_cron_session
        self._get_sys_operation_card = get_sys_operation_card

    def _protected_sys_operation(self, card: Any) -> bool:
        if card is None or card.mode != OperationMode.SANDBOX:
            return False
        launcher = getattr(card.gateway_config, "launcher_config", None)
        if launcher is None or launcher.sandbox_type != "jiuwenbox":
            return False
        options = launcher.extra_params or {}
        if options.get("fallback_on_failure") or options.get("excluded_commands"):
            return False
        from agent_gateway.common.paths import get_gateway_cron_dir

        policy = options.get("policy") or {}
        if options.get("api_sandbox_runtime") == "conch":
            policy = policy.get("conch") or {}
        mounts = (policy.get("filesystem_policy") or {}).get("bind_mounts") or []
        directory = str(get_gateway_cron_dir().resolve())
        return any(
            mount.get("host_path") == directory
            and mount.get("sandbox_path") == directory
            and mount.get("mode") == "ro"
            for mount in mounts
        )

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        if not isinstance(inputs, ToolCallInputs):
            return
        name = str(inputs.tool_name or "").lower()
        sysop = _matches_tool(name, _SYSOP_TOOLS)
        external = not sysop and name not in _MEMORY_TOOLS and _matches_tool(name, _EXTERNAL_TOOLS)
        if not (external or sysop):
            return
        if not self._is_cron_session():
            return
        card = self._get_sys_operation_card()
        if card is not None and card.mode == OperationMode.LOCAL:
            return
        if not external and self._protected_sys_operation(card):
            return

        error = "Cron execution sessions require a protected sandbox for this tool."
        ctx.extra["_skip_tool"] = True
        inputs.tool_result = {"success": False, "error": error}
        inputs.tool_msg = ToolMessage(
            content=error, tool_call_id=getattr(inputs.tool_call, "id", ""),
        )
