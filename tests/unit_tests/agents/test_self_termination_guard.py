# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Self-termination guard: the agent must never be able to kill its own tree.

Regression for 2026-12-07 / OA.05000010: while cleaning up an orphaned
``officecli.exe``, the model ran ``taskkill /PID 16096 /T /F`` where 16096 was
the sidecar hosting the agent. The call succeeded, the WebSocket dropped, and
the user saw "智能体连接不稳定，OA.05000010" although the deliverable had already
been sent.

The guard has to be surgical: killing an orphaned helper we spawned is the
legitimate cleanup this feature exists to *enable*, so only kills aimed at
ourselves / our ancestors / non-child relatives may be refused.
"""

from __future__ import annotations

import os

import pytest

from jiuwenswarm.agents.harness.common.tools.self_termination_guard import (
    collect_protected_pids,
    detect_self_termination,
)


class _FakeProc:
    def __init__(self, pid: int, name: str, ppid: int = 0, children: list[_FakeProc] | None = None) -> None:
        self.pid = pid
        self._name = name
        self._ppid = ppid
        self._children = children or []

    def name(self) -> str:
        return self._name

    def ppid(self) -> int:
        return self._ppid

    def children(self, recursive: bool = False) -> list[_FakeProc]:
        if not recursive:
            return list(self._children)
        out: list[_FakeProc] = []
        stack = list(self._children)
        while stack:
            node = stack.pop()
            out.append(node)
            stack.extend(node._children)
        return out


@pytest.fixture
def fake_tree(monkeypatch: pytest.MonkeyPatch):
    """self(100) -> parent(200) -> root(300); self has child 400; 500 unrelated."""
    me = _FakeProc(100, "python.exe", ppid=200, children=[_FakeProc(400, "officecli.exe", ppid=100)])
    parent = _FakeProc(200, "cmd.exe", ppid=300, children=[me, _FakeProc(250, "node.exe", ppid=200)])
    root = _FakeProc(300, "OfficeClaw.exe", ppid=0)
    unrelated = _FakeProc(500, "notepad.exe", ppid=0)
    by_pid = {100: me, 200: parent, 300: root, 400: me._children[0], 250: parent._children[1], 500: unrelated}

    class _FakePsutil:
        @staticmethod
        def Process(pid):
            return by_pid[pid]

        @staticmethod
        def process_iter(attrs=None):
            # Mirror one snapshot of the tree above so sibling discovery works
            # without touching the real process table.
            return [type("P", (), {"info": {"pid": p, "ppid": n.ppid()}})() for p, n in by_pid.items()]

    monkeypatch.setattr(os, "getpid", lambda: 100)
    monkeypatch.setattr(os, "getppid", lambda: 200)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.self_termination_guard.psutil",
        _FakePsutil,
    )
    return by_pid


def test_self_pid_is_protected(fake_tree) -> None:
    protected = collect_protected_pids()
    assert 100 in protected


def test_ancestors_are_protected(fake_tree) -> None:
    protected = collect_protected_pids()
    assert 200 in protected
    assert 300 in protected


def test_sibling_in_same_runtime_is_protected(fake_tree) -> None:
    protected = collect_protected_pids()
    assert 250 in protected


def test_own_child_is_not_protected(fake_tree) -> None:
    """The orphaned helper we spawned must stay killable, or cleanup breaks."""
    protected = collect_protected_pids()
    assert 400 not in protected


@pytest.mark.parametrize(
    "command",
    [
        "taskkill /PID 100 /T /F",
        "taskkill /F /PID 100",
        "taskkill /pid 100",
        "Stop-Process -Id 100 -Force",
        "Stop-Process -ProcessId 100 -Force",
        "wmic process where processid=100 delete",
        "kill -9 100",
    ],
)
def test_blocks_kill_of_self(fake_tree, command: str) -> None:
    assert detect_self_termination(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "taskkill /PID 200 /T /F",
        "taskkill /PID 300 /T /F",
        "taskkill /PID 250 /T /F",
    ],
)
def test_blocks_kill_of_ancestor_or_sibling(fake_tree, command: str) -> None:
    assert detect_self_termination(command) is not None


def test_allows_kill_of_own_child(fake_tree) -> None:
    assert detect_self_termination("taskkill /PID 400 /T /F") is None


def test_allows_kill_of_unrelated_process(fake_tree) -> None:
    assert detect_self_termination("taskkill /PID 500 /T /F") is None


@pytest.mark.parametrize(
    "command",
    [
        "tasklist | findstr /i officecli",
        "dir /b out.xlsx",
        "echo taskkill /PID 100",
        "type log.txt",
        "find . -name '*.lock'",
    ],
)
def test_allows_read_only_and_literal_commands(fake_tree, command: str) -> None:
    assert detect_self_termination(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.lock' -exec kill -9 100 \\;",
        "find /tmp -exec taskkill /PID 100 +",
        "echo ok | xargs kill 100",
    ],
)
def test_executor_flags_are_not_treated_as_print_only(fake_tree, command: str) -> None:
    """`find ... -exec kill ...` executes; dropping the segment would be a bypass.

    `find`/`findstr` are deliberately absent from the print-only list: the guard
    must not build its own escape hatch.
    """
    assert detect_self_termination(command) is not None


def test_protected_set_stops_at_host_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """A desktop launch chain must not swallow the whole user session.

    python -> node/host -> explorer.exe: protecting everything under
    explorer.exe would refuse `taskkill /PID <EXCEL.EXE>`, i.e. routine work.
    """
    me = _FakeProc(100, "python.exe", ppid=200)
    host = _FakeProc(200, "OfficeClaw.exe", ppid=300, children=[me])
    desktop = _FakeProc(300, "explorer.exe", ppid=400,
                        children=[host, _FakeProc(900, "EXCEL.EXE", ppid=300)])
    by_pid = {100: me, 200: host, 300: desktop, 900: desktop._children[1]}

    class _BoundaryPsutil:
        @staticmethod
        def Process(pid):
            return by_pid[pid]

        @staticmethod
        def process_iter(attrs=None):
            return [type("P", (), {"info": {"pid": p, "ppid": n.ppid()}})() for p, n in by_pid.items()]

    monkeypatch.setattr(os, "getpid", lambda: 100)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.self_termination_guard.psutil",
        _BoundaryPsutil,
    )
    protected = collect_protected_pids()
    assert 200 in protected          # host process: fatal to kill
    assert 300 not in protected      # explorer.exe: the user's session, not ours
    assert 900 not in protected      # so killing EXCEL.EXE stays possible


def test_single_process_iter_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sibling discovery must not scan the process table once per ancestor."""
    calls = {"n": 0}

    # The ancestor walk needs Process(200) to resolve, otherwise the chain stops
    # immediately and no sibling can ever be discovered.
    nodes = {
        100: _FakeProc(100, "python.exe", ppid=200),
        200: _FakeProc(200, "cmd.exe", ppid=300),
        300: _FakeProc(300, "OfficeClaw.exe", ppid=0),
    }

    class _IterPsutil:
        @staticmethod
        def Process(pid):
            return nodes[pid]

        @staticmethod
        def process_iter(attrs=None):
            calls["n"] += 1
            return [
                type("P", (), {"info": {"pid": 250, "ppid": 200}})(),
                type("P", (), {"info": {"pid": 100, "ppid": 200}})(),
            ]

    monkeypatch.setattr(os, "getpid", lambda: 100)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.self_termination_guard.psutil",
        _IterPsutil,
    )
    protected = collect_protected_pids()
    assert 250 in protected
    # One snapshot for the whole walk, not one full scan per ancestor.
    assert calls["n"] == 1


def test_sibling_protected_when_parent_handle_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gone/unreadable parent handle must not drop the siblings it still has.

    ``psutil.Process(200)`` raising is routine when the wrapper exited or we lack
    permission to inspect it — but the ``ppid()`` relation we already read stays
    authoritative, and a concurrent snapshot can still list that pid's children.
    Bailing out there would silently downgrade the guard exactly when the runtime
    is in flux (the state right after a restart), leaving sibling agents
    unprotected.
    """
    calls = {"n": 0}

    class _BrokenParentPsutil:
        @staticmethod
        def Process(pid):
            if pid == 200:
                raise OSError("parent gone")
            if pid == 100:
                return _FakeProc(100, "python.exe", ppid=200)
            raise KeyError(pid)

        @staticmethod
        def process_iter(attrs=None):
            calls["n"] += 1
            return [
                type("P", (), {"info": {"pid": 250, "ppid": 200}})(),
                type("P", (), {"info": {"pid": 100, "ppid": 200}})(),
            ]

    monkeypatch.setattr(os, "getpid", lambda: 100)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.self_termination_guard.psutil",
        _BrokenParentPsutil,
    )
    protected = collect_protected_pids()
    assert 250 in protected          # sibling survives the broken handle
    assert 200 in protected          # the parent pid itself is still fatal to kill
    assert calls["n"] == 1           # still a single snapshot


def test_refusal_message_explains_instead_of_bare_deny(fake_tree) -> None:
    """A bare denial gets retried; the message must say *why* it is us."""
    message = detect_self_termination("taskkill /PID 100 /T /F")
    assert message is not None
    assert "100" in message
    assert "OfficeAce" in message


@pytest.mark.parametrize(
    ("target_pid", "must_contain", "must_not_contain"),
    [
        (100, "实际是你自己", "祖先"),
        (200, "祖先", "实际是你自己"),
        (250, "同一个宿主运行时", "实际是你自己"),
    ],
)
def test_refusal_message_matches_actual_reason(
    fake_tree, target_pid: int, must_contain: str, must_not_contain: str
) -> None:
    """The identity sentence must be true for the actual target.

    Claiming "that pid is you" about an ancestor is a false statement the model
    can disprove with `tasklist`; it would then distrust the guard and retry in
    another form, which is the opposite of what the teaching message is for.
    """
    message = detect_self_termination(f"taskkill /PID {target_pid} /T /F")
    assert message is not None
    assert must_contain in message
    assert must_not_contain not in message


@pytest.mark.parametrize(
    "command",
    [
        "bash -c \"kill -9 100\"",
        "kill -9 $PPID",
        "kill -9 $$",
        "ps -o pid= | xargs kill -9",
        "kill -9 1111 100",
        "kill -9 1111 2222 100",
        "kill 0",
        "kill -9 -1",
        "kill -- -1234",
        "taskkill /F /FI \"PID eq 100\"",
    ],
)
def test_blocks_indirect_and_multi_target_kill_forms(fake_tree, command: str) -> None:
    """Shell-quoted, variable, piped, multi-target and group kills are all hits."""
    assert detect_self_termination(command) is not None


def test_xargs_refusal_teaches_how_to_proceed(fake_tree) -> None:
    message = detect_self_termination("ps -o pid= | xargs kill -9")
    assert message is not None
    assert "xargs" in message


def test_multi_target_keeps_unrelated_cleanup_possible(fake_tree) -> None:
    """`kill -9 900 500` targets no protected pid, so ordinary cleanup passes."""
    assert detect_self_termination("kill -9 900 500") is None


def test_generic_image_name_kill_is_not_claimed_here() -> None:
    """`python.exe` is shared with unrelated processes; by-name kills are left to
    the host-level guard so ordinary housekeeping is not refused here."""
    assert detect_self_termination("taskkill /F /IM python.exe") is None


def test_empty_command_is_safe() -> None:
    assert detect_self_termination("") is None


def test_collect_never_raises_when_psutil_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.self_termination_guard.psutil",
        None,
    )
    protected = collect_protected_pids()
    assert os.getpid() in protected
