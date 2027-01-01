# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Command execution tools implemented with openjiuwen @tool style."""

from __future__ import annotations

import asyncio
import contextlib
import json
import locale
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Sequence

from openjiuwen.core.foundation.tool import tool
from openjiuwen.core.sys_operation.shell_discovery import (
    available_bash as _available_bash,
    available_sh as _available_sh,
    git_bash_environment,
)
from openjiuwen.core.sys_operation.shell_process_registry import (
    consume_shell_session_cancelled,
    register_shell_process,
    resolve_shell_session_id,
    terminate_shell_process,
    unregister_shell_process,
)

from jiuwenswarm.common.paths import get_agent_workspace_dir
from jiuwenswarm.agents.harness.common.tools.command_execution_context import (
    current_command_execution,
)
from jiuwenswarm.agents.harness.common.tools.windows_elevation import check_elevation
from jiuwenswarm.agents.harness.common.tools.command_runtime import (
    CommandRuntimePaths,
    resolve_command_workdir,
)


class CommandCancelled(Exception):
    """Raised when a blocking command is terminated by user interrupt."""


# Blocking host commands: drain stdio in short slices so large output keeps
# flowing while timeout / cancellation stay responsive.
_DRAIN_POLL_SECONDS = 0.1
# The child has exited but a grandchild may still hold the pipe FDs open.
_DRAIN_GRACE_SECONDS = 1.0
_DRAIN_READ_CHARS = 64 * 1024
# Hard memory ceiling for the blocking drain: UTF-8 bytes kept per stream.
# 32MiB per pipe bounds the drain's own footprint at about 100MB (measured),
# whatever the command prints: the retained text, the joined copy and the JSON
# payload built from it all derive from this limit.  Output past the ceiling is
# read and dropped so the writer never blocks.
_DRAIN_STREAM_LIMIT_BYTES = 32 * 1024 * 1024
_DRAIN_JOIN_SECONDS = 2.0
_DRAIN_TRUNCATED_SUFFIX = "\n...[output truncated: output limit reached]"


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


_DANGEROUS_COMMAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\bpkill\b[^\n\r;|&]*jiuwenswarm", re.IGNORECASE),
        "blocked pattern: pkill targeting jiuwenswarm (includes user TUI)",
    ),
    (
        re.compile(r"\bkillall\b[^\n\r;|&]*jiuwenswarm", re.IGNORECASE),
        "blocked pattern: killall targeting jiuwenswarm (includes user TUI)",
    ),
    (
        re.compile(r"\bpkill\b[^\n\r;|&]*jiuwenclaw", re.IGNORECASE),
        "blocked pattern: pkill targeting jiuwenclaw backend",
    ),
    (
        re.compile(r"\bkillall\b[^\n\r;|&]*jiuwenclaw", re.IGNORECASE),
        "blocked pattern: killall targeting jiuwenclaw backend",
    ),
    (
        re.compile(r"\bkill\b[^\n\r;|&]*jiuwenswarm", re.IGNORECASE),
        "blocked pattern: kill targeting jiuwenswarm (includes user TUI)",
    ),
    (
        re.compile(
            r"jiuwenswarm[^\n\r;|&]{0,240}\|\s*xargs\s+kill\b",
            re.IGNORECASE,
        ),
        "blocked pattern: xargs kill pipeline targeting jiuwenswarm",
    ),
]

# Every backend process (launcher, AgentServer, Gateway, Web) is a Python
# interpreter, so killing Python by name takes the whole service down.
# Matches python, python3.13, pythonw.exe, py.exe and python*.
_PYTHON_IMAGE = r"(?:python|pythonw|py)[\d.]*(?:\.exe)?\*?"
_PYTHON_KILL_BY_NAME = (
    "blocked pattern: killing python processes by name also kills the JiuwenSwarm backend; "
    "kill the specific PIDs your command started instead"
)
_PYTHON_NAME_KILL_PATTERNS = (
    re.compile(
        rf"\btaskkill\b[^\n\r;|&]*?/im\s+['\"]?\*?{_PYTHON_IMAGE}['\"]?(?=\s|$|[;&|])",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\btaskkill\b[^\n\r;|&]*?/fi\s+['\"]\s*imagename\s+eq\s+\*?{_PYTHON_IMAGE}(?=['\"\s]|$)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:stop-process|spps)\b[^\n\r;|&]*?-(?:name|processname)\s+['\"]?\*?{_PYTHON_IMAGE}['\"]?(?=\s|$|[;&|,)])",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:get-process|gps)\s+(?:-name\s+)?['\"]?\*?{_PYTHON_IMAGE}"
        rf"['\"]?(?=\s|\|)[^\n\r;]*?\|\s*(?:stop-process|spps|kill)\b",
        re.IGNORECASE,
    ),
    # Sub-expression form: Stop-Process -Id (Get-Process python).Id — the
    # pipe pattern above never sees the `)` and there is no literal PID.
    re.compile(
        rf"\b(?:stop-process|spps)\b[^\n\r;|&]*\(\s*(?:get-process|gps)\s+"
        rf"(?:-name\s+)?['\"]?\*?{_PYTHON_IMAGE}(?=['\"\s).,;|]|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:wmic|win32_process)\b[^\n\r]*?\bname\s*(?:=|like|-eq|-like|-match)\s*['\"]?%?\*?python"
        r"[^\n\r]*?\b(?:delete|terminate)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:pkill|killall)\b(?:\s+-\S+)*\s+"
        r"(?:'python[\d.]*w?'|\"python[\d.]*w?\"|python[\d.]*w?(?=$|[\s;&|]))",
        re.IGNORECASE,
    ),
)
_DANGEROUS_COMMAND_PATTERNS.extend((p, _PYTHON_KILL_BY_NAME) for p in _PYTHON_NAME_KILL_PATTERNS)

# Kill-by-PID forms whose targets are checked against the backend processes.
_TASKKILL_SEGMENT_RE = re.compile(r"\btaskkill\b[^\n\r;|&]*", re.IGNORECASE)
_TASKKILL_PID_RE = re.compile(r"/pid\s+(\d+)", re.IGNORECASE)
_TASKKILL_FI_PID_RE = re.compile(r"\bpid\s+eq\s+(\d+)", re.IGNORECASE)
_STOP_PROCESS_IDS_RE = re.compile(
    r"\b(?:stop-process|spps)\b(?:[^\n\r;|&]*?\s-id[:\s]*|\s+)(\d+(?:\s*,\s*\d+)*)\b",
    re.IGNORECASE,
)
_GET_PROCESS_ID_PIPE_RE = re.compile(
    r"\b(?:get-process|gps)\s+-id\s+(\d+(?:\s*,\s*\d+)*)[^\n\r;|&]*"
    r"\|\s*(?:stop-process|spps|kill)\b",
    re.IGNORECASE,
)
_WMIC_TERMINATE_PID_RE = re.compile(
    r"\bwmic\b[^\n\r]*?\bprocessid\s*=\s*(\d+)[^\n\r]*?\b(?:terminate|delete)\b",
    re.IGNORECASE,
)
_CIM_PROCESSID_RE = re.compile(r"\bprocessid\s*=\s*'?(\d+)", re.IGNORECASE)
# Shell words, keeping separators as standalone tokens so the POSIX kill
# argument scan stops at `;`, `|` and `&`.
_SHELL_TOKEN_RE = re.compile(r"[^\s;&|]+|[;&|]")
_SIGSPEC_RE = re.compile(r"-(\d+)")
# Largest signal number bash accepts as a `-N` sigspec; larger magnitudes are
# negative-PID operands (`kill -9 -4242` targets a process group).
_MAX_SIGNAL_NUMBER = 64

_BACKEND_MODULES = (
    "jiuwenswarm.app",
    "jiuwenswarm.start_services",
    "jiuwenswarm.server.app_agentserver",
    "agent_gateway.app_gateway",
    "jiuwenswarm.channels.web.app_web",
)
_BACKEND_SCRIPT_SUFFIXES = tuple(module.replace(".", "/") + ".py" for module in _BACKEND_MODULES)
_BACKEND_ENTRY_POINTS = frozenset(
    {
        "jiuwenswarm-start",
        "jiuwenswarm-app",
        "jiuwenswarm-agentserver",
        "jiuwenswarm-gateway",
        "jiuwenswarm-web",
        "jiuwenswarm-desktop",
    }
)
_BACKEND_FLAGS = frozenset({"--desktop-run-agent", "--desktop-run-gateway"})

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

# Approved verbs (`Get-Verb`) plus the unapproved ones used by built-in *-Object cmdlets. Matching any
# `word-word` name instead would also catch CLIs such as docker-compose, pre-commit and apt-get.
_CMDLET_VERBS = (
    "add", "approve", "assert", "backup", "block", "build", "checkpoint", "clear", "close", "compare",
    "complete", "compress", "confirm", "connect", "convert", "convertfrom", "convertto", "copy", "debug",
    "deny", "deploy", "disable", "disconnect", "dismount", "edit", "enable", "enter", "exit", "expand",
    "export", "find", "foreach", "format", "get", "grant", "group", "hide", "import", "initialize",
    "install", "invoke", "join", "limit", "lock", "measure", "merge", "mount", "move", "new", "open",
    "optimize", "out", "ping", "pop", "protect", "publish", "push", "read", "receive", "redo", "register",
    "remove", "rename", "repair", "request", "reset", "resize", "resolve", "restart", "restore", "resume",
    "revoke", "save", "search", "select", "send", "set", "show", "skip", "sort", "split", "start", "step",
    "stop", "submit", "suspend", "switch", "sync", "tee", "test", "trace", "unblock", "undo", "uninstall",
    "unlock", "unprotect", "unpublish", "unregister", "update", "use", "wait", "watch", "where", "write",
)
_CMDLET_NAME_PATTERN = re.compile(rf"(?:{'|'.join(_CMDLET_VERBS)})-[a-z][a-z0-9]*(?=\s|$)", re.IGNORECASE)
# `<<TAG ... TAG`, or up to the end when unterminated; `<<<` is a here-string and has no body.
_HEREDOC_PATTERN = re.compile(
    r"""(?<!<)<<-?[ \t]*(?P<quote>['"]?)(?P<tag>[A-Za-z_]\w*)(?P=quote)(?P<rest>[^\r\n]*)\r?\n"""
    r""".*?(?:^[ \t]*(?P=tag)[ \t]*\r?$|\Z)""",
    re.DOTALL | re.MULTILINE,
)

_VALID_SHELL_TYPES = {"auto", "cmd", "powershell", "bash", "sh"}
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


def _check_command_safety(command: str) -> str | None:
    for pattern, message in _DANGEROUS_COMMAND_PATTERNS:
        if pattern.search(command):
            return message
    return _check_backend_pid_kill(command)


def _posix_kill_pids(command: str) -> set[int]:
    """PIDs a POSIX ``kill`` invocation would actually signal.

    Mirrors bash's parsing: ``-0``/``-9``/``-TERM`` are sigspecs, ``-s SIG``
    and ``-n NUM`` consume the next token, and the LAST sigspec wins — so
    ``kill -0 -n 9 <pid>`` is a SIGKILL, not an existence probe. A negative
    operand too large to be a signal number targets a process group.
    Quoted forms (``bash -c 'kill -9 <pid>'``) are seen through because
    tokens are stripped of surrounding quotes.
    """
    tokens = _SHELL_TOKEN_RE.findall(command)
    pids: set[int] = set()
    index = 0
    while index < len(tokens):
        word = tokens[index].strip("'\"")
        if word != "kill" and not word.endswith(("/kill", "\\kill")):
            index += 1
            continue
        index += 1
        found: set[int] = set()
        signal_is_zero = False
        options_done = False
        while index < len(tokens):
            token = tokens[index].strip("'\"")
            index += 1
            if token in (";", "|", "&"):
                break
            if not options_done:
                if token == "--":
                    options_done = True
                    continue
                if token == "-l":  # `kill -l` lists signal names; no targets
                    found.clear()
                    break
                if token in ("-s", "-n"):
                    if index < len(tokens):
                        signal_is_zero = tokens[index].strip("'\"") == "0"
                        index += 1
                    continue
                sigspec = _SIGSPEC_RE.fullmatch(token)
                if sigspec and int(sigspec.group(1)) <= _MAX_SIGNAL_NUMBER:
                    signal_is_zero = sigspec.group(1) == "0"
                    continue
                if re.fullmatch(r"-[A-Za-z]+", token):  # -TERM / -SIGHUP
                    signal_is_zero = False
                    continue
            operand = re.fullmatch(r"-?(\d+)", token)
            if operand:
                found.add(int(operand.group(1)))
                continue
            break  # job spec (%1) or any other word ends this invocation
        if found and not signal_is_zero:
            pids.update(found)
    return pids


def _kill_target_pids(command: str) -> set[int]:
    pids: set[int] = _posix_kill_pids(command)
    for segment in _TASKKILL_SEGMENT_RE.findall(command):
        pids.update(int(pid) for pid in _TASKKILL_PID_RE.findall(segment))
        pids.update(int(pid) for pid in _TASKKILL_FI_PID_RE.findall(segment))
    for pattern in (_STOP_PROCESS_IDS_RE, _GET_PROCESS_ID_PIPE_RE):
        for group in pattern.findall(command):
            pids.update(int(pid) for pid in re.split(r"\s*,\s*", group))
    pids.update(int(pid) for pid in _WMIC_TERMINATE_PID_RE.findall(command))
    lowered = command.lower()
    if "invoke-cimmethod" in lowered and "terminate" in lowered:
        pids.update(int(pid) for pid in _CIM_PROCESSID_RE.findall(command))
    return pids


def _is_backend_cmdline(cmdline: Sequence[str]) -> bool:
    for index, arg in enumerate(cmdline):
        if arg in _BACKEND_FLAGS:
            return True
        if arg == "-m" and index + 1 < len(cmdline) and cmdline[index + 1] in _BACKEND_MODULES:
            return True
    # Script paths and entry-point names are only trusted in executable
    # positions (the command word or the first two arguments). Scanning every
    # argument made the agent's own shells unkillable whenever a command merely
    # mentioned a backend file (`git diff -- jiuwenswarm/app.py`).
    for index, arg in enumerate(cmdline[:3]):
        if index and (arg.startswith("-") or any(ch.isspace() for ch in arg)):
            continue
        normalized = arg.replace("\\", "/")
        if normalized.endswith(_BACKEND_SCRIPT_SUFFIXES):
            return True
        if normalized.rsplit("/", 1)[-1].lower().removesuffix(".exe") in _BACKEND_ENTRY_POINTS:
            return True
    return False


def _backend_pids() -> set[int]:
    """PIDs of this process, its ancestors and every JiuwenSwarm service process."""
    import psutil

    pids = {os.getpid()}
    with contextlib.suppress(psutil.Error):
        pids.update(parent.pid for parent in psutil.Process().parents())
    for proc in psutil.process_iter(["pid", "cmdline"]):
        if _is_backend_cmdline(proc.info.get("cmdline") or ()):
            pids.add(proc.info["pid"])
    return pids


def _check_backend_pid_kill(command: str) -> str | None:
    targets = _kill_target_pids(command)
    if not targets:
        return None
    protected = sorted(targets & _backend_pids())
    if not protected:
        return None
    return (
        f"blocked: PID {', '.join(map(str, protected))} belongs to the JiuwenSwarm backend "
        "or its launcher; kill only the processes your command started"
    )


# Options of `git worktree add` that consume the following token as a value.
_WORKTREE_ADD_VALUE_OPTS = frozenset({"-b", "-B", "--branch", "--no-track"})

# Cheap prescreen: only commands mentioning `worktree add` are worth the full
# shlex parse. This runs on every bash command, so it must be O(regex) for the
# common (non-worktree) case.
_WORKTREE_ADD_PRESCREEN = re.compile(r"\bworktree\s+add\b", re.IGNORECASE)


def _parse_worktree_add_target(command: str) -> str | None:
    """Return the target path token of a `git worktree add` command, else None.

    The target is the first non-option positional after `add`. Handles
    `-b <branch>` / `-B <branch>` / `--branch=<branch>` (value-bearing) and
    boolean options like `-f`/`--detach`/`--no-checkout`. Returns None if the
    command is not a worktree-add or no positional target is present.
    """
    if not _WORKTREE_ADD_PRESCREEN.search(command):
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    # Find `worktree add` (allow a leading `git` and `sudo git` etc.).
    try:
        add_idx = _find_worktree_add_index(tokens)
    except ValueError:
        return None
    i = add_idx + 1
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("--") and "=" in tok:
            i += 1
            continue
        if tok in _WORKTREE_ADD_VALUE_OPTS:
            i += 2  # skip opt + its value
            continue
        if tok.startswith("-"):
            i += 1  # boolean option
            continue
        return tok  # first positional = worktree target path
    return None


def _find_worktree_add_index(tokens: list[str]) -> int:
    """Return the index of the `add` token in a `... worktree add` chain.

    Matches the positional `worktree add` pair regardless of a leading
    `git`/`sudo` prefix. Raises ValueError if not found.
    """
    lowered = [t.lower() for t in tokens]
    for i in range(len(lowered) - 1):
        if lowered[i] == "worktree" and lowered[i + 1] == "add":
            return i + 1
    raise ValueError("not a git worktree add command")


def _check_worktree_path_safety(command: str) -> str | None:
    """Block `git worktree add` whose target lands outside the project dir.

    team.code does not mount the `enter_worktree` tool, so the LLM may hand-run
    `git worktree add`. Without a constraint it tends to target the project's
    sibling directory (../). This refuses out-of-project targets and points the
    model at `.worktrees/<name>`. Self-gating: only triggers on a manual
    `git worktree add`; when the `enter_worktree` tool is mounted the LLM does
    not hand-run the command, so this never fires.
    """
    target = _parse_worktree_add_target(command)
    if target is None:
        return None
    try:
        project_root = _context_project_root()
    except Exception:
        return None  # no project context → do not risk false positives
    try:
        target_path = Path(target)
        if not target_path.is_absolute():
            target_path = project_root / target_path
        target_path = target_path.resolve()
    except Exception:
        return None
    if _is_relative_to(target_path, project_root):
        return None  # inside the project (e.g. .worktrees/<name>) → allow
    return (
        f"worktree target must live under the project dir at "
        f".worktrees/<name> (e.g. `git worktree add .worktrees/<name> "
        f"-b <branch> HEAD`); refused path outside the project: {target}. "
        f"Do NOT use `../` or sibling directories."
    )


def _context_cwd() -> Path:
    try:
        from openjiuwen.core.sys_operation.cwd import get_cwd

        return Path(get_cwd()).resolve()
    except Exception:
        return get_agent_workspace_dir().resolve()


def _context_project_root() -> Path:
    try:
        from openjiuwen.core.sys_operation.cwd import get_project_root

        return Path(get_project_root()).resolve()
    except Exception:
        return _context_cwd()


def _context_workspace_root() -> Path | None:
    try:
        from openjiuwen.core.sys_operation.cwd import get_workspace

        workspace = get_workspace()
        return Path(workspace).resolve() if workspace else None
    except Exception:
        return None


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_command_workdir(workdir: str) -> Path:
    return resolve_command_workdir(
        workdir,
        runtime_paths=CommandRuntimePaths(
            current_cwd=_context_cwd(),
            project_root=_context_project_root(),
            workspace_root=_context_workspace_root(),
            agent_workspace_root=get_agent_workspace_dir().resolve(),
        ),
    )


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
    return _has_cmdlet_segment(command)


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


def _has_cmdlet_segment(command: str) -> bool:
    """Return whether any command segment starts with a Verb-Noun cmdlet name."""
    # Heredoc bodies are data: a line such as "Read-only mode" is not a cmdlet.
    command = _HEREDOC_PATTERN.sub(lambda match: match.group("rest"), command)
    for segment in _split_shell_segments(command):
        # Match the raw text: a path such as ./start-server is a script, not a cmdlet.
        match = _CMDLET_NAME_PATTERN.match(segment)
        # An executable of that name on PATH (wait-on, test-storybook) is a CLI, not a cmdlet.
        if match and shutil.which(match.group()) is None:
            return True
    return False


def _looks_like_posix(command: str) -> bool:
    return any(_segment_base_command(segment) in _POSIX_COMMANDS for segment in _split_shell_segments(command or ""))


def _normalize_windows_paths_for_bash(command: str) -> str:
    def replace_path(match: re.Match[str]) -> str:
        value = match.group("path").replace("\\", "/")
        quote = match.groupdict().get("quote")
        return f"{quote}{value}{quote}" if quote else value

    normalized = _QUOTED_WINDOWS_PATH_PATTERN.sub(replace_path, command)
    return _UNQUOTED_WINDOWS_PATH_PATTERN.sub(replace_path, normalized)


def _available_unix_shell(prefer_bash: bool) -> Sequence[str]:
    if prefer_bash:
        bash = shutil.which("bash")
        if bash:
            return [bash, "-lc"]
    sh = shutil.which("sh") or "/bin/sh"
    return [sh, "-lc" if prefer_bash else "-c"]


def _resolve_execution_plan(command: str, shell_type: str) -> tuple[list[str] | str, bool, str]:
    normalized = _normalize_shell_type(shell_type)
    is_windows = os.name == "nt"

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

    if normalized == "auto":
        normalized = "bash" if shutil.which("bash") else "sh"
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


def _decode_subprocess_output(output: bytes | None) -> str:
    """Decode CLI output as UTF-8, falling back to the system encoding."""
    if not output:
        return ""
    try:
        return output.decode("utf-8")
    except UnicodeDecodeError:
        encoding = locale.getpreferredencoding(False) or "utf-8"
        return output.decode(encoding, errors="replace")


class _BoundedPipeDrain(threading.Thread):
    """Read one binary pipe to EOF, keeping at most *limit_bytes* of raw bytes.

    Output past the limit is still read (so the writer never blocks) but
    dropped, which bounds process memory however much the command prints.
    Chunks stay as ``bytes``: the single decode happens at EOF through
    ``_decode_subprocess_output``, so UTF-8 is still preferred over the
    system code page.

    The thread owns its pipe: it closes the stream when it reaches EOF.  That
    keeps the fd from outliving the reader even when the caller has already
    given up waiting for it (no process group to kill, e.g. on Windows).
    """

    def __init__(self, stream: Any, limit_bytes: int) -> None:
        super().__init__(name="command-output-drain", daemon=True)
        self._stream = stream
        self._limit_bytes = limit_bytes
        self._chunks: list[bytes] = []
        self._kept_bytes = 0
        self.truncated = False
        self.done = threading.Event()

    def run(self) -> None:
        try:
            while True:
                chunk = self._stream.read(_DRAIN_READ_CHARS)
                if not chunk:
                    return
                room = self._limit_bytes - self._kept_bytes
                if room <= 0:
                    self.truncated = True
                    continue
                if len(chunk) <= room:
                    self._chunks.append(chunk)
                    self._kept_bytes += len(chunk)
                    continue
                self._chunks.append(self._prefix_within(chunk, room))
                self._kept_bytes = self._limit_bytes
                self.truncated = True
        except (OSError, ValueError):
            # Stream closed from the coordinating thread (timeout / cancel).
            pass
        finally:
            # Closing here, not only from the coordinating thread, is the only
            # fallback when the caller could not kill the writer: the fd is
            # released as soon as the pipe finally drains.
            with contextlib.suppress(Exception):
                self._stream.close()
            self.done.set()

    @staticmethod
    def _prefix_within(chunk: bytes, room: int) -> bytes:
        """Cut *chunk* at *room* bytes without splitting a UTF-8 sequence."""
        cut = min(room, len(chunk))
        while 0 < cut < len(chunk) and (chunk[cut] & 0xC0) == 0x80:
            cut -= 1
        return chunk[:cut]

    @staticmethod
    def _trim_partial_utf8_tail(data: bytes) -> bytes:
        """Drop a trailing unfinished UTF-8 sequence so the prefix decodes.

        A stream cut at the byte limit can end inside a multi-byte character;
        the strict UTF-8 decode would then fail and fall back to the system
        code page for the whole buffer.
        """
        end = len(data)
        start = end - 1
        while start >= 0 and end - start <= 4 and data[start] & 0xC0 == 0x80:
            start -= 1
        if start < 0:
            return data
        lead = data[start]
        if lead < 0x80:
            width = 1
        elif lead & 0xE0 == 0xC0:
            width = 2
        elif lead & 0xF0 == 0xE0:
            width = 3
        elif lead & 0xF8 == 0xF0:
            width = 4
        else:
            return data  # Invalid lead byte: leave it to the decode fallback.
        return data[:start] if end - start < width else data

    def data(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        if self.truncated:
            data = self._trim_partial_utf8_tail(data)
        return data


def _kill_drain_writers(proc: subprocess.Popen[Any], pgid: int | None) -> None:
    """Kill the command and anything still holding its output pipes.

    ``terminate_shell_process`` returns at once when the direct child already
    exited, which would leave grandchildren writing into the pipes and the
    drains blocked in ``read()`` forever.  Kill the session group we created
    in that case too, so the drains reach EOF and the threads can finish.
    """

    if terminate_shell_process(proc):
        return
    if pgid is None:
        return
    with contextlib.suppress(OSError):
        os.killpg(pgid, signal.SIGKILL)


def _execution_process_environment() -> dict[str, str]:
    """Merge the current tool overlay without mutating process-global state."""
    from openjiuwen.core.sys_operation.execution_environment import (
        apply_environment_overlay,
        execution_environment_overlay,
    )

    env = apply_environment_overlay(os.environ, execution_environment_overlay())
    # Skill scripts resolve their own paths: expose the session's tenant-aware
    # agent root (unbound = default tenant root) so standalone resolution never
    # targets a wrong tenant or a stale layout.
    try:
        from jiuwenswarm.common.paths import get_agent_root_dir

        env["JIUWENSWARM_AGENT_ROOT"] = str(get_agent_root_dir())
    except Exception:  # noqa: BLE001 - path hint is best-effort only
        pass
    return env


def _command_process_environment(plan: list[str] | str, resolved_shell: str) -> dict[str, str]:
    """Return the environment for a resolved execution plan."""
    env = _execution_process_environment()
    if os.name == "nt" and resolved_shell == "bash":
        env.update(git_bash_environment(plan[0]))
    return env


def _run_command_sync(
    command: str,
    timeout_seconds: int,
    workdir: Path,
    shell_type: str,
    session_id: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], str]:
    plan, use_shell, resolved_shell = _resolve_execution_plan(command, shell_type)
    popen_kw: dict[str, Any] = {}
    if os.name != "nt":
        _jw_start_new_session = os.getenv("JW_START_NEW_SESSION", "true").strip().lower()
        if _jw_start_new_session not in ("0", "false", "no", "off"):
            popen_kw["start_new_session"] = True
    proc = subprocess.Popen(
        plan,
        shell=use_shell,
        cwd=str(workdir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_command_process_environment(plan, resolved_shell),
        **popen_kw,
    )
    sid = (session_id or "").strip()
    if sid:
        register_shell_process(sid, proc)
    # POSIX: start_new_session makes the child a process-group leader, so its
    # pid is also the pgid shared by everything it spawns.
    pgid = proc.pid if popen_kw.get("start_new_session") else None
    stdout_drain = _BoundedPipeDrain(proc.stdout, _DRAIN_STREAM_LIMIT_BYTES)
    stderr_drain = _BoundedPipeDrain(proc.stderr, _DRAIN_STREAM_LIMIT_BYTES)
    drains = (stdout_drain, stderr_drain)
    deadline = time.monotonic() + timeout_seconds
    try:
        # Drain stdout/stderr while waiting instead of polling with a bare
        # sleep: a child that fills the pipe buffer (~64KB) blocks in write()
        # and never exits, so a poll-only wait reports a bogus timeout no
        # matter how long the command really needs.  Reading the pipes here
        # (instead of communicate()) also caps how much output is retained.
        for drain in drains:
            drain.start()
        exit_deadline: float | None = None
        while True:
            now = time.monotonic()
            if exit_deadline is None and proc.poll() is not None:
                # Child exited, but grandchildren may still hold pipe FDs open.
                # Same grace as before: exit + 1s, never earlier than deadline.
                exit_deadline = max(deadline, now + _DRAIN_GRACE_SECONDS)
            endtime = exit_deadline if exit_deadline is not None else deadline
            if now >= endtime:
                _kill_drain_writers(proc, pgid)
                raise subprocess.TimeoutExpired(cmd=command, timeout=timeout_seconds) from None
            if sid and consume_shell_session_cancelled(sid):
                _kill_drain_writers(proc, pgid)
                raise CommandCancelled(command)
            if exit_deadline is not None and all(d.done.is_set() for d in drains):
                break
            time.sleep(_DRAIN_POLL_SECONDS)
        # Final cancel check after the pipes drain — covers the case where
        # cancel arrived between the last poll iteration and the final read.
        if sid and consume_shell_session_cancelled(sid):
            raise CommandCancelled(command)
    except CommandCancelled:
        raise
    except Exception:
        _kill_drain_writers(proc, pgid)
        raise
    finally:
        if sid:
            unregister_shell_process(sid, proc)
        join_deadline = time.monotonic() + _DRAIN_JOIN_SECONDS
        for drain in drains:
            if not drain.is_alive():
                continue
            remaining_join = join_deadline - time.monotonic()
            if remaining_join > 0:
                drain.join(timeout=remaining_join)
        # A drain still reading means someone survived the shell and holds the
        # pipes open (a grandchild that outlived the SIGTERM above).  Whatever
        # holds them is still in the group we created, so the pgid cannot have
        # been recycled: kill it and let the threads finish instead of leaking
        # them until the writer goes away.
        if pgid is not None and any(drain.is_alive() for drain in drains):
            with contextlib.suppress(OSError):
                os.killpg(pgid, signal.SIGKILL)
            for drain in drains:
                if drain.is_alive():
                    drain.join(timeout=_DRAIN_JOIN_SECONDS)
        # Only close a pipe once its reader finished: closing a stream another
        # thread is blocked reading on would block that close.  The drains close
        # their own pipes too, so this is a no-op on the normal path and the
        # safety net for a drain that never started.
        for stream, drain in ((proc.stdout, stdout_drain), (proc.stderr, stderr_drain)):
            if stream is not None and not drain.is_alive():
                with contextlib.suppress(Exception):
                    stream.close()
    stdout = _decode_subprocess_output(stdout_drain.data())
    stderr = _decode_subprocess_output(stderr_drain.data())
    if stdout_drain.truncated:
        stdout += _DRAIN_TRUNCATED_SUFFIX
    if stderr_drain.truncated:
        stderr += _DRAIN_TRUNCATED_SUFFIX
    return subprocess.CompletedProcess(
        args=plan,
        returncode=proc.returncode if proc.returncode is not None else -1,
        stdout=stdout,
        stderr=stderr,
    ), resolved_shell


def _run_command_background(
    command: str,
    workdir: Path,
    shell_type: str,
    grace_seconds: float = 5.0,
) -> tuple[int, str, str | None]:
    """Start command in background. Returns (pid, resolved_shell, error_msg).
    error_msg is None on success.
    """
    plan, use_shell, resolved_shell = _resolve_execution_plan(command, shell_type)
    popen_kw = {}
    if os.name != "nt":
        _jw_start_new_session = os.getenv("JW_START_NEW_SESSION", "true").strip().lower()
        if _jw_start_new_session not in ("0", "false", "no", "off"):
            popen_kw["start_new_session"] = True
    proc = subprocess.Popen(
        plan,
        shell=use_shell,
        cwd=str(workdir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_command_process_environment(plan, resolved_shell),
        **popen_kw,
    )
    try:
        exit_code = proc.wait(timeout=grace_seconds)
        if exit_code != 0:
            return proc.pid, resolved_shell, f"Process exited with code {exit_code}"
    except subprocess.TimeoutExpired:
        pass  # Still running after grace period -> success
    return proc.pid, resolved_shell, None


def _value_field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _sandbox_host_fallback_reason(sys_operation: Any) -> str | None:
    run_config = _value_field(sys_operation, "_run_config")
    gateway_config = _value_field(run_config, "config")
    launcher_config = _value_field(gateway_config, "launcher_config")
    extra_params = _value_field(launcher_config, "extra_params", {})
    if not isinstance(extra_params, dict):
        return None
    if extra_params.get("fallback_on_failure") is True:
        return "sandbox host fallback is enabled"
    if extra_params.get("excluded_commands"):
        return "sandbox excluded commands may route to the host"
    return None


def _sandbox_resolved_shell(shell_type: str) -> str:
    return "bash" if shell_type == "auto" else shell_type


async def _run_command_in_bound_sandbox(
    *,
    sys_operation: Any,
    command: str,
    timeout_seconds: int,
    workdir: Path,
    max_output_chars: int,
    shell_type: str,
    background: bool,
) -> str:
    from openjiuwen.core.sys_operation.execution_environment import execution_environment_overlay

    fallback_reason = _sandbox_host_fallback_reason(sys_operation)
    if fallback_reason:
        return f"[ERROR]: command execution failed closed: {fallback_reason}."
    shell_factory = getattr(sys_operation, "shell", None)
    if not callable(shell_factory):
        return "[ERROR]: sandbox shell operation is unavailable."
    try:
        shell = shell_factory()
        if background:
            execute = getattr(shell, "execute_cmd_background", None)
            if not callable(execute):
                return "[ERROR]: sandbox background shell operation is unavailable."
            result = await execute(
                command,
                cwd=str(workdir),
                environment=execution_environment_overlay(),
                grace=5.0,
                shell_type=shell_type,
            )
        else:
            execute = getattr(shell, "execute_cmd", None)
            if not callable(execute):
                return "[ERROR]: sandbox shell operation is unavailable."
            result = await execute(
                command,
                cwd=str(workdir),
                environment=execution_environment_overlay(),
                timeout=timeout_seconds,
                shell_type=shell_type,
            )
    except Exception as exc:
        return f"[ERROR]: sandbox command execution failed: {exc}"

    if _value_field(result, "code", 1) != 0:
        message = str(_value_field(result, "message", "sandbox execution failed"))
        if "timeout" in message.lower():
            return f"[ERROR]: command timed out after {timeout_seconds}s."
        return f"[ERROR]: sandbox command execution failed: {message}"
    data = _value_field(result, "data")
    if data is None:
        return "[ERROR]: sandbox command execution returned no result."

    if background:
        payload = {
            "command": command,
            "cwd": str(workdir),
            "shell_type": shell_type,
            "resolved_shell": _sandbox_resolved_shell(shell_type),
            "background": True,
            "pid": _value_field(data, "pid"),
            "status": "started",
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    payload = {
        "command": command,
        "cwd": str(workdir),
        "shell_type": shell_type,
        "resolved_shell": _sandbox_resolved_shell(shell_type),
        "exit_code": _value_field(data, "exit_code", -1),
        "stdout": _clip_text(
            str(_value_field(data, "stdout", "") or ""), max_output_chars
        ),
        "stderr": _clip_text(
            str(_value_field(data, "stderr", "") or ""), max_output_chars
        ),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


@tool(
    name="mcp_exec_command",
    description=(
        "Execute simple cross-platform command-line command in project workspace. "
        "Supports Windows cmd/PowerShell and macOS/Linux bash/sh. "
        "Optional shell_type=auto|cmd|powershell|bash|sh. "
        "Set background=True to run non-blocking (e.g. start a server); "
        "returns immediately on success, error on failure. "
        "Set max_output_chars=0 to disable output clipping. "
        "Use a larger timeout_seconds for long-running commands. "
        "Returns JSON: exit_code/stdout/stderr (blocking) or pid/status (background)."
    ),
)
async def mcp_exec_command(
    command: str,
    timeout_seconds: int = 300,
    workdir: str = ".",
    max_output_chars: int = 0,
    shell_type: str = "auto",
    background: bool = False,
) -> str:
    command = (command or "").strip()
    if not command:
        return "[ERROR]: command cannot be empty."

    blocked_reason = _check_command_safety(command)
    if blocked_reason:
        return f"[ERROR]: command rejected for safety ({blocked_reason})."

    # Guardrail: rate-limit jiuwenswarm-tui spawn loops. Returns a friendly
    # error (not a safety block) so the LLM can recover and pick an
    # alternative path. Bucket is per-session so unrelated sessions don't
    # interfere; resolution falls back to "__global__" when no session id
    # contextvar is set.
    spawn_block = _enforce_tui_spawn_budget(command, resolve_shell_session_id() or "")
    if spawn_block:
        return f"[ERROR]: {spawn_block}"

    # cron_guard L1 (issue #5018): sleep/poll interception for cron scheduled
    # runs only.  Fail-open on guard errors; interactive requests unaffected.
    try:
        from jiuwenswarm.common.cron_guard.sleep_guard import (
            guard_shell_command,
        )

        cron_block = guard_shell_command(
            command, background=background, session_id=resolve_shell_session_id() or ""
        )
        if cron_block:
            return cron_block
    except Exception:  # noqa: BLE001 — guard failure must not break the command tool
        pass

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

    try:
        max_output_chars = int(max_output_chars)
    except (TypeError, ValueError):
        max_output_chars = 0
    if max_output_chars < 0:
        max_output_chars = 0
    normalized_shell_type = _normalize_shell_type(shell_type)
    execution_binding = current_command_execution()

    # cron_guard L3/L4 (issue #5018): accumulate foreground shell wait into
    # the cron run budget (no-op for interactive requests; never raises).
    # review root 200900610: an ImportError here must degrade to a no-op like
    # the sleep_guard import above, never break the command tool.
    try:
        from jiuwenswarm.common.cron_guard.identity import (
            record_shell_wait,
        )
    except Exception:  # noqa: BLE001 — guard failure must not break the command tool
        def record_shell_wait(*_args: Any, **_kwargs: Any) -> None:  # type: ignore[misc]
            return None

    if execution_binding is not None and execution_binding.sandboxed:
        _shell_started = time.monotonic()
        try:
            return await _run_command_in_bound_sandbox(
                sys_operation=execution_binding.sys_operation,
                command=command,
                timeout_seconds=timeout_seconds,
                workdir=resolved_workdir,
                max_output_chars=max_output_chars,
                shell_type=normalized_shell_type,
                background=background,
            )
        finally:
            record_shell_wait(_shell_started, resolve_shell_session_id() or None)

    elevation_error = check_elevation(command)
    if elevation_error:
        return f"[ERROR]: {elevation_error}"

    if background:
        try:
            pid, resolved_shell, err = await asyncio.to_thread(
                _run_command_background,
                command,
                resolved_workdir,
                normalized_shell_type,
            )
        except Exception as exc:
            return f"[ERROR]: command failed to start: {exc}"
        if err:
            return f"[ERROR]: background command failed: {err}"
        # cron_guard (issue #5018): register background pids under the active
        # cron run so the request-entry reaper terminates them on run end.
        try:
            from jiuwenswarm.common.cron_guard.identity import (
                get_current_or_registered_run,
                get_run_registry,
            )

            _cron_ctx = get_current_or_registered_run(resolve_shell_session_id() or "")
            if _cron_ctx is not None and pid:
                get_run_registry().register_proc(_cron_ctx.run_id, int(pid))
        except Exception:  # noqa: BLE001 — registration failure never blocks start
            pass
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

    # Time the wait even on timeout/cancel — the tool really waited that long.
    _shell_started = time.monotonic()
    try:
        try:
            result, resolved_shell = await asyncio.to_thread(
                _run_command_sync,
                command,
                timeout_seconds,
                resolved_workdir,
                normalized_shell_type,
                resolve_shell_session_id(),
            )
        finally:
            record_shell_wait(_shell_started, resolve_shell_session_id() or None)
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

    payload = {
        "command": command,
        "cwd": str(resolved_workdir),
        "shell_type": normalized_shell_type,
        "resolved_shell": resolved_shell,
        "exit_code": result.returncode,
        "stdout": _clip_text(result.stdout or "", max_output_chars),
        "stderr": _clip_text(result.stderr or "", max_output_chars),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def reset_tui_spawn_history() -> None:
    """Clear the TUI spawn history (for testing)."""
    _TUI_SPAWN_HISTORY.clear()
