# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The shell prompt and mcp_exec_command must agree on, and correctly start, Git Bash."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from openjiuwen.core.sys_operation import shell_discovery

from jiuwenswarm.agents.harness.common.prompt import shell_environment
from jiuwenswarm.agents.harness.common.tools import command_tools

requires_git_bash = pytest.mark.skipif(
    os.name != "nt" or shell_discovery.available_git_bash() is None, reason="requires Git Bash on Windows",
)


@pytest.fixture
def minimal_path(monkeypatch):
    """A host whose PATH has no Git; MSYSTEM is inherited when tests run in Git Bash."""
    system = str(Path(os.environ["SystemRoot"], "System32"))
    assert shutil.which("git", path=system) is None
    monkeypatch.setenv("PATH", system)
    monkeypatch.delenv("MSYSTEM", raising=False)


@pytest.mark.parametrize(("directory", "variable", "git"), [
    ("Git", "ProgramFiles", None),
    ("Programs/Git", "LocalAppData", None),
    ("CustomTools", None, "cmd/git.exe"),
    ("CustomTools", None, "mingw64/bin/git.exe"),
])
def test_prompt_and_execution_use_the_same_bash(monkeypatch, tmp_path, directory, variable, git):
    for name in ("GIT_BASH", "GIT_BASH_PATH", "ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / directory
    real = root / "usr" / "bin" / "bash.exe"
    for path in (real, root / "bin" / "bash.exe"):
        path.parent.mkdir(parents=True)
        path.touch()
    if variable:
        monkeypatch.setenv(variable, str(tmp_path))
    on_path = {"git": str(root / git)} if git else {}
    monkeypatch.setattr(shell_discovery, "_is_windows", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda name, **_: on_path.get(name))

    prompt = shell_environment._detect_shell_capabilities("win32").git_bash
    execution = command_tools._available_bash(allow_wsl=False)

    assert prompt == execution == str(real)


@requires_git_bash
def test_foreground_bash_finds_git_when_it_is_not_on_path(minimal_path, tmp_path):
    result, shell = command_tools._run_command_sync("git --version && pwd -W", 30, tmp_path, "bash")

    assert shell == "bash"
    assert result.returncode == 0, result.stderr
    # A login shell must still start in the requested directory.
    assert Path(result.stdout.splitlines()[-1]).samefile(tmp_path)


@requires_git_bash
def test_background_bash_finds_git_when_it_is_not_on_path(minimal_path, tmp_path):
    _, shell, error = command_tools._run_command_background(
        "git --version > version.txt", tmp_path, "bash", grace_seconds=30,
    )

    assert (shell, error) == ("bash", None)
    assert (tmp_path / "version.txt").read_text().startswith("git version")


@requires_git_bash
def test_timeout_stops_the_real_shell(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        command_tools._run_command_sync("touch started; sleep 4; touch survived", 2, tmp_path, "bash")

    assert (tmp_path / "started").exists()
    time.sleep(4)
    assert not (tmp_path / "survived").exists()
