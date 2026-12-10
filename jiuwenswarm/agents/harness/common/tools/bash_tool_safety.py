# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Apply jiuwenswarm shell safety rules to openjiuwen BashTool / PowerShellTool.

The agent's primary shell tool is ``bash`` (openjiuwen ``BashTool``), not
``mcp_exec_command``.  Safety checks in ``command_tools`` only affect the latter
unless we hook the harness tools here.
"""

from __future__ import annotations

import contextlib
import inspect
import logging
import os
import pathlib
import re
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

_installed = False
_script_safety_missing = False
_script_safety_error_logged = False

_COMPACT_BASH_DESCRIPTION = {
    "cn": (
        "执行 Bash 命令并返回输出。工作目录会在调用之间保留，"
        "但变量、函数和别名等 Shell 状态不会保留。此工具固定使用 Bash/POSIX 语法，"
        "不要传入 PowerShell 或 CMD 语法。"
        "禁止按进程名/镜像名批量结束进程（taskkill /IM、Stop-Process -Name、"
        "wmic process delete、pkill/killall）：这类命令会连带杀掉宿主进程和用户"
        "自己的程序。停止自己启动的后台脚本时，用该进程的 PID 精确终止。"
        "可设置 run_in_background=true 在后台运行；后台任务完成时会自动收到完成通知。"
        "查询一次仍在运行就先去做别的，不要用 sleep 循环轮询。"
        "删除目录前必须打印并确认绝对路径；禁止对变量、通配符或盘根目标使用递归删除。"
    ),
    "en": (
        "Execute a command with Bash and return its output. "
        "The working directory persists between calls, but shell state such as "
        "variables, functions, and aliases does not. Use POSIX/Bash syntax; "
        "do not send PowerShell or CMD syntax to this tool. "
        "Never terminate processes by name or image (taskkill /IM, "
        "Stop-Process -Name, wmic process delete, pkill/killall): such commands "
        "also kill the host runtime and the user's own programs. Stop a "
        "background script you started by its PID instead. "
        "Set run_in_background=true to run in the background; a completion "
        "notification arrives when a background task finishes. Check it once, "
        "and if it is still running go do other work — do not poll in a loop. "
        "Before deleting a directory, print and verify the absolute path; never "
        "recursively delete a variable, wildcard, or drive-root target."
    ),
}
_COMPACT_POWERSHELL_DESCRIPTION = {
    "cn": (
        "执行 PowerShell 命令并返回输出。工作目录会在调用之间保留，"
        "但变量、函数和别名等 Shell 状态不会保留。命令在非交互模式下运行，"
        "不要调用需要交互输入、交互编辑器或图形界面的命令。"
        "默认按 Windows PowerShell 5.1 语法编写：不要使用 `&&`、`||`、`?:`、`??` 或 `?.`；"
        "条件执行使用 `A; if ($?) { B }`。5.1 下避免对原生命令使用 `2>&1`，"
        "写文本文件时显式指定 UTF-8。使用 `$env:NAME` 访问环境变量；"
        "调用路径含空格的可执行文件时使用 `&`。"
        "禁止按进程名批量结束进程（Stop-Process -Name、Get-Process ... | "
        "Stop-Process、taskkill /IM）：这类命令会连带杀掉宿主进程和用户自己的"
        "程序。停止自己启动的后台脚本时，用该进程的 PID 精确终止"
        "（`Stop-Process -Id <pid>` 或 `taskkill /F /PID <pid>`）。"
        "可设置 background=true 在后台运行；后台任务完成时会自动收到完成通知，"
        "输出可用输出查询工具读取。"
        "删除目录前必须打印并确认绝对路径；禁止对变量、通配符或盘根目标使用递归删除。"
    ),
    "en": (
        "Execute a PowerShell command and return its output. "
        "The working directory persists between calls, but shell state such as "
        "variables, functions, and aliases does not. Commands run non-interactively; "
        "do not invoke prompts, interactive editors, or GUI input. "
        "Write commands compatible with Windows PowerShell 5.1 unless the runtime "
        "is known to use PowerShell 7+. Do not use `&&`, `||`, `?:`, `??`, or `?.` "
        "in 5.1; use `A; if ($?) { B }` for conditional execution. "
        "Avoid `2>&1` on native executables in 5.1 and specify UTF-8 when writing "
        "text files. Use `$env:NAME` for environment variables and `&` to invoke "
        "an executable whose path contains spaces. "
        "Never terminate processes by name (Stop-Process -Name, "
        "Get-Process ... | Stop-Process, taskkill /IM): such commands also kill "
        "the host runtime and the user's own programs. Stop a background script "
        "you started by its PID instead (`Stop-Process -Id <pid>` or "
        "`taskkill /F /PID <pid>`). "
        "Set background=true to run in the background; a background launch "
        "returns immediately and its output can be read later with the output "
        "query tool. "
        "Before deleting a directory, print and verify the absolute path; never "
        "recursively delete a variable, wildcard, or drive-root target."
    ),
}

_BASH_BACKGROUND_PARAM = {
    "cn": "是否后台运行，默认 false；设为 true 时立即返回进程 PID，命令在后台继续执行",
    "en": (
        "Run in background (default false); returns the process PID immediately "
        "while the command keeps running"
    ),
}
_POWERSHELL_BACKGROUND_PARAM = {
    "cn": "是否后台运行，默认 false；设为 true 时立即返回进程 PID，命令在后台继续执行",
    "en": (
        "Run in background (default false); returns the process PID immediately "
        "while the command keeps running"
    ),
}


def _check_script_safety(
        command: str, workdir: str | Path | None = None,
) -> str | None:
    """Reject unsafe generated scripts before cmd/PowerShell runs them.

    The helper lives in agent-core so file tools and shell tools share one
    scanner.  Older openjiuwen builds do not ship it yet; in that case the
    check degrades to a warning instead of breaking the command path.  Once
    the scanner exists, an unexpected scan failure blocks the command instead
    of silently sharing the "no finding" return value.
    """
    global _script_safety_missing, _script_safety_error_logged
    if _script_safety_missing:
        return None
    try:
        from openjiuwen.harness.security.script_safety import check_script_invocation
    except ImportError:
        _script_safety_missing = True
        logger.warning(
            "[CommandGuard] script_safety unavailable; generated-script check skipped",
        )
        return None
    try:
        from jiuwenswarm.agents.harness.common.tools.command_tools import _context_cwd

        base = Path(workdir).expanduser() if workdir else _context_cwd()
        if not base.is_absolute():
            base = _context_cwd() / base
        return check_script_invocation(command, base)
    except Exception:
        if not _script_safety_error_logged:
            _script_safety_error_logged = True
            logger.warning(
                "[CommandGuard] script safety check failed; blocking unverifiable command",
                exc_info=True,
            )
        else:
            logger.warning(
                "[CommandGuard] script safety check failed; blocking unverifiable command",
            )
        return "[SCRIPT_SAFETY] blocked: cannot verify generated script safety"


def _pre_execute_shell_command(
        command: str, tool_name: str = "shell",
) -> str | None:
    """Return an error string when *command* must not run; else None."""
    from openjiuwen.core.sys_operation.shell_process_registry import (
        resolve_shell_session_id,
    )

    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _blocked_kind,
        _check_command_safety,
        _check_worktree_path_safety,
        _enforce_tui_spawn_budget,
    )

    blocked = _check_command_safety(command)
    if blocked:
        # 只记录被拦截的类型（自然语言描述），不打印命令内容。
        logger.warning(
            "[CommandGuard] blocked tool=%s reason=%s",
            tool_name, _blocked_kind(blocked),
        )
        return f"[ERROR]: command rejected for safety ({blocked})."
    script_error = _check_script_safety(command)
    if script_error:
        logger.warning(
            "[CommandGuard] blocked tool=%s reason=unsafe generated script",
            tool_name,
        )
        return f"[ERROR]: {script_error}"
    worktree_block = _check_worktree_path_safety(command)
    if worktree_block:
        return f"[ERROR]: {worktree_block}"
    spawn_block = _enforce_tui_spawn_budget(command, resolve_shell_session_id() or "")
    if spawn_block:
        return f"[ERROR]: {spawn_block}"
    return None


def _shell_mismatch(tool_name: str, command: str) -> str | None:
    """Reject commands whose syntax belongs to a different shell tool."""
    if tool_name == "bash":
        from jiuwenswarm.agents.harness.common.tools.command_tools import _is_powershell_command

        if _is_powershell_command(command):
            return (
                "PowerShell syntax was sent to the bash tool; retry with the "
                "powershell tool (or mcp_exec_command with shell_type=\"powershell\")."
            )
    return None


def _safe_path_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value or "default")
    return cleaned[:80] or "default"


def _background_output_paths(session_id: str, task_id: str) -> tuple[str, str]:
    from openjiuwen.core.sys_operation.cwd import get_cwd, get_workspace

    base = pathlib.Path(get_workspace() or get_cwd()).resolve()
    directory = base / ".jiuwenswarm" / "bg_tasks" / _safe_path_component(session_id)
    directory.mkdir(parents=True, exist_ok=True)
    return (
        str(directory / f"{task_id}.stdout.log"),
        str(directory / f"{task_id}.stderr.log"),
    )


def _remove_model_facing_shell_params(tool: Any) -> None:
    """Remove shell inputs that Swarm does not expose to the model."""
    card = getattr(tool, "card", None)
    params = getattr(card, "input_params", None) if card is not None else None
    if not isinstance(params, dict):
        return
    properties = params.get("properties")
    if isinstance(properties, dict):
        properties.pop("description", None)


def _ensure_bash_background_card(tool: Any, language: str) -> None:
    """Normalize the model-facing Bash card without changing execution behavior."""
    card = getattr(tool, "card", None)
    if card is None:
        return
    _remove_model_facing_shell_params(tool)
    lang = language if language in _COMPACT_BASH_DESCRIPTION else "cn"
    params = getattr(card, "input_params", None)
    if isinstance(params, dict):
        properties = params.setdefault("properties", {})
        if isinstance(properties, dict):
            # The BashTool wrapper fixes shell_type to "bash" before invoking
            # the upstream tool. Do not expose a model-facing selector that
            # cannot affect execution.
            properties.pop("shell_type", None)
            entry = properties.get("run_in_background")
            if not isinstance(entry, dict):
                entry = {"type": "boolean"}
            entry["type"] = "boolean"
            entry["description"] = _BASH_BACKGROUND_PARAM[lang]
            properties["run_in_background"] = entry
    card.description = _COMPACT_BASH_DESCRIPTION[lang]


def _ensure_powershell_background_card(tool: Any, language: str) -> None:
    """Normalize the model-facing PowerShell card without changing execution behavior."""
    card = getattr(tool, "card", None)
    if card is None:
        return
    _remove_model_facing_shell_params(tool)
    lang = language if language in _COMPACT_POWERSHELL_DESCRIPTION else "cn"
    params = getattr(card, "input_params", None)
    if isinstance(params, dict):
        properties = params.setdefault("properties", {})
        if isinstance(properties, dict):
            entry = properties.get("background")
            if not isinstance(entry, dict):
                entry = {"type": "boolean"}
            entry["type"] = "boolean"
            entry["description"] = _POWERSHELL_BACKGROUND_PARAM[lang]
            properties["background"] = entry
    card.description = _COMPACT_POWERSHELL_DESCRIPTION[lang]


def _wrap_card_init(
        original: Callable[..., None],
        ensure_fn: Callable[[Any, str], None],
) -> Callable[..., None]:
    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        language = "cn"
        try:
            bound = inspect.signature(original).bind(self, *args, **kwargs)
            bound.apply_defaults()
            raw_language = bound.arguments.get("language", "cn")
            if isinstance(raw_language, str):
                language = raw_language
        except TypeError:
            raw_language = kwargs.get("language")
            if isinstance(raw_language, str):
                language = raw_language
        ensure_fn(self, language)

    init.jiuwenswarm_card_wrapped = True  # type: ignore[attr-defined]
    return init


def _file_size(path: str | None) -> int:
    if not path:
        return 0
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _apply_background_contract(
    data: dict[str, Any],
    *,
    timed_out: bool,
    foreground_budget_seconds: int | None = None,
) -> None:
    task_id = str(data.get("task_id") or "")
    if timed_out:
        data["status"] = "detached"
        decision_note = (
            "The command is still running after the foreground timeout. "
            "Keep it with bash_output(task_id) or discard it with bash_kill(task_id). "
            "If the next command replaces this one (same goal, better approach), "
            "bash_kill this task first; if it is a different task, you may keep "
            "this running — a completion notification arrives. "
            "Do not rerun the same command unchanged."
        )
        next_actions = [
            f"bash_output(task_id={task_id!r}) to read the result",
            f"bash_kill(task_id={task_id!r}) if it is no longer needed",
            "If the next command replaces this one (same goal, better approach), "
            f"bash_kill(task_id={task_id!r}) first — do not leave a superseded "
            "command running; if it is a different task, you may keep this one "
            "running and a completion notification arrives.",
            "Do not rerun the same command unchanged.",
            "For long outputs, read incrementally (offset=next_offset) or use "
            "filter='<regex>' (e.g. 'error|warn|failed'); use mode=tail for the "
            "latest status instead of pulling everything.",
            "Check the task once with bash_output; if it is still running, go "
            "do other work — a completion notification arrives when it finishes. "
            "Do not poll in a loop.",
        ]
    else:
        data["status"] = "background"
        decision_note = "The command was explicitly started in the background."
        next_actions = [
            f"bash_output(task_id={task_id!r}) to read the result",
            f"bash_kill(task_id={task_id!r}) if it is no longer needed",
            "If the next command replaces this one (same goal, better approach), "
            f"bash_kill(task_id={task_id!r}) first — do not leave a superseded "
            "command running; if it is a different task, you may keep this one "
            "running and a completion notification arrives.",
            "For long outputs, read incrementally (offset=next_offset) or use "
            "filter='<regex>' (e.g. 'error|warn|failed'); use mode=tail for the "
            "latest status instead of pulling everything.",
            "Check the task once with bash_output; if it is still running, go "
            "do other work — a completion notification arrives when it finishes. "
            "Do not poll in a loop.",
        ]
    data["kind"] = "background_task"
    data["is_complete"] = False
    if timed_out and foreground_budget_seconds is not None:
        data["foreground_budget_seconds"] = int(foreground_budget_seconds)
    data["decision"] = {"keep": "bash_output(task_id)", "discard": "bash_kill(task_id)", "note": decision_note}
    data["next_actions"] = next_actions
    data["output"] = {
        "stdout_path": data.get("stdout_path"),
        "stderr_path": data.get("stderr_path"),
        "bytes_so_far": _file_size(data.get("stdout_path")),
    }


def _wrap_invoke(
        original: Callable[..., Awaitable[Any]],
        tool_name: str,
) -> Callable[..., Awaitable[Any]]:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    async def invoke(self: Any, inputs: dict[str, Any], **kwargs: Any) -> Any:
        parsed = getattr(self, "_parse_inputs")(inputs)
        if parsed.command:
            mismatch = _shell_mismatch(tool_name, parsed.command)
            if mismatch:
                return ToolOutput(success=False, error=mismatch)
            err = _pre_execute_shell_command(parsed.command, tool_name)
            if err:
                return ToolOutput(success=False, error=err)
        routed_inputs = dict(inputs)
        routed_inputs["shell_type"] = tool_name
        background_ctx = None
        session_id = "default"
        if tool_name in ("bash", "powershell"):
            from openjiuwen.core.sys_operation.shell_process_registry import (
                resolve_shell_session_id,
            )

            session_id = resolve_shell_session_id() or "default"
        bg_requested = bool(inputs.get("run_in_background") or inputs.get("background"))
        if tool_name in ("bash", "powershell") and bg_requested:
            # Always generate the task id server-side: a model-supplied value
            # would flow into output file paths and must never be trusted.
            task_id = f"cmd_{uuid.uuid4().hex[:12]}"
            stdout_path, stderr_path = _background_output_paths(session_id, task_id)
            routed_inputs["_task_id"] = task_id
            routed_inputs["_stdout_path"] = stdout_path
            routed_inputs["_stderr_path"] = stderr_path
            background_ctx = (task_id, session_id, stdout_path, stderr_path)
        output = await original(self, routed_inputs, **kwargs)
        data = getattr(output, "data", None)
        if (
            tool_name in ("bash", "powershell")
            and getattr(output, "success", False)
            and isinstance(data, dict)
            and data.get("task_id")
            and (data.get("timed_out") or data.get("status") in {"started", "running"})
        ):
            from jiuwenswarm.agents.harness.common.channel_runtime_context import (
                CURRENT_CHANNEL_ID,
            )
            from jiuwenswarm.agents.harness.common.tools.background_notifier import (
                start_background_monitor,
            )
            from jiuwenswarm.agents.harness.common.tools.background_tasks import (
                BackgroundTask,
                register_background_task,
            )
            from jiuwenswarm.agents.harness.common.tools.turn_request_identity import (
                resolve_artifact_delivery,
            )

            task_id = str(data["task_id"])
            stdout_path = data.get("stdout_path")
            stderr_path = data.get("stderr_path")
            if background_ctx is not None:
                _, session_id, default_stdout, default_stderr = background_ctx
                stdout_path = stdout_path or default_stdout
                stderr_path = stderr_path or default_stderr
            delivery = resolve_artifact_delivery(
                fallback_request_id=None,
                fallback_session_id=session_id,
                fallback_channel_id=CURRENT_CHANNEL_ID.get(),
                metadata=None,
            )
            timed_out = bool(data.get("timed_out"))
            _apply_background_contract(
                data,
                timed_out=timed_out,
                foreground_budget_seconds=int(getattr(parsed, "timeout", 0) or 0) or None,
            )
            data.setdefault("session_id", session_id)
            data.setdefault("output_file", stdout_path)
            data.setdefault("output_stderr_file", stderr_path)
            register_background_task(
                BackgroundTask(
                    task_id=task_id,
                    session_id=session_id,
                    pid=data.get("pid"),
                    command=str(routed_inputs.get("command") or ""),
                    cwd=str(routed_inputs.get("workdir") or getattr(parsed, "workdir", "") or ""),
                    stdout_path=stdout_path,
                    stderr_path=stderr_path,
                    status=str(data.get("status") or "running"),
                    request_id=delivery.turn_request_id,
                    channel_id=delivery.channel_id,
                    metadata=delivery.metadata,
                )
            )
            start_background_monitor(task_id)
        return output

    invoke.jiuwenswarm_safety_wrapped = True
    return invoke


def _wrap_stream(
        original: Callable[..., Any],
        tool_name: str,
) -> Callable[..., Any]:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    async def stream(self: Any, inputs: dict[str, Any], **kwargs: Any):
        parsed = getattr(self, "_parse_inputs")(inputs)
        if parsed.command:
            mismatch = _shell_mismatch(tool_name, parsed.command)
            if mismatch:
                yield ToolOutput(success=False, error=mismatch)
                return
            err = _pre_execute_shell_command(parsed.command, tool_name)
            if err:
                yield ToolOutput(success=False, error=err)
                return
        routed_inputs = dict(inputs)
        routed_inputs["shell_type"] = tool_name
        async for item in original(self, routed_inputs, **kwargs):
            yield item

    stream.jiuwenswarm_safety_wrapped = True
    return stream


def _patch_tool_class(tool_cls: type, tool_name: str) -> None:
    if not getattr(tool_cls.invoke, "jiuwenswarm_safety_wrapped", False):
        tool_cls.invoke = _wrap_invoke(tool_cls.invoke, tool_name)
    if not getattr(tool_cls.stream, "jiuwenswarm_safety_wrapped", False):
        tool_cls.stream = _wrap_stream(tool_cls.stream, tool_name)
    already_card_wrapped = getattr(tool_cls.__init__, "jiuwenswarm_card_wrapped", False)
    if tool_name == "bash" and not already_card_wrapped:
        tool_cls.__init__ = _wrap_card_init(tool_cls.__init__, _ensure_bash_background_card)
    elif tool_name == "powershell" and not already_card_wrapped:
        tool_cls.__init__ = _wrap_card_init(
            tool_cls.__init__, _ensure_powershell_background_card
        )


def _contains_unquoted_semicolon(command: str) -> bool:
    quote: str | None = None
    for char in command:
        if char in {'"', "'"}:
            quote = None if quote == char else char if quote is None else quote
        elif char == ";" and quote is None:
            return True
    return False


def _patch_shell_execution_plan() -> None:
    import openjiuwen.core.sys_operation.local.shell_operation as shell_module

    operation_cls = shell_module.ShellOperation
    original = operation_cls._resolve_execution_plan
    if getattr(original, "jiuwenswarm_semicolon_routing_wrapped", False):
        return

    def resolve_execution_plan(command: str, shell_type: Any) -> tuple[list[str] | str, bool, str]:
        plan, use_shell, resolved_shell = original(command, shell_type)
        if resolved_shell != "cmd" or getattr(shell_type, "value", shell_type) != "auto":
            return plan, use_shell, resolved_shell

        if not _contains_unquoted_semicolon(command):
            return plan, use_shell, resolved_shell

        exe = shell_module._available_bash(allow_wsl=False)
        if exe:
            normalized = shell_module._normalize_windows_paths_for_bash(command)
            return [exe, "-lc", normalized], False, "bash"

        ps_exe = shell_module._available_powershell()
        return [ps_exe, "-NoProfile", "-NonInteractive", "-Command", command], False, "powershell"

    resolve_execution_plan.jiuwenswarm_semicolon_routing_wrapped = True
    operation_cls._resolve_execution_plan = staticmethod(resolve_execution_plan)


def _kill_windows_descendants(pid: int | None) -> None:
    """Kill every live descendant of *pid*, deepest first."""
    if pid is None:
        return
    import psutil

    try:
        descendants = psutil.Process(pid).children(recursive=True)
    except psutil.Error:
        return
    for proc in reversed(descendants):
        with contextlib.suppress(psutil.Error):
            proc.kill()


def _install_windows_tree_kill() -> None:
    """Make shell-tool timeouts and interrupts kill the whole tree on Windows.

    openjiuwen kills only the direct child there (cmd / powershell / bash), so
    everything a command started (python -> node -> chrome ...) kept running
    after each timeout or interrupt. POSIX already kills the process group.
    Processes whose parent has already exited cannot be found this way.

    Deliberately patches openjiuwen private internals (hence the waiver
    below) until the tree-kill moves into openjiuwen itself as one shared
    helper; every access is guarded by the jiuwenswarm_tree_kill marker so
    re-installation never double-wraps.
    """
    # pylint: disable=protected-access
    from openjiuwen.core.sys_operation import shell_process_registry
    from openjiuwen.core.sys_operation.local.utils import AsyncProcessHandler

    from jiuwenswarm.agents.harness.common.tools import command_tools

    original_kill_tree = AsyncProcessHandler._kill_process_tree
    if not getattr(original_kill_tree, "jiuwenswarm_tree_kill", False):

        def _kill_process_tree(self: Any) -> None:
            # An exited-and-reaped process may have a recycled PID: its
            # "descendants" would then belong to a stranger. asyncio fills
            # returncode once it observes the exit, and until then the PID
            # cannot be recycled, so a None check is a safe liveness gate.
            if getattr(self._process, "returncode", None) is None:
                _kill_windows_descendants(self._process.pid)
            original_kill_tree(self)

        _kill_process_tree.jiuwenswarm_tree_kill = True
        AsyncProcessHandler._kill_process_tree = _kill_process_tree

    original_terminate = shell_process_registry.terminate_shell_process
    if not getattr(original_terminate, "jiuwenswarm_tree_kill", False):

        def terminate_shell_process(proc: Any) -> bool:
            # Popen-style handles keep returncode None until somebody polls,
            # so an already-exited child would slip through a bare attribute
            # check and its recycled PID's "descendants" would be killed.
            if getattr(proc, "returncode", None) is None:
                poll = getattr(proc, "poll", None)
                if poll is not None:
                    with contextlib.suppress(Exception):
                        poll()
            if getattr(proc, "returncode", None) is None:
                _kill_windows_descendants(getattr(proc, "pid", None))
            return original_terminate(proc)

        terminate_shell_process.jiuwenswarm_tree_kill = True
        shell_process_registry.terminate_shell_process = terminate_shell_process
        # command_tools imported the function by name, so rebind it there too.
        command_tools.terminate_shell_process = terminate_shell_process


def install_shell_tool_safety_hooks() -> None:
    """Idempotently wire safety checks into harness shell tools.

    Imports the tool classes. Startup uses ``register_shell_safety_import_hook``
    so the import waits until something actually loads BashTool.
    """
    global _installed
    if _installed:
        return

    from openjiuwen.harness.tools.shell.bash._tool import BashTool

    _patch_tool_class(BashTool, "bash")
    _patch_shell_execution_plan()

    try:
        from openjiuwen.harness.tools.shell.powershell._tool import PowerShellTool

        _patch_tool_class(PowerShellTool, "powershell")
    except ImportError:
        pass

    if os.name == "nt":
        _install_windows_tree_kill()

    _installed = True


def _on_bash_tool_loaded(module: Any) -> None:
    _patch_tool_class(module.BashTool, "bash")
    _patch_shell_execution_plan()
    if os.name == "nt":
        _install_windows_tree_kill()
    global _installed
    _installed = True


def _on_powershell_tool_loaded(module: Any) -> None:
    _patch_tool_class(module.PowerShellTool, "powershell")


def register_shell_safety_import_hook() -> None:
    """Patch BashTool / PowerShellTool when their modules load.

    Does not import those modules. A command that loads the class therefore
    runs with the safety wrapper already installed.
    """
    from jiuwenswarm.common.import_hook import register_post_import_hook

    register_post_import_hook(
        "openjiuwen.harness.tools.shell.bash._tool",
        _on_bash_tool_loaded,
    )
    register_post_import_hook(
        "openjiuwen.harness.tools.shell.powershell._tool",
        _on_powershell_tool_loaded,
    )


def reset_installed_flag() -> None:
    """Reset the installed flag so hooks can be re-applied (for testing)."""
    global _installed
    _installed = False


__all__ = [
    "_remove_model_facing_shell_params",
    "_ensure_bash_background_card",
    "_ensure_powershell_background_card",
    "_install_windows_tree_kill",
    "_kill_windows_descendants",
    "_patch_tool_class",
    "_pre_execute_shell_command",
    "_shell_mismatch",
    "_wrap_invoke",
    "install_shell_tool_safety_hooks",
    "register_shell_safety_import_hook",
    "reset_installed_flag",
]
