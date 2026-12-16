# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Refuse shell commands that would terminate the agent's own process tree.

Why this exists (2026-12-07, OA.05000010): while cleaning up an orphaned
``officecli.exe`` left behind by a timed-out builder, the model ran
``tasklist | findstr /i "officecli python"``, saw ``python.exe 16096``, and
concluded it was a leftover build process. It then ran
``taskkill /PID 16096 /T /F`` — but 16096 was the sidecar itself, i.e. the
process hosting the agent. The tool call succeeded and killed its own host:
the WebSocket dropped, the in-flight request could not be recovered, and the
user was shown "智能体连接不稳定，OA.05000010" even though the delivery had
already succeeded.

The host-level guard (``command-guard`` in the node process) only matched
``taskkill /im`` (kill by image name) and deliberately allowed ``/pid`` as
"precise and therefore safe". Precise is exactly what makes self-termination
possible: the model can read its own pid out of ``tasklist`` output.

This module closes that gap at the tool layer, before the command runs:

- resolve the protected set — this process, its ancestors, and their
  descendants (the whole tree we live in);
- parse the pids a command would terminate (taskkill, Stop-Process, kill,
  wmic process delete, plus ``/im`` image-name kills that match a protected
  process name);
- refuse with a message that *teaches* the model why, so it does not retry.

Deliberately narrow: only kills aimed at our own tree are blocked. Killing an
unrelated pid, or an orphaned child we spawned (the legitimate cleanup this
feature must not break), still works — that distinction is what separates a
guard from an obstacle.
"""

from __future__ import annotations

import os
import re
from typing import Any

try:  # psutil ships with the sidecar env; fall back to os-level lookups.
    import psutil
except ImportError:  # pragma: no cover - exercised only in minimal envs
    psutil = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Target pid extraction
# ---------------------------------------------------------------------------

# `taskkill /F /T /PID 1234` and `taskkill /PID 1234 /T /F` are equally valid.
# `/T` matters: it takes the tree down, so a protected descendant dies with it.
_TASKKILL_PID = re.compile(r"\btaskkill\b[^\n\r]*?/pid\s+\"?(\d+)", re.IGNORECASE)
# `taskkill /FI "PID eq 1234"` filters by pid instead of /PID.
_TASKKILL_PID_FILTER = re.compile(
    r"\btaskkill\b[^\n\r]*?/fi\s+\"?[^\n\r]*?pid\s+eq\s+\"?(\d+)", re.IGNORECASE
)
_STOP_PROCESS_ID = re.compile(r"\b(?:stop-process|spps)\b[^\n\r]*?-(?:id|processid)\s+\"?(\d+)", re.IGNORECASE)
_WMIC_DELETE = re.compile(r"\bwmic\b[^\n\r]*?processid\s*=\s*\"?(\d+)", re.IGNORECASE)

# A shell separator that can also be a quote/backtick, so `bash -c "kill -9 N"`
# is matched after the opening quote.
_SEP = r"""[\s;&|()"'`]"""

# `kill` accepts a *list* of targets (`kill -9 1111 16096`), and negative /
# zero targets are process-group kills. All three forms are handled:
#   - a run of consecutive positive pids is collected one by one, so self being
#     the second target is still caught;
#   - `kill 0`, `kill -9 -1`, `kill -9 -<pgid>` are group/all kills that必然
#     include this process, so they are treated as hits outright;
#   - `$PPID` / `$$` are resolved to real pids before comparison.
_KILL_TARGETS = re.compile(
    rf"""(?:^|{_SEP})kill\s+(?P<args>(?:-\w+\s+)*)(?P<targets>[^\n\r;&|]*)""",
    re.IGNORECASE,
)
_KILL_PID_TOKEN = re.compile(r"(?<![\w-])(\d+)(?![\w-])")
# `kill -- -1234` / `kill -9 -1234` / `kill -1234`: a process group.
_KILL_GROUP_TOKEN = re.compile(r"(?:^|\s)-(\d+)(?![\w])")
# Shell pid variables that resolve to a real process at execution time. `$$` is
# this shell (whose ancestor chain is ours); `$PPID` is its parent. Neither can
# be allowed through, since both are protected by definition.
_KILL_VAR_TOKENS = (
    (re.compile(r"\$\{?PPID\}?"), "ppid"),
    (re.compile(r"\$\$"), "self"),
)

_IMAGE_NAME_KILL = (
    re.compile(r"\btaskkill\b[^\n\r]*?/im\s+\"?([^\s\"/]+)", re.IGNORECASE),
    re.compile(r"\b(?:stop-process|spps)\b[^\n\r]*?-name\s+\"?([^\s\"/]+)", re.IGNORECASE),
    re.compile(rf"(?:^|{_SEP})pkill\s+(?:-\w+\s+)*([A-Za-z0-9_.\-]+)", re.IGNORECASE),
    re.compile(rf"(?:^|{_SEP})killall\s+(?:-\w+\s+)*([A-Za-z0-9_.\-]+)", re.IGNORECASE),
)


# Verbs that only *print* their argument and can never execute it. These are
# dropped before scanning so `echo taskkill /PID <self>` is not refused.
#
# `find` / `findstr` are deliberately NOT in this list:
#   - `find . -name '*.lock' -exec kill -9 <self> \;` executes a kill. Dropping
#     the segment would leave only `;` and the guard would pass it through —
#     a bypass built into the guard itself.
#   - They need no stripping anyway: `tasklist | findstr /i "officecli python"`
#     has no kill verb, so the cheap pre-filter in `detect_self_termination`
#     returns None immediately; and a quoted `"kill 100"` cannot match
#     `_KILL_PID` because that pattern requires a separator before `kill`.
_PRINT_ONLY_VERB = re.compile(r"(?i)^(echo|type|rem)\b")

# Executor flags that turn a following verb into an actual command:
# `find ... -exec kill ... \;`, `xargs kill`. A segment starting with a
# print-only verb is still dangerous when one of these appears in it.
_EXEC_FLAG = re.compile(r"(?i)(?:\s-exec\b|\|\s*xargs\b|\bxargs\s)")


def _segment_executes_kill(segment: str) -> bool:
    """True when a print-only verb is *not* enough to make the segment safe.

    The only case where a segment starts with a print verb yet still executes a
    kill is an executor flag in between: `find . -name '*.lock' -exec kill -9 N
    \\;` prints nothing, it runs `kill`. Everything else after `echo`/`type`/`rem`
    is that command's argument and never executes.
    """
    return bool(_EXEC_FLAG.search(segment))


def _strip_print_only_segments(command: str) -> str:
    """Drop ``echo …`` / ``type …`` / ``rem …`` segments before scanning.

    Without this, `echo taskkill /PID <self>` — a harmless command that merely
    prints text — would be refused. The guard should only react to commands that
    actually *execute* a kill. Segments are split on the cmd/posix separators so
    `echo ok & taskkill /PID 100` keeps its second half.

    A segment is only dropped when it starts with a print-only verb *and* holds
    no kill verb of its own; that keeps `find ... -exec kill ...` in scope even
    if a print-only verb ever appears in front of it.
    """
    kept: list[str] = []
    for segment in re.split(r"(&{1,2}|\||;|\n)", command):
        stripped = segment.strip()
        if _PRINT_ONLY_VERB.match(stripped) and not _segment_executes_kill(stripped):
            continue
        kept.append(segment)
    return "".join(kept)


def _extract_target_pids(command: str) -> tuple[list[int], bool]:
    """Every pid the command text appears to terminate.

    Returns ``(pids, group_kill)``. ``group_kill`` is True when the command uses
    a process-group or all-processes form (``kill 0``, ``kill -9 -1``,
    ``kill -- -1234``); those always include this process, so the caller treats
    them as a hit without needing a pid comparison.

    ``kill`` accepts a list of targets, so every pid after the verb is collected
    — not just the first. Otherwise `kill -9 1111 <self>` would slip through when
    the agent's own pid happens to be the second target.
    """
    pids: list[int] = []
    group_kill = False

    for pattern in (_TASKKILL_PID, _TASKKILL_PID_FILTER, _STOP_PROCESS_ID, _WMIC_DELETE):
        for match in pattern.finditer(command):
            try:
                pids.append(int(match.group(1)))
            except (TypeError, ValueError):
                continue

    for match in _KILL_TARGETS.finditer(command):
        args = match.group("args") or ""
        targets = match.group("targets") or ""

        # `-1` / `--1` style group targets appear in the flag area too.
        if "all" in args.lower():
            group_kill = True

        for var_pattern, kind in _KILL_VAR_TOKENS:
            if var_pattern.search(targets):
                # `$$` is this process; `$PPID` is the parent. Both are protected
                # by definition, so a variable target is a hit outright.
                pids.append(os.getpid() if kind == "self" else os.getppid())

        for token in _KILL_GROUP_TOKEN.finditer(targets):
            raw = token.group(1)
            if raw == "1" or raw == "0":
                group_kill = True
            else:
                # A negative target is a process group id; whether it contains
                # us is unknowable from text alone, so refuse rather than guess.
                group_kill = True

        for token in _KILL_PID_TOKEN.finditer(targets):
            try:
                value = int(token.group(1))
            except ValueError:
                continue
            if value == 0:
                # POSIX `kill 0` signals the whole current process group, which
                # by definition contains this process.
                group_kill = True
            else:
                pids.append(value)

    return pids, group_kill


def _extract_target_image_names(command: str) -> list[str]:
    names: list[str] = []
    for pattern in _IMAGE_NAME_KILL:
        for match in pattern.finditer(command):
            raw = str(match.group(1) or "").strip().strip('"').strip("'")
            if not raw:
                continue
            # Normalise to the stem so `python.exe` and `python` compare equal.
            names.append(re.sub(r"\.exe$", "", raw, flags=re.IGNORECASE).lower())
    return names


# ---------------------------------------------------------------------------
# Protected set
# ---------------------------------------------------------------------------

# Interpreter/shell image names are shared by unrelated processes on the same
# machine. `taskkill /IM python.exe` cannot be told apart from "clean up the
# leftover builder python", so the by-name heuristic stays out of it — the
# host-level guard and the pid checks carry that case instead.
_GENERIC_IMAGE_NAMES = frozenset(
    {"python", "python3", "pythonw", "py", "cmd", "powershell", "pwsh", "conhost", "node"}
)

# Launcher chains deeper than this are not credible and would only slow the
# guard down; a cycle is already handled by the `seen` set.
_MAX_ANCESTOR_DEPTH = 32

# Walking every ancestor's full descendant set would swallow the entire user
# session: a desktop launch gives a chain like
# python -> node/host -> explorer.exe -> userinit.exe -> winlogdll, and
# explorer.exe's descendants are *every* process the user started. Protecting
# those would refuse legitimate work (killing a stuck EXCEL.EXE to release a
# file lock is a routine ask) and would also re-protect our own grandchildren.
#
# Instead we stop at the host process: the nearest ancestor whose image is not
# a generic interpreter/shell wrapper. Only that ancestor's *direct* children
# (our siblings) are protected, which covers "another agent / the API process"
# without reaching into the desktop session.
_HOST_BOUNDARY_STOP_IMAGES = frozenset(
    {
        # Session/system roots: everything below these is the user's own world.
        "explorer", "userinit", "winlogon", "services", "svchost", "csrss",
        "lsass", "wininit", "smss", "system", "idle",
    }
)


def _process_name(proc: Any) -> str:
    try:
        return re.sub(r"\.exe$", "", str(proc.name() or ""), flags=re.IGNORECASE).lower()
    except Exception:  # noqa: BLE001 - psutil raises varied OS errors
        return ""


def _children_by_ppid() -> dict[int, list[int]]:
    """One ``process_iter`` snapshot as a ppid -> children map.

    The previous version called ``children(recursive=True)`` once per ancestor,
    which is a full process scan each time (up to 32 scans per command on a hot
    path). One pass over ``process_iter`` gives the same information.

    Never raises: an unavailable snapshot yields an empty map, and the caller
    keeps the self/ancestor pids that stop the reported incident.
    """
    mapping: dict[int, list[int]] = {}
    if psutil is None:
        return mapping
    try:
        for proc in psutil.process_iter(["pid", "ppid"]):
            info = proc.info or {}
            pid, ppid = info.get("pid"), info.get("ppid")
            if not isinstance(pid, int) or not isinstance(ppid, int):
                continue
            mapping.setdefault(ppid, []).append(pid)
    except Exception:  # noqa: BLE001
        return mapping
    return mapping


def collect_protected_pids() -> dict[int, str]:
    """Map protected pid -> short reason, covering the runtime this process lives in.

    Protected:

    - this process;
    - every ancestor up to (and including) the host process — killing any of
      them takes the agent down with it;
    - the **direct children of the host process**, i.e. our siblings (other
      agents, the API process) — all in the same runtime, all fatal to kill.

    Deliberately *not* protected:

    - our own direct children — the orphaned ``officecli.exe`` left behind by a
      timed-out builder is exactly what the agent is supposed to clean up.
      Protecting it would block the legitimate cleanup this guard must not
      break;
    - anything beneath the host boundary (``explorer.exe`` and below) — that is
      the user's session, not our runtime. A guard that refuses
      ``taskkill /PID <EXCEL.EXE>`` is an obstacle, not a safeguard;
    - our grandchildren. They live under our own child (e.g.
      ``cmd -> builder -> officecli``); protecting them would silently extend
      "own child" to "all descendants except the direct child" and re-block the
      cleanup path.

    Never raises: a failure to enumerate simply yields a smaller set, and the
    caller then falls through to the existing permission machinery.
    """
    protected: dict[int, str] = {}
    own_pid = os.getpid()
    protected[own_pid] = "current process"
    if psutil is None:
        return protected
    try:
        me = psutil.Process(own_pid)
    except Exception:  # noqa: BLE001
        return protected

    # Ancestors: killing any of them takes the agent down with it.
    #
    # `me.parents()` walks the chain but raises NoSuchProcess as soon as one
    # link has exited (routine on Windows: the launcher/cmd wrapper is often
    # already gone), and the exception discards the ancestors found so far.
    # Walk `ppid()` manually instead so a broken link truncates the chain rather
    # than losing all of it.
    chain: list[tuple[int, str]] = []
    seen: set[int] = {own_pid}
    cursor = me
    for _ in range(_MAX_ANCESTOR_DEPTH):
        try:
            parent_pid = cursor.ppid()
        except Exception:  # noqa: BLE001
            break
        if parent_pid <= 0 or parent_pid in seen:
            break
        seen.add(parent_pid)
        try:
            parent = psutil.Process(parent_pid)
        except Exception:  # noqa: BLE001 - parent handle unavailable
            # The *handle* is gone (exited, or no permission to inspect it), but
            # the ppid relation we just read is still authoritative: a concurrent
            # `process_iter` snapshot can still list this pid's children. Keep the
            # pid in the chain so those siblings stay protected; dropping it here
            # would silently downgrade the guard for exactly the case where the
            # runtime is in flux.
            protected.setdefault(parent_pid, "ancestor process")
            chain.append((parent_pid, ""))
            break
        name = _process_name(parent)
        if name in _HOST_BOUNDARY_STOP_IMAGES:
            # Reached the session root: everything past it is the user's world.
            break
        protected.setdefault(parent_pid, "ancestor process")
        chain.append((parent_pid, name))
        cursor = parent

    if not chain:
        return protected

    # Siblings: direct children of *any* ancestor in the chain.
    #
    # Picking one "host" link does not work: in python -> cmd.exe -> OfficeClaw.exe
    # the sibling agent hangs off cmd.exe (a generic wrapper), while OfficeClaw.exe
    # is the product and has no other children. Taking only non-wrapper ancestors
    # therefore misses the very siblings we mean to protect. The chain is already
    # bounded (we stopped before explorer.exe), so every ancestor's direct
    # children stay inside this runtime and never reach the user's session.
    #
    # Our own direct children are still excluded: they are the orphans the agent
    # must be able to clean up.
    children_map = _children_by_ppid()
    for ancestor_pid, _name in chain:
        for sibling in children_map.get(ancestor_pid, ()):
            if sibling != own_pid:
                protected.setdefault(sibling, "process in the same runtime")
    return protected


def _protected_image_names(protected: dict[int, str]) -> set[str]:
    """Image names that must never be killed wholesale.

    Only the *unambiguous* case is included: an image name shared by every
    python process on the machine (``python.exe``, ``cmd.exe``) is not useful
    here, because a `/IM` kill targeting it is already covered by the host-level
    guard and blocking it here would refuse ordinary housekeeping. What this
    catches is the sidecar-specific image (or a wrapper we are running under),
    where a by-name kill is unambiguously aimed at us.
    """
    names: set[str] = set()
    if psutil is None:
        return names
    try:
        own = _process_name(psutil.Process(os.getpid()))
    except Exception:  # noqa: BLE001
        return names
    # A generic interpreter name cannot distinguish "kill the leftover python"
    # from "kill ourselves", so it is not treated as a reliable signal.
    if own in _GENERIC_IMAGE_NAMES or not own:
        return names
    names.add(own)
    return names


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def detect_self_termination(command: str) -> str | None:
    """Return a refusal message when *command* would kill our own tree.

    ``None`` means the command is not aimed at us and should proceed to the
    normal permission adjudication.
    """
    if not isinstance(command, str) or not command:
        return None
    lowered = command.lower()
    # Cheap pre-filter: no kill verb, nothing to do (keeps the hot path free).
    if not any(verb in lowered for verb in ("taskkill", "stop-process", "spps", "pkill", "killall", "wmic", "kill")):
        return None

    # Drop segments that only print their argument (`echo taskkill /PID 100`)
    # so harmless text is not refused. Scanning continues on what is left.
    scannable = _strip_print_only_segments(command)
    if not scannable.strip():
        return None

    # `xargs kill` / `| xargs kill`: the pid list is produced at runtime, so the
    # guard cannot tell whether ours is in it. Refuse rather than guess — this is
    # a common way to phrase "clean up the leftover python processes".
    if _EXEC_FLAG.search(scannable) and _KILL_TARGETS.search(scannable):
        return _refusal_xargs()

    protected = collect_protected_pids()
    if not protected:
        return None

    pids, group_kill = _extract_target_pids(scannable)
    if group_kill:
        return _refusal_group_kill()

    for pid in pids:
        if pid in protected:
            return _refusal_message(pid, protected[pid])

    protected_names = _protected_image_names(protected)
    for name in _extract_target_image_names(scannable):
        if name in protected_names:
            return _refusal_message_name(name)
    return None


# reason -> (identity phrasing, follow-up). The identity sentence must be true
# for the actual target: telling the model "that pid is you" about an ancestor
# is a false claim it can disprove with `tasklist`, which destroys trust in the
# guard and invites a retry in another form.
_REASON_IDENTITY = {
    "current process": (
        "你所在的 Agent 宿主进程就是 PID {pid}；它看起来像“残留进程”，实际是你自己。",
        "如需清理你自己启动的子进程，请只针对非宿主 PID；不确定时请向用户说明情况，由用户手动处理。",
    ),
    "ancestor process": (
        "PID {pid} 是当前 Agent 的祖先进程（启动它的宿主/包装进程）；终止它会连带中断本会话。",
        "如需清理残留进程，请先确认目标 PID 不是本 Agent 的祖先；不确定时请向用户说明情况，由用户手动处理。",
    ),
    "process in the same runtime": (
        "PID {pid} 与当前 Agent 运行在同一个宿主运行时（兄弟进程，如另一个 Agent 或 API 进程）；"
        "终止它会破坏共享运行时。",
        "如需清理残留进程，请先确认目标 PID 不属于当前运行时；不确定时请向用户说明情况，由用户手动处理。",
    ),
}


def _refusal_message(pid: int, reason: str) -> str:
    """Explain *why* rather than just denying — the model retries when it cannot
    tell our own process apart from an orphan it should clean up."""
    identity, follow_up = _REASON_IDENTITY.get(
        reason,
        (
            "PID {pid} 属于当前 Agent 的进程树；终止它会中断本次会话。",
            "不确定时请向用户说明情况，由用户手动处理。",
        ),
    )
    return (
        f"已拒绝：PID {pid} 是 OfficeAce 自身的进程（{reason}），终止它会中断当前会话。\n"
        f"{identity.format(pid=pid)}\n"
        f"{follow_up}"
    )


def _refusal_group_kill() -> str:
    """`kill 0` / `kill -9 -1` / `kill -- -<pgid>` signal a whole process group."""
    return (
        "已拒绝：该 kill 的目标是进程组或全部进程（如 kill 0、kill -9 -1、kill -- -<pgid>），"
        "信号范围必然包含当前 Agent 自身，属于自杀操作。\n"
        "请改为精确 PID 形式，并先确认目标不属于本 Agent 的进程树；"
        "不确定时请向用户说明情况，由用户手动处理。"
    )


def _refusal_xargs() -> str:
    """`xargs kill`: the pid list is built at runtime, so it cannot be verified."""
    return (
        "已拒绝：`xargs kill` 的 PID 列表在执行时才生成，无法确认其中是否包含当前 Agent 自身"
        "（用管道清理“残留进程”时常把宿主一起带上）。\n"
        "请先用 ps/tasklist 列出候选 PID，确认都不是本 Agent 的宿主或其祖先，再逐个精确终止；"
        "不确定时请向用户说明情况，由用户手动处理。"
    )


def _refusal_message_name(name: str) -> str:
    return (
        f"已拒绝：按进程名 `{name}` 终止会连同 OfficeAce 自身进程一起杀掉，属于自杀操作。\n"
        "如需清理残留进程，请改用精确 PID，且确认该 PID 不属于 Agent 宿主进程树；"
        "不确定时请向用户说明情况，由用户手动处理。"
    )


__all__ = [
    "detect_self_termination",
    "collect_protected_pids",
]
