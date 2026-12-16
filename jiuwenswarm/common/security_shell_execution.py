"""Verify Swarm's actual bound executor, including its fixed-shell wrappers."""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from openjiuwen.harness.security.permission_engine.toolguard.workspace_delete import LocalDeleteExecution


def _registered_tool(ctx: Any, tool_call: Any) -> Any:
    manager = getattr(getattr(ctx, "agent", None), "ability_manager", None)
    instances = getattr(manager, "_tool_instances", None)
    return instances.get(getattr(tool_call, "name", "")) if isinstance(instances, dict) else None


def resolve_shell_type(ctx: Any, tool_call: Any, _args: dict[str, Any]) -> str | None:
    """Report only the fixed dialect of an actually installed safety wrapper."""
    from openjiuwen.harness.tools.shell.bash import BashTool

    tool = _registered_tool(ctx, tool_call)
    if not getattr(getattr(tool, "invoke", None), "jiuwenswarm_safety_wrapped", False):
        return None
    if isinstance(tool, BashTool):
        return "bash"
    try:
        from openjiuwen.harness.tools.shell.powershell import PowerShellTool
    except ImportError:
        return None
    if isinstance(tool, PowerShellTool):
        return "powershell"
    return None


def resolve_shell_cwd(ctx: Any, tool_call: Any, args: dict[str, Any]) -> str | None:
    """Best-effort execution cwd for deletion counting; never a delete proof.

    Only the agent-bound command tool needs a Swarm answer; native Bash/PowerShell
    tools fall back to the rail's own registered-tool inference. An uncertain
    boundary returns None so counting degrades to the workspace root, exactly
    like the pre-hook behavior.
    """
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _BoundCommandTool,
        _resolve_command_workdir,
    )

    instance = _registered_tool(ctx, tool_call)
    if type(instance) is not _BoundCommandTool:
        return None
    try:
        return str(_resolve_command_workdir(args.get("workdir", ".")))
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def resolve_shell_execution(ctx: Any, tool_call: Any, args: dict[str, Any]) -> LocalDeleteExecution | None:
    """Return native execution proof or retain ordinary policy on uncertainty.

    ACP terminals and external MCP/SANDBOX providers have no verified native
    path namespace. A model-supplied name, cwd or shell_type cannot provide one.
    """
    from openjiuwen.harness.security.permission_engine.toolguard.workspace_delete import (
        local_delete_execution,
        local_operation_delete_execution,
    )
    from openjiuwen.harness.tools.shell.bash import BashTool
    from openjiuwen.harness.tools.shell.powershell import PowerShellTool
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _AGENT_SHELL_TYPES,
        _BoundCommandTool,
        _resolve_command_workdir,
    )

    instance = _registered_tool(ctx, tool_call)
    if type(instance) in {BashTool, PowerShellTool}:
        routed = dict(args)
        if getattr(instance.invoke, "jiuwenswarm_safety_wrapped", False):
            routed["shell_type"] = "bash" if type(instance) is BashTool else "powershell"
        return local_delete_execution(instance, routed)
    if type(instance) is _BoundCommandTool:
        from openjiuwen.core.sys_operation import OperationMode

        if getattr(instance._operation, "mode", None) != OperationMode.LOCAL:
            return None
        shell_type = str(args.get("shell_type") or "").strip().lower()
        if shell_type not in _AGENT_SHELL_TYPES:
            return None
        command = args.get("command")
        if not isinstance(command, str):
            return None
        try:
            cwd = _resolve_command_workdir(args.get("workdir", "."))
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
        return local_operation_delete_execution(instance._operation, command.strip(), shell_type, str(cwd))
    return None
