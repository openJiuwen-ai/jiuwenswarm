# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Apply jiuwenswarm shell safety rules to openjiuwen BashTool / PowerShellTool.

The agent's primary shell tool is ``bash`` (openjiuwen ``BashTool``), not
``mcp_exec_command``.  Safety checks in ``command_tools`` only affect the latter
unless we hook the harness tools here.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import re
import uuid
from typing import Any, Awaitable, Callable

from jiuwenswarm.agents.harness.common.tools.windows_elevation import check_elevation, report_child_status

_installed = False


def _pre_execute_shell_command(command: str, *, foreground_shell: bool = False) -> str | None:
    """Return an error string when *command* must not run; else None."""
    from openjiuwen.core.sys_operation.shell_process_registry import (
        resolve_shell_session_id,
    )

    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _check_command_safety,
        _check_worktree_path_safety,
        _enforce_tui_spawn_budget,
    )

    blocked = _check_command_safety(command)
    if blocked:
        return f"[ERROR]: command rejected for safety ({blocked})."
    worktree_block = _check_worktree_path_safety(command)
    if worktree_block:
        return f"[ERROR]: {worktree_block}"
    spawn_block = _enforce_tui_spawn_budget(command, resolve_shell_session_id() or "")
    if spawn_block:
        return f"[ERROR]: {spawn_block}"
    return check_elevation(command, foreground_shell=foreground_shell)


def _foreground_powershell(parsed: Any) -> bool:
    background = getattr(parsed, "run_in_background", False) or getattr(parsed, "background", False)
    return not background and getattr(parsed, "shell_type", "powershell") in {"auto", "powershell"}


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
    detach_reason: str | None = None,
) -> None:
    task_id = str(data.get("task_id") or "")
    if detach_reason is None and timed_out:
        detach_reason = "timeout"
    is_detached = bool(data.get("detached") or data.get("detach_reason") or timed_out)
    if is_detached:
        data["status"] = "detached"
        data.setdefault("detach_reason", detach_reason or "timeout")
        if detach_reason == "shell_exited":
            decision_note = (
                "The command shell exited but left background descendants running. "
                "Keep them with bash_output(task_id) or discard them with bash_kill(task_id). "
                "If the next command replaces this one (same goal, better approach), "
                "bash_kill this task first; if it is a different task, you may keep "
                "these processes running — a completion notification arrives. "
                "Do not rerun the same command unchanged."
            )
            next_actions = [
                f"bash_output(task_id={task_id!r}) to read the result",
                f"bash_kill(task_id={task_id!r}) if it is no longer needed",
                "The shell itself exited while its descendants keep running; "
                "shell_exit_code records the shell exit status.",
                "For long outputs, read incrementally (offset=next_offset) or use "
                "filter='error' (literal substring matching, e.g. 'error' or 'failed'); "
                "use mode=tail for the latest status instead of pulling everything.",
                "Check the task once with bash_output; if it is still running, go "
                "do other work — a completion notification arrives when it finishes. "
                "Do not poll in a loop.",
            ]
        else:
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
                "filter='error' (literal substring matching, e.g. 'error' or 'failed'); "
                "use mode=tail for the latest status instead of pulling everything.",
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
            "filter='error' (literal substring matching, e.g. 'error' or 'failed'); "
            "use mode=tail for the latest status instead of pulling everything.",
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
    tool_name: str = "",
) -> Callable[..., Awaitable[Any]]:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    async def invoke(self: Any, inputs: dict[str, Any], **kwargs: Any) -> Any:
        parsed = getattr(self, "_parse_inputs")(inputs)
        if parsed.command:
            err = _pre_execute_shell_command(parsed.command, foreground_shell=_foreground_powershell(parsed))
            if err:
                return ToolOutput(success=False, error=err)
        routed_inputs = {k: v for k, v in inputs.items() if not str(k).startswith("_")}
        if tool_name in ("bash", "powershell") and not routed_inputs.get("shell_type"):
            routed_inputs["shell_type"] = tool_name
        background_ctx = None
        capture_binding = None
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
            capture_binding = {
                "task_id": task_id,
                "stdout_path": stdout_path,
                "stderr_path": stderr_path,
            }
            background_ctx = (task_id, session_id, stdout_path, stderr_path)
        call_kwargs = dict(kwargs)
        if capture_binding is not None:
            # Trusted host plumbing goes through invoke kwargs; models can only
            # influence the tool arguments dict.
            call_kwargs["_background_capture"] = capture_binding
        output = report_child_status(
            parsed.command, await original(self, routed_inputs, **call_kwargs)
        )
        data = getattr(output, "data", None)
        if (
            tool_name in ("bash", "powershell")
            and getattr(output, "success", False)
            and isinstance(data, dict)
            and data.get("task_id")
            and (
                data.get("detached")
                or data.get("timed_out")
                or data.get("detach_reason")
                or data.get("status") in {"started", "running"}
            )
        ):
            from jiuwenswarm.agents.harness.common.tools.background_notifier import (
                start_background_monitor,
            )
            from jiuwenswarm.agents.harness.common.tools.background_tasks import (
                BackgroundTask,
                register_background_task,
            )

            task_id = str(data["task_id"])
            stdout_path = data.get("stdout_path")
            stderr_path = data.get("stderr_path")
            if background_ctx is not None:
                _, session_id, default_stdout, default_stderr = background_ctx
                stdout_path = stdout_path or default_stdout
                stderr_path = stderr_path or default_stderr
            request_id = ""
            channel_id = ""
            try:
                from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
                    TOOL_PERMISSION_CHANNEL_ID,
                    TOOL_PERMISSION_REQUEST_ID,
                )

                request_id = TOOL_PERMISSION_REQUEST_ID.get() or ""
                channel_id = TOOL_PERMISSION_CHANNEL_ID.get() or ""
            except Exception:
                pass
            timed_out = bool(data.get("timed_out"))
            _apply_background_contract(
                data,
                timed_out=timed_out,
                foreground_budget_seconds=int(getattr(parsed, "timeout", 0) or 0) or None,
                detach_reason=data.get("detach_reason"),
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
                    request_id=request_id,
                    channel_id=channel_id,
                    metadata={},
                )
            )
            start_background_monitor(task_id)
        return output

    invoke.jiuwenswarm_safety_wrapped = True
    return invoke


def _wrap_stream(
    original: Callable[..., Any],
    tool_name: str = "",
) -> Callable[..., Any]:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    async def stream(self: Any, inputs: dict[str, Any], **kwargs: Any):
        parsed = getattr(self, "_parse_inputs")(inputs)
        if parsed.command:
            err = _pre_execute_shell_command(parsed.command, foreground_shell=_foreground_powershell(parsed))
            if err:
                yield ToolOutput(success=False, error=err)
                return
        if tool_name in ("bash", "powershell") and bool(
            inputs.get("run_in_background") or inputs.get("background")
        ):
            yield ToolOutput(
                success=False,
                error=(
                    "Background execution is not supported on the streaming shell "
                    "path; call the non-streaming tool with run_in_background=true "
                    "instead."
                ),
            )
            return
        routed_inputs = {k: v for k, v in inputs.items() if not str(k).startswith("_")}
        if tool_name in ("bash", "powershell") and not routed_inputs.get("shell_type"):
            routed_inputs["shell_type"] = tool_name
        async for item in original(self, routed_inputs, **kwargs):
            yield report_child_status(parsed.command, item)

    stream.jiuwenswarm_safety_wrapped = True
    return stream


def _patch_tool_class(tool_cls: type, tool_name: str = "") -> None:
    if not getattr(tool_cls.invoke, "jiuwenswarm_safety_wrapped", False):
        tool_cls.invoke = _wrap_invoke(tool_cls.invoke, tool_name)
    if not getattr(tool_cls.stream, "jiuwenswarm_safety_wrapped", False):
        tool_cls.stream = _wrap_stream(tool_cls.stream, tool_name)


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
    """Idempotently wire safety checks into harness shell tools."""
    global _installed
    if _installed:
        return

    from openjiuwen.harness.tools.shell.bash._tool import BashTool

    _patch_tool_class(BashTool, "bash")

    try:
        from openjiuwen.harness.tools.shell.powershell._tool import PowerShellTool

        _patch_tool_class(PowerShellTool, "powershell")
    except ImportError:
        pass

    if os.name == "nt":
        _install_windows_tree_kill()

    _installed = True


def reset_installed_flag() -> None:
    """Reset the installed flag so hooks can be re-applied (for testing)."""
    global _installed
    _installed = False


__all__ = [
    "_apply_background_contract",
    "_background_output_paths",
    "_install_windows_tree_kill",
    "_kill_windows_descendants",
    "_patch_tool_class",
    "_pre_execute_shell_command",
    "_wrap_invoke",
    "_wrap_stream",
    "install_shell_tool_safety_hooks",
    "reset_installed_flag",
]
