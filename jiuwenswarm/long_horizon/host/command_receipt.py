# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Observe the exit code discarded by BashTool's foreground ToolOutput.

Only a coding worker's explicitly owned BashTool gets a private view of its
operation. The registered tool, invoke method, safety rails and original shell
continue to do the work. No shared shell or class is patched.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from copy import copy
from typing import Any

logger = logging.getLogger(__name__)


class _OperationView:
    """Preserve the original SysOperation and delegate everything except the observed shell."""

    def __init__(self, operation: Any, shell: Any) -> None:
        self._original = operation
        self._shell = shell

    def shell(self) -> Any:
        """Return this worker's private shell view."""
        return self._shell

    def __getattr__(self, name: str) -> Any:
        return getattr(self._original, name)


class CommandReceipts:
    """Keep a call-local receipt for the active build, including concurrent tools."""

    def __init__(self) -> None:
        self._active: ContextVar[str] = ContextVar("lh_coding_command", default="")
        self._results: dict[str, tuple[str, str | None, int]] = {}
        self._tool: Any = None
        self._original: Any = None
        self._view: Any = None

    def begin(self, agent: Any, call_id: str) -> None:
        """Observe only a stateful, owner-qualified native bash implementation."""
        from openjiuwen.harness.tools.shell.bash._tool import BashTool

        from jiuwenswarm.agents.harness.common.rails.permissions.tool_binding import resolve_tool_binding

        self._active.set("")
        if not agent or not call_id:
            return
        try:
            tool = resolve_tool_binding(agent, "bash", BashTool)
            owner = getattr(agent.ability_manager, "_owner_id", None)
            if not owner or tool is None or tool.card.stateless or tool.card.id != f"bash_{owner}":
                return
            if self._tool is None:
                self._attach(tool)
            if tool is self._tool and tool._operation is self._view:
                self._active.set(call_id)
        except Exception:  # noqa: BLE001 - observation must not affect tool admission
            logger.debug("[long_horizon] no native shell receipt", exc_info=True)

    def _attach(self, tool: Any) -> None:
        operation = tool._operation
        shell = operation.shell()
        # BashTool.analyze_local_paths requires the original local shell class.
        # Attach only to a shallow copy, dispatch execution to the original shell.
        private_shell = copy(shell)
        if private_shell is shell:
            return

        async def observed(command: str, *, cwd: str | None = None, timeout: int | None = 300,
                           environment: dict[str, str | None] | None = None, options: dict | None = None,
                           shell_type: str = "auto") -> Any:
            result = await shell.execute_cmd(command, cwd=cwd, timeout=timeout, environment=environment,
                                             options=options, shell_type=shell_type)
            call_id = self._active.get()
            code = getattr(getattr(result, "data", None), "exit_code", None)
            if call_id and type(code) is int:
                self._results[call_id] = (command, cwd, code)
            return result

        private_shell.execute_cmd = observed
        view = _OperationView(operation, private_shell)
        tool._operation = view
        self._tool, self._original, self._view = tool, operation, view

    def finish(self, call_id: str, arguments: dict, payload: dict) -> None:
        """Bind an exit code only when it matches the actual command and directory."""
        self._active.set("")
        result = self._results.pop(call_id, None)
        if result is None:
            return
        command, cwd, code = result
        if command != str(arguments.get("command") or "").strip() or cwd != (
                arguments.get("workdir") or payload.get("cwd")):
            payload["exit_code"] = None
            return
        payload["exit_code"] = code if payload.get("exit_code", code) == code else None

    def close(self) -> None:
        """Restore only the binding still owned by this build."""
        if self._tool is not None and self._tool._operation is self._view:
            self._tool._operation = self._original
        self._tool = self._original = self._view = None
        self._results.clear()
