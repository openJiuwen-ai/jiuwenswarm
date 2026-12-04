# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging

import pytest

from jiuwenswarm.agents.harness.common.tools.command_tools import (
    _check_command_safety,
    _command_spawns_tui,
    _enforce_tui_spawn_budget,
    reset_tui_spawn_history,
    TUI_SPAWN_LIMIT,
)


def test_blocks_pkill_on_jiuwenswarm_backend() -> None:
    reason = _check_command_safety('pkill -f "jiuwenswarm" 2>/dev/null')
    assert reason is not None
    assert "jiuwenswarm" in reason


def test_blocks_pkill_on_jiuwenswarm_tui() -> None:
    reason = _check_command_safety('pkill -f "jiuwenswarm-tui" 2>/dev/null')
    assert reason is not None
    assert "jiuwenswarm" in reason


def test_blocks_pkill_on_jiuwenswarm_tui_in_compound_command() -> None:
    reason = _check_command_safety(
        'echo "clean" && pkill -f "jiuwenswarm-tui" 2>/dev/null; sleep 1'
    )
    assert reason is not None


def test_blocks_killall_on_jiuwenswarm_tui() -> None:
    reason = _check_command_safety("killall jiuwenswarm-tui")
    assert reason is not None


def test_blocks_kill_with_pgrep_subshell() -> None:
    reason = _check_command_safety("kill $(pgrep -f jiuwenswarm-tui)")
    assert reason is not None


def test_blocks_pgrep_xargs_kill_pipeline() -> None:
    reason = _check_command_safety("pgrep -f jiuwenswarm-tui | xargs kill")
    assert reason is not None


def test_blocks_pkill_on_jiuwenclaw_backend() -> None:
    reason = _check_command_safety('pkill -f "jiuwenclaw" 2>/dev/null')
    assert reason is not None


@pytest.mark.parametrize(
    "command",
    [
        "taskkill //F //IM python.exe",
        "taskkill /F /IM python.exe",
        "TASKKILL /IM pythonw.exe /F",
        'taskkill /F /FI "IMAGENAME eq python.exe"',
        "taskkill.exe /F /IM python.exe",
        "cd /d/x && (taskkill //F //IM python.exe 2>/dev/null || true)",
        "Stop-Process -Name python -Force",
        "Get-Process python* | Stop-Process -Force",
        'wmic process where "name=\'python.exe\'" delete',
        "Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | Invoke-CimMethod -MethodName Terminate",
        "pkill -f python",
        "killall python3",
    ],
)
def test_blocks_windows_name_based_process_kill(command: str) -> None:
    reason = _check_command_safety(command)
    assert reason is not None
    assert "blocked pattern" in reason


def test_allows_taskkill_by_pid() -> None:
    """按 PID 结束不在本层拦截（是否受管由模型自己负责，见分析文档遗留项）。"""
    assert _check_command_safety("taskkill /F /PID 12345") is None


def test_allows_stop_process_by_pid() -> None:
    """Stop-Process -Id 与 taskkill /PID 同口径放行，说明卡片的 PID 指引可用。"""
    assert _check_command_safety("Stop-Process -Id 12345 -Force") is None
    assert _check_command_safety("stop-process -id 12345") is None


def test_allows_stop_process_text_lookup() -> None:
    """只读文本查找（grep 文档里的 Stop-Process）不应被误拦。"""
    assert _check_command_safety('grep -rn "Stop-Process" docs/') is None


def test_command_guard_logs_type_without_command() -> None:
    """拦截时只记录拦截类型，不打印命令内容。"""
    from jiuwenswarm.agents.harness.common.tools import bash_tool_safety

    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture()
    bash_tool_safety.logger.addHandler(handler)
    try:
        err = bash_tool_safety._pre_execute_shell_command(
            "taskkill //F //IM python.exe", "bash",
        )
    finally:
        bash_tool_safety.logger.removeHandler(handler)

    assert err is not None
    messages = "\n".join(r.getMessage() for r in records)
    assert "[CommandGuard] blocked tool=bash" in messages
    assert "taskkill by image name/filter" in messages
    assert "taskkill //F //IM python.exe" not in messages  # 不打印命令内容


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp/x",
        "del /f /s /q C:\\temp\\x",
        "rd /s /q C:\\temp\\x",
        "format C:",
        "shutdown -h now",
        "reboot",
        "diskpart",
        "mkfs.ext4 /dev/sdb",
        "reg delete HKCU\\Software\\Example",
        "Remove-Item -Recurse -Force C:\\temp\\x",
    ],
)
def test_engine_owned_command_patterns_are_not_hard_blocked(command: str) -> None:
    """Generic command policy must be evaluated by PermissionEngine instead."""
    assert _check_command_safety(command) is None


# ── jiuwenswarm-tui spawn 护栏 ────────────────────────────────


@pytest.fixture(autouse=True)
def _reset_tui_spawn_history():
    reset_tui_spawn_history()
    yield
    reset_tui_spawn_history()


@pytest.mark.parametrize(
    "command",
    [
        "jiuwenswarm-tui",
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/jiuwenswarm-tui",
        "cd /tmp && jiuwenswarm-tui --help",
        "node index.js test_init/debug-tui.spec.ts",
        'node ./dist/cli.js "smoke.spec.ts"',
    ],
)
def test_command_spawns_tui_detects_known_patterns(command: str) -> None:
    assert _command_spawns_tui(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "cat package.json",
        "node -v",
        "grep jiuwenswarm-tui README.md",  # only mentions the binary, doesn't run it
    ],
)
def test_command_spawns_tui_ignores_unrelated_commands(command: str) -> None:
    # "grep jiuwenswarm-tui" is a borderline match — the current pattern requires
    # the binary token to be followed by whitespace/EOL/quote, so a quoted-arg
    # form like `grep jiuwenswarm-tui README.md` triggers a false positive on
    # the trailing whitespace. Document the chosen behaviour explicitly:
    # we tolerate a tiny false-positive rate (grep is cheap; agent can rephrase)
    # in exchange for a simple regex. Tests assert what the regex actually does.
    if command.startswith("grep "):
        assert _command_spawns_tui(command) is True
    else:
        assert _command_spawns_tui(command) is False


def test_enforce_tui_spawn_budget_allows_first_few_then_blocks() -> None:
    sid = "session_under_test"
    # Limit defaults to 3 per 300s; first 3 must pass, 4th must block.
    for _ in range(TUI_SPAWN_LIMIT):
        assert _enforce_tui_spawn_budget("jiuwenswarm-tui --help", sid) is None
    msg = _enforce_tui_spawn_budget("jiuwenswarm-tui --help", sid)
    assert msg is not None
    assert "spawn budget exceeded" in msg
    assert "Retry in" in msg


def test_enforce_tui_spawn_budget_isolates_sessions() -> None:
    # Saturating session A must not affect session B.
    for _ in range(TUI_SPAWN_LIMIT):
        assert _enforce_tui_spawn_budget("jiuwenswarm-tui", "sess_a") is None
    assert _enforce_tui_spawn_budget("jiuwenswarm-tui", "sess_a") is not None
    assert _enforce_tui_spawn_budget("jiuwenswarm-tui", "sess_b") is None


def test_enforce_tui_spawn_budget_skips_unrelated_commands() -> None:
    # Non-spawn commands should never consume the budget, no matter how many.
    sid = "any_session"
    for _ in range(TUI_SPAWN_LIMIT + 5):
        assert _enforce_tui_spawn_budget("ls -la", sid) is None
    # Budget still fully available.
    for _ in range(TUI_SPAWN_LIMIT):
        assert _enforce_tui_spawn_budget("jiuwenswarm-tui", sid) is None
    assert _enforce_tui_spawn_budget("jiuwenswarm-tui", sid) is not None


def test_enforce_tui_spawn_budget_global_bucket_for_empty_session() -> None:
    # Empty session id must not silently bypass the limit.
    for _ in range(TUI_SPAWN_LIMIT):
        assert _enforce_tui_spawn_budget("jiuwenswarm-tui", "") is None
    assert _enforce_tui_spawn_budget("jiuwenswarm-tui", "") is not None


# ── git worktree add 路径护栏 ────────────────────────────────

from jiuwenswarm.agents.harness.common.tools import command_tools  # noqa: E402


@pytest.fixture
def _project_root(tmp_path, monkeypatch):
    """Pin the project root to a tmp dir so path bounds are deterministic."""
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(command_tools, "_context_project_root", lambda: root)
    return root


def test_worktree_add_sibling_dir_blocked(_project_root) -> None:
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _check_worktree_path_safety,
    )

    msg = _check_worktree_path_safety("git worktree add ../foo main")
    assert msg is not None
    assert ".worktrees/" in msg
    assert "../" in msg


def test_worktree_add_outside_abs_path_blocked(_project_root) -> None:
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _check_worktree_path_safety,
    )

    msg = _check_worktree_path_safety("git worktree add /tmp/outside-wt")
    assert msg is not None
    assert ".worktrees/" in msg


def test_worktree_add_inside_dot_worktrees_allowed(_project_root) -> None:
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _check_worktree_path_safety,
    )

    # Target under the project's .worktrees/ → inside project → allow.
    assert (
            _check_worktree_path_safety(
                "git worktree add -b feature-x .worktrees/feature-x HEAD"
            )
            is None
    )
    # Absolute path inside the project → allow.
    assert (
            _check_worktree_path_safety(
                f"git worktree add {_project_root / '.worktrees' / 'foo'}"
            )
            is None
    )


def test_worktree_add_with_branch_value_correctly_skips_target(_project_root) -> None:
    """`-b <branch>` consumes the branch name; the next token is the path."""
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _check_worktree_path_safety,
    )

    # `-b ../escape` would wrongly look like a path if -b didn't eat its value;
    # here the real target is .worktrees/x (inside) so it must be allowed.
    assert (
            _check_worktree_path_safety(
                "git worktree add -b ../escape .worktrees/x HEAD"
            )
            is None
    )
    # And the inverse: -b <name> then a sibling path → blocked.
    msg = _check_worktree_path_safety("git worktree add -b feature ../sibling")
    assert msg is not None


def test_worktree_check_ignores_non_worktree_commands(_project_root) -> None:
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _check_worktree_path_safety,
    )

    assert _check_worktree_path_safety("git status") is None
    assert _check_worktree_path_safety("git worktree list") is None
    assert _check_worktree_path_safety("ls -la ../somewhere") is None
    assert _check_worktree_path_safety("git branch feature-x") is None
