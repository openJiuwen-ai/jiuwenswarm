# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from jiuwenswarm.agents.harness.common.tools import command_tools
from jiuwenswarm.agents.harness.common.tools.command_tools import (
    _looks_like_posix,
    _resolve_execution_plan,
    _split_shell_segments,
    _translate_mkdir_p_to_powershell,
    _translate_posix_for_powershell,
    _translate_posix_segment_for_powershell,
    _available_bash,
    _available_powershell,
    _build_subprocess_env,
    _runtime_python_dir,
)


# ── _translate_mkdir_p_to_powershell ────────────────────────────────


class TestTranslateMkdirP:
    @pytest.mark.parametrize(
        "command, expected",
        [
            ("mkdir -p dir", "New-Item -ItemType Directory -Path 'dir' -Force"),
            ("mkdir -p a/b/c", "New-Item -ItemType Directory -Path 'a/b/c' -Force"),
            ("mkdir -p 'path with spaces'", "New-Item -ItemType Directory -Path 'path with spaces' -Force"),
            ("mkdir -p a b c", "New-Item -ItemType Directory -Path 'a' -Force; New-Item -ItemType Directory -Path 'b' -Force; New-Item -ItemType Directory -Path 'c' -Force"),
            ("mkdir --parents dir", "New-Item -ItemType Directory -Path 'dir' -Force"),
            ("mkdir -p dir/subdir", "New-Item -ItemType Directory -Path 'dir/subdir' -Force"),
        ],
    )
    def test_translates_mkdir_p(self, command: str, expected: str) -> None:
        assert _translate_mkdir_p_to_powershell(command) == expected

    @pytest.mark.parametrize(
        "command",
        [
            "mkdir dir",
            "mkdir -p",
            "mkdir -p dir -v",
            "mkdir -p dir -m 755",
            "ls -la",
            "cat file.txt",
            "",
        ],
    )
    def test_returns_none_for_untranslatable(self, command: str) -> None:
        assert _translate_mkdir_p_to_powershell(command) is None

    @pytest.mark.parametrize(
        "command, expected",
        [
            ("mkdir -p 'path with \"quotes\"'", "New-Item -ItemType Directory -Path 'path with \"quotes\"' -Force"),
            ('mkdir -p "$(Start-Process calc)"', "New-Item -ItemType Directory -Path '$(Start-Process calc)' -Force"),
            ('mkdir -p "$env:TEMP"', "New-Item -ItemType Directory -Path '$env:TEMP' -Force"),
            ("mkdir -p \"it's here\"", "New-Item -ItemType Directory -Path 'it''s here' -Force"),
        ],
    )
    def test_injection_vectors_neutralized(self, command: str, expected: str) -> None:
        assert _translate_mkdir_p_to_powershell(command) == expected


# ── _translate_posix_segment_for_powershell ─────────────────────────


class TestTranslatePosixSegment:
    def test_translates_mkdir_p_segment(self) -> None:
        assert _translate_posix_segment_for_powershell("mkdir -p dir") is not None

    def test_returns_none_for_ls(self) -> None:
        assert _translate_posix_segment_for_powershell("ls -la") is None

    def test_returns_none_for_empty(self) -> None:
        assert _translate_posix_segment_for_powershell("") is None

    def test_returns_none_for_mkdir_without_p(self) -> None:
        assert _translate_posix_segment_for_powershell("mkdir dir") is None


# ── _translate_posix_for_powershell ─────────────────────────────────


class TestTranslatePosixForPowershell:
    def test_translates_single_mkdir_p(self) -> None:
        result = _translate_posix_for_powershell("mkdir -p dir")
        assert result == "New-Item -ItemType Directory -Path 'dir' -Force"

    @pytest.mark.parametrize(
        "command",
        [
            "mkdir -p dir && echo done",
            "mkdir -p dir; ls",
            "ls -la",
            "echo hello",
        ],
    )
    def test_returns_none_for_compound_or_untranslatable(self, command: str) -> None:
        assert _translate_posix_for_powershell(command) is None


# ── _looks_like_posix ───────────────────────────────────────────────


class TestLooksLikePosix:
    @pytest.mark.parametrize(
        "command",
        [
            "mkdir -p dir",
            "ls -la",
            "cat file.txt",
            "grep pattern file",
            "find . -name '*.py'",
            "rm -rf dir",
            "touch file.txt",
            "chmod 755 script.sh",
            "ls && cat file.txt",
            "mkdir dir; ls",
        ],
    )
    def test_detects_posix_commands(self, command: str) -> None:
        assert _looks_like_posix(command) is True

    @pytest.mark.parametrize(
        "command",
        [
            "echo hello",
            "python script.py",
            "git status",
            "npm install",
            "dir /s pattern",
            "powershell Get-ChildItem",
        ],
    )
    def test_rejects_non_posix_commands(self, command: str) -> None:
        assert _looks_like_posix(command) is False

    def test_empty_command(self) -> None:
        assert _looks_like_posix("") is False


# ── _resolve_execution_plan on Windows ──────────────────────────────


class TestResolveExecutionPlanWindows:
    @pytest.fixture(autouse=True)
    def _require_windows(self) -> None:
        if os.name != "nt":
            pytest.skip("Windows-only tests")

    @pytest.fixture()
    def _no_bash(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "jiuwenswarm.agents.harness.common.tools.command_tools._available_bash",
            lambda **kw: None,
        )

    @pytest.fixture()
    def _with_bash(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "jiuwenswarm.agents.harness.common.tools.command_tools._available_bash",
            lambda **kw: "C:\\Program Files\\Git\\bin\\bash.exe",
        )

    def test_mkdir_p_translated_to_powershell_when_no_bash(self, _no_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("mkdir -p dir", "auto")
        assert resolved_shell == "powershell"
        assert use_shell is False
        assert "New-Item" in plan[-1]
        assert "-ItemType Directory" in plan[-1]

    def test_mkdir_p_uses_bash_when_available(self, _with_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("mkdir -p dir", "auto")
        assert resolved_shell == "bash"
        assert use_shell is False

    def test_ls_routes_to_powershell_when_no_bash(self, _no_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("ls", "auto")
        assert resolved_shell == "powershell"
        assert use_shell is False

    def test_non_posix_stays_on_cmd(self, _no_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("echo hello", "auto")
        assert resolved_shell == "cmd"
        assert use_shell is True

    def test_compound_posix_routes_to_powershell_raw_when_no_bash(self, _no_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("mkdir -p dir && echo done", "auto")
        assert resolved_shell == "powershell"
        assert use_shell is False

    def test_mkdir_without_p_routes_to_powershell_when_no_bash(self, _no_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("mkdir dir", "auto")
        assert resolved_shell == "powershell"
        assert use_shell is False

    def test_mkdir_p_nested_path_translated(self, _no_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("mkdir -p output/slides", "auto")
        assert resolved_shell == "powershell"
        assert "New-Item" in plan[-1]
        assert "output/slides" in plan[-1]

    def test_mkdir_p_with_spaces_translated(self, _no_bash) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("mkdir -p \"path with spaces\"", "auto")
        assert resolved_shell == "powershell"
        assert "New-Item" in plan[-1]
        assert "path with spaces" in plan[-1]


class TestResolveExecutionPlanNonWindows:
    @pytest.fixture(autouse=True)
    def _require_non_windows(self) -> None:
        if os.name == "nt":
            pytest.skip("Non-Windows-only tests")

    def test_auto_routes_to_bash(self) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("mkdir -p dir", "auto")
        assert resolved_shell in ("bash", "sh")


class TestResolveExecutionPlanNonWindowsSimulated:
    """Cross-platform coverage for the POSIX no-shell fallback (not OS-dependent)."""

    @pytest.fixture(autouse=True)
    def _simulate_posix_without_shell(self, monkeypatch) -> None:
        monkeypatch.setattr(command_tools, "_host_is_windows", lambda: False)
        monkeypatch.setattr(command_tools, "_posix_shell_candidates", lambda name: [])
        monkeypatch.setattr(command_tools.os.path, "exists", lambda path: True)
        monkeypatch.setattr(command_tools.os, "access", lambda path, mode: False)

    def test_auto_direct_argv(self) -> None:
        plan, use_shell, resolved_shell = _resolve_execution_plan("echo ok", "auto")
        assert resolved_shell == "direct"
        assert use_shell is False
        assert plan == ["echo", "ok"]

    @pytest.mark.parametrize(
        "command",
        ["echo ok | grep ok", "echo ok > out.txt", "cd /tmp && ls", "FOO=bar echo ok", "echo $HOME", "cd /tmp"],
    )
    def test_auto_complex_rejected(self, command: str) -> None:
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_execution_plan(command, "auto")
        assert "No executable POSIX shell" in str(exc_info.value)

    def test_explicit_sh_raises(self) -> None:
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_execution_plan("echo ok", "sh")
        assert "No executable POSIX shell" in str(exc_info.value)

    def test_available_unix_shell_raises(self) -> None:
        with pytest.raises(RuntimeError) as exc_info:
            command_tools._available_unix_shell(False)
        assert "No executable POSIX shell" in str(exc_info.value)

    def test_auto_prefers_bash_login_shell_then_sh_then_direct(self, monkeypatch) -> None:
        candidates = {"bash": ["/usr/bin/bash"], "sh": ["/bin/sh"]}
        monkeypatch.setattr(command_tools, "_posix_shell_candidates", lambda name: candidates.get(name, []))
        plans = command_tools._resolve_execution_plans("echo ok", "auto")
        assert plans == (
            (["/usr/bin/bash", "-lc", "echo ok"], False, "bash"),
            (["/bin/sh", "-c", "echo ok"], False, "sh"),
            (["echo", "ok"], False, "direct"),
        )

    def test_auto_keeps_direct_plan_after_shell_candidates(self, monkeypatch) -> None:
        candidates = ["/data/app/bin/sh"]
        monkeypatch.setattr(
            command_tools,
            "_posix_shell_candidates",
            lambda name: candidates if name == "sh" else [],
        )
        plans = command_tools._resolve_execution_plans("echo ok", "auto")
        assert [plan[2] for plan in plans] == ["sh", "direct"]

    def test_explicit_bash_returns_all_candidates(self, monkeypatch) -> None:
        monkeypatch.setattr(
            command_tools,
            "_posix_shell_candidates",
            lambda name: ["/data/app/bin/bash", "/bin/bash"] if name == "bash" else [],
        )
        plans = command_tools._resolve_execution_plans("echo ok", "bash")
        assert plans == (
            (["/data/app/bin/bash", "-lc", "echo ok"], False, "bash"),
            (["/bin/bash", "-lc", "echo ok"], False, "bash"),
        )

    @pytest.mark.asyncio
    async def test_explicit_bash_rotates_on_eacces(self, monkeypatch, tmp_path) -> None:
        calls = []

        class FakeProc:
            pid = 789
            returncode = 0
            stdout = None
            stdin = None
            stderr = None

            def poll(self):
                return 0

            def communicate(self, timeout=None):
                return "ok", ""

        def fake_popen(plan, **kwargs):
            calls.append(plan[0])
            if len(calls) == 1:
                raise PermissionError(errno.EACCES, "denied", plan[0])
            return FakeProc()

        monkeypatch.setattr(
            command_tools,
            "_posix_shell_candidates",
            lambda name: ["/data/app/bin/bash", "/bin/bash"] if name == "bash" else [],
        )
        monkeypatch.setattr(command_tools.subprocess, "Popen", fake_popen)
        result, resolved = command_tools._run_command_sync("echo ok", 5, tmp_path, "bash")
        assert result.returncode == 0
        assert resolved == "bash"
        assert calls == ["/data/app/bin/bash", "/bin/bash"]

    @pytest.mark.asyncio
    async def test_sync_rotates_on_eacces(self, monkeypatch, tmp_path) -> None:
        calls = []

        class FakeProc:
            pid = 123
            returncode = 0
            stdout = None
            stdin = None
            stderr = None

            def poll(self):
                return 0

            def communicate(self, timeout=None):
                return "ok", ""

        def fake_popen(plan, **kwargs):
            calls.append(plan[0])
            if len(calls) == 1:
                raise PermissionError(errno.EACCES, "denied", plan[0])
            return FakeProc()

        monkeypatch.setattr(command_tools, "_resolve_execution_plans", lambda command, shell_type: (
            (["/data/app/bin/sh", "-c", command], False, "sh"),
            (["/bin/bash", "-lc", command], False, "bash"),
        ))
        monkeypatch.setattr(command_tools.subprocess, "Popen", fake_popen)
        result, resolved = command_tools._run_command_sync("echo ok", 5, tmp_path, "auto")
        assert result.returncode == 0
        assert resolved == "bash"
        assert calls == ["/data/app/bin/sh", "/bin/bash"]

    @pytest.mark.asyncio
    async def test_background_rotates_on_eacces(self, monkeypatch, tmp_path) -> None:
        calls = []

        class FakeProc:
            pid = 456

            def wait(self, timeout=None):
                return 0

        def fake_popen(plan, **kwargs):
            calls.append(plan[0])
            if len(calls) == 1:
                raise PermissionError(errno.EACCES, "denied", plan[0])
            return FakeProc()

        monkeypatch.setattr(command_tools, "_resolve_execution_plans", lambda command, shell_type: (
            (["/data/app/bin/sh", "-c", command], False, "sh"),
            (["/bin/bash", "-lc", command], False, "bash"),
        ))
        monkeypatch.setattr(command_tools.subprocess, "Popen", fake_popen)
        pid, resolved, error = command_tools._run_command_background("sleep 1", tmp_path, "auto")
        assert pid == 456
        assert resolved == "bash"
        assert error is None
        assert calls == ["/data/app/bin/sh", "/bin/bash"]


# ── _runtime_python_dir / Windows PATH hardening ────────────────────


class TestRuntimePythonDir:
    def test_custom_install_root_from_executable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """自定义盘安装（D:\\Application\\OfficeAce）由 sys.executable 直接解析。"""
        python_dir = tmp_path / "tools" / "python"
        python_dir.mkdir(parents=True)
        (python_dir / "python.exe").write_bytes(b"")
        monkeypatch.setattr(command_tools.sys, "executable", str(python_dir / "python.exe"))

        assert _runtime_python_dir() == str(python_dir)

    def test_venv_scripts_layout(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        scripts = tmp_path / "venv" / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "python.exe").write_bytes(b"")
        monkeypatch.setattr(command_tools.sys, "executable", str(scripts / "python.exe"))

        assert _runtime_python_dir() == str(scripts)

    def test_skips_directory_without_python_exe(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """冻结入口（同级没有 python.exe）不得向 PATH 注入无效目录。"""
        exe_dir = tmp_path / "OfficeAce"
        exe_dir.mkdir()
        monkeypatch.setattr(command_tools.sys, "executable", str(exe_dir / "OfficeAce.exe"))

        assert _runtime_python_dir() is None

    def test_returns_none_for_empty_executable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(command_tools.sys, "executable", "")

        assert _runtime_python_dir() is None


class TestWindowsPathHardeningNonWindows:
    def test_returns_filtered_env_on_non_windows(self) -> None:
        if os.name == "nt":
            pytest.skip("Non-Windows-only")
        # POSIX 不再 return None（继承父环境 = 全量泄露），改为显式传过滤后的 env。
        merged = _build_subprocess_env(None)
        assert merged is not None
        assert "MODEL_NAME" not in merged


class TestBuildSubprocessEnvTrackBFilter:
    """bash/exec 子进程出口：驻留的 Track B 业务键一律剔除（printenv 泄露兜底）。"""

    def test_filters_resident_track_b_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MODEL_NAME", "your-model-name")
        monkeypatch.setenv("FREE_SEARCH_DDG_ENABLED", "false")
        monkeypatch.setenv("EMAIL_TOKEN", "tok")
        merged = _build_subprocess_env(None)
        assert "MODEL_NAME" not in merged
        assert "FREE_SEARCH_DDG_ENABLED" not in merged
        assert "EMAIL_TOKEN" not in merged

    def test_keeps_track_a_and_non_blacklisted_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PATH", os.environ.get("PATH", "/usr/bin"))
        monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://hub.example.com")
        merged = _build_subprocess_env(None)
        assert "PATH" in merged
        assert merged["TEAM_SKILLS_HUB_BASE_URL"] == "https://hub.example.com"

    def test_extra_env_explicit_pass_is_kept(self) -> None:
        # extra_env 是工具调用显式传入（skill 凭证注入）的合法出口，不在此过滤。
        merged = _build_subprocess_env({"BOCHA_API_KEY": "sk-skill"})
        assert merged["BOCHA_API_KEY"] == "sk-skill"

    def test_extra_env_wins_over_filtered_ambient(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MODEL_NAME", "ambient")
        merged = _build_subprocess_env({"MODEL_NAME": "explicit"})
        assert merged["MODEL_NAME"] == "explicit"

    def test_product_legacy_alias_filtered(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("JIUWENCLAW_DISABLED_SKILLS", "search_skill")
        merged = _build_subprocess_env(None)
        assert "JIUWENCLAW_DISABLED_SKILLS" not in merged


def test_mcp_exec_command_default_output_limit_is_bounded() -> None:
    """mcp_exec_command 的默认 max_output_chars 不能是 0（无界）。

    不变量：0 是唯一显式无界值；非法/负值必须回落到有界默认值。默认对齐
    stock BashTool 的 20000；0 会让失败命令的 stderr 全文进入 tool_result。
    """
    import inspect

    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        mcp_exec_command,
    )

    default = inspect.signature(mcp_exec_command._raw_func).parameters[
        "max_output_chars"
    ].default
    assert default == 20_000


def test_resolve_max_output_chars_never_falls_back_to_unbounded() -> None:
    """非法/负值回落到有界默认值；只有显式整数 0 才是无界。"""
    from jiuwenswarm.agents.harness.common.tools.command_tools import (
        _DEFAULT_MAX_OUTPUT_CHARS,
        _resolve_max_output_chars,
    )

    assert _resolve_max_output_chars(None) == _DEFAULT_MAX_OUTPUT_CHARS
    assert _resolve_max_output_chars("") == _DEFAULT_MAX_OUTPUT_CHARS
    assert _resolve_max_output_chars("abc") == _DEFAULT_MAX_OUTPUT_CHARS
    assert _resolve_max_output_chars(-1) == _DEFAULT_MAX_OUTPUT_CHARS
    assert _resolve_max_output_chars(0) == 0
    assert _resolve_max_output_chars(5000) == 5000
