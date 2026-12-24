# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Command execution tools implemented with openjiuwen @tool style."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import locale
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from openjiuwen.core.foundation.tool import tool
from openjiuwen.core.sys_operation.shell_process_registry import (
    consume_shell_session_cancelled,
    register_shell_process,
    resolve_shell_session_id,
    terminate_shell_process,
    unregister_shell_process,
)

from jiuwenswarm.common.pip_isolation_patterns import FALLBACK_PIP_MUTATION_RE
from jiuwenswarm.common.utils import get_agent_workspace_dir

logger = logging.getLogger(__name__)


class CommandCancelled(Exception):
    """Raised when a blocking command is terminated by user interrupt."""


# ── jiuwenswarm-tui 反复 spawn 护栏 ────────────────────────────────
#
# Background:
#   The agent has been observed entering reflexive loops where it spawns the
#   ``jiuwenswarm-tui`` binary (directly or via ``@microsoft/tui-test`` specs)
#   over and over, each subprocess opening a real WebSocket session against
#   the same gateway. Every spawn does full session init + teardown, burns
#   API tokens, floods the gateway with TUI sessions opening/closing within
#   seconds, and ends up confusing the user (the agent's child TUIs appear
#   to "mysteriously open and close" on screen).
#
# Scope:
#   Only ``mcp_exec_command`` invocations that *start* a TUI subprocess are
#   throttled. Reading docs, listing files, building wheels, etc. are
#   untouched. Throttling is per-session_id so two unrelated user sessions
#   never block each other.
#
# Policy:
#   Max ``TUI_SPAWN_LIMIT`` spawns per ``_TUI_SPAWN_WINDOW_SECONDS`` per
#   session. When exceeded we return an error string explaining the limit
#   and pointing the agent at non-spawning alternatives. No silent failure.
TUI_SPAWN_LIMIT = 3
_TUI_SPAWN_WINDOW_SECONDS = 300.0
_TUI_SPAWN_HISTORY: dict[str, list[float]] = {}
_TUI_SPAWN_LAST_PURGE: float = 0.0

_TUI_SPAWN_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Direct invocation of the installed binary.
    re.compile(r"\bjiuwenswarm-tui(?:\s|$|['\"])", re.IGNORECASE),
    # @microsoft/tui-test runner driving a spec that launches the TUI.
    # We deliberately keep this loose; false positives just mean the agent
    # is asked to slow down on something that *probably* spawns TUIs.
    re.compile(r"\bnode\b[^|;&\n]*\.spec\.ts\b", re.IGNORECASE),
)


def _command_spawns_tui(command: str) -> bool:
    return any(p.search(command) for p in _TUI_SPAWN_PATTERNS)


def _purge_stale_tui_spawn_buckets(now: float) -> None:
    """Remove buckets whose entries have all expired.

    Called opportunistically from ``_enforce_tui_spawn_budget`` so the
    module-level ``_TUI_SPAWN_HISTORY`` dict does not grow without bound
    as sessions come and go.  We rate-limit the sweep to at most once per
    window; it is O(n_buckets) and only needed when traffic is heavy enough
    for stale keys to matter.
    """
    global _TUI_SPAWN_LAST_PURGE
    if now - _TUI_SPAWN_LAST_PURGE < _TUI_SPAWN_WINDOW_SECONDS:
        return
    _TUI_SPAWN_LAST_PURGE = now
    cutoff = now - _TUI_SPAWN_WINDOW_SECONDS
    stale_keys = [
        bucket
        for bucket, history in _TUI_SPAWN_HISTORY.items()
        if not history or history[-1] < cutoff
    ]
    for bucket in stale_keys:
        del _TUI_SPAWN_HISTORY[bucket]


def _enforce_tui_spawn_budget(command: str, session_id: str) -> str | None:
    """Return an error string if this session has exceeded the spawn budget; else None.

    ``session_id`` may be empty (no contextvar set). In that case we still
    throttle under a synthetic "__global__" bucket so unattached invocations
    can't trivially bypass the limit by clearing the session id.
    """
    if not _command_spawns_tui(command):
        return None
    bucket = (session_id or "").strip() or "__global__"
    now = time.monotonic()
    _purge_stale_tui_spawn_buckets(now)
    history = _TUI_SPAWN_HISTORY.get(bucket, [])
    cutoff = now - _TUI_SPAWN_WINDOW_SECONDS
    history = [t for t in history if t >= cutoff]
    if len(history) >= TUI_SPAWN_LIMIT:
        oldest = history[0]
        retry_in = max(1, int(_TUI_SPAWN_WINDOW_SECONDS - (now - oldest)))
        _TUI_SPAWN_HISTORY[bucket] = history
        return (
            f"jiuwenswarm-tui spawn budget exceeded for this session "
            f"({TUI_SPAWN_LIMIT} spawns / {int(_TUI_SPAWN_WINDOW_SECONDS)}s). "
            f"Retry in ~{retry_in}s, or — preferred — stop driving the TUI "
            f"via @microsoft/tui-test loops. To validate TUI behaviour, "
            f"inspect existing recordings/snapshots, exercise the gateway "
            f"with a non-interactive script, or ask the user to run the TUI "
            f"manually. Each real TUI spawn opens a full gateway session and "
            f"burns API tokens; treat it as expensive."
        )
    history.append(now)
    _TUI_SPAWN_HISTORY[bucket] = history
    return None


_POWERSHELL_TOKENS = (
    "powershell ",
    "powershell.exe ",
    "pwsh ",
    "pwsh.exe ",
    "get-childitem",
    "set-location",
    "remove-item",
    "test-path",
    "join-path",
    "select-object",
    "where-object",
    "foreach-object",
    "invoke-webrequest",
    "invoke-restmethod",
    "out-file",
    "start-process",
    "$env:",
    "$psversiontable",
    "$null",
    "$true",
    "$false",
)

_VALID_SHELL_TYPES = {"auto", "cmd", "powershell", "bash", "sh"}
# 命令输出默认上限。0 只作为调用方显式 opt-out；非法/负值回落到这里，
# 不能回落到 0（否则模型把参数传成 null/"" 时又会恢复无界 stderr）。
_DEFAULT_MAX_OUTPUT_CHARS = 20_000
_POWERSHELL_EXECUTABLE_PATTERN = re.compile(r"^\s*(?:powershell(?:\.exe)?|pwsh(?:\.exe)?)\b", re.IGNORECASE)
_POWERSHELL_COMMAND_ARG_PATTERN = re.compile(r"(?is)(?:^|\s)-(?:command|c)\s+(?P<script>.+)\s*$")
_POSIX_COMMANDS = frozenset({
    "ls", "grep", "egrep", "fgrep", "cat", "head", "tail", "find", "rm",
    "cp", "mv", "touch", "chmod", "chown", "sed", "awk", "gawk", "cut",
    "sort", "uniq", "wc", "du", "df", "pwd", "which", "mkdir",
})
_QUOTED_WINDOWS_PATH_PATTERN = re.compile(r"(?P<quote>['\"])(?P<path>[A-Za-z]:\\[^'\"]+)(?P=quote)")
_UNQUOTED_WINDOWS_PATH_PATTERN = re.compile(r"(?<![\w/])(?P<path>[A-Za-z]:\\[^\s|&;]+)")


def _translate_mkdir_p_to_powershell(segment: str) -> str | None:
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        return None
    if not tokens:
        return None
    base = _strip_matching_quotes(tokens[0]).rsplit("/", maxsplit=1)[-1].rsplit("\\", maxsplit=1)[-1].lower()
    if base.endswith(".exe"):
        base = base[:-4]
    if base != "mkdir":
        return None
    has_p = False
    paths: list[str] = []
    other_flags: list[str] = []
    for tok in tokens[1:]:
        stripped = _strip_matching_quotes(tok)
        if stripped == "-p" or stripped == "--parents":
            has_p = True
        elif stripped.startswith("-"):
            other_flags.append(stripped)
        else:
            paths.append(tok)
    if not has_p:
        return None
    if other_flags:
        return None
    if not paths:
        return None
    items = []
    for p in paths:
        bare = _strip_matching_quotes(p)
        escaped = bare.replace("'", "''")
        items.append(f"New-Item -ItemType Directory -Path '{escaped}' -Force")
    return "; ".join(items)


def _translate_posix_segment_for_powershell(segment: str) -> str | None:
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        return None
    if not tokens:
        return None
    base = _strip_matching_quotes(tokens[0]).rsplit("/", maxsplit=1)[-1].rsplit("\\", maxsplit=1)[-1].lower()
    if base.endswith(".exe"):
        base = base[:-4]
    if base == "mkdir":
        return _translate_mkdir_p_to_powershell(segment)
    return None


def _translate_posix_for_powershell(command: str) -> str | None:
    segments = _split_shell_segments(command)
    if len(segments) != 1:
        return None
    return _translate_posix_segment_for_powershell(segments[0])


def _clip_text(value: str, max_chars: int) -> str:
    if max_chars <= 0 or len(value) <= max_chars:
        return value
    return f"{value[:max_chars]}\n...[truncated]"


def _resolve_max_output_chars(raw_value: Any) -> int:
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_OUTPUT_CHARS
    if value < 0:
        return _DEFAULT_MAX_OUTPUT_CHARS
    return value


def _host_is_windows() -> bool:
    """宿主是否 Windows。独立成函数便于单测替换（直接篡改 ``os.name`` 会破坏
    pathlib 在 Windows 上的行为，不可用于测试）。"""
    return os.name == "nt"


def _is_posix_absolute_path(value) -> bool:
    """远端工作区：沙箱机器（Linux）的绝对路径（如 /workspace）。

    Windows 上 ``Path("/workspace")`` 会被解析成 ``C:\\workspace``，破坏 Linux 路径。
    POSIX 绝对路径应原样保留字符串，不经过 Path 解析。

    判定必须限定 Windows 宿主：Linux/macOS 宿主上本地路径同样以 ``/`` 开头，
    若走字符串分支会同时绕过 ``_resolve_command_workdir`` 的 workdir 边界检查
    （本地 ``/etc`` 等绝对路径被放行）与 ``Path.resolve`` 规范化，属于安全回归。
    Linux 宿主 + 远端沙箱的场景不受影响：cwd 与 project_root 均为远端 POSIX
    路径，``Path`` 解析不改变其值，边界检查（相对 project_root）照常成立。
    """
    if not _host_is_windows():
        return False
    s = str(value or "")
    return s.startswith("/") and not s.startswith("//")


def _context_cwd() -> str | Path:
    try:
        from openjiuwen.core.sys_operation.cwd import get_cwd

        raw = get_cwd()
        if _is_posix_absolute_path(raw):
            return raw
        return Path(raw).resolve()
    except Exception:
        return get_agent_workspace_dir().resolve()


def _context_project_root() -> str | Path:
    try:
        from openjiuwen.core.sys_operation.cwd import get_project_root

        raw = get_project_root()
        if _is_posix_absolute_path(raw):
            return raw
        return Path(raw).resolve()
    except Exception:
        return _context_cwd()


def _context_workspace_root() -> str | Path | None:
    try:
        from openjiuwen.core.sys_operation.cwd import get_workspace

        workspace = get_workspace()
        if _is_posix_absolute_path(workspace):
            return workspace
        return Path(workspace).resolve() if workspace else None
    except Exception:
        return None


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_command_workdir(workdir: str) -> str | Path:
    current_cwd = _context_cwd()
    # 远端工作区：cwd 是 Linux 绝对路径（如 /workspace）。Windows 的 Path 会把它解析成
    # C:\workspace，破坏路径——POSIX 路径应原样作为字符串传给沙箱（Linux 侧），
    # 不做 Path 解析与"是否在 workspace 内"校验（Windows 无法校验 Linux 路径）。
    if isinstance(current_cwd, str):
        if not workdir or workdir in (".", "./"):
            return current_cwd
        if _is_posix_absolute_path(workdir):
            return workdir
        return f"{current_cwd.rstrip('/')}/{workdir.lstrip('/')}"

    candidate = Path(workdir) if workdir else current_cwd
    if not candidate.is_absolute():
        candidate = current_cwd / candidate
    candidate = candidate.resolve()

    allowed_roots = [_context_project_root()]
    workspace_root = _context_workspace_root()
    if workspace_root is not None:
        allowed_roots.append(workspace_root)
    allowed_roots.append(get_agent_workspace_dir().resolve())

    if not any(_is_relative_to(candidate, root) for root in allowed_roots):
        raise ValueError("workdir is outside project workspace")
    return candidate


def _normalize_shell_type(shell_type: str) -> str:
    value = (shell_type or "auto").strip().lower()
    return value if value in _VALID_SHELL_TYPES else "auto"


def _looks_like_powershell(command: str) -> bool:
    lowered = (command or "").strip().lower()
    if not lowered:
        return False
    if any(token in lowered for token in _POWERSHELL_TOKENS):
        return True
    if "@'" in command or '@"' in command:
        return True
    if re.search(r"(^|[\s;(])\$[A-Za-z_][A-Za-z0-9_]*", command):
        return True
    return False


def _available_powershell() -> str:
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        system_powershell = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if system_powershell.exists():
            return str(system_powershell)

    for candidate in ("pwsh", "powershell", "powershell.exe"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return "powershell"


def _is_wsl_bash_path(path: str) -> bool:
    normalized = os.path.normcase(os.path.normpath(path))
    system_root = os.path.normcase(os.path.normpath(os.environ.get("SystemRoot") or r"C:\Windows"))
    return normalized == os.path.join(system_root, "system32", "bash.exe") or (
        "\\microsoft\\windowsapps\\bash.exe" in normalized
    )


def _git_bash_candidates() -> list[Path]:
    candidates: list[Path] = []
    env_path = os.environ.get("GIT_BASH") or os.environ.get("GIT_BASH_PATH")
    if env_path:
        candidates.append(Path(env_path))

    for root in (
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("LocalAppData") and str(Path(os.environ["LocalAppData"]) / "Programs"),
    ):
        if root:
            candidates.append(Path(root) / "Git" / "bin" / "bash.exe")

    git_path = shutil.which("git")
    if git_path:
        git_exe = Path(git_path)
        candidates.append(git_exe.parent.parent / "bin" / "bash.exe")

    return candidates


def _available_git_bash() -> str | None:
    if os.name != "nt":
        return None
    for candidate in _git_bash_candidates():
        if candidate.exists():
            return str(candidate)
    return None


def _available_bash(*, allow_wsl: bool = True) -> str | None:
    if os.name == "nt":
        git_bash = _available_git_bash()
        if git_bash:
            return git_bash
    resolved = shutil.which("bash")
    if resolved and (allow_wsl or not _is_wsl_bash_path(resolved)):
        return resolved
    return None


def _available_sh() -> str | None:
    if os.name == "nt":
        git_bash = _available_git_bash()
        if git_bash:
            sh_path = Path(git_bash).parent.parent / "usr" / "bin" / "sh.exe"
            if sh_path.exists():
                return str(sh_path)
    return shutil.which("sh")


def _strip_matching_quotes(value: str) -> str:
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {'"', "'"}:
        return stripped[1:-1]
    return stripped


def _unwrap_powershell_command(command: str) -> str | None:
    if not _POWERSHELL_EXECUTABLE_PATTERN.match(command or ""):
        return None
    remainder = _POWERSHELL_EXECUTABLE_PATTERN.sub("", command, count=1).strip()
    match = _POWERSHELL_COMMAND_ARG_PATTERN.search(remainder)
    if not match:
        return None
    script = _strip_matching_quotes(match.group("script"))
    return script or None


def _split_shell_segments(command: str) -> list[str]:
    segments: list[str] = []
    current: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(command):
        char = command[index]
        if char in {'"', "'"}:
            quote = None if quote == char else char if quote is None else quote
        if quote is None and command.startswith(("&&", "||"), index):
            segment = "".join(current).strip()
            if segment:
                segments.append(segment)
            current = []
            index += 2
            continue
        if quote is None and char in {"|", ";", "\n", "\r"}:
            segment = "".join(current).strip()
            if segment:
                segments.append(segment)
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    segment = "".join(current).strip()
    if segment:
        segments.append(segment)
    return segments


def _segment_base_command(segment: str) -> str:
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        return ""
    if not tokens:
        return ""
    base = _strip_matching_quotes(tokens[0]).rsplit("/", maxsplit=1)[-1].rsplit("\\", maxsplit=1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def _looks_like_posix(command: str) -> bool:
    return any(_segment_base_command(segment) in _POSIX_COMMANDS for segment in _split_shell_segments(command or ""))


def _normalize_windows_paths_for_bash(command: str) -> str:
    def replace_path(match: re.Match[str]) -> str:
        value = match.group("path").replace("\\", "/")
        quote = match.groupdict().get("quote")
        return f"{quote}{value}{quote}" if quote else value

    normalized = _QUOTED_WINDOWS_PATH_PATTERN.sub(replace_path, command)
    return _UNQUOTED_WINDOWS_PATH_PATTERN.sub(replace_path, normalized)


def _is_executable_file(path: str) -> bool:
    try:
        return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)
    except OSError:
        return False


_POSIX_SHELL_FALLBACK_DIRS = ("/data/app/bin", "/usr/local/bin", "/usr/bin", "/bin")
_POSIX_SHELL_METACHARACTERS = frozenset("|&;<>()$`\\*?[]{}~!\n\r")
_POSIX_SHELL_BUILTINS = frozenset(
    {
        ".", "alias", "bg", "break", "cd", "continue", "eval", "exec", "exit",
        "export", "fg", "for", "function", "if", "jobs", "return", "set",
        "shift", "source", "then", "else", "elif", "fi", "do", "done", "case",
        "esac", "trap", "ulimit", "umask", "unset", "until", "wait", "while",
    }
)
_POSIX_SHELL_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _posix_shell_probe_paths(name: str) -> list[str]:
    paths: list[str] = []
    if name == "sh":
        override = (os.environ.get("JIUWEN_SHELL_PATH") or "").strip()
        if override:
            paths.append(override)
    resolved = shutil.which(name)
    if resolved:
        paths.append(resolved)
    for directory in _POSIX_SHELL_FALLBACK_DIRS:
        paths.append(f"{directory.rstrip('/')}/{name}")
    deduped: list[str] = []
    seen: set[str] = set()
    for path in paths:
        if path not in seen:
            seen.add(path)
            deduped.append(path)
    return deduped


def _posix_shell_candidates(name: str) -> list[str]:
    return [path for path in _posix_shell_probe_paths(name) if _is_executable_file(path)]


def _has_unquoted_shell_metacharacter(command: str) -> bool:
    quote: str | None = None
    index = 0
    while index < len(command):
        char = command[index]
        if quote is not None:
            if char == "\\" and quote == '"':
                index += 2
                continue
            if char == quote:
                quote = None
            elif quote == '"' and char in {"$", "`"}:
                return True
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        if char == "\\":
            return True
        if char in _POSIX_SHELL_METACHARACTERS:
            return True
        index += 1
    return False


def _direct_exec_argv(command: str) -> list[str] | None:
    if not command or _has_unquoted_shell_metacharacter(command):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv:
        return None
    first = argv[0]
    if _POSIX_SHELL_ASSIGNMENT_RE.match(first):
        return None
    base = first.rsplit("/", maxsplit=1)[-1].lower()
    if base.endswith(".exe"):
        base = base[:-4]
    if base in _POSIX_SHELL_BUILTINS:
        return None
    return argv


def _available_unix_shell(prefer_bash: bool) -> Sequence[str]:
    name = "bash" if prefer_bash else "sh"
    for candidate in _posix_shell_candidates(name):
        return [candidate, "-lc" if prefer_bash else "-c"]
    raise RuntimeError(
        f"No executable POSIX shell '{name}' is available on this system "
        f"(probed: {', '.join(_posix_shell_probe_paths(name))})."
    )


def _resolve_execution_plans(command: str, shell_type: str) -> tuple[tuple[list[str] | str, bool, str], ...]:
    normalized = _normalize_shell_type(shell_type)
    if _host_is_windows():
        return (_resolve_execution_plan(command, shell_type),)
    if normalized == "auto":
        plans: list[tuple[list[str] | str, bool, str]] = []
        # Preserve base auto semantics: prefer bash (login shell -lc) when it is
        # executable, and fall back to sh only on hosts without executable bash
        # (e.g. OHOS normal-mode sandbox). Direct argv stays the last fallback
        # for X_OK-but-EACCES hosts.
        for name in ("bash", "sh"):
            flag = "-lc" if name == "bash" else "-c"
            for candidate in _posix_shell_candidates(name):
                plans.append(([candidate, flag, command], False, name))
        argv = _direct_exec_argv(command)
        if argv is not None:
            plans.append((argv, False, "direct"))
        if plans:
            return tuple(plans)
        raise RuntimeError(
            "No executable POSIX shell is available on this system "
            f"(probed: {', '.join(_posix_shell_probe_paths('bash') + _posix_shell_probe_paths('sh'))})."
        )
    if normalized == "sh":
        plans = [([candidate, "-c", command], False, "sh") for candidate in _posix_shell_candidates("sh")]
        if plans:
            return tuple(plans)
        raise RuntimeError(
            "No executable POSIX shell 'sh' is available on this system "
            f"(probed: {', '.join(_posix_shell_probe_paths('sh'))})."
        )
    if normalized == "bash":
        plans = [([candidate, "-lc", command], False, "bash") for candidate in _posix_shell_candidates("bash")]
        if plans:
            return tuple(plans)
        raise RuntimeError(
            "No executable POSIX shell 'bash' is available on this system "
            f"(probed: {', '.join(_posix_shell_probe_paths('bash'))})."
        )
    return (_resolve_execution_plan(command, shell_type),)


def _resolve_execution_plan(command: str, shell_type: str) -> tuple[list[str] | str, bool, str]:
    normalized = _normalize_shell_type(shell_type)
    is_windows = _host_is_windows()

    if is_windows:
        if normalized == "auto":
            powershell_command = _unwrap_powershell_command(command)
            if powershell_command is not None:
                exe = _available_powershell()
                return [exe, "-NoProfile", "-NonInteractive", "-Command", powershell_command], False, "powershell"
            if _looks_like_powershell(command):
                exe = _available_powershell()
                return [exe, "-NoProfile", "-NonInteractive", "-Command", command], False, "powershell"
            if _looks_like_posix(command):
                exe = _available_bash(allow_wsl=False)
                if exe:
                    return [exe, "-lc", _normalize_windows_paths_for_bash(command)], False, "bash"
                translated = _translate_posix_for_powershell(command)
                ps_exe = _available_powershell()
                if translated is not None and ps_exe:
                    return [ps_exe, "-NoProfile", "-NonInteractive", "-Command", translated], False, "powershell"
                if ps_exe:
                    return [ps_exe, "-NoProfile", "-NonInteractive", "-Command", command], False, "powershell"
            normalized = "cmd"
        if normalized == "powershell":
            exe = _available_powershell()
            command = _unwrap_powershell_command(command) or command
            return [exe, "-NoProfile", "-NonInteractive", "-Command", command], False, "powershell"
        if normalized == "cmd":
            return command, True, "cmd"
        if normalized in {"bash", "sh"}:
            exe = _available_bash() if normalized == "bash" else _available_sh()
            if not exe:
                raise RuntimeError(f"Requested shell '{normalized}' is not available on this system.")
            flag = "-lc" if normalized == "bash" else "-c"
            return [exe, flag, _normalize_windows_paths_for_bash(command)], False, normalized
        raise RuntimeError(f"Unsupported shell_type for Windows: {normalized}")

    if normalized in {"", "auto"}:
        # _resolve_execution_plan only handles explicit shells after auto; the
        # candidate list path is used at runtime by _resolve_execution_plans.
        return _resolve_execution_plans(command, "auto")[0]
    if normalized == "powershell":
        exe = shutil.which("pwsh") or shutil.which("powershell")
        if not exe:
            raise RuntimeError("Requested shell 'powershell' is not available on this system.")
        return [exe, "-NoProfile", "-NonInteractive", "-Command", command], False, "powershell"
    if normalized == "cmd":
        raise RuntimeError("shell_type 'cmd' is only supported on Windows.")
    if normalized == "bash":
        exe, flag = _available_unix_shell(prefer_bash=True)
        return [exe, flag, command], False, "bash"
    if normalized == "sh":
        exe, flag = _available_unix_shell(prefer_bash=False)
        return [exe, flag, command], False, "sh"
    raise RuntimeError(f"Unsupported shell_type: {normalized}")


_WINDOWS_TOOL_DIRS: tuple[list[str], list[str]] | None = None
"""Cached ``(trusted, workspace)`` tool-dir split from :func:`_discover_windows_tool_dirs`.

``trusted`` (LOCALAPPDATA / Program Files) is prepended ahead of the system
PATH so bundled python / officecli resolve. ``workspace`` (bounded ancestor
walk from cwd) is appended after the system PATH so an agent-writable region
cannot shadow system binaries via PATH-precedence tricks.
"""


_WORKSPACE_TOOL_DIR_BOUNDARY: int = 4
"""Max ancestor levels to walk up from cwd when probing workspace-relative tool dirs.

Bounds the agent-writable region so a workspace sub-tree cloned by an external
source cannot plant a same-named ``office-claw-skills/common_binary/windows``
dir and have it prepended ahead of the system PATH. Workspace-relative hits
are :func:`_prepend_windows_tool_paths`-appended (lower priority) while
trusted install locations (LOCALAPPDATA/Program Files) are still prepended.

A workspace-relative hit is **only** adopted if the current user cannot write
to it (verified via :func:`os.access` with ``os.W_OK``). User-writable
ancestor dirs are skipped with a WARNING log so the operator can investigate
why a workspace-relative install landed in an agent-controlled location.
"""


def _path_key(env: dict[str, str]) -> str:
    """Return the canonical ``PATH`` key in *env*, falling back to ``"PATH"``.

    On Windows the env-var name is case-insensitive but a plain ``dict`` is
    case-sensitive, so a caller-supplied ``extra_env`` may have used
    ``Path`` / ``path`` instead of ``PATH``. PATH writers should always read
    and write through this helper to avoid losing the existing PATH value
    (and silently shadowing it under a duplicate key).
    """
    for key in env:
        if key.upper() == "PATH":
            return key
    return "PATH"


def _runtime_python_dir() -> str | None:
    """Return the directory of the running interpreter, if it ships ``python.exe``.
    """
    if not sys.executable:
        return None
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    if os.path.isfile(os.path.join(exe_dir, "python.exe")):
        return exe_dir
    return None


def _discover_windows_tool_dirs() -> tuple[list[str], list[str]]:
    """Discover tool dirs to merge into subprocess PATH (Windows only).

    Returns a ``(trusted, workspace)`` tuple. ``trusted`` entries
    (LOCALAPPDATA / Program Files) are prepended ahead of system PATH so
    bundled python / officecli resolve. ``workspace`` entries (bounded
    ancestor walk from cwd, see :data:`_WORKSPACE_TOOL_DIR_BOUNDARY`) are
    appended after the existing PATH so an agent-writable region cannot
    shadow system binaries. Each workspace hit is filtered through an
    :func:`os.access` ``W_OK`` check so a user-writable ancestor cannot
    poison the merged PATH; rejected entries are logged at WARNING with the
    reason for operator visibility. Discovery runs once per process; the
    cached split is applied to every subprocess env.
    """
    trusted: list[str] = []
    workspace: list[str] = []

    # Custom install roots (e.g. D:\Application\OfficeAce) are invisible to the
    # default-root scan below. Reuse the running interpreter's directory so the
    # subprocess gets the same Python that the prompt probed.
    runtime_python_dir = _runtime_python_dir()
    if runtime_python_dir:
        trusted.append(runtime_python_dir)

    local_app_data = os.environ.get("LOCALAPPDATA")
    program_files = os.environ.get("ProgramFiles")
    program_files_root = (
        os.path.join(local_app_data, "Programs") if local_app_data else None
    )
    for base in (program_files_root, program_files):
        if not base or not os.path.isdir(base):
            continue
        for app in ("OfficeAce", "OfficeClaw"):
            root = os.path.join(base, app)
            if not os.path.isdir(root):
                continue
            bundled_py = os.path.join(root, "tools", "python")
            if os.path.isdir(bundled_py):
                trusted.append(bundled_py)
            bin_dir = os.path.join(root, "office-claw-skills", "common_binary", "windows")
            if os.path.isdir(bin_dir):
                trusted.append(bin_dir)
    try:
        current = os.getcwd()
    except OSError as exc:
        logger.warning("[BashEnv] os.getcwd failed, skipping workspace walk: %s", exc)
        current = None
    depth = 0
    while current and os.path.isdir(current) and depth < _WORKSPACE_TOOL_DIR_BOUNDARY:
        bin_dir = os.path.join(current, "office-claw-skills", "common_binary", "windows")
        if os.path.isdir(bin_dir):
            if os.access(bin_dir, os.W_OK):
                logger.warning(
                    "[BashEnv] workspace tool dir is user-writable, "
                    "skipping to avoid PATH poisoning: %s (cwd=%s)",
                    bin_dir,
                    current,
                )
            else:
                workspace.append(bin_dir)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
        depth += 1
    office_cli = (
        os.path.join(local_app_data, "OfficeCLI") if local_app_data else None
    )
    if office_cli and os.path.isdir(office_cli):
        trusted.append(office_cli)
    return trusted, workspace


def _prepend_windows_tool_paths(env: dict[str, str]) -> None:
    """Merge known tool directories into ``PATH`` in *env* (Windows only).

    Trusted install locations (LOCALAPPDATA / Program Files) are prepended
    ahead of the existing PATH so bundled python / officecli resolve even
    when the agent process PATH is incomplete. Workspace-relative hits from
    :func:`_discover_windows_tool_dirs` (bounded ancestor walk from cwd) are
    appended *after* the existing PATH so an agent-writable region cannot
    shadow system binaries via PATH-precedence tricks. Both lists are deduped
    against the current PATH. Discovery runs once per process; the cached
    list is applied on every call so each fresh subprocess env still gets
    the hardened PATH.
    """
    global _WINDOWS_TOOL_DIRS
    if _WINDOWS_TOOL_DIRS is None:
        _WINDOWS_TOOL_DIRS = _discover_windows_tool_dirs()
    trusted, workspace = _WINDOWS_TOOL_DIRS
    if not trusted and not workspace:
        return

    path_key = _path_key(env)
    existing = set(p.lower() for p in env.get(path_key, "").split(os.pathsep))
    trusted_entries: list[str] = []
    for d in trusted:
        normalized = os.path.normcase(os.path.normpath(d))
        if normalized.lower() not in existing:
            trusted_entries.append(d)
            existing.add(normalized.lower())
    workspace_entries: list[str] = []
    for d in workspace:
        normalized = os.path.normcase(os.path.normpath(d))
        if normalized.lower() not in existing:
            workspace_entries.append(d)
            existing.add(normalized.lower())
    if not trusted_entries and not workspace_entries:
        return

    current_path = env.get(path_key, "")
    new_path = current_path
    if trusted_entries:
        new_path = (
            os.pathsep.join(trusted_entries)
            + (os.pathsep + new_path if new_path else "")
        )
    if workspace_entries:
        workspace_join = os.pathsep.join(workspace_entries)
        new_path = new_path + (
            os.pathsep + workspace_join if new_path else workspace_join
        )
    env[path_key] = new_path
    logger.info(
        "[BashEnv] merged %d trusted + %d workspace tool dirs into subprocess PATH: trusted=%s workspace=%s",
        len(trusted_entries),
        len(workspace_entries),
        trusted_entries,
        workspace_entries,
    )


def _windows_not_found_hint(command: str, stderr: str, exit_code: int) -> str | None:
    """Return a diagnostic hint when a Windows subprocess could not find a command."""
    if os.name != "nt":
        return None
    if exit_code == 9009:
        pass  # fall through
    elif not any(marker in stderr.lower() for marker in ("not recognized", "不是内部或外部命令", "不是可识别的")):
        return None
    cmd_name = command.split(None, 1)[0] if command else ""
    if not cmd_name:
        return None
    return (
        f"\n[Diagnostic] 命令「{cmd_name}」未在子进程 PATH 中找到"
        f"（exit={exit_code}）。"
        f"已尝试自动探测并添加常见工具目录（OfficeAce 捆绑 python、"
        f"Python 安装目录、skill 二进制目录等），但仍未找到。"
        f"可尝试使用完整路径执行："
        f"如 C:\\Users\\<用户名>\\AppData\\Local\\Programs\\OfficeAce\\tools\\python\\python.exe"
    )


@lru_cache(maxsize=1)
def _track_b_child_env_blacklist() -> frozenset[str]:
    """Track B 业务键黑名单全集（含 JIUWENCLAW_*/JIUWENSWARM_* 产品别名）。

    惰性导入 local_env_config，避免 command_tools 在 agentserver 启动早期被
    import 时拉起循环依赖。
    """
    from jiuwenswarm.common.local_env_config import (
        BUSINESS_MIRROR_KEYS,
        env_keys_with_product_aliases,
    )

    return env_keys_with_product_aliases(BUSINESS_MIRROR_KEYS)


def _strip_track_b_keys(env: dict[str, str]) -> dict[str, str]:
    """剔除 Track B 业务键：业务键只允许经 export_agent_environ / skill 凭证注入
    （extra_env 显式传入）两条合法出口进入子进程，绝不随进程环境驻留外泄
    （否则 ``bash -c printenv`` 即可看到黑名单键）。
    """
    blocked = _track_b_child_env_blacklist()
    return {key: value for key, value in env.items() if key not in blocked}


# 同步路径的注入绑定解码假设：仅父侧按 UTF-8 严格解码的 bash/sh 注入；
# cmd/powershell 走字节捕获 + _decode_child_output 单编码探测，不注入。
_UTF8_DECODE_BOUND_SHELLS = frozenset({"bash", "sh"})


def _build_subprocess_env(
    extra_env: dict[str, str] | None,
    *,
    inject_utf8: bool = False,
    shell_name: str | None = None,
) -> dict[str, str]:
    """Merge skill-injected env vars into a copy of os.environ.

    ``os.environ`` 拷贝先按 Track B 黑名单过滤，再 merge ``extra_env``：skill
    注入是工具调用显式传入（会话内可见）的合法出口，予以保留；驻留污染在
    此处统一兜底。恒返回显式 env（POSIX 若传 None 给 Popen 即继承父进程
    全量环境，泄露面失控）。sync/background 两条 spawn 路径共用本函数。

    On Windows, also prepend common tool directories to subprocess PATH
    to mitigate PATH inconsistencies between the agent process and the
    spawned shell (python, officecli, etc.).

    UTF-8 编码环境注入（issue #8758）默认关闭，仅 command_tools 的两条
    spawn 路径显式开启，按解码假设绑定：

    - ``inject_utf8=True`` 且 ``shell_name`` 落在 bash/sh（同步路径）：父侧
      按 UTF-8 严格解码子进程输出，需要子进程同为 UTF-8——未声明编码的
      Python 子进程在中文 locale (cp936) 下按 GBK 编码管道输出，正是中文
      回显乱码的根源。
    - cmd/powershell 同步路径不注入：父侧走字节捕获 +
      ``_decode_child_output`` 单编码探测，注入会制造 cp936(内建/原生程序)
      与 UTF-8(python 子进程) 混合流，Python 段被 GB18030 静默误解，而纯
      cp936 流原本即可正确解码。
    - ``shell_name=None``（background 路径）：stdout/stderr 走 DEVNULL，
      无父侧解码假设，全部 shell 注入（后台子进程落盘/日志统一 UTF-8）。
    - FlashBashTool 等共享调用方保持默认（不注入）：SDK bash 工具路径父侧
      按 ``locale.getpreferredencoding`` (cp936) 解码，单方面注入会让
      UTF-8 子进程输出被 cp936 静默误解（如「项目周报」→「椤圭洰鍛ㄦ姤」
      且不触发 UTF-8 回退），须与 agent-core 解码策略配对修改后才可放开
      （B_37 检视决策）。

    ``setdefault`` 保证用户/父进程显式设置的值优先（含 ``extra_env`` 随后
    merge 的覆盖）。注入仅影响 CPython 子进程（shell 自身与原生程序不读
    这两个变量）。POSIX 不注入：父侧按 ``locale.getpreferredencoding`` 解
    码，与子进程 locale 管道契约自洽，强注 UTF-8 反而会在 legacy locale
    宿主上错位。
    """
    merged = _strip_track_b_keys(dict(os.environ))
    if _host_is_windows():
        _prepend_windows_tool_paths(merged)
        if inject_utf8 and (shell_name is None or shell_name in _UTF8_DECODE_BOUND_SHELLS):
            merged.setdefault("PYTHONUTF8", "1")
            merged.setdefault("PYTHONIOENCODING", "utf-8")
    if extra_env:
        merged.update(extra_env)
    return merged


_FALLBACK_PIP_MUTATION_RE = FALLBACK_PIP_MUTATION_RE


def _set_env_case_insensitive(env: dict[str, str], name: str, value: str) -> None:
    upper = name.upper()
    for key in list(env):
        if key.upper() == upper:
            env[key] = value
            return
    env[name] = value


def _isolation_shell_hint(command: str, shell_type: str | None = None) -> str | None:
    normalized = _normalize_shell_type(shell_type or "auto")
    if normalized == "powershell":
        return "powershell"
    if normalized == "auto":
        if os.name == "nt" and (
            _unwrap_powershell_command(command) is not None
            or _looks_like_powershell(command)
        ):
            return "powershell"
        return None
    if normalized in {"cmd", "bash", "sh"}:
        return normalized
    return None


def _fallback_command_mutates_pip(command: str) -> bool:
    return bool(_FALLBACK_PIP_MUTATION_RE.search(command or ""))


def _command_mutates_pip(command: str) -> bool:
    try:
        from jiuwenswarm.server.runtime import pip_env

        return pip_env.is_pip_mutation_command(command)
    except Exception:  # noqa: BLE001 - fall back to regex when parser is unavailable
        return _fallback_command_mutates_pip(command)


_PIP_DESTINATION_ENV_KEYS = ("PIP_TARGET", "PIP_PREFIX", "PIP_ROOT")


def _normalize_env_path(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.normpath(raw))
    except Exception:  # noqa: BLE001
        return raw.lower()


_PROJECT_INTERPRETER_NAMES = (
    "python.exe",
    "python.bat",
    "python.com",
    "python3.exe",
    "python",
    "python3",
)


def _path_first_entry_selects_project_env(value: str, isolation_scripts: str) -> bool:
    """True when the first PATH entry of an explicit env map hosts an interpreter.

    Selecting a project env by putting its Scripts/bin first (without
    VIRTUAL_ENV/CONDA_PREFIX) is still an explicit selection; benign commands
    must honor it instead of being redirected to the isolation venv.  A PATH
    whose first entry IS the isolation scripts dir is not a project selection.
    """
    first = next((part for part in str(value).split(os.pathsep) if part.strip()), "")
    if not first:
        return False
    normalized = _normalize_env_path(first)
    if not normalized or normalized == isolation_scripts:
        return False
    base = Path(first)
    for name in _PROJECT_INTERPRETER_NAMES:
        try:
            if (base / name).is_file():
                return True
        except OSError:
            return False
    return False


def _env_selects_project_env(env: object) -> bool:
    """Return True when an explicit env map selects a non-isolation project env."""
    if not isinstance(env, dict):
        return False
    isolation_venv = ""
    isolation_scripts = ""
    try:
        from jiuwenswarm.server.runtime import pip_env

        isolation_venv = _normalize_env_path(pip_env.get_runtime_venv_dir())
        isolation_scripts = _normalize_env_path(str(pip_env.get_runtime_scripts_dir()))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[pip_env] failed to resolve isolation venv: %s", exc)
    for key, value in env.items():
        if not isinstance(key, str) or value is None:
            continue
        upper = key.upper()
        if upper in {"VIRTUAL_ENV", "CONDA_PREFIX"}:
            normalized = _normalize_env_path(value)
            if normalized and normalized != isolation_venv:
                return True
        elif upper == "PATH":
            if _path_first_entry_selects_project_env(str(value), isolation_scripts):
                return True
    return False


def _destination_env_offenders(env: object) -> list[str]:
    if not hasattr(env, "items"):
        return []
    offenders: list[str] = []
    for key, value in env.items():
        if not isinstance(key, str) or value is None:
            continue
        if key.upper() in _PIP_DESTINATION_ENV_KEYS and str(value).strip():
            offenders.append(key)
    return offenders


def _validate_pip_destination_envs(*envs: object) -> None:
    try:
        from jiuwenswarm.server.runtime import pip_env

        pip_env.validate_pip_install_environment(*envs)
        return
    except ImportError:
        pass
    for env in envs:
        offenders = _destination_env_offenders(env)
        if offenders:
            raise RuntimeError(
                "pip isolation failed: explicit install destination environment "
                f"variable {offenders[0].upper()} is not allowed"
            )


def _prepare_isolated_shell_command(
    command: str,
    shell_type: str | None = None,
    *,
    rewrite_non_mutation: bool = True,
) -> str:
    """Rewrite shell command so pip installs target isolation_venv.

    Pip-mutating commands fail closed (RuntimeError) when isolation cannot be
    prepared or verified; non-mutating default python/pip commands are
    redirected once the isolation venv is ready unless an explicit project
    environment was selected.
    """
    hint = _isolation_shell_hint(command, shell_type)
    try:
        from jiuwenswarm.server.runtime import pip_env
    except Exception as exc:
        if _fallback_command_mutates_pip(command):
            raise RuntimeError(
                f"pip isolation unavailable, refusing pip install command: {exc}"
            ) from exc
        logger.warning(
            "[pip_env] isolation module unavailable; running command unchanged: %s", exc
        )
        return command

    try:
        return pip_env.ensure_isolated_shell_command(
            command, shell=hint, rewrite_non_mutation=rewrite_non_mutation
        )
    except RuntimeError:
        raise
    except Exception as exc:
        if _fallback_command_mutates_pip(command):
            raise RuntimeError(
                f"pip isolation failed for pip install command: {exc}"
            ) from exc
        logger.warning(
            "[pip_env] command isolation failed; running command unchanged: %s", exc
        )
        return command


def _apply_pip_isolation_env(
    env: dict[str, str], *, validate_target: bool = False
) -> dict[str, str]:
    """Add isolation_venv env guard (VIRTUAL_ENV/PATH/PYTHONPATH/PIP_REQUIRE_VIRTUALENV)."""
    if validate_target:
        _validate_pip_destination_envs(env)
    try:
        from jiuwenswarm.server.runtime import pip_env

        if validate_target:
            pip_env.validate_pip_target_env(env)
        return pip_env.runtime_subprocess_env(env, ensure=False)
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[pip_env] failed to apply isolation env: %s", exc)
        guarded = dict(env)
        _set_env_case_insensitive(guarded, "PIP_REQUIRE_VIRTUALENV", "1")
        return guarded


def _isolation_env_delta() -> dict[str, str]:
    try:
        from jiuwenswarm.server.runtime import pip_env

        return pip_env.runtime_env_delta(ensure=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[pip_env] failed to build isolation env delta: %s", exc)
        return {"PIP_REQUIRE_VIRTUALENV": "1"}


def _command_invokes_runtime(command: str) -> bool:
    try:
        from jiuwenswarm.server.runtime import pip_env

        return pip_env.command_invokes_runtime(command)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[pip_env] failed to detect runtime invocation: %s", exc)
        return False


def _apply_pip_isolation_to_inputs(
    inputs: dict[str, Any],
    *,
    shell: str | None = None,
    include_env: bool = True,
    inject_env_for_explicit: bool = True,
) -> tuple[dict[str, Any], str | None]:
    """Return (new_inputs, error) with command/env isolated for pip installs.

    Pip-mutating commands are rewritten/env-guarded.  Once the isolation venv
    is ready, non-mutating default python/pip commands are redirected too so
    installs and follow-up imports agree; an explicit project environment
    (tool-level env map or activation command) preserves the original command.
    Explicit pip destination overrides (``--target`` or ``PIP_TARGET`` and
    friends) are rejected for mutating commands.  Env injection carries only
    the isolation delta (never a copy of the host environment), keeping host
    values out of tool-call logs.

    ``error`` is non-None when a pip-mutating command could not be isolated;
    callers must reject the tool call (fail closed).
    """
    if not isinstance(inputs, dict):
        return inputs, None
    command = inputs.get("command")
    if not isinstance(command, str) or not command.strip():
        return inputs, None

    raw_environment = inputs.get("environment")
    raw_env = inputs.get("env")
    explicit_env_map: object = None
    if isinstance(raw_environment, dict) and raw_environment:
        explicit_env_map = raw_environment
    elif isinstance(raw_env, dict) and raw_env:
        explicit_env_map = raw_env

    mutates = _command_mutates_pip(command)
    if mutates:
        try:
            _validate_pip_destination_envs(os.environ, explicit_env_map)
        except RuntimeError as exc:
            return inputs, f"[ERROR]: {exc}"

    effective_shell = shell
    if effective_shell is None:
        shell_type = inputs.get("shell_type")
        if isinstance(shell_type, str) and shell_type.strip():
            effective_shell = shell_type
    project_env_selected = _env_selects_project_env(explicit_env_map)
    try:
        rewritten = _prepare_isolated_shell_command(
            command,
            effective_shell,
            rewrite_non_mutation=not project_env_selected,
        )
    except Exception as exc:  # noqa: BLE001
        return inputs, f"[ERROR]: {exc}"

    new_inputs = inputs
    if rewritten != command:
        new_inputs = dict(inputs)
        new_inputs["command"] = rewritten
        mutates = True
    if not mutates:
        # A previous hook pass may already have redirected this non-mutating
        # command to the isolation runtime while deferring env injection
        # (FlashBashTool uses inject_env_for_explicit=False); merge the delta
        # now so the second pass closes the loop.
        deferred_env_merge = (
            include_env
            and not project_env_selected
            and _command_invokes_runtime(rewritten)
        )
        if deferred_env_merge:
            mutates = True
    if not mutates:
        return new_inputs, None
    if not include_env:
        return new_inputs, None

    delta = _isolation_env_delta()
    if not delta:
        return new_inputs, None
    explicit_key: str | None = None
    raw_environment = new_inputs.get("environment")
    raw_env = new_inputs.get("env")
    if isinstance(raw_environment, dict) and raw_environment:
        explicit_key = "environment"
    elif isinstance(raw_env, dict) and raw_env:
        explicit_key = "env"
    if explicit_key is None:
        if new_inputs is inputs:
            new_inputs = dict(inputs)
        new_inputs["environment"] = dict(delta)
    elif inject_env_for_explicit:
        explicit_env = dict(new_inputs[explicit_key])
        for key, value in delta.items():
            _set_env_case_insensitive(explicit_env, key, value)
        if new_inputs is inputs:
            new_inputs = dict(inputs)
        new_inputs[explicit_key] = explicit_env
    return new_inputs, None


def _resolve_encoding(resolved_shell: str) -> str:
    """Choose subprocess text encoding based on the resolved shell type.

    - bash / sh on Windows (e.g. Git Bash / MSYS2) output UTF-8 by default.
    - 非 Windows 沿用系统 locale 编码.
    - Windows cmd / powershell 走字节捕获 + _decode_child_output, 此返回值不适用.
    """
    if os.name == "nt" and resolved_shell in ("bash", "sh"):
        return "utf-8"
    return locale.getpreferredencoding(False) or "utf-8"


def _decode_child_output(data: bytes) -> str:
    """解码子进程管道输出的原始字节, 自动探测编码.

    Windows cmd / powershell 管道重定向下子进程输出编码不固定:
    cmd 内建命令与原生程序按系统代码页 (中文 Windows 为 GBK/CP936),
    而 Node/Python 等运行时直写 UTF-8, WSL/部分系统资源串为 UTF-16LE.
    单一 ``encoding`` 参数无法覆盖, 按优先级探测:

    1. BOM 判定 (UTF-16LE/BE/UTF-8-sig);
    2. UTF-8 严格 (ASCII/UTF-8 文本在此成功; GBK 中文序列几乎不可能是
       合法 UTF-8, 因此不会误判方向);
    3. UTF-16LE 启发式 (严格 UTF-8 失败后, 高位字节 0x00 占比 >0.3);
    4. GB18030 (GBK 超集, 中文 Windows 最可能 OEM/ANSI 代码页);
    5. UTF-8 errors=replace 兜底, 永不抛.

    参考 ``jiuwenbox.supervisor.win_exec._decode_child_output``.
    """
    if not data:
        return ""

    # 1. BOM.
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", errors="replace")
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", errors="replace")
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")

    # 2. UTF-8 严格. 纯 ASCII / UTF-8 文本在此成功, 不会误判为 UTF-16.
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass

    # 3. UTF-16LE 启发式: 严格 UTF-8 失败后, 试 UTF-16LE.
    sample = data[:128]
    hi = sample[1::2]
    if len(hi) >= 4:
        zero_ratio = sum(1 for b in hi if b == 0) / len(hi)
        if zero_ratio > 0.3:
            try:
                return data.decode("utf-16-le", errors="replace")
            except ValueError:  # UnicodeDecodeError 是 ValueError 子类, 勿同时捕获父子异常
                pass

    # 4. GB18030 (GBK 超集, 中文 Windows 最可能 OEM/ANSI 代码页).
    try:
        return data.decode("gb18030", errors="replace")
    except (UnicodeDecodeError, LookupError):
        pass

    # 5. 兜底: 永不抛.
    return data.decode("utf-8", errors="replace")


def _command_requires_isolation_env(command: str, isolated_command: str) -> bool:
    return isolated_command != command or _command_mutates_pip(command)


def _run_command_sync(
    command: str,
    timeout_seconds: int,
    workdir: Path,
    shell_type: str,
    session_id: str | None = None,
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], str]:
    project_env_selected = _env_selects_project_env(extra_env)
    isolated_command = _prepare_isolated_shell_command(
        command, shell_type, rewrite_non_mutation=not project_env_selected
    )
    plans = _resolve_execution_plans(isolated_command, shell_type)
    encoding = _resolve_encoding(plans[0][2])
    proc: subprocess.Popen[str] | None = None
    resolved_shell = plans[0][2]
    last_exec_error: OSError | None = None
    requires_isolation_env = _command_requires_isolation_env(command, isolated_command)
    validates_target_env = _command_mutates_pip(command)
    for plan_index, (plan, use_shell, shell_name) in enumerate(plans):
        resolved_shell = shell_name
        encoding = _resolve_encoding(shell_name)
        # Windows cmd / powershell: 单一编码假设无法覆盖原生程序 (系统代码页)
        # 与 Node/Python 等运行时 (UTF-8 直写) 的混合场景, 改为字节捕获 +
        # _decode_child_output 多编码探测.
        use_byte_capture = _host_is_windows() and shell_name in ("cmd", "powershell")
        popen_kw: dict[str, Any] = {}
        if not _host_is_windows():
            _jw_start_new_session = os.getenv("JW_START_NEW_SESSION", "true").strip().lower()
            if _jw_start_new_session not in ("0", "false", "no", "off"):
                popen_kw["start_new_session"] = True
        subprocess_env = _build_subprocess_env(extra_env, inject_utf8=True, shell_name=shell_name)
        if requires_isolation_env:
            subprocess_env = _apply_pip_isolation_env(
                subprocess_env, validate_target=validates_target_env
            )
        popen_kw["env"] = subprocess_env
        try:
            if use_byte_capture:
                proc = subprocess.Popen(
                    plan,
                    shell=use_shell,
                    cwd=str(workdir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    **popen_kw,
                )
            else:
                proc = subprocess.Popen(
                    plan,
                    shell=use_shell,
                    cwd=str(workdir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding=encoding,
                    errors="replace",
                    **popen_kw,
                )
        except OSError as exc:
            last_exec_error = exc
            if _host_is_windows() or exc.errno not in (errno.EACCES, errno.EPERM, errno.ENOENT):
                raise
            if plan_index + 1 < len(plans):
                continue
            raise RuntimeError(str(last_exec_error)) from last_exec_error
        break
    if proc is None:
        raise RuntimeError(str(last_exec_error) if last_exec_error else "no shell candidate")
    sid = (session_id or "").strip()
    if sid:
        register_shell_process(sid, proc)
    stdout: str = ""
    stderr: str = ""
    deadline = time.monotonic() + timeout_seconds
    try:
        while proc.poll() is None:
            if time.monotonic() >= deadline:
                terminate_shell_process(proc)
                raise subprocess.TimeoutExpired(cmd=command, timeout=timeout_seconds) from None
            # Check cancel flag inside the poll loop for responsive cancellation.
            # Without this, a long-running command could block for up to 600s
            # after the user cancels, waiting for communicate() to drain pipes.
            if sid and consume_shell_session_cancelled(sid):
                terminate_shell_process(proc)
                raise CommandCancelled(command)
            time.sleep(0.1)
        # Child exited, but grandchildren may still hold pipe FDs open.
        # Use the remaining deadline as communicate() timeout to avoid blocking
        # forever when a grandchild inherits stdout/stderr (e.g. `cmd &` in shell).
        remaining = max(deadline - time.monotonic(), 1.0)
        try:
            raw_stdout, raw_stderr = proc.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            terminate_shell_process(proc)
            raise subprocess.TimeoutExpired(cmd=command, timeout=timeout_seconds) from None
        # Final cancel check after communicate drains — covers the case where
        # cancel arrived between the last poll iteration and communicate().
        if sid and consume_shell_session_cancelled(sid):
            raise CommandCancelled(command)
        if use_byte_capture:
            stdout = _decode_child_output(raw_stdout or b"")
            stderr = _decode_child_output(raw_stderr or b"")
        else:
            # text=True 路径下 raw_* 恒为 str (G.VAR.01 类型收窄).
            stdout = raw_stdout if isinstance(raw_stdout, str) else ""
            stderr = raw_stderr if isinstance(raw_stderr, str) else ""
    except CommandCancelled:
        raise
    except Exception:
        terminate_shell_process(proc)
        raise
    finally:
        if sid:
            unregister_shell_process(sid, proc)
        # Close pipe FDs that communicate() would have closed on the
        # normal path.  Without this, exception paths (cancel / timeout)
        # leak FDs and trigger ResourceWarning.
        for stream in (proc.stdout, proc.stdin, proc.stderr):
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()
    return subprocess.CompletedProcess(
        args=plan,
        returncode=proc.returncode if proc.returncode is not None else -1,
        stdout=stdout or "",
        stderr=stderr or "",
    ), resolved_shell


def _run_command_background(
    command: str,
    workdir: Path,
    shell_type: str,
    grace_seconds: float = 5.0,
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str, str | None]:
    """Start command in background. Returns (pid, resolved_shell, error_msg).
    error_msg is None on success.
    """
    project_env_selected = _env_selects_project_env(extra_env)
    isolated_command = _prepare_isolated_shell_command(
        command, shell_type, rewrite_non_mutation=not project_env_selected
    )
    plans = _resolve_execution_plans(isolated_command, shell_type)
    requires_isolation_env = _command_requires_isolation_env(command, isolated_command)
    validates_target_env = _command_mutates_pip(command)
    last_exec_error: OSError | None = None
    proc = None
    resolved_shell = ""
    for plan_index, (plan, use_shell, shell_name) in enumerate(plans):
        popen_kw = {}
        if not _host_is_windows():
            _jw_start_new_session = os.getenv("JW_START_NEW_SESSION", "true").strip().lower()
            if _jw_start_new_session not in ("0", "false", "no", "off"):
                popen_kw["start_new_session"] = True
        subprocess_env = _build_subprocess_env(extra_env, inject_utf8=True)
        if requires_isolation_env:
            subprocess_env = _apply_pip_isolation_env(
                subprocess_env, validate_target=validates_target_env
            )
        popen_kw["env"] = subprocess_env
        try:
            proc = subprocess.Popen(
                plan,
                shell=use_shell,
                cwd=str(workdir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                **popen_kw,
            )
        except OSError as exc:
            last_exec_error = exc
            if _host_is_windows() or exc.errno not in (errno.EACCES, errno.EPERM, errno.ENOENT):
                raise
            if plan_index + 1 < len(plans):
                continue
            return -1, resolved_shell or "direct", str(last_exec_error)
        resolved_shell = shell_name
        break
    if proc is None:
        return -1, resolved_shell, str(last_exec_error) if last_exec_error else "no shell candidate"
    try:
        exit_code = proc.wait(timeout=grace_seconds)
        if exit_code != 0:
            return proc.pid, resolved_shell, f"Process exited with code {exit_code}"
    except subprocess.TimeoutExpired:
        pass  # Still running after grace period -> success
    return proc.pid, resolved_shell, None


@tool(
    name="mcp_exec_command",
    description=(
        "在项目工作区执行跨平台命令行命令。"
        "支持 Windows cmd/PowerShell 与 macOS/Linux bash/sh。"
        "可选 shell_type=auto|cmd|powershell|bash|sh。"
        "设置 background=True 可非阻塞运行（如启动服务）；成功立即返回，失败返回错误。"
        "输出默认截断到 20000 字符；设置 max_output_chars=0 可显式禁用截断。"
        "长时间命令可增大 timeout_seconds。"
        "返回 JSON：exit_code/stdout/stderr（阻塞）或 pid/status（后台）。"
    ),
)
async def mcp_exec_command(
    command: str,
    timeout_seconds: int = 300,
    workdir: str = ".",
    max_output_chars: int = _DEFAULT_MAX_OUTPUT_CHARS,
    shell_type: str = "auto",
    background: bool = False,
    env: dict[str, str] | None = None,
) -> str:
    command = (command or "").strip()
    if not command:
        return "[ERROR]: command cannot be empty."

    # 远端沙箱工作区（模型 B）：本工具在宿主机本地执行（Popen），而会话 cwd 是
    # 沙箱机器上的路径——Linux 宿主若恰有同名目录会静默写穿宿主文件系统，Windows
    # 则解析成不存在路径。明确拒绝并引导改用 bash（sandbox-bound，经 gateway 路由
    # 到沙箱内执行）。信号缺失（旧版 agent-core 无 get_cwd_remote）时保守放行。
    try:
        from openjiuwen.core.sys_operation.cwd import get_cwd_remote

        if get_cwd_remote():
            return (
                "[ERROR]: mcp_exec_command runs locally on the host machine, "
                "but this session's working directory is a remote sandbox "
                "path. Use the bash tool instead to run commands inside the "
                "sandbox."
            )
    except ImportError:
        pass

    # Self-termination guard: this tool runs on the host machine, so a kill aimed
    # at our own process tree is as fatal here as it is through BashTool. The
    # bash/powershell safety hook only wraps those two tool classes, so without
    # this call `taskkill /PID <sidecar> /T /F` submitted via mcp_exec_command
    # would bypass the guard entirely.
    from jiuwenswarm.agents.harness.common.tools.self_termination_guard import (
        detect_self_termination,
    )

    self_kill_block = detect_self_termination(command)
    if self_kill_block:
        return f"[ERROR]: {self_kill_block}"

    # Guardrail: rate-limit jiuwenswarm-tui spawn loops. Returns a friendly
    # error (not a safety block) so the LLM can recover and pick an
    # alternative path. Bucket is per-session so unrelated sessions don't
    # interfere; resolution falls back to "__global__" when no session id
    # contextvar is set.
    spawn_block = _enforce_tui_spawn_budget(command, resolve_shell_session_id() or "")
    if spawn_block:
        return f"[ERROR]: {spawn_block}"

    try:
        resolved_workdir = _resolve_command_workdir(workdir)
    except Exception:
        return "[ERROR]: workdir is outside project workspace."

    try:
        timeout_seconds = int(timeout_seconds)
    except (TypeError, ValueError):
        timeout_seconds = 300
    try:
        max_timeout_seconds = int(os.getenv("MCP_EXEC_COMMAND_MAX_TIMEOUT_SECONDS") or "600")
    except ValueError:
        max_timeout_seconds = 3600
    max_timeout_seconds = max(1, max_timeout_seconds)
    timeout_seconds = max(1, min(timeout_seconds, max_timeout_seconds))

    max_output_chars = _resolve_max_output_chars(max_output_chars)
    normalized_shell_type = _normalize_shell_type(shell_type)

    if background:
        try:
            pid, resolved_shell, err = await asyncio.to_thread(
                _run_command_background,
                command,
                resolved_workdir,
                normalized_shell_type,
                extra_env=env,
            )
        except Exception as exc:
            return f"[ERROR]: command failed to start: {exc}"
        if err:
            return f"[ERROR]: background command failed: {err}"
        payload = {
            "command": command,
            "cwd": str(resolved_workdir),
            "shell_type": normalized_shell_type,
            "resolved_shell": resolved_shell,
            "background": True,
            "pid": pid,
            "status": "started",
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    try:
        result, resolved_shell = await asyncio.to_thread(
            _run_command_sync,
            command,
            timeout_seconds,
            resolved_workdir,
            normalized_shell_type,
            resolve_shell_session_id(),
            extra_env=env,
        )
    except CommandCancelled:
        payload = {
            "command": command,
            "cwd": str(resolved_workdir),
            "shell_type": normalized_shell_type,
            "resolved_shell": normalized_shell_type,
            "exit_code": -1,
            "stdout": "",
            "stderr": "[Interrupted] Command cancelled by user.",
            "cancelled": True,
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)
    except subprocess.TimeoutExpired:
        return f"[ERROR]: command timed out after {timeout_seconds}s."
    except Exception as exc:
        return f"[ERROR]: command execution failed: {exc}"

    hint = _windows_not_found_hint(command, result.stderr or "", result.returncode)
    hint_text = hint or ""
    if max_output_chars <= 0:
        stderr_text = (result.stderr or "") + hint_text
    else:
        base_budget = max(0, max_output_chars - len(hint_text))
        stderr_text = _clip_text(result.stderr or "", base_budget) + hint_text
    payload = {
        "command": command,
        "cwd": str(resolved_workdir),
        "shell_type": normalized_shell_type,
        "resolved_shell": resolved_shell,
        "exit_code": result.returncode,
        "stdout": _clip_text(result.stdout or "", max_output_chars),
        "stderr": stderr_text,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def reset_tui_spawn_history() -> None:
    """Clear the TUI spawn history (for testing)."""
    _TUI_SPAWN_HISTORY.clear()
