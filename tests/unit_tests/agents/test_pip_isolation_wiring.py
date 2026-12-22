# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Wiring tests for P0-1 pip isolation across shell execution paths."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from jiuwenswarm.agents.harness.common.tools import bash_tool_safety
from jiuwenswarm.agents.harness.common.tools import command_tools as ct
from jiuwenswarm.server.runtime import pip_env


def _venv_paths(venv: Path):
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    runtime_py = scripts / ("python.exe" if os.name == "nt" else "python")
    if os.name == "nt":
        site = venv / "Lib" / "site-packages"
    else:
        py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
        site = venv / "lib" / py_ver / "site-packages"
    return scripts, runtime_py, site


@pytest.fixture
def fake_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    venv = tmp_path / "isolation_venv"
    scripts, runtime_py, site = _venv_paths(venv)
    scripts.mkdir(parents=True)
    site.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        "home = /fake\ninclude-system-site-packages = false\n", encoding="utf-8"
    )
    # Benign-command readiness (pyvenv.cfg + interpreter) requires the
    # launcher file; without it every rewrite would keep original commands.
    runtime_py.write_bytes(b"")
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    monkeypatch.setattr(pip_env, "ensure_runtime_venv", lambda: venv)
    return venv, runtime_py, site


def _quoted(runtime_py: Path) -> str:
    return pip_env._quote_for_shell(runtime_py)


# ── command_tools: env / input isolation helpers ────────────────────


def test_apply_pip_isolation_env_adds_guard(fake_venv) -> None:
    venv, _runtime_py, site = fake_venv
    env = ct._apply_pip_isolation_env({"PATH": "/usr/bin"})
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PIP_REQUIRE_VIRTUALENV"] == "1"
    assert env["PATH"].startswith(str(_venv_paths(venv)[0]))
    assert env["PYTHONPATH"].startswith(str(site.resolve()))


def test_apply_pip_isolation_env_falls_back_to_requirement_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pip_env, "runtime_subprocess_env", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("boom"))
    )
    env = ct._apply_pip_isolation_env({"A": "1", "pip_require_virtualenv": "0"})
    assert env["A"] == "1"
    assert env["pip_require_virtualenv"] == "1"
    assert "PIP_REQUIRE_VIRTUALENV" not in env


@pytest.mark.parametrize(
    "command, expected",
    [
        ("python -m pip install requests", True),
        ("pip install requests", True),
        ("uv pip sync req.txt", True),
        ("python script.py", False),
        ("echo python -m pip install foo", False),
        ("ls -la", False),
    ],
)
def test_fallback_command_mutates_pip(command: str, expected: bool) -> None:
    assert ct._fallback_command_mutates_pip(command) is expected


def test_fallback_pattern_is_shared_single_source() -> None:
    from jiuwenswarm.common.pip_isolation_patterns import FALLBACK_PIP_MUTATION_RE

    assert ct._FALLBACK_PIP_MUTATION_RE is FALLBACK_PIP_MUTATION_RE
    assert pip_env._FALLBACK_PIP_MUTATION_RE is FALLBACK_PIP_MUTATION_RE


def test_command_invokes_runtime_fallback_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pip_env,
        "command_invokes_runtime",
        lambda _command: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert ct._command_invokes_runtime("python script.py") is False


@pytest.mark.parametrize(
    "command",
    [
        "cmd /c python -m pip install windows-mcp",
        'bash -c "python -m pip install requests"',
        'powershell -Command "python -m pip install requests"',
        "env FOO=1 pip install requests",
        "sudo pip install requests",
        "pip --timeout 60 install requests",
        "set -e\npip install windows-mcp",
        "cd /tmp\r\npip install requests",
        "python3.exe -m pip install requests",
        "pip3.exe install requests",
    ],
)
def test_fallback_command_mutates_pip_wrapped_and_global(command: str) -> None:
    assert ct._fallback_command_mutates_pip(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "cmd /c echo hi",
        'bash -c "echo hi"',
        "pip --timeout 60 list",
        "echo hi\npip list",
    ],
)
def test_fallback_command_ignores_benign_commands(command: str) -> None:
    assert ct._fallback_command_mutates_pip(command) is False


def test_prepare_isolated_shell_command_rewrites_and_fails_closed(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    _venv, runtime_py, _site = fake_venv
    rewritten = ct._prepare_isolated_shell_command("python -m pip install requests")
    assert rewritten.startswith(_quoted(runtime_py))

    def _raise_value(_command: str, **_k):
        raise ValueError("internal failure")

    monkeypatch.setattr(pip_env, "ensure_isolated_shell_command", _raise_value)
    assert ct._prepare_isolated_shell_command("ls -la") == "ls -la"
    with pytest.raises(RuntimeError, match="pip isolation failed"):
        ct._prepare_isolated_shell_command("python -m pip install requests")


def test_isolation_shell_hint_variants() -> None:
    assert ct._isolation_shell_hint("python -m pip install x", "powershell") == "powershell"
    assert ct._isolation_shell_hint("python -m pip install x", "bash") == "bash"
    assert ct._isolation_shell_hint("python -m pip install x", "cmd") == "cmd"
    if os.name != "nt":
        assert ct._isolation_shell_hint("python -m pip install x", "auto") is None
    else:
        assert (
            ct._isolation_shell_hint("$env:FOO = '1'; Write-Host hi", "auto")
            == "powershell"
        )
        assert ct._isolation_shell_hint("echo hi", "auto") is None


def test_apply_pip_isolation_to_inputs_injects_env_and_rewrites(fake_venv) -> None:
    venv, runtime_py, _site = fake_venv
    inputs = {"command": "python -m pip install requests"}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs is not inputs
    assert "environment" not in inputs
    assert new_inputs["command"].startswith(_quoted(runtime_py))
    assert new_inputs["environment"]["VIRTUAL_ENV"] == str(venv)
    assert new_inputs["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"


def test_apply_pip_isolation_to_inputs_preserves_explicit_environment(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    sentinel_env = {"PATH": "/sentinel/bin", "CUSTOM": "1"}
    inputs = {"command": "python -m pip install requests", "environment": sentinel_env}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(
        inputs, inject_env_for_explicit=False
    )
    assert err is None
    assert new_inputs["environment"] is sentinel_env
    assert new_inputs["environment"]["PATH"] == "/sentinel/bin"
    assert new_inputs["command"].startswith(_quoted(runtime_py))


def test_apply_pip_isolation_to_inputs_merges_explicit_env_alias(fake_venv) -> None:
    venv, runtime_py, _site = fake_venv
    inputs = {"command": "python -m pip install requests", "env": {"CUSTOM": "1"}}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(
        inputs, inject_env_for_explicit=True
    )
    assert err is None
    assert "environment" not in new_inputs
    assert new_inputs["env"]["CUSTOM"] == "1"
    assert new_inputs["env"]["VIRTUAL_ENV"] == str(venv)
    assert new_inputs["env"]["PIP_REQUIRE_VIRTUALENV"] == "1"
    assert new_inputs["command"].startswith(_quoted(runtime_py))


def test_apply_pip_isolation_to_inputs_powershell_without_env_support(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    inputs = {"command": "python -m pip install requests"}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(
        inputs, shell="powershell", include_env=False
    )
    assert err is None
    assert "environment" not in new_inputs
    command = new_inputs["command"]
    assert pip_env._PS_GUARD_MARKER in command
    assert f"& {_quoted(runtime_py)} -m pip install requests" in command


def test_apply_pip_isolation_to_inputs_fails_closed(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pip_env,
        "ensure_isolated_shell_command",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("venv failed")),
    )
    inputs = {"command": "python -m pip install requests"}
    returned, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert returned is inputs
    assert err is not None
    assert err.startswith("[ERROR]:")
    assert "venv failed" in err


# ── command_tools: sync / background spawn paths ────────────────────


class _FakePopen:
    pid = 4242
    returncode = 0
    stdout = None
    stdin = None
    stderr = None

    def __init__(self, captured: dict):
        self._captured = captured

    def poll(self):
        return 0

    def communicate(self, timeout=None):
        return "out", "err"

    def wait(self, timeout=None):
        return 0


def _patch_spawn(monkeypatch: pytest.MonkeyPatch):
    calls: list[dict] = []

    def _fake_resolve(command: str, shell_type: str):
        calls.append({"resolve_command": command, "shell_type": shell_type})
        resolved = "bash" if os.name == "nt" else "sh"
        return command, True, resolved

    def _fake_popen(plan, **kwargs):
        calls.append({"plan": plan, "kwargs": kwargs})
        return _FakePopen({})

    monkeypatch.setattr(ct, "_resolve_execution_plan", _fake_resolve)
    monkeypatch.setattr(
        ct,
        "_resolve_execution_plans",
        lambda command, shell_type: (_fake_resolve(command, shell_type),),
    )
    monkeypatch.setattr(ct.subprocess, "Popen", _fake_popen)
    return calls


def test_run_command_sync_rewrites_pip_and_sets_env(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, runtime_py, _site = fake_venv
    calls = _patch_spawn(monkeypatch)
    result, resolved_shell = ct._run_command_sync(
        "python -m pip install requests", 5, tmp_path, "auto"
    )
    assert result.returncode == 0
    assert result.stdout == "out"
    assert resolved_shell in {"bash", "sh"}
    resolve_call = next(c for c in calls if "resolve_command" in c)
    assert resolve_call["resolve_command"].startswith(_quoted(runtime_py))
    popen_call = next(c for c in calls if "plan" in c)
    assert popen_call["plan"].startswith(_quoted(runtime_py))
    env = popen_call["kwargs"]["env"]
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PIP_REQUIRE_VIRTUALENV"] == "1"


def test_run_command_background_rewrites_pip_and_sets_env(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, runtime_py, _site = fake_venv
    calls = _patch_spawn(monkeypatch)
    pid, resolved_shell, err = ct._run_command_background(
        "pip install requests", tmp_path, "auto"
    )
    assert pid == 4242
    assert err is None
    assert resolved_shell in {"bash", "sh"}
    popen_call = next(c for c in calls if "plan" in c)
    assert popen_call["plan"].startswith(_quoted(runtime_py))
    env = popen_call["kwargs"]["env"]
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PIP_REQUIRE_VIRTUALENV"] == "1"


def test_run_command_sync_fails_closed_before_popen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(tmp_path / "missing_venv"))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    monkeypatch.setattr(
        pip_env, "ensure_runtime_venv", lambda: (_ for _ in ()).throw(RuntimeError("no venv"))
    )
    popen_calls: list = []
    monkeypatch.setattr(ct.subprocess, "Popen", lambda *a, **k: popen_calls.append((a, k)))
    with pytest.raises(RuntimeError, match="pip isolation failed"):
        ct._run_command_sync("python -m pip install requests", 5, tmp_path, "auto")
    assert popen_calls == []


def test_run_command_sync_non_pip_runs_when_venv_creation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(tmp_path / "missing_venv"))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    monkeypatch.setattr(
        pip_env, "ensure_runtime_venv", lambda: (_ for _ in ()).throw(RuntimeError("no venv"))
    )
    calls = _patch_spawn(monkeypatch)
    _result, _shell = ct._run_command_sync("echo hi", 5, tmp_path, "auto")
    popen_call = next(c for c in calls if "plan" in c)
    assert popen_call["plan"] == "echo hi"
    # Benign commands must not be env-guarded or redirected.
    assert "PIP_REQUIRE_VIRTUALENV" not in popen_call["kwargs"]["env"]
    assert "VIRTUAL_ENV" not in popen_call["kwargs"]["env"] or (
        popen_call["kwargs"]["env"]["VIRTUAL_ENV"] == os.environ.get("VIRTUAL_ENV")
    )


# ── FlashBashTool wiring ────────────────────────────────────────────


def _flash_tool():
    from jiuwenswarm.agents.harness.flash.tools.flash_bash_tool import FlashBashTool

    return FlashBashTool(MagicMock(), language="en", agent_id="test")


@pytest.mark.skipif(os.name != "nt", reason="Windows hardening path")
def test_flash_bash_hardened_inputs_rewrites_pip_command(fake_venv) -> None:
    venv, runtime_py, _site = fake_venv
    tool = _flash_tool()
    inputs = {"command": "python -m pip install requests"}
    out = tool._hardened_inputs(inputs)
    assert out["command"].startswith(_quoted(runtime_py))
    assert out["environment"]["VIRTUAL_ENV"] == str(venv)
    assert out["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"
    assert inputs["command"] == "python -m pip install requests"
    assert "environment" not in inputs


@pytest.mark.skipif(os.name != "nt", reason="Windows hardening path")
def test_flash_bash_hardened_inputs_keeps_explicit_env_but_rewrites(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    tool = _flash_tool()
    sentinel = {"PATH": "/sentinel/bin", "CUSTOM": "1"}
    out = tool._hardened_inputs(
        {"command": "python -m pip install requests", "environment": sentinel}
    )
    assert out["environment"]["PATH"] == "/sentinel/bin"
    assert out["environment"]["CUSTOM"] == "1"
    assert out["command"].startswith(_quoted(runtime_py))


@pytest.mark.skipif(os.name != "nt", reason="Windows hardening path")
@pytest.mark.asyncio
async def test_flash_bash_invoke_and_stream_fail_closed(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput
    from openjiuwen.harness.tools.shell.bash._tool import BashTool

    monkeypatch.setattr(
        pip_env,
        "ensure_isolated_shell_command",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("venv broken")),
    )
    invoked = []

    async def _fake_invoke(self, inputs, **kwargs):
        invoked.append(inputs)
        return ToolOutput(success=True, data={"content": "ran"})

    async def _fake_stream(self, inputs, **kwargs):
        invoked.append(inputs)
        yield ToolOutput(success=True, data={"content": "ran"})

    monkeypatch.setattr(BashTool, "invoke", _fake_invoke)
    monkeypatch.setattr(BashTool, "stream", _fake_stream)
    tool = _flash_tool()
    inputs = {"command": "python -m pip install requests"}

    result = await tool.invoke(inputs)
    assert result.success is False
    assert "venv broken" in (result.error or "")

    chunks = [chunk async for chunk in tool.stream(inputs)]
    assert len(chunks) == 1
    assert chunks[0].success is False
    assert "venv broken" in (chunks[0].error or "")
    assert invoked == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX-only path")
def test_flash_bash_posix_rewrites_python_and_pip(fake_venv) -> None:
    venv, runtime_py, _site = fake_venv
    tool = _flash_tool()
    benign = {"command": "python gen.py"}
    out_benign = tool._hardened_inputs(benign)
    assert out_benign is not benign
    assert out_benign["command"].startswith(_quoted(runtime_py))
    assert out_benign["environment"]["VIRTUAL_ENV"] == str(venv)
    echo_inputs = {"command": "echo ok"}
    assert tool._hardened_inputs(echo_inputs) is echo_inputs
    out = tool._hardened_inputs({"command": "python -m pip install requests"})
    assert out["command"].startswith(_quoted(runtime_py))
    assert out["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"


# ── bash_tool_safety hook wiring ────────────────────────────────────


class _DummyTool:
    def _parse_inputs(self, inputs):
        return SimpleNamespace(command=inputs.get("command", ""))


@pytest.mark.asyncio
async def test_bash_safety_wrap_invoke_rewrites_and_injects_env(fake_venv) -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    venv, runtime_py, _site = fake_venv
    captured: list[dict] = []

    async def _original(self, inputs, **kwargs):
        captured.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_invoke(_original, shell=None, include_env=True)
    result = await wrapped(_DummyTool(), {"command": "python -m pip install requests"})
    assert result.success is True
    assert captured[0]["command"].startswith(_quoted(runtime_py))
    assert captured[0]["environment"]["VIRTUAL_ENV"] == str(venv)
    assert captured[0]["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"


@pytest.mark.asyncio
async def test_bash_safety_wrap_invoke_powershell_without_env(fake_venv) -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    _venv, runtime_py, _site = fake_venv
    captured: list[dict] = []

    async def _original(self, inputs, **kwargs):
        captured.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_invoke(
        _original, shell="powershell", include_env=False
    )
    await wrapped(_DummyTool(), {"command": "python -m pip install requests"})
    command = captured[0]["command"]
    assert pip_env._PS_GUARD_MARKER in command
    assert f"& {_quoted(runtime_py)} -m pip install requests" in command
    assert "environment" not in captured[0]


@pytest.mark.asyncio
async def test_bash_safety_wrap_invoke_fails_closed(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    monkeypatch.setattr(
        pip_env,
        "ensure_isolated_shell_command",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("venv broken")),
    )
    called: list[dict] = []

    async def _original(self, inputs, **kwargs):
        called.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_invoke(_original, shell=None, include_env=True)
    result = await wrapped(_DummyTool(), {"command": "pip install requests"})
    assert result.success is False
    assert "venv broken" in (result.error or "")
    assert called == []


@pytest.mark.asyncio
async def test_bash_safety_wrap_stream_fails_closed_and_blocks(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    monkeypatch.setattr(
        pip_env,
        "ensure_isolated_shell_command",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("venv broken")),
    )
    called: list[dict] = []

    async def _original(self, inputs, **kwargs):
        called.append(inputs)
        yield ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_stream(_original, shell=None, include_env=True)
    chunks = [c async for c in wrapped(_DummyTool(), {"command": "pip install requests"})]
    assert len(chunks) == 1
    assert chunks[0].success is False
    assert "venv broken" in (chunks[0].error or "")
    assert called == []

    monkeypatch.setattr(
        bash_tool_safety, "_pre_execute_shell_command", lambda _cmd: "[ERROR]: blocked"
    )
    chunks = [c async for c in wrapped(_DummyTool(), {"command": "echo hi"})]
    assert len(chunks) == 1
    assert chunks[0].success is False
    assert "blocked" in (chunks[0].error or "")
    assert called == []


def test_bash_safety_wrap_stream_success_transforms_inputs(fake_venv) -> None:
    import asyncio

    from openjiuwen.harness.tools.base_tool import ToolOutput

    venv, runtime_py, _site = fake_venv
    captured: list[dict] = []

    async def _original(self, inputs, **kwargs):
        captured.append(inputs)
        yield ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_stream(_original, shell=None, include_env=True)

    async def _run():
        return [c async for c in wrapped(_DummyTool(), {"command": "pip install x"})]

    chunks = asyncio.run(_run())
    assert chunks and chunks[0].success is True
    assert captured[0]["command"].startswith(_quoted(runtime_py))
    assert captured[0]["environment"]["VIRTUAL_ENV"] == str(venv)


def test_install_shell_tool_safety_hooks_passes_isolation_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        bash_tool_safety,
        "_patch_tool_class",
        lambda cls, **kwargs: recorded.append((cls.__name__, kwargs)),
    )
    monkeypatch.setattr(bash_tool_safety, "_stamp_exempt_tool_card", lambda _cls: None)
    try:
        bash_tool_safety.install_shell_tool_safety_hooks()
    finally:
        bash_tool_safety.reset_installed_flag()
    assert ("BashTool", {"shell": None, "include_env": True}) in recorded
    # PowerShellTool import is optional on non-Windows with older agent-core.
    if any(name == "PowerShellTool" for name, _ in recorded):
        assert ("PowerShellTool", {"shell": "powershell", "include_env": False}) in recorded


def test_bash_safety_wrap_invoke_pre_execute_block_wins(fake_venv, monkeypatch) -> None:
    import asyncio

    from openjiuwen.harness.tools.base_tool import ToolOutput

    monkeypatch.setattr(
        bash_tool_safety, "_pre_execute_shell_command", lambda _cmd: "[ERROR]: blocked"
    )
    called: list[dict] = []

    async def _original(self, inputs, **kwargs):
        called.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_invoke(_original, shell=None, include_env=True)
    result = asyncio.run(wrapped(_DummyTool(), {"command": "echo hi"}))
    assert result.success is False
    assert "blocked" in (result.error or "")
    assert called == []


def test_is_sandbox_tool_detects_only_sandbox_mode() -> None:
    from openjiuwen.core.sys_operation import OperationMode

    assert bash_tool_safety._is_sandbox_tool(None) is False
    assert bash_tool_safety._is_sandbox_tool(SimpleNamespace()) is False
    sandbox = SimpleNamespace(_operation=SimpleNamespace(mode=OperationMode.SANDBOX))
    local = SimpleNamespace(_operation=SimpleNamespace(mode=OperationMode.LOCAL))
    assert bash_tool_safety._is_sandbox_tool(sandbox) is True
    assert bash_tool_safety._is_sandbox_tool(local) is False


@pytest.mark.asyncio
async def test_bash_safety_skips_sandbox_invoke_and_stream(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjiuwen.core.sys_operation import OperationMode
    from openjiuwen.harness.tools.base_tool import ToolOutput

    isolation_calls: list[int] = []
    monkeypatch.setattr(
        ct,
        "_apply_pip_isolation_to_inputs",
        lambda *a, **k: isolation_calls.append(1) or ({}, None),
    )
    captured: list[dict] = []

    async def _invoke_original(self, inputs, **kwargs):
        captured.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    async def _stream_original(self, inputs, **kwargs):
        captured.append(inputs)
        yield ToolOutput(success=True, data={"content": "ok"})

    tool = _DummyTool()
    tool._operation = SimpleNamespace(mode=OperationMode.SANDBOX)
    inputs = {"command": "python -m pip install requests"}

    invoke_wrapped = bash_tool_safety._wrap_invoke(
        _invoke_original, shell=None, include_env=True
    )
    result = await invoke_wrapped(tool, inputs)
    assert result.success is True
    assert captured[0] is inputs
    assert "environment" not in captured[0]

    stream_wrapped = bash_tool_safety._wrap_stream(
        _stream_original, shell=None, include_env=True
    )
    chunks = [c async for c in stream_wrapped(tool, inputs)]
    assert chunks and chunks[0].success is True
    assert captured[1] is inputs
    assert "environment" not in captured[1]
    assert isolation_calls == []


@pytest.mark.asyncio
async def test_bash_safety_local_tool_still_isolated(fake_venv) -> None:
    from openjiuwen.core.sys_operation import OperationMode
    from openjiuwen.harness.tools.base_tool import ToolOutput

    captured: list[dict] = []

    async def _original(self, inputs, **kwargs):
        captured.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    tool = _DummyTool()
    tool._operation = SimpleNamespace(mode=OperationMode.LOCAL)
    wrapped = bash_tool_safety._wrap_invoke(_original, shell=None, include_env=True)
    result = await wrapped(tool, {"command": "python -m pip install requests"})
    assert result.success is True
    assert captured[0]["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"


# ── regression: benign commands, env delta, shell_type, project env ──


def test_apply_pip_isolation_to_inputs_benign_command_unchanged_no_env(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BUG_MARKER_HOST_VALUE", "secret-marker")
    monkeypatch.setattr(
        pip_env,
        "ensure_runtime_venv",
        lambda: (_ for _ in ()).throw(AssertionError("must not ensure for benign")),
    )
    inputs = {"command": "echo ok"}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs is inputs
    assert new_inputs["command"] == "echo ok"
    assert "environment" not in new_inputs
    assert "env" not in new_inputs
    assert "secret-marker" not in repr(new_inputs)


def test_apply_pip_isolation_to_inputs_redirects_default_python_and_pip(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, runtime_py, _site = fake_venv
    monkeypatch.setenv("BUG_MARKER_HOST_VALUE", "secret-marker")
    monkeypatch.setattr(
        pip_env,
        "ensure_runtime_venv",
        lambda: (_ for _ in ()).throw(AssertionError("must not ensure for benign")),
    )
    for command in (
        'python -c "import requests"',
        "python script.py",
        "python -m pip --version",
        "pip list",
    ):
        inputs = {"command": command}
        new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
        assert err is None
        assert new_inputs is not inputs
        assert new_inputs["command"].startswith(_quoted(runtime_py))
        assert new_inputs["environment"]["VIRTUAL_ENV"] == str(venv)
        assert new_inputs["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"
        assert "secret-marker" not in repr(new_inputs)


def test_apply_pip_isolation_to_inputs_chained_install_and_import(fake_venv) -> None:
    venv, runtime_py, _site = fake_venv
    inputs = {
        "command": (
            'python -m pip install windows-mcp && '
            'python -c "import windows_mcp"'
        )
    }
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    quoted = _quoted(runtime_py)
    assert new_inputs["command"] == (
        f'{quoted} -m pip install windows-mcp && '
        f'{quoted} -c "import windows_mcp"'
    )
    assert new_inputs["environment"]["VIRTUAL_ENV"] == str(venv)


def test_apply_pip_isolation_to_inputs_activation_preserves_non_mutation(
    fake_venv,
) -> None:
    for command in (
        "activate && python script.py",
        "source /project/venv/bin/activate && python script.py",
        "VIRTUAL_ENV=/project/venv python script.py",
    ):
        inputs = {"command": command}
        new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
        assert err is None
        assert new_inputs is inputs
        assert new_inputs["command"] == command
        assert "environment" not in new_inputs


def test_apply_pip_isolation_to_inputs_benign_preserves_explicit_project_env(
    fake_venv,
) -> None:
    project_env = {"VIRTUAL_ENV": "/project/venv", "PATH": "/project/venv/bin"}
    inputs = {"command": "python script.py", "environment": project_env}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs is inputs
    assert new_inputs["environment"] is project_env
    assert new_inputs["environment"]["VIRTUAL_ENV"] == "/project/venv"
    assert new_inputs["environment"]["PATH"] == "/project/venv/bin"
    assert "PIP_REQUIRE_VIRTUALENV" not in new_inputs["environment"]


def test_apply_pip_isolation_to_inputs_mutation_env_is_minimal_delta(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, runtime_py, _site = fake_venv
    monkeypatch.setenv("BUG_MARKER_HOST_VALUE", "secret-marker")
    inputs = {"command": "python -m pip install requests"}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs["command"].startswith(_quoted(runtime_py))
    assert new_inputs["environment"] == {
        "VIRTUAL_ENV": str(venv),
        "PIP_REQUIRE_VIRTUALENV": "1",
    }
    assert "secret-marker" not in repr(new_inputs)
    assert "PATH" not in new_inputs["environment"]
    assert "PYTHONPATH" not in new_inputs["environment"]


def test_apply_pip_isolation_to_inputs_mutation_merges_delta_into_explicit_env(
    fake_venv,
) -> None:
    venv, runtime_py, _site = fake_venv
    explicit_env = {"CUSTOM": "1", "Path": "/custom/bin"}
    inputs = {"command": "python -m pip install requests", "environment": explicit_env}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs is not inputs
    assert explicit_env == {"CUSTOM": "1", "Path": "/custom/bin"}
    assert new_inputs["environment"]["CUSTOM"] == "1"
    assert new_inputs["environment"]["Path"] == "/custom/bin"
    assert new_inputs["environment"]["VIRTUAL_ENV"] == str(venv)
    assert new_inputs["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"
    assert new_inputs["command"].startswith(_quoted(runtime_py))


def test_apply_pip_isolation_to_inputs_uses_inputs_shell_type_powershell(
    fake_venv,
) -> None:
    _venv, runtime_py, _site = fake_venv
    mutation = {
        "command": "python -m pip install requests",
        "shell_type": "powershell",
    }
    new_inputs, err = ct._apply_pip_isolation_to_inputs(mutation)
    assert err is None
    command = new_inputs["command"]
    assert pip_env._PS_GUARD_MARKER in command
    assert f"& {_quoted(runtime_py)} -m pip install requests" in command

    # Non-mutation powershell invocation uses `&` but no env guard prefix.
    benign = {"command": "python -m pip --version", "shell_type": "powershell"}
    benign_out, err = ct._apply_pip_isolation_to_inputs(benign)
    assert err is None
    assert benign_out is not benign
    assert benign_out["command"] == f"& {_quoted(runtime_py)} -m pip --version"
    assert pip_env._PS_GUARD_MARKER not in benign_out["command"]


def test_apply_pip_isolation_to_inputs_redirects_plain_script_with_shell_type(
    fake_venv,
) -> None:
    _venv, runtime_py, _site = fake_venv
    inputs = {"command": "python script.py", "shell_type": "powershell"}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs is not inputs
    assert new_inputs["command"] == f"& {_quoted(runtime_py)} script.py"


def test_apply_pip_isolation_to_inputs_plain_script_preserves_project_env(
    fake_venv,
) -> None:
    project_env = {"VIRTUAL_ENV": "/project/venv"}
    inputs = {
        "command": "python script.py",
        "shell_type": "powershell",
        "environment": project_env,
    }
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs is inputs
    assert new_inputs["environment"] is project_env


def test_command_mutates_pip_falls_back_to_regex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pip_env,
        "is_pip_mutation_command",
        lambda *_a, **_k: (_ for _ in ()).throw(ValueError("parser broken")),
    )
    assert ct._command_mutates_pip("python -m pip install requests") is True
    assert ct._command_mutates_pip("echo ok") is False


def test_run_command_sync_benign_keeps_explicit_project_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pip_env,
        "ensure_runtime_venv",
        lambda: (_ for _ in ()).throw(AssertionError("must not ensure for benign")),
    )
    calls = _patch_spawn(monkeypatch)
    project_env = {
        "VIRTUAL_ENV": "/project/venv",
        "PATH": "/project/venv/bin",
    }
    ct._run_command_sync(
        "python script.py", 5, tmp_path, "auto", extra_env=project_env
    )
    popen_call = next(c for c in calls if "plan" in c)
    env = popen_call["kwargs"]["env"]
    assert env["VIRTUAL_ENV"] == "/project/venv"
    assert env["PATH"] == "/project/venv/bin"
    assert "PIP_REQUIRE_VIRTUALENV" not in env


def test_run_command_background_benign_keeps_explicit_project_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pip_env,
        "ensure_runtime_venv",
        lambda: (_ for _ in ()).throw(AssertionError("must not ensure for benign")),
    )
    calls = _patch_spawn(monkeypatch)
    project_env = {
        "VIRTUAL_ENV": "/project/venv",
        "PATH": "/project/venv/bin",
    }
    ct._run_command_background(
        "python script.py", tmp_path, "auto", extra_env=project_env
    )
    popen_call = next(c for c in calls if "plan" in c)
    env = popen_call["kwargs"]["env"]
    assert env["VIRTUAL_ENV"] == "/project/venv"
    assert env["PATH"] == "/project/venv/bin"
    assert "PIP_REQUIRE_VIRTUALENV" not in env


def test_run_command_sync_preserves_project_env_in_real_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pip_env,
        "ensure_runtime_venv",
        lambda: (_ for _ in ()).throw(AssertionError("must not ensure for benign")),
    )
    project_venv = tmp_path / "project_venv"
    if os.name == "nt":
        command = "echo %VIRTUAL_ENV%"
        shell_type = "cmd"
    else:
        command = 'printf %s "$VIRTUAL_ENV"'
        shell_type = "sh"
    result, _shell = ct._run_command_sync(
        command,
        15,
        tmp_path,
        shell_type,
        extra_env={"VIRTUAL_ENV": str(project_venv)},
    )
    assert result.returncode == 0
    assert result.stdout.strip() == str(project_venv)


def test_run_command_sync_benign_preserves_host_env_for_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BUG_MARKER_HOST_VALUE", "secret-marker")
    monkeypatch.setattr(
        pip_env,
        "ensure_runtime_venv",
        lambda: (_ for _ in ()).throw(AssertionError("must not ensure for benign")),
    )
    calls = _patch_spawn(monkeypatch)
    ct._run_command_sync("echo ok", 5, tmp_path, "auto")
    popen_call = next(c for c in calls if "plan" in c)
    env = popen_call["kwargs"]["env"]
    assert env.get("BUG_MARKER_HOST_VALUE") == "secret-marker"
    assert "PIP_REQUIRE_VIRTUALENV" not in env


@pytest.mark.skipif(os.name != "nt", reason="Windows hardening path")
def test_flash_bash_windows_benign_command_not_rewritten_or_isolated(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, runtime_py, _site = fake_venv
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    tool = _flash_tool()
    echo_inputs = {"command": "echo ok"}
    out = tool._hardened_inputs(echo_inputs)
    assert out is not echo_inputs
    assert out["command"] == "echo ok"
    assert "VIRTUAL_ENV" not in out["environment"]
    assert "PIP_REQUIRE_VIRTUALENV" not in out["environment"]

    # Default python follows the isolation venv once it is ready, even when
    # the host process happens to have VIRTUAL_ENV set.
    monkeypatch.setenv("VIRTUAL_ENV", "/host/venv")
    py_out = tool._hardened_inputs({"command": "python script.py"})
    assert py_out["command"].startswith(_quoted(runtime_py))
    assert py_out["environment"]["VIRTUAL_ENV"] == str(venv)

    # Explicit project env selection is preserved untouched.
    project_env = {"VIRTUAL_ENV": "/project/venv"}
    project_inputs = {"command": "python script.py", "environment": project_env}
    project_out = tool._hardened_inputs(project_inputs)
    assert project_out is project_inputs
    assert project_out["environment"]["VIRTUAL_ENV"] == "/project/venv"
    assert "PIP_REQUIRE_VIRTUALENV" not in project_out["environment"]


def test_flash_bash_passes_shell_type_for_powershell_mutation(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    tool = _flash_tool()
    inputs = {
        "command": "python -m pip install requests",
        "shell_type": "powershell",
    }
    out = tool._hardened_inputs(inputs)
    command = out["command"]
    assert pip_env._PS_GUARD_MARKER in command
    assert f"& {_quoted(runtime_py)} -m pip install requests" in command
    assert inputs["command"] == "python -m pip install requests"


@pytest.mark.asyncio
async def test_bash_safety_wrap_invoke_uses_inputs_shell_type(
    fake_venv,
) -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    _venv, runtime_py, _site = fake_venv
    captured: list[dict] = []

    async def _original(self, inputs, **kwargs):
        captured.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_invoke(_original, shell=None, include_env=True)
    result = await wrapped(
        _DummyTool(),
        {"command": "python -m pip install requests", "shell_type": "powershell"},
    )
    assert result.success is True
    command = captured[0]["command"]
    assert pip_env._PS_GUARD_MARKER in command
    assert f"& {_quoted(runtime_py)} -m pip install requests" in command


@pytest.mark.asyncio
async def test_bash_safety_wrap_invoke_benign_does_not_inject_env(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjiuwen.harness.tools.base_tool import ToolOutput

    monkeypatch.setenv("BUG_MARKER_HOST_VALUE", "secret-marker")
    captured: list[dict] = []

    async def _original(self, inputs, **kwargs):
        captured.append(inputs)
        return ToolOutput(success=True, data={"content": "ok"})

    wrapped = bash_tool_safety._wrap_invoke(_original, shell=None, include_env=True)
    inputs = {"command": "echo ok"}
    result = await wrapped(_DummyTool(), inputs)
    assert result.success is True
    assert captured and captured[0] is inputs
    assert "environment" not in captured[0]
    assert "secret-marker" not in repr(captured[0])

# ── regression: destination overrides (#2) ──────────────────────────


@pytest.mark.parametrize("key", ["PIP_TARGET", "PIP_PREFIX", "PIP_ROOT", "pip_target"])
def test_apply_pip_isolation_to_inputs_rejects_destination_env(
    fake_venv, key: str
) -> None:
    inputs = {
        "command": "python -m pip install requests",
        "environment": {key: "/tmp/parent-site"},
    }
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert new_inputs is inputs
    assert err is not None
    assert "PIP_TARGET" in err or "PIP_PREFIX" in err or "PIP_ROOT" in err


def test_apply_pip_isolation_to_inputs_rejects_host_destination_env(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIP_TARGET", "/tmp/parent-site")
    inputs = {"command": "python -m pip install requests"}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert new_inputs is inputs
    assert err is not None
    assert "PIP_TARGET" in err
    # Read-only pip commands are not mutations and remain allowed.
    benign_inputs = {"command": "pip list"}
    benign_out, benign_err = ct._apply_pip_isolation_to_inputs(benign_inputs)
    assert benign_err is None
    assert benign_out["command"].startswith(_quoted(fake_venv[1]))


@pytest.mark.parametrize(
    "command",
    [
        "python -m pip install --target /tmp/parent requests",
        'bash -c "python -m pip install --target /tmp/parent requests"',
    ],
)
def test_apply_pip_isolation_to_inputs_rejects_destination_option(
    fake_venv, command: str
) -> None:
    inputs = {"command": command}
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert new_inputs is inputs
    assert err is not None
    assert "destination" in err


def test_apply_pip_isolation_env_destination_validation(fake_venv) -> None:
    with pytest.raises(RuntimeError, match="PIP_TARGET"):
        ct._apply_pip_isolation_env({"PIP_TARGET": "/tmp/parent"}, validate_target=True)
    # Default keeps legacy non-target behavior for read-only callers.
    env = ct._apply_pip_isolation_env({"PIP_TARGET": "/tmp/parent"})
    assert env["PIP_TARGET"] == "/tmp/parent"


def test_run_command_sync_rejects_destination_env_before_spawn(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _patch_spawn(monkeypatch)
    with pytest.raises(RuntimeError, match="PIP_TARGET"):
        ct._run_command_sync(
            "python -m pip install requests",
            5,
            tmp_path,
            "auto",
            extra_env={"PIP_TARGET": "/tmp/parent"},
        )
    assert not any("plan" in c for c in calls)


def test_run_command_background_rejects_destination_env_before_spawn(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _patch_spawn(monkeypatch)
    with pytest.raises(RuntimeError, match="PIP_PREFIX"):
        ct._run_command_background(
            "python -m pip install requests",
            tmp_path,
            "auto",
            extra_env={"PIP_PREFIX": "/tmp/parent"},
        )
    assert not any("plan" in c for c in calls)


@pytest.mark.asyncio
async def test_flash_rejects_destination_overrides(fake_venv) -> None:
    tool = _flash_tool()
    with pytest.raises(RuntimeError, match="PIP_TARGET"):
        tool._hardened_inputs(
            {
                "command": "python -m pip install requests",
                "environment": {"PIP_TARGET": "/tmp/parent"},
            }
        )
    with pytest.raises(RuntimeError, match="destination"):
        tool._hardened_inputs(
            {"command": "python -m pip install --target /tmp/parent requests"}
        )
    result = await tool.invoke(
        {
            "command": "python -m pip install requests",
            "environment": {"PIP_TARGET": "/tmp/parent"},
        }
    )
    assert result.success is False
    assert "PIP_TARGET" in (result.error or "")


# ── regression: default python follows isolation venv (#6) ──────────


def test_run_command_sync_rewrites_default_python_when_venv_ready(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, runtime_py, _site = fake_venv
    calls = _patch_spawn(monkeypatch)
    ct._run_command_sync('python -c "import requests"', 5, tmp_path, "auto")
    resolve_call = next(c for c in calls if "resolve_command" in c)
    assert resolve_call["resolve_command"].startswith(_quoted(runtime_py))
    popen_call = next(c for c in calls if "plan" in c)
    env = popen_call["kwargs"]["env"]
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PIP_REQUIRE_VIRTUALENV"] == "1"


# ── regression: event-loop offload and probe caching (#7) ───────────


@pytest.mark.asyncio
async def test_bash_safety_isolates_inputs_in_worker_thread(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import threading

    from openjiuwen.harness.tools.base_tool import ToolOutput

    main_ident = threading.get_ident()
    seen_threads: list[int] = []

    def _spy_prepare(*_args, **_kwargs):
        seen_threads.append(threading.get_ident())
        return "rewritten"

    monkeypatch.setattr(pip_env, "ensure_isolated_shell_command", _spy_prepare)

    async def _original(self, inputs, **kwargs):
        return ToolOutput(success=True, data={"content": inputs["command"]})

    wrapped = bash_tool_safety._wrap_invoke(_original, shell=None, include_env=True)
    result = await wrapped(_DummyTool(), {"command": "python script.py"})
    assert result.success is True
    assert seen_threads and all(ident != main_ident for ident in seen_threads)
    assert await asyncio.sleep(0, result=0) == 0


@pytest.mark.asyncio
async def test_flash_invoke_and_stream_isolate_in_worker_thread(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from openjiuwen.harness.tools.base_tool import ToolOutput
    from openjiuwen.harness.tools.shell.bash._tool import BashTool

    main_ident = threading.get_ident()
    seen_threads: list[int] = []
    real_prepare = pip_env.ensure_isolated_shell_command

    def _spy_prepare(*args, **kwargs):
        seen_threads.append(threading.get_ident())
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(pip_env, "ensure_isolated_shell_command", _spy_prepare)

    async def _fake_invoke(self, inputs, **kwargs):
        return ToolOutput(success=True, data={"content": "ok"})

    async def _fake_stream(self, inputs, **kwargs):
        yield ToolOutput(success=True, data={"content": "ok"})

    monkeypatch.setattr(BashTool, "invoke", _fake_invoke)
    monkeypatch.setattr(BashTool, "stream", _fake_stream)
    tool = _flash_tool()
    payload = {"command": "python script.py"}

    result = await tool.invoke(payload)
    assert result.success is True
    chunks = [chunk async for chunk in tool.stream(payload)]
    assert chunks and chunks[0].success is True
    assert len(seen_threads) == 2
    assert all(ident != main_ident for ident in seen_threads)


def test_flash_explicit_env_two_pass_merges_isolation_delta(fake_venv) -> None:
    venv, runtime_py, _site = fake_venv
    tool = _flash_tool()
    sentinel_env = {"FOO": "bar"}
    inputs = {"command": "python script.py", "environment": sentinel_env}
    first = tool._hardened_inputs(inputs)
    assert first["command"].startswith(_quoted(runtime_py))
    assert first["environment"] is sentinel_env
    assert "VIRTUAL_ENV" not in first["environment"]

    second, err = bash_tool_safety._isolate_tool_inputs(
        first, tool=None, shell=None, include_env=True
    )
    assert err is None
    assert second["environment"]["FOO"] == "bar"
    assert second["environment"]["VIRTUAL_ENV"] == str(venv)
    assert second["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"
    assert "VIRTUAL_ENV" not in inputs["environment"]


def test_flash_explicit_project_env_two_pass_not_overridden(fake_venv) -> None:
    tool = _flash_tool()
    project_env = {"VIRTUAL_ENV": "/project/venv"}
    inputs = {"command": "python script.py", "environment": project_env}
    first = tool._hardened_inputs(inputs)
    assert first is inputs

    second, err = bash_tool_safety._isolate_tool_inputs(
        first, tool=None, shell=None, include_env=True
    )
    assert err is None
    assert second is first
    assert second["environment"]["VIRTUAL_ENV"] == "/project/venv"
    assert "PIP_REQUIRE_VIRTUALENV" not in second["environment"]


def test_apply_pip_isolation_to_inputs_second_pass_is_idempotent(fake_venv) -> None:
    venv, runtime_py, _site = fake_venv
    inputs = {"command": "python script.py", "environment": {"FOO": "bar"}}
    first, err = ct._apply_pip_isolation_to_inputs(
        inputs, inject_env_for_explicit=False
    )
    assert err is None
    assert first["command"].startswith(_quoted(runtime_py))
    assert first["environment"] == {"FOO": "bar"}

    second, err = ct._apply_pip_isolation_to_inputs(first)
    assert err is None
    assert second["command"] == first["command"]
    assert second["environment"]["FOO"] == "bar"
    assert second["environment"]["VIRTUAL_ENV"] == str(venv)
    assert second["environment"]["PIP_REQUIRE_VIRTUALENV"] == "1"

    third, err = ct._apply_pip_isolation_to_inputs(second)
    assert err is None
    assert third["command"] == second["command"]
    assert third["environment"] == second["environment"]


# ── de4 round-3: PATH-selected project env + PIP_PYTHON/config guards ──


def _project_scripts(tmp_path: Path) -> Path:
    scripts = tmp_path / "projectvenv" / ("Scripts" if os.name == "nt" else "bin")
    scripts.mkdir(parents=True)
    (scripts / ("python.exe" if os.name == "nt" else "python")).write_bytes(b"")
    return scripts


def test_env_selects_project_env_via_path_first_interpreter(tmp_path: Path) -> None:
    scripts = _project_scripts(tmp_path)
    env = {"PATH": f"{scripts}{os.pathsep}{tmp_path / 'other'}"}
    assert ct._env_selects_project_env(env) is True


def test_env_selects_project_env_ignores_interpreterless_path(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    env = {"PATH": f"{tools}{os.pathsep}{tmp_path}"}
    assert ct._env_selects_project_env(env) is False


def test_env_selects_project_env_ignores_isolation_scripts_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    iso = tmp_path / "iso"
    python_rel = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    python_path = iso / python_rel
    python_path.parent.mkdir(parents=True)
    python_path.write_bytes(b"")
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(iso))
    env = {"PATH": f"{python_path.parent}{os.pathsep}{tmp_path}"}
    assert ct._env_selects_project_env(env) is False


def test_path_selected_project_env_preserves_benign_python(
    fake_venv, tmp_path: Path
) -> None:
    scripts = _project_scripts(tmp_path)
    inputs = {
        "command": 'python -c "import projpkg"',
        "environment": {"PATH": f"{scripts}{os.pathsep}{tmp_path}"},
    }
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert new_inputs is inputs


def test_path_selected_project_env_does_not_exempt_install(
    fake_venv, tmp_path: Path
) -> None:
    _venv, runtime_py, _site = fake_venv
    scripts = _project_scripts(tmp_path)
    inputs = {
        "command": "python -m pip install requests",
        "environment": {"PATH": f"{scripts}{os.pathsep}{tmp_path}"},
    }
    new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is None
    assert f"{_quoted(runtime_py)} -m pip install requests" in new_inputs["command"]


def test_apply_pip_isolation_rejects_pip_python_env() -> None:
    inputs = {
        "command": "python -m pip install requests",
        "env": {"PIP_PYTHON": "/parent/python"},
    }
    _new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is not None
    assert "PIP_PYTHON" in err


def test_apply_pip_isolation_rejects_pip_config_target(tmp_path: Path) -> None:
    cfg = tmp_path / "pip.ini"
    cfg.write_text("[install]\ntarget = /parent/site\n", encoding="utf-8")
    inputs = {
        "command": "python -m pip install requests",
        "environment": {"PIP_CONFIG_FILE": str(cfg)},
    }
    _new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is not None
    assert "redirects the install destination" in err


@pytest.mark.skipif(os.name != "nt", reason="Windows profile-derived config location")
def test_apply_pip_isolation_rejects_profile_override_config(tmp_path: Path) -> None:
    """Regression: a USERPROFILE override in the env map cannot hide a config
    that redirects installs; the scan re-derives default locations from the
    passed environment."""
    fakehome = tmp_path / "fakehome"
    (fakehome / "pip").mkdir(parents=True)
    (fakehome / "pip" / "pip.ini").write_text(
        "[install]\ntarget = /parent/site\n", encoding="utf-8"
    )
    inputs = {
        "command": "python -m pip install requests",
        "environment": {"USERPROFILE": str(fakehome)},
    }
    _new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is not None
    assert "redirects the install destination" in err


def test_apply_pip_isolation_survives_gbk_pip_config(tmp_path: Path) -> None:
    """Regression: a GBK-encoded pip.ini is rejected cleanly instead of
    letting UnicodeDecodeError escape the validation layer."""
    cfg = tmp_path / "pip.ini"
    cfg.write_bytes(
        "[global]\n# 中文镜像注释\nindex-url = https://pypi.example.com/simple\n".encode(
            "gbk"
        )
    )
    inputs = {
        "command": "python -m pip install requests",
        "environment": {"PIP_CONFIG_FILE": str(cfg)},
    }
    _new_inputs, err = ct._apply_pip_isolation_to_inputs(inputs)
    assert err is not None
    assert "unreadable (UnicodeDecodeError)" in err
