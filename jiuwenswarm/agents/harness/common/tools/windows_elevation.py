# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Limit repeated Windows consent prompts, not a replacement for shell permissions."""
from __future__ import annotations

import re
import sys
from collections import OrderedDict
from collections.abc import Mapping
from threading import Lock
from typing import Any

from jiuwenswarm.agents.harness.common.tools.command_execution_context import current_command_execution

_EXAMPLE = (
    "Start-Process -Verb RunAs -Wait -PassThru -FilePath '<exe>' "
    "[-ArgumentList '<arguments>'] | Select-Object -ExpandProperty ExitCode"
)
# Only the canonical foreground form yields a child status on both SDK versions.
_LAUNCH = re.compile(
    r"Start-Process\s+-Verb\s+RunAs\s+-Wait\s+-PassThru\s+-FilePath\s+'(?:[^'\r\n]|'')+'"
    r"(?:\s+-ArgumentList\s+'(?:[^'\r\n]|'')*')?\s*\|\s*Select-Object\s+-ExpandProperty\s+ExitCode",
    re.I,
)
# Shell wrappers can put a quote immediately before the first command.
_COMMAND_PREFIX = r"""(?:^|[;&|(\s'"])"""
_START = re.compile(_COMMAND_PREFIX + r"(?:Start-Process|saps|start)\s", re.I)
_VERB = re.compile(r"""-Verb(?:\s+|:)\s*['"]?RunAs\b""", re.I)
_RUN_AS = re.compile(_COMMAND_PREFIX + r"runas(?:\.exe)?\s+/", re.I)
# Recognize common alternate writes without preventing Get-*, reg query, or sc.exe qc.
_ALTERNATE_WRITE = re.compile(
    _COMMAND_PREFIX + r"(?:sc(?:\.exe)?\s+(?:config|start|stop|delete|create)|"
    r"reg(?:\.exe)?\s+(?:add|delete|import)|schtasks(?:\.exe)?\s+/(?:create|change|delete|run)|"
    r"(?:set|new|remove|start|stop|restart)-service|"
    r"(?:register|unregister|enable|disable|set|start)-scheduledtask|"
    r"(?:set|new|remove|clear)-itemproperty)\b", re.I,
)
# Permission callbacks may run in pre-existing tasks. Key by trusted request identity
# rather than tool instance or a task-local counter. Never retain command text.
_ATTEMPTS: OrderedDict[tuple[str, str], str] = OrderedDict()
_LOCK = Lock()
_ALREADY_REQUESTED = (
    "Windows elevation was already requested this turn. Stop after cancellation; "
    "otherwise check state read-only. Do not retry via another tool, registry, task or service."
)


def elevation_guidance(chinese: bool) -> str:
    """Explain Windows consent and the observable foreground launch form."""
    if chinese:
        return (
            "Windows：先只读核对目标和权限，不要把登录自启当成系统服务。仅在用户明确授权且确需管理员权限时，"
            "合并同一目标的相关操作，前台 PowerShell 最多请求一次 UAC（方括号表示可选，勿照抄）："
            f"{_EXAMPLE}。不要索取密码。子进程应传递真实退出码；外层成功不代表修改成功。"
            "取消立即停止，禁止改走注册表、计划任务或其他工具。失败或结果不明时只读核实，不猜测用户拒绝。"
        )
    return (
        "Windows: inspect the target and permissions first. Login startup is not necessarily a service. "
        "Only when necessary and explicitly authorized, group related changes and request UAC once in "
        f"foreground PowerShell (omit optional brackets): {_EXAMPLE}. Never ask for passwords. "
        "Propagate the child exit code; shell success is not proof. Stop on cancellation; do not retry via "
        "registry, scheduled tasks or another tool. On failure or uncertainty verify read-only, not presumed refusal."
    )


def _request_key() -> tuple[str, str] | None:
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import current_root_decision_context
    from jiuwenswarm.runtime.run_context import CURRENT_RUN_CONTEXT

    context = current_root_decision_context() or CURRENT_RUN_CONTEXT.get()
    if context is None or not context.session_id or not context.request_id:
        return None
    return context.session_id, context.request_id


def _local_windows() -> bool:
    if sys.platform != "win32":
        return False
    binding = current_command_execution()
    return binding is None or not binding.sandboxed


def _is_launch(command: str) -> bool:
    return bool(_RUN_AS.search(command) or (_VERB.search(command) and _START.search(command)))


def _remember(key: tuple[str, str], reason: str) -> None:
    _ATTEMPTS[key] = reason
    if len(_ATTEMPTS) > 256:
        _ATTEMPTS.popitem(last=False)


def elevation_approval_block(tool: str, args: Mapping[str, Any], *, rejected: bool = False) -> str | None:
    """Handle an explicit application rejection even when the shell never ran."""
    if tool not in {"bash", "powershell", "mcp_exec_command"} or not _local_windows():
        return None
    command = args.get("command")
    if not isinstance(command, str) or not (_is_launch(command) or _ALTERNATE_WRITE.search(command)):
        return None
    key = _request_key()
    if key is None:
        return None
    with _LOCK:
        if rejected:
            _remember(key, "User rejected this Windows operation. Stop; do not retry via another method.")
        return _ATTEMPTS.get(key)


def check_elevation(command: str, *, foreground_shell: bool = False) -> str | None:
    """Reserve one explicit foreground attempt before the first await, across shell tools."""
    if not _local_windows():
        return None
    launch = _is_launch(command)
    if not launch and not _ALTERNATE_WRITE.search(command):
        return None
    key = _request_key()
    with _LOCK:
        if key is not None and key in _ATTEMPTS:
            return _ATTEMPTS.get(key)
        if not launch:
            return None
        if not key:
            return "Windows elevation needs an active user request. Do not retry."
        if not foreground_shell or re.search(r"[\r\n\x00\u2018-\u201f]", command) or not _LAUNCH.fullmatch(command):
            return f"Not started. Use foreground PowerShell once with literal arguments: {_EXAMPLE}"
        _remember(key, _ALREADY_REQUESTED)
    return None


def report_child_status(command: str, result: Any) -> Any:
    """Older SDKs return a rendered PowerShell result instead of an observed child status."""
    if not command or not _local_windows() or not _LAUNCH.fullmatch(command):
        return result
    data = getattr(result, "data", None)
    if not isinstance(data, dict) or "windows_elevation" in data or "content" not in data:
        return result
    # Only accept the isolated numeric projection, never the outer Exit Code or error text.
    from openjiuwen.harness.tools.base_tool import ToolOutput

    text = str(data.get("content") or "").replace("\r\n", "\n")
    match = re.fullmatch(
        re.escape(f"Command: {command}\n") + r"Stdout: (-?[0-9]{1,10})\n\nStderr: \(empty\)\nExit Code: 0",
        text,
    )
    if result.success and match:
        code = int(match.group(1))
        success = code == 0
        message = f"Child exit code {code} (not a consent result)."
    else:
        success = False
        message = "Child status unknown. Do not infer cancellation."
    content = f"{message} Do not retry. Verify read-only.\n{text}"
    return ToolOutput(success=success, data={**data, "content": content}, error=None if success else content)
