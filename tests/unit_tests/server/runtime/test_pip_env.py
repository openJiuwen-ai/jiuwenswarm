# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for jiuwenswarm.server.runtime.pip_env isolation logic.

Covers the P0-1 regression where an agent ran
``python -m pip install windows-mcp`` against the bundled Python interpreter
and polluted the sidecar runtime.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime import pip_env


def _venv_scripts(venv: Path) -> Path:
    return venv / ("Scripts" if os.name == "nt" else "bin")


def _venv_python(venv: Path) -> Path:
    return _venv_scripts(venv) / ("python.exe" if os.name == "nt" else "python")


def _venv_site(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Lib" / "site-packages"
    py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return venv / "lib" / py_ver / "site-packages"


@pytest.fixture
def fake_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    venv = tmp_path / "isolation_venv"
    scripts = _venv_scripts(venv)
    site = _venv_site(venv)
    scripts.mkdir(parents=True)
    site.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        "home = /fake\ninclude-system-site-packages = false\n", encoding="utf-8"
    )
    # Benign-command readiness (pyvenv.cfg + interpreter) requires the
    # launcher file; without it every rewrite would keep original commands.
    _venv_python(venv).write_bytes(b"")
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    monkeypatch.setattr(pip_env, "ensure_runtime_venv", lambda: venv)
    return venv, _venv_python(venv), site


def _quoted_runtime(runtime_py: Path) -> str:
    return pip_env._quote_for_shell(runtime_py)


# ── Regression: exact production command ────────────────────────────


def test_bug_command_rewritten_to_isolation_venv(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    original = (
        "python -m pip install windows-mcp -i "
        "https://pypi.tuna.tsinghua.edu.cn/simple 2>&1 | tail -5"
    )
    rewritten = pip_env.ensure_isolated_shell_command(original)
    quoted = _quoted_runtime(runtime_py)
    expected = (
        f"{quoted} -m pip install windows-mcp -i "
        "https://pypi.tuna.tsinghua.edu.cn/simple 2>&1 | tail -5"
    )
    assert rewritten == expected
    assert not rewritten.startswith("python ")
    assert "| tail -5" in rewritten


@pytest.mark.parametrize(
    "command, expected_tail",
    [
        ("pip install requests", "-m pip install requests"),
        ("pip3 install requests", "-m pip install requests"),
        ("pip uninstall -y requests", "-m pip uninstall -y requests"),
        ("python3 -m pip install requests", "-m pip install requests"),
        ("py -m pip install requests", "-m pip install requests"),
        ("py -3 -m pip install requests", "-m pip install requests"),
        ("python.exe -m pip install --upgrade x", "-m pip install --upgrade x"),
        ("python -m pip uninstall requests", "-m pip uninstall requests"),
    ],
)
def test_python_and_pip_variants_rewritten(fake_venv, command: str, expected_tail: str) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(command)
    assert rewritten.startswith(quoted)
    assert expected_tail in rewritten
    assert "python " not in rewritten.replace(quoted, "")
    assert pip_env.rewrite_shell_command(rewritten) == rewritten


@pytest.mark.parametrize(
    "command",
    [
        "uv pip install requests",
        "uv pip install --python other.exe requests",
        "uv pip install --python=other.exe requests",
        "uv pip sync requirements.txt",
        "uv pip uninstall requests",
    ],
)
def test_uv_pip_mutations_target_runtime_python(fake_venv, command: str) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(command)
    assert f"--python {quoted}" in rewritten or f"--python={quoted}" in rewritten
    assert "other.exe" not in rewritten
    assert pip_env.rewrite_shell_command(rewritten) == rewritten


def test_uv_pip_list_not_rewritten(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    assert pip_env.rewrite_shell_command("uv pip list") == "uv pip list"


@pytest.mark.parametrize("style", ["raw", "quoted", "forward"])
def test_direct_bundled_python_path_rewritten(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, style: str
) -> None:
    _venv, runtime_py, _site = fake_venv
    bundled_dir = tmp_path / "bundle" / "python"
    bundled_dir.mkdir(parents=True)
    bundled_py = bundled_dir / ("python.exe" if os.name == "nt" else "python")
    bundled_py.write_text("", encoding="utf-8")
    monkeypatch.setenv("JIUWENCLAW_BASE_PYTHON", str(bundled_py))
    if style == "raw":
        exe_text = str(bundled_py)
    elif style == "quoted":
        exe_text = f'"{bundled_py}"'
    else:
        exe_text = str(bundled_py).replace("\\", "/")
    rewritten = pip_env.rewrite_shell_command(f"{exe_text} -m pip install requests")
    assert rewritten.startswith(_quoted_runtime(runtime_py))
    assert "-m pip install requests" in rewritten


def test_unrelated_other_venv_python_untouched(fake_venv, tmp_path: Path) -> None:
    _venv, _runtime_py, _site = fake_venv
    other = tmp_path / "other_venv" / ("Scripts" if os.name == "nt" else "bin") / (
        "python.exe" if os.name == "nt" else "python"
    )
    command = f'"{other}" -m pip install requests'
    assert pip_env.rewrite_shell_command(command) == command


def test_already_runtime_command_unchanged(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    command = f'{_quoted_runtime(runtime_py)} -m pip install requests'
    assert pip_env.rewrite_shell_command(command) == command


def test_chained_commands_and_quoted_strings(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(
        "pip install a && python script.py | tee log ; echo 'pip install b'"
    )
    assert rewritten.startswith(
        f"{quoted} -m pip install a && {quoted} script.py | tee log"
    )
    assert "| tee log" in rewritten
    assert "echo 'pip install b'" in rewritten
    assert pip_env.rewrite_shell_command(rewritten) == rewritten


def test_chained_install_and_import_in_one_command_are_both_rewritten(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(
        'python -m pip install windows-mcp && python -c "import windows_mcp"'
    )
    assert rewritten == (
        f'{quoted} -m pip install windows-mcp && '
        f'{quoted} -c "import windows_mcp"'
    )


@pytest.mark.parametrize(
    "command",
    [
        "npm install bar",
        "git ls-remote origin",
        "ls -la",
        "echo python -m pip install foo",
    ],
)
def test_non_python_commands_unchanged(fake_venv, command: str) -> None:
    _venv, _runtime_py, _site = fake_venv
    assert pip_env.rewrite_shell_command(command) == command


def test_powershell_rewrite_has_guard_and_call_operator(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(
        "python -m pip install requests", shell="powershell"
    )
    assert pip_env._PS_GUARD_MARKER in rewritten
    assert "$env:VIRTUAL_ENV = " in rewritten
    assert f"& {quoted} -m pip install requests" in rewritten
    assert pip_env.rewrite_shell_command(rewritten, shell="powershell") == rewritten


def test_powershell_already_call_operator_not_duplicated(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(
        '& python -m pip install requests', shell="powershell"
    )
    assert f"& {quoted}" in rewritten
    assert f"& & {quoted}" not in rewritten


def test_venv_created_lazily_for_pip_but_not_plain_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "lazy_venv"
    scripts = _venv_scripts(venv)
    site = _venv_site(venv)
    scripts.mkdir(parents=True)
    site.mkdir(parents=True)
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    calls: list[str] = []

    def _ensure() -> Path:
        calls.append("ensure")
        (venv / "pyvenv.cfg").write_text("home = /fake\n", encoding="utf-8")
        return venv

    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _ensure)

    assert pip_env.rewrite_shell_command("python gen.py") == "python gen.py"
    assert calls == []

    rewritten = pip_env.rewrite_shell_command("python -m pip install requests")
    assert calls == ["ensure"]
    assert rewritten.startswith(_quoted_runtime(_venv_python(venv)))


def test_rewrite_without_candidates_does_not_touch_venv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom() -> Path:
        raise AssertionError("ensure_runtime_venv should not be called")

    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _boom)
    assert pip_env.rewrite_shell_command("echo hi") == "echo hi"


# ── is_pip_mutation_command ─────────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "pip install requests",
        "pip uninstall requests",
        "pip3 install requests",
        "python -m pip install requests",
        "py -3 -m pip install requests",
        "uv pip install requests",
        "uv pip sync req.txt",
        "echo hi && python -m pip install requests",
    ],
)
def test_is_pip_mutation_command_true(command: str) -> None:
    assert pip_env.is_pip_mutation_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "",
        "echo hi",
        "python script.py",
        "python -m pip list",
        "pip show requests",
        "uv pip list",
        "npm install foo",
        "echo python -m pip install foo",
    ],
)
def test_is_pip_mutation_command_false(command: str) -> None:
    assert pip_env.is_pip_mutation_command(command) is False


def test_is_pip_mutation_command_falls_back_to_regex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom() -> Path:
        raise AssertionError("should not create venv")

    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _boom)
    monkeypatch.setattr(
        pip_env, "_analyze_chunk", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad"))
    )
    assert pip_env.is_pip_mutation_command("python -m pip install requests") is True
    assert pip_env.is_pip_mutation_command("ls -la") is False


# ── ensure_isolated_shell_command fail-closed semantics ─────────────


def test_ensure_isolated_fails_closed_when_venv_creation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(tmp_path / "missing_venv"))
    monkeypatch.setattr(pip_env, "_venv_ready", None)

    def _boom() -> Path:
        raise RuntimeError("cannot create venv")

    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _boom)
    with pytest.raises(RuntimeError, match="pip isolation failed"):
        pip_env.ensure_isolated_shell_command("python -m pip install requests")
    # Non-mutating commands never need venv creation and pass through.
    assert pip_env.ensure_isolated_shell_command("ls -la") == "ls -la"


def test_ensure_isolated_fails_closed_when_rewrite_leaves_unredirected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pip_env, "rewrite_shell_command", lambda command, **_k: command
    )
    with pytest.raises(RuntimeError, match="still mutates packages"):
        pip_env.ensure_isolated_shell_command("python -m pip install requests")


def test_ensure_isolated_falls_back_on_non_mutation_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(command: str, **_k: str) -> str:
        raise ValueError("parser exploded")

    monkeypatch.setattr(pip_env, "rewrite_shell_command", _boom)
    assert pip_env.ensure_isolated_shell_command("ls -la") == "ls -la"
    with pytest.raises(RuntimeError, match="pip isolation failed"):
        pip_env.ensure_isolated_shell_command("python -m pip install requests")


# ── runtime_subprocess_env ──────────────────────────────────────────


def test_runtime_subprocess_env_guard_vars(fake_venv) -> None:
    venv, _runtime_py, site = fake_venv
    base = {"Path": "/existing/bin", "PYTHONPATH": "/existing/pp", "VIRTUAL_ENV": "/old"}
    env = pip_env.runtime_subprocess_env(base)
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PIP_REQUIRE_VIRTUALENV"] == "1"
    assert env["Path"].startswith(str(_venv_scripts(venv)))
    assert env["Path"].endswith("/existing/bin")
    assert "PATH" not in env  # no duplicate key alongside "Path"
    assert env["PYTHONPATH"].startswith(str(site.resolve()))
    assert env["PYTHONPATH"].endswith("/existing/pp")

    again = pip_env.runtime_subprocess_env(env)
    assert again["Path"].count(str(_venv_scripts(venv))) == 1
    assert again["PYTHONPATH"].count(str(site.resolve())) == 1


def test_runtime_subprocess_env_without_site_packages(tmp_path: Path, monkeypatch) -> None:
    venv = tmp_path / "venv_no_site"
    _venv_scripts(venv).mkdir(parents=True)
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    env = pip_env.runtime_subprocess_env({"PYTHONPATH": "/keep"}, ensure=False)
    assert env["PYTHONPATH"] == "/keep"
    assert env["PIP_REQUIRE_VIRTUALENV"] == "1"
    assert env["PATH"] == str(_venv_scripts(venv))


def test_runtime_subprocess_env_ensure_false_skips_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom() -> Path:
        raise AssertionError("ensure_runtime_venv must not be called")

    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _boom)
    env = pip_env.runtime_subprocess_env({}, ensure=False)
    assert env["PIP_REQUIRE_VIRTUALENV"] == "1"


def test_runtime_subprocess_env_default_ensures_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "ensured_venv"
    scripts = _venv_scripts(venv)
    scripts.mkdir(parents=True)
    calls: list[str] = []

    def _ensure() -> Path:
        calls.append("ensure")
        return venv

    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _ensure)
    env = pip_env.runtime_subprocess_env({})
    assert calls == ["ensure"]
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PATH"] == str(scripts)


def test_normalize_shell_hint_variants() -> None:
    assert pip_env._normalize_shell_hint(None) is None
    assert pip_env._normalize_shell_hint("PowerShell") == "powershell"
    assert pip_env._normalize_shell_hint("pwsh") == "powershell"
    assert pip_env._normalize_shell_hint("cmd.exe") == "cmd"
    assert pip_env._normalize_shell_hint("bash") == "bash"
    assert pip_env._normalize_shell_hint("sh") == "bash"
    assert pip_env._normalize_shell_hint("gitbash") == "bash"
    assert pip_env._normalize_shell_hint("unknown-shell") is None


def test_pip_global_option_before_verb_is_recognized(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    assert pip_env.is_pip_mutation_command(
        "pip --disable-pip-version-check install requests"
    )
    rewritten = pip_env.rewrite_shell_command(
        "pip --disable-pip-version-check install requests"
    )
    assert rewritten == (
        f"{_quoted_runtime(runtime_py)} -m pip "
        "--disable-pip-version-check install requests"
    )


def test_seed_pip_into_venv_noop_when_pip_present(tmp_path: Path) -> None:
    base_python = tmp_path / "base" / ("python.exe" if os.name == "nt" else "python")
    base_python.parent.mkdir(parents=True)
    base_site = tmp_path / "base" / "Lib" / "site-packages"
    (base_site / "pip").mkdir(parents=True)
    (base_site / "pip" / "__marker__").write_text("base", encoding="utf-8")
    venv_site = tmp_path / "venv_site"
    (venv_site / "pip").mkdir(parents=True)
    marker = venv_site / "pip" / "__marker__"
    marker.write_text("venv", encoding="utf-8")

    pip_env._seed_pip_into_venv(base_python, venv_site)
    assert marker.read_text(encoding="utf-8") == "venv"


def test_seed_pip_into_venv_without_base_site_is_graceful(tmp_path: Path) -> None:
    base_python = tmp_path / "base" / ("python.exe" if os.name == "nt" else "python")
    base_python.parent.mkdir(parents=True)
    venv_site = tmp_path / "venv_site"
    venv_site.mkdir()
    pip_env._seed_pip_into_venv(base_python, venv_site)
    assert not (venv_site / "pip").exists()


def test_create_runtime_venv_wraps_builder_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "virtualenv", None)
    monkeypatch.setitem(sys.modules, "virtualenv.run", None)
    monkeypatch.setattr(pip_env, "resolve_base_python", lambda: tmp_path / "base")
    monkeypatch.setattr(
        pip_env,
        "_create_runtime_venv_without_virtualenv",
        lambda _venv: (_ for _ in ()).throw(OSError("disk full")),
    )
    with pytest.raises(subprocess.CalledProcessError):
        pip_env._create_runtime_venv_dir(tmp_path / "venv")


# ── fallback venv builder (bundled Python has no virtualenv) ────────


def test_create_runtime_venv_falls_back_without_virtualenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_dir = tmp_path / "bundled_python"
    base_site = base_dir / "Lib" / "site-packages"
    (base_site / "pip").mkdir(parents=True)
    (base_site / "pip" / "__init__.py").write_text("# pip", encoding="utf-8")
    (base_site / "pip-24.0.dist-info").mkdir(parents=True)
    (base_site / "pip-24.0.dist-info" / "METADATA").write_text("Name: pip\n", encoding="utf-8")
    base_python = base_dir / ("python.exe" if os.name == "nt" else "python")
    base_python.write_text("", encoding="utf-8")
    if os.name == "nt":
        (base_dir / "python313.dll").write_text("dll", encoding="utf-8")
        (base_dir / "vcruntime140.dll").write_text("dll", encoding="utf-8")

    monkeypatch.setattr(pip_env, "resolve_base_python", lambda: base_python)
    monkeypatch.setitem(sys.modules, "virtualenv", None)
    monkeypatch.setitem(sys.modules, "virtualenv.run", None)

    venv_dir = tmp_path / "isolation_venv"
    pip_env._create_runtime_venv_dir(venv_dir)

    cfg = (venv_dir / "pyvenv.cfg").read_text(encoding="utf-8")
    assert f"home = {base_dir}" in cfg
    assert "include-system-site-packages = false" in cfg
    assert "version = " in cfg
    assert _venv_python(venv_dir).is_file()
    if os.name == "nt":
        assert (_venv_scripts(venv_dir) / "python313.dll").is_file()
        assert (_venv_scripts(venv_dir) / "vcruntime140.dll").is_file()
    site = _venv_site(venv_dir)
    assert (site / "pip" / "__init__.py").is_file()
    assert (site / "pip-24.0.dist-info" / "METADATA").is_file()


def test_create_runtime_venv_ignores_virtualenv_and_uses_builtin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def _cli_run(argv: list[str]) -> None:
        calls.append(argv)
        raise AssertionError("virtualenv must not be imported in-process")

    fake_module = type(sys)("virtualenv.run")
    fake_module.cli_run = _cli_run
    monkeypatch.setitem(sys.modules, "virtualenv", type(sys)("virtualenv"))
    monkeypatch.setitem(sys.modules, "virtualenv.run", fake_module)

    base_dir = tmp_path / "bundled_python"
    base_site = base_dir / "Lib" / "site-packages"
    (base_site / "pip").mkdir(parents=True)
    (base_site / "pip" / "__init__.py").write_text("# pip", encoding="utf-8")
    base_python = base_dir / ("python.exe" if os.name == "nt" else "python")
    base_python.write_text("base", encoding="utf-8")
    monkeypatch.setattr(pip_env, "resolve_base_python", lambda: base_python)

    venv_dir = tmp_path / "iso_builtin"
    pip_env._create_runtime_venv_dir(venv_dir)
    assert calls == []
    assert (venv_dir / "pyvenv.cfg").is_file()
    assert f"home = {base_dir}" in (venv_dir / "pyvenv.cfg").read_text(encoding="utf-8")


def test_create_runtime_venv_without_virtualenv_raises_when_no_pyvenv_cfg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pip_env, "resolve_base_python", lambda: tmp_path / "base")
    monkeypatch.setattr(
        pip_env,
        "_create_runtime_venv_without_virtualenv",
        lambda _venv: None,  # does not create pyvenv.cfg
    )

    with pytest.raises(subprocess.CalledProcessError):
        pip_env._create_runtime_venv_dir(tmp_path / "broken_venv")


# ── shell wrapper handling (cmd / powershell / bash / launchers) ────


@pytest.mark.parametrize(
    "command, shell",
    [
        ("cmd /c python -m pip install windows-mcp", "cmd"),
        ('cmd.exe /c "python -m pip install requests"', "cmd"),
        ('bash -c "python -m pip install requests"', "bash"),
        ("sh -lc 'pip install requests'", "bash"),
        (
            'powershell -NoProfile -Command "python -m pip install requests"',
            "powershell",
        ),
        ("env FOO=1 python -m pip install requests", None),
        ("sudo -u root python -m pip install requests", None),
        ("exec python -m pip install requests", None),
        ('env bash -c "python -m pip install requests"', None),
    ],
)
def test_wrapped_pip_mutation_is_rewritten(fake_venv, command: str, shell) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(command, shell=shell)
    assert quoted in rewritten
    assert "-m pip" in rewritten
    assert pip_env.rewrite_shell_command(rewritten, shell=shell) == rewritten


@pytest.mark.parametrize(
    "command",
    [
        "cmd /c echo hi",
        'bash -c "echo hi"',
        'powershell -Command "Write-Host hi"',
        "env FOO=1 echo hi",
        "sudo ls -la",
    ],
)
def test_wrapper_without_python_is_unchanged(fake_venv, command: str) -> None:
    _venv, _runtime_py, _site = fake_venv
    assert pip_env.rewrite_shell_command(command) == command


@pytest.mark.parametrize(
    "command",
    [
        "cmd /c python -m pip install windows-mcp",
        "cmd.exe /k pip install requests",
        'powershell -NoProfile -Command "python -m pip install requests"',
        'bash -c "python -m pip install requests"',
        "sh -lc 'pip install requests'",
        "env FOO=1 pip install requests",
        "sudo -u root python -m pip install requests",
        "exec python -m pip install requests",
    ],
)
def test_is_pip_mutation_command_sees_wrapped_commands(command: str) -> None:
    assert pip_env.is_pip_mutation_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "cmd /c echo hi",
        'bash -c "echo hi"',
        'powershell -Command "Write-Host hi"',
        "env FOO=1 python script.py",
        "sudo ls -la",
    ],
)
def test_is_pip_mutation_command_ignores_benign_wrappers(command: str) -> None:
    assert pip_env.is_pip_mutation_command(command) is False


@pytest.mark.parametrize(
    "command",
    [
        "cmd /c python -m pip install windows-mcp",
        'bash -c "python -m pip install requests"',
        'powershell -Command "pip install requests"',
    ],
)
def test_ensure_isolated_fails_closed_for_wrapped_pip_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(tmp_path / "missing_venv"))
    monkeypatch.setattr(pip_env, "_venv_ready", None)

    def _boom() -> Path:
        raise RuntimeError("cannot create venv")

    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _boom)
    with pytest.raises(RuntimeError, match="pip isolation failed"):
        pip_env.ensure_isolated_shell_command(command)


def test_ensure_isolated_detects_wrapped_unredirected_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pip_env, "rewrite_shell_command", lambda command, **_k: command)
    with pytest.raises(RuntimeError, match="still mutates packages"):
        pip_env.ensure_isolated_shell_command('bash -c "python -m pip install requests"')


def test_unredirected_detection_handles_wrapped_commands(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    command = 'bash -c "python -m pip install requests"'
    assert pip_env._unredirected_pip_mutations(command)
    rewritten = pip_env.rewrite_shell_command(command)
    assert pip_env._unredirected_pip_mutations(rewritten) == []


# ── pip global options with values ──────────────────────────────────


@pytest.mark.parametrize(
    "command, tail",
    [
        ("pip --timeout 60 install requests", "install requests"),
        ("pip --proxy http://proxy:8080 install requests", "install requests"),
        ("pip --retries 5 uninstall -y requests", "uninstall -y requests"),
        ("pip --trusted-host pypi.org install requests", "install requests"),
        ("python -m pip --disable-pip-version-check install requests", "install requests"),
        ("python -m pip --timeout 60 install requests", "install requests"),
        ("python -m pip --proxy http://proxy install requests", "install requests"),
    ],
)
def test_pip_global_value_options_before_verb(
    fake_venv, command: str, tail: str
) -> None:
    _venv, runtime_py, _site = fake_venv
    assert pip_env.is_pip_mutation_command(command) is True
    rewritten = pip_env.rewrite_shell_command(command)
    assert rewritten.startswith(_quoted_runtime(runtime_py))
    assert rewritten.endswith(tail)
    assert pip_env.rewrite_shell_command(rewritten) == rewritten


def test_pip_global_value_option_non_mutation_false() -> None:
    assert pip_env.is_pip_mutation_command("pip --timeout 60 list") is False


# ── PowerShell guard readiness and idempotence ──────────────────────


def test_powershell_guard_skipped_when_venv_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(tmp_path / "missing_venv"))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    command = "python script.py"
    rewritten = pip_env.rewrite_shell_command(command, shell="powershell")
    assert rewritten == command
    assert pip_env._PS_GUARD_MARKER not in rewritten


def test_powershell_guard_not_suppressed_by_literal_marker(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    command = (
        "$env:PIP_REQUIRE_VIRTUALENV = '1'; Write-Host hi; "
        "python -m pip install requests"
    )
    rewritten = pip_env.rewrite_shell_command(command, shell="powershell")
    assert rewritten.startswith("$env:VIRTUAL_ENV = ")
    assert _quoted_runtime(runtime_py) in rewritten
    assert pip_env.rewrite_shell_command(rewritten, shell="powershell") == rewritten


# ── bundled python directories caching ──────────────────────────────


def test_bundled_python_dirs_is_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def _discover() -> None:
        calls.append(1)

    monkeypatch.setattr(pip_env, "_discover_bundled_python", _discover)
    monkeypatch.setenv(
        "JIUWENCLAW_BASE_PYTHON", str(tmp_path / "no_such_python")
    )
    pip_env._bundled_python_dirs_cached.cache_clear()
    try:
        first = pip_env._bundled_python_dirs()
        second = pip_env._bundled_python_dirs()
    finally:
        pip_env._bundled_python_dirs_cached.cache_clear()
    assert first == second
    assert len(calls) == 1


# ── extras: spec extraction still works for warning checks ──────────


def test_extract_pip_install_specs_supports_variants() -> None:
    specs = pip_env._extract_pip_install_specs(
        "python -m pip install requests==2.0 flask && pip install numpy"
    )
    assert "requests==2.0" in specs
    assert "flask" in specs
    assert "numpy" in specs


# ── real base interpreter resolution & validation ───────────────────


def _write_python(path: Path, content: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _make_venv_layout(
    venv_dir: Path, home: Path, *, launcher_content: str = "venv-launcher"
) -> Path:
    venv_py = _write_python(_venv_python(venv_dir), launcher_content)
    venv_dir.mkdir(parents=True, exist_ok=True)
    (venv_dir / "pyvenv.cfg").write_text(
        f"home = {home}\ninclude-system-site-packages = false\n",
        encoding="utf-8",
    )
    return venv_py


def test_resolve_base_python_unwraps_override_venv(tmp_path: Path, monkeypatch) -> None:
    real_base = tmp_path / "real_python"
    real_py = _write_python(real_base / ("python.exe" if os.name == "nt" else "python"))
    parent_venv = tmp_path / "sidecar_venv"
    parent_py = _make_venv_layout(parent_venv, real_base)

    monkeypatch.setenv("JIUWENCLAW_BASE_PYTHON", str(parent_py))
    assert pip_env.resolve_base_python().resolve() == real_py.resolve()


def test_resolve_base_python_unwraps_sys_executable_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_base = tmp_path / "real_python"
    real_py = _write_python(real_base / ("python.exe" if os.name == "nt" else "python"))
    parent_venv = tmp_path / "sidecar_venv"
    parent_py = _make_venv_layout(parent_venv, real_base)

    monkeypatch.delenv("JIUWENCLAW_BASE_PYTHON", raising=False)
    monkeypatch.setattr(pip_env.sys, "executable", str(parent_py))
    assert pip_env.resolve_base_python().resolve() == real_py.resolve()


def test_resolve_base_python_keeps_non_venv_and_falls_back_on_missing_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    standalone = _write_python(tmp_path / "standalone" / "python")
    monkeypatch.delenv("JIUWENCLAW_BASE_PYTHON", raising=False)
    monkeypatch.setattr(pip_env.sys, "executable", str(standalone))
    assert pip_env.resolve_base_python().resolve() == standalone.resolve()

    broken_venv = tmp_path / "broken_venv"
    broken_py = _make_venv_layout(broken_venv, tmp_path / "missing_home")
    monkeypatch.setenv("JIUWENCLAW_BASE_PYTHON", str(broken_py))
    assert pip_env.resolve_base_python().resolve() == broken_py.resolve()

    monkeypatch.setenv("JIUWENCLAW_BASE_PYTHON", str(tmp_path / "no_such_python"))
    with pytest.raises(RuntimeError, match="does not exist"):
        pip_env.resolve_base_python()


def test_base_python_site_packages_follows_venv_home(tmp_path: Path) -> None:
    real_base = tmp_path / "real_python"
    real_py = _write_python(real_base / ("python.exe" if os.name == "nt" else "python"))
    real_site = pip_env._site_packages_candidates_for_dir(
        real_base, include_parent=False
    )[0]
    real_site.mkdir(parents=True)
    parent_venv = tmp_path / "sidecar_venv"
    parent_py = _make_venv_layout(parent_venv, real_base)

    assert pip_env._base_python_site_packages(parent_py) == real_site
    # Unwrapped base resolves directly.
    assert pip_env._base_python_site_packages(real_py) == real_site


def test_create_runtime_venv_uses_real_base_and_seeds_pip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_base = tmp_path / "uv_python"
    real_py = _write_python(
        real_base / ("python.exe" if os.name == "nt" else "python"), "real-base"
    )
    real_site = pip_env._site_packages_candidates_for_dir(
        real_base, include_parent=False
    )[0]
    (real_site / "pip").mkdir(parents=True)
    (real_site / "pip" / "__init__.py").write_text("# pip", encoding="utf-8")
    (real_site / "pip-24.0.dist-info").mkdir(parents=True)
    (real_site / "pip-24.0.dist-info" / "METADATA").write_text(
        "Name: pip\n", encoding="utf-8"
    )
    parent_venv = tmp_path / "sidecar_venv"
    parent_py = _make_venv_layout(parent_venv, real_base, launcher_content="parent-launcher")

    monkeypatch.setenv("JIUWENCLAW_BASE_PYTHON", str(parent_py))
    venv_dir = tmp_path / "isolation_venv"
    pip_env._create_runtime_venv_dir(venv_dir)

    cfg = (venv_dir / "pyvenv.cfg").read_text(encoding="utf-8")
    assert f"home = {real_base}" in cfg
    assert str(real_base) in cfg
    runtime_py = _venv_python(venv_dir)
    assert runtime_py.is_file()
    assert runtime_py.read_text(encoding="utf-8") == "real-base"
    assert (venv_dir / "pyvenv.cfg").is_file()
    site = _venv_site(venv_dir)
    assert (site / "pip" / "__init__.py").is_file()
    assert (site / "pip-24.0.dist-info" / "METADATA").is_file()
    assert real_py.is_file()


def test_create_runtime_venv_succeeds_when_virtualenv_import_hook_would_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _DistlibLikeError(Exception):
        pass

    fake_module = type(sys)("virtualenv.run")

    def _cli_run(_argv: list[str]) -> None:
        raise _DistlibLikeError("Unable to locate finder for 'distlib'")

    fake_module.cli_run = _cli_run
    monkeypatch.setitem(sys.modules, "virtualenv", type(sys)("virtualenv"))
    monkeypatch.setitem(sys.modules, "virtualenv.run", fake_module)

    base_dir = tmp_path / "base"
    base_py = _write_python(
        base_dir / ("python.exe" if os.name == "nt" else "python"), "base"
    )
    monkeypatch.setattr(pip_env, "resolve_base_python", lambda: base_py)
    venv_dir = tmp_path / "iso_import_hook"
    pip_env._create_runtime_venv_dir(venv_dir)
    assert (venv_dir / "pyvenv.cfg").is_file()


def _fake_venv_probe(
    monkeypatch: pytest.MonkeyPatch,
    *,
    prefix: str,
    purelib: str,
    version: str | None = None,
    stdout: str | None = None,
    exc: Exception | None = None,
) -> list[list[str]]:
    calls: list[list[str]] = []

    def _run(cmd, **_kwargs):
        calls.append(list(cmd))
        if exc is not None:
            raise exc
        if stdout is not None:
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        payload = {
            "prefix": prefix,
            "base_prefix": prefix + "_base",
            "purelib": purelib,
            "version": version
            or f"{sys.version_info.major}.{sys.version_info.minor}",
            "executable": cmd[0],
        }
        output = "JIUWENCLAW_VENV_CHECK:" + json.dumps(payload) + "\n"
        return subprocess.CompletedProcess(cmd, 0, output, "")

    monkeypatch.setattr(pip_env.subprocess, "run", _run)
    return calls


def test_validate_runtime_venv_accepts_matching_prefix_and_purelib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "isolation_venv"
    runtime_py = _write_python(_venv_python(venv), "runtime")
    expected_site = pip_env._venv_site_packages_path(venv)
    calls = _fake_venv_probe(
        monkeypatch, prefix=str(venv), purelib=str(expected_site)
    )
    pip_env._validate_runtime_venv(runtime_py, venv)
    assert calls and calls[0][0] == str(runtime_py)


def test_venv_site_packages_path_honors_probe_python_version(tmp_path: Path) -> None:
    venv = tmp_path / "isolation_venv"
    assert pip_env._posix_venv_site_packages_path(venv, "3.11") == (
        venv / "lib" / "python3.11" / "site-packages"
    )
    assert pip_env._venv_site_packages_path(venv, "bad/version") == (
        pip_env._venv_site_packages_path(venv)
    )


def test_validate_runtime_venv_uses_probe_python_version_for_purelib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "isolation_venv"
    runtime_py = _write_python(_venv_python(venv), "runtime")
    probe_version = "3.11"
    expected_site = pip_env._venv_site_packages_path(venv, probe_version)
    _fake_venv_probe(
        monkeypatch,
        prefix=str(venv),
        purelib=str(expected_site),
        version=probe_version,
    )
    pip_env._validate_runtime_venv(runtime_py, venv)


def test_validate_runtime_venv_rejects_parent_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "isolation_venv"
    runtime_py = _write_python(_venv_python(venv), "runtime")
    parent_venv = tmp_path / "sidecar_venv"
    parent_site = pip_env._venv_site_packages_path(parent_venv)
    _fake_venv_probe(monkeypatch, prefix=str(parent_venv), purelib=str(parent_site))
    with pytest.raises(RuntimeError, match="isolation_venv validation failed"):
        pip_env._validate_runtime_venv(runtime_py, venv)


def test_validate_runtime_venv_rejects_mismatched_purelib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "isolation_venv"
    runtime_py = _write_python(_venv_python(venv), "runtime")
    _fake_venv_probe(
        monkeypatch,
        prefix=str(venv),
        purelib=str(tmp_path / "other_site"),
    )
    with pytest.raises(RuntimeError, match="purelib="):
        pip_env._validate_runtime_venv(runtime_py, venv)


def test_validate_runtime_venv_rejects_missing_runtime_and_bad_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "isolation_venv"
    missing = _venv_python(venv)
    with pytest.raises(RuntimeError, match="runtime python missing"):
        pip_env._validate_runtime_venv(missing, venv)

    runtime_py = _write_python(missing, "runtime")
    _fake_venv_probe(monkeypatch, prefix="", purelib="", stdout="garbage\n")
    with pytest.raises(RuntimeError, match="unexpected runtime probe output"):
        pip_env._validate_runtime_venv(runtime_py, venv)

    _fake_venv_probe(
        monkeypatch,
        prefix="",
        purelib="",
        exc=subprocess.CalledProcessError(1, "python"),
    )
    with pytest.raises(RuntimeError, match="cannot query runtime python"):
        pip_env._validate_runtime_venv(runtime_py, venv)


def test_ensure_runtime_pip_raises_when_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_py = _write_python(tmp_path / "venv" / "python", "runtime")

    def _ok(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, "pip 24.0\n", "")

    monkeypatch.setattr(pip_env.subprocess, "run", _ok)
    pip_env._ensure_runtime_pip(runtime_py)

    _fake_venv_probe(
        monkeypatch,
        prefix="",
        purelib="",
        exc=subprocess.CalledProcessError(1, "python"),
    )
    with pytest.raises(RuntimeError, match="pip unavailable"):
        pip_env._ensure_runtime_pip(runtime_py)


def test_ensure_runtime_venv_validates_before_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "ensured_iso"
    runtime_py = _write_python(_venv_python(venv), "runtime")
    (venv / "pyvenv.cfg").write_text("home = /base\n", encoding="utf-8")
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    checked: list[tuple[Path, Path]] = []

    def _validate(py: Path, vdir: Path) -> None:
        checked.append((py, vdir))

    monkeypatch.setattr(pip_env, "_validate_and_prepare_runtime_venv", _validate)
    assert pip_env.ensure_runtime_venv() == venv
    assert checked == [(runtime_py, venv)]
    assert pip_env._venv_ready == venv

    # Cached hit reuses the validation stamp without spawning probes again.
    assert pip_env.ensure_runtime_venv() == venv
    assert len(checked) == 1

    # Any change to pyvenv.cfg invalidates the cache and re-validates.
    (venv / "pyvenv.cfg").write_text(
        "home = /base\ninclude-system-site-packages = false\n", encoding="utf-8"
    )
    assert pip_env.ensure_runtime_venv() == venv
    assert len(checked) == 2
    pip_env._venv_ready = None
    pip_env._venv_ready_stamp = None


def test_repeated_rewrite_reuses_validation_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "cached_iso"
    _write_python(_venv_python(venv), "runtime")
    (venv / "pyvenv.cfg").write_text(
        "home = /base\ninclude-system-site-packages = false\n", encoding="utf-8"
    )
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    monkeypatch.setattr(pip_env, "_venv_ready_stamp", None)
    checked: list[Path] = []

    def _validate(py: Path, vdir: Path) -> None:
        checked.append(py)

    monkeypatch.setattr(pip_env, "_validate_and_prepare_runtime_venv", _validate)
    for _ in range(3):
        rewritten = pip_env.rewrite_shell_command("python -m pip install requests")
        assert rewritten.startswith(_quoted_runtime(_venv_python(venv)))
    assert len(checked) == 1
    pip_env._venv_ready = None
    pip_env._venv_ready_stamp = None


def test_ensure_runtime_venv_does_not_cache_validation_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "bad_iso"
    _write_python(_venv_python(venv), "runtime")
    (venv / "pyvenv.cfg").write_text("home = /base\n", encoding="utf-8")
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    monkeypatch.setattr(pip_env, "_venv_ready_stamp", None)
    monkeypatch.setattr(
        pip_env,
        "_validate_and_prepare_runtime_venv",
        lambda *_a, **_k: (_ for _ in ()).throw(
            RuntimeError("isolation_venv validation failed")
        ),
    )
    with pytest.raises(RuntimeError, match="validation failed"):
        pip_env.ensure_runtime_venv()
    assert pip_env._venv_ready is None

    # Cached fast path must also fail closed if validation later fails.
    monkeypatch.setattr(pip_env, "_venv_ready", venv)
    try:
        with pytest.raises(RuntimeError, match="validation failed"):
            pip_env.ensure_runtime_venv()
    finally:
        pip_env._venv_ready = None


def test_runtime_env_delta_only_returns_isolation_markers(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, _runtime_py, _site = fake_venv
    monkeypatch.setenv("BUG_MARKER_HOST_VALUE", "secret-marker")
    delta = pip_env.runtime_env_delta()
    assert delta == {
        "VIRTUAL_ENV": str(venv),
        "PIP_REQUIRE_VIRTUALENV": "1",
    }
    assert "secret-marker" not in repr(delta)
    assert "PATH" not in delta
    assert "PYTHONPATH" not in delta


def test_runtime_env_delta_ensure_false_skips_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "delta_venv"
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(
        pip_env,
        "ensure_runtime_venv",
        lambda: (_ for _ in ()).throw(AssertionError("must not ensure")),
    )
    delta = pip_env.runtime_env_delta(ensure=False)
    assert delta["VIRTUAL_ENV"] == str(venv.resolve())


# ── mutation-only rewrite & explicit pip --python target ────────────


@pytest.mark.parametrize(
    "command, expected_tail",
    [
        ("python script.py", " script.py"),
        ("python script.py --python other", " script.py --python other"),
        ("python -m pip --version", " -m pip --version"),
        ("python -m pip list", " -m pip list"),
        ("pip --version", " -m pip --version"),
        ("pip list", " -m pip list"),
        ("py -3 -m pip show requests", " -m pip show requests"),
    ],
)
def test_non_mutation_python_and_pip_redirected_when_venv_ready(
    fake_venv, command: str, expected_tail: str
) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    rewritten = pip_env.rewrite_shell_command(command)
    assert rewritten.startswith(f"{quoted} ")
    assert rewritten.endswith(expected_tail.lstrip())
    assert pip_env.rewrite_shell_command(rewritten) == rewritten
    if "--python other" in command:
        # Non-mutating commands keep user argv untouched (no --python redirect).
        assert "--python other" in rewritten
        assert f"--python {quoted}" not in rewritten


def test_non_mutation_rewrite_can_be_disabled_for_project_env(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    for command in ("python script.py", "pip list"):
        assert (
            pip_env.rewrite_shell_command(command, rewrite_non_mutation=False)
            == command
        )


@pytest.mark.parametrize(
    "command",
    [
        "activate && python script.py",
        "source /project/venv/bin/activate && python script.py",
        "call activate.bat && python script.py",
        ".\\venv\\Scripts\\activate.ps1; python script.py",
        "VIRTUAL_ENV=/project/venv python script.py",
        "CONDA_PREFIX=/opt/conda python script.py",
        "conda activate myenv && python script.py",
    ],
)
def test_project_env_activation_keeps_non_mutation_command_unchanged(
    fake_venv, command: str
) -> None:
    assert pip_env.command_selects_project_env(command) is True
    assert pip_env.rewrite_shell_command(command) == command


@pytest.mark.parametrize(
    "command, expected_tail",
    [
        (
            "pip --python other.exe install requests",
            "-m pip --python {quoted} install requests",
        ),
        (
            "pip --python=other.exe install requests",
            "-m pip --python={quoted} install requests",
        ),
        (
            "python -m pip --python other.exe install requests",
            "-m pip --python {quoted} install requests",
        ),
        (
            "python -m pip --python=other.exe uninstall requests",
            "-m pip --python={quoted} uninstall requests",
        ),
        (
            "py -3 -m pip --python=other.exe install requests",
            "-m pip --python={quoted} install requests",
        ),
        (
            "pip --python other.exe --disable-pip-version-check install requests",
            "-m pip --python {quoted} --disable-pip-version-check install requests",
        ),
    ],
)
def test_pip_explicit_python_option_redirected_to_runtime(
    fake_venv, command: str, expected_tail: str
) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    assert pip_env._unredirected_pip_mutations(command)
    rewritten = pip_env.rewrite_shell_command(command)
    assert rewritten.startswith(quoted)
    assert expected_tail.format(quoted=quoted) in rewritten
    assert "other.exe" not in rewritten
    assert pip_env._unredirected_pip_mutations(rewritten) == []
    assert pip_env.rewrite_shell_command(rewritten) == rewritten


def test_runtime_python_pip_conflicting_option_is_redirected_and_detected(
    fake_venv,
) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command = f"{quoted} -m pip --python other.exe install requests"
    assert pip_env._unredirected_pip_mutations(command)
    rewritten = pip_env.rewrite_shell_command(command)
    assert f"--python {quoted}" in rewritten
    assert "other.exe" not in rewritten
    assert pip_env._unredirected_pip_mutations(rewritten) == []


def test_pip_python_option_with_missing_value_fails_closed(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    with pytest.raises(RuntimeError, match="still mutates packages"):
        pip_env.ensure_isolated_shell_command("pip install requests --python")


def test_ensure_isolated_rejects_conflicting_option_even_if_rewrite_noop(
    fake_venv, monkeypatch: pytest.MonkeyPatch
) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    monkeypatch.setattr(pip_env, "rewrite_shell_command", lambda command, **_k: command)
    command = f"{quoted} -m pip --python other.exe install requests"
    with pytest.raises(RuntimeError, match="still mutates packages"):
        pip_env.ensure_isolated_shell_command(command)


def test_uv_multiple_python_options_are_all_redirected(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command = "uv pip install --python other1.exe --python=other2.exe requests"
    rewritten = pip_env.rewrite_shell_command(command)
    assert "other1.exe" not in rewritten
    assert "other2.exe" not in rewritten
    assert f"--python {quoted}" in rewritten
    assert f"--python={quoted}" in rewritten
    assert pip_env._unredirected_pip_mutations(rewritten) == []
    assert pip_env.rewrite_shell_command(rewritten) == rewritten


def test_uv_python_option_missing_value_fails_closed(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    with pytest.raises(RuntimeError, match="still mutates packages"):
        pip_env.ensure_isolated_shell_command("uv pip install requests --python")


@pytest.mark.parametrize(
    "command",
    [
        "python -m pip install --target /tmp/parent requests",
        "pip install -t /tmp/parent requests",
        "pip install --target=/tmp/parent requests",
        "pip install --prefix /tmp/parent requests",
        "pip install --root /tmp/parent requests",
        "uv pip install --target /tmp/parent requests",
        'bash -c "python -m pip install --target /tmp/parent requests"',
        'cmd /c "pip install -t C:\\parent\\site-packages requests"',
        "PIP_TARGET=/tmp/parent python -m pip install requests",
        "env PIP_TARGET=/tmp/parent pip install requests",
        "export PIP_PREFIX=/tmp/parent && pip install requests",
        'bash -c "PIP_TARGET=/tmp/parent pip install requests"',
        'cmd /c "set PIP_ROOT=C:\\parent && pip install requests"',
    ],
)
def test_destination_override_options_fail_closed(fake_venv, command: str) -> None:
    with pytest.raises(RuntimeError, match="destination options"):
        pip_env.ensure_isolated_shell_command(command)


def test_destination_env_literal_in_echo_is_not_treated_as_assignment(
    fake_venv,
) -> None:
    _venv, runtime_py, _site = fake_venv
    rewritten = pip_env.ensure_isolated_shell_command(
        "echo PIP_TARGET=/tmp/parent && pip install requests"
    )
    assert rewritten.startswith(
        f"echo PIP_TARGET=/tmp/parent && {_quoted_runtime(runtime_py)}"
    )


def test_destination_env_validation_rejects_non_empty_values() -> None:
    for key in ("PIP_TARGET", "PIP_PREFIX", "PIP_ROOT"):
        with pytest.raises(RuntimeError, match=key):
            pip_env.validate_pip_target_env({key: "/tmp/parent"})
        with pytest.raises(RuntimeError, match=key):
            pip_env.validate_pip_target_env({key.lower(): "/tmp/parent"})
    # Empty values are harmless.
    pip_env.validate_pip_target_env(
        {"PIP_TARGET": "", "PIP_PREFIX": "   ", "PIP_ROOT": None}
    )
    pip_env.validate_pip_target_env(None)


def test_powershell_benign_commands_rewritten_without_guard(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    for command in ("python script.py", "python -m pip --version", "pip list"):
        rewritten = pip_env.rewrite_shell_command(command, shell="powershell")
        assert rewritten.startswith(f"& {quoted} ")
        assert pip_env._PS_GUARD_MARKER not in rewritten
        assert "$env:VIRTUAL_ENV" not in rewritten


def test_pip_list_does_not_create_or_touch_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / "lazy_no_mutation"
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    calls: list[str] = []

    def _ensure() -> Path:
        calls.append("ensure")
        raise AssertionError("should not create venv for non-mutation")

    monkeypatch.setattr(pip_env, "ensure_runtime_venv", _ensure)
    assert pip_env.rewrite_shell_command("pip list") == "pip list"
    assert pip_env.rewrite_shell_command("python -m pip --version") == "python -m pip --version"
    assert calls == []


# ── regression: heredoc body must stay opaque ───────────────────────


def test_heredoc_body_is_not_rewritten(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command = (
        "cat <<EOF > install.sh\n"
        "python -m pip install requests\n"
        "EOF\n"
        "python script.py"
    )
    rewritten = pip_env.rewrite_shell_command(command)
    assert (
        "cat <<EOF > install.sh\n"
        "python -m pip install requests\n"
        "EOF\n"
    ) in rewritten
    assert rewritten.endswith(f"{quoted} script.py")
    assert pip_env.is_pip_mutation_command(command) is False
    assert pip_env.ensure_isolated_shell_command(command) == rewritten


def test_heredoc_only_command_is_unchanged(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    command = (
        "cat <<'PY' > script.py\n"
        "python -m pip install requests\n"
        "python script.py\n"
        "PY\n"
    )
    assert pip_env.rewrite_shell_command(command) == command
    assert pip_env.ensure_isolated_shell_command(command) == command


def test_heredoc_with_quoted_delimiter_and_trailing_command(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command = (
        "cat <<'EOF' > a.txt\n"
        "pip install requests\n"
        "EOF\n"
        "pip install requests"
    )
    rewritten = pip_env.rewrite_shell_command(command)
    assert "cat <<'EOF' > a.txt\npip install requests\nEOF\n" in rewritten
    assert rewritten.endswith(f"{quoted} -m pip install requests")


def test_unterminated_heredoc_preserved(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    command = "cat <<EOF > a.txt\npip install requests\n"
    rewritten = pip_env.rewrite_shell_command(command)
    assert rewritten == command


def test_project_env_detection_handles_posix_escaped_windows_path() -> None:
    # The POSIX tokenizer consumes backslashes as escape characters, so the
    # parsed value loses the Windows path separators; raw token must also be
    # inspected to recognize activate scripts on Linux runners.
    assert (
        pip_env._word_selects_project_env(
            ".venvScriptsactivate.ps1", r".\venv\Scripts\activate.ps1"
        )
        is True
    )
    assert (
        pip_env._word_selects_project_env(
            ".venvScriptsrun.ps1", r".\venv\Scripts\run.ps1"
        )
        is False
    )


def test_arithmetic_shift_is_not_treated_as_heredoc(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command_lines = ["offset=$((1 << 4))", "pip install requests"]
    command = "\n".join(command_lines)
    assert pip_env.is_pip_mutation_command(command) is True
    rewritten = pip_env.ensure_isolated_shell_command(command)
    expected_lines = ["offset=$((1 << 4))", f"{quoted} -m pip install requests"]
    assert rewritten == "\n".join(expected_lines)


def test_arithmetic_shift_destination_override_rejected(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    command_lines = ["x=$((1 << 2))", "pip install --target /tmp/p requests"]
    command = "\n".join(command_lines)
    with pytest.raises(RuntimeError, match="destination options"):
        pip_env.ensure_isolated_shell_command(command)


def test_arithmetic_shift_chained_command_keeps_following_lines_parsed(
    fake_venv,
) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command_lines = ["echo $((1 << 2)) && pip install requests", "python app.py"]
    command = "\n".join(command_lines)
    assert pip_env.is_pip_mutation_command(command) is True
    rewritten = pip_env.rewrite_shell_command(command)
    expected_lines = [
        f"echo $((1 << 2)) && {quoted} -m pip install requests",
        f"{quoted} app.py",
    ]
    assert rewritten == "\n".join(expected_lines)


def test_standalone_arithmetic_command_not_treated_as_heredoc(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command_lines = ["((1 << 4))", "python script.py"]
    command = "\n".join(command_lines)
    rewritten = pip_env.rewrite_shell_command(command)
    expected_lines = ["((1 << 4))", f"{quoted} script.py"]
    assert rewritten == "\n".join(expected_lines)


def test_command_invokes_runtime_detection(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    assert pip_env.command_invokes_runtime(f"{quoted} script.py") is True
    assert pip_env.command_invokes_runtime(f"sh -c '{runtime_py} script.py'") is True
    assert pip_env.command_invokes_runtime("python script.py") is False
    assert pip_env.command_invokes_runtime("echo ok") is False
    assert pip_env.command_invokes_runtime("") is False


@pytest.mark.parametrize(
    "command_lines",
    [
        ["if ((1 << 2)); then", "pip install requests", "fi"],
        ["while ((n << 1)); do", "pip install requests", "done"],
        ["until ((n << 1)); do", "pip install requests", "done"],
        ["for ((i = 1 << 2; i > 0; i--)); do", "pip install requests", "done"],
        ["elif ((1 << 2)); then", "pip install requests", "fi"],
        ["if true; then (( x << 2 )); pip install requests"],
        ["if true; then (( x << 2 ))", "pip install requests"],
        ["if ! (( x << 2 )); then", "pip install requests", "fi"],
        ["while ! (( n << 1 )); do", "pip install requests", "done"],
    ],
)
def test_control_keyword_arithmetic_not_treated_as_heredoc(
    fake_venv, command_lines: list[str]
) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command = "\n".join(command_lines)
    assert pip_env.is_pip_mutation_command(command) is True
    rewritten = pip_env.rewrite_shell_command(command)
    assert f"{quoted} -m pip install requests" in rewritten
    if len(command_lines) > 1:
        # Multi-line form: the arithmetic line must stay verbatim; only the
        # pip line is redirected.
        assert rewritten.splitlines()[0] == command_lines[0]
    else:
        # Single-line form: the arithmetic fragment between the keyword
        # prefix and the redirected pip command survives untouched.
        assert "if true; then (( x << 2 ));" in rewritten


def test_keyword_arithmetic_destination_override_rejected(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    command_lines = ["if ((1 << 2)); then", "pip install --target /tmp/p requests", "fi"]
    command = "\n".join(command_lines)
    with pytest.raises(RuntimeError, match="destination options"):
        pip_env.ensure_isolated_shell_command(command)


def test_heredoc_after_control_keyword_still_parsed(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    command_lines = [
        "while true; do",
        "cat <<'EOF'",
        "pip install requests",
        "EOF",
        "done",
    ]
    command = "\n".join(command_lines)
    assert pip_env.is_pip_mutation_command(command) is False
    # Heredoc bodies keep their literal text even after keyword arithmetic
    # contexts are recognized elsewhere in the command.
    assert pip_env.rewrite_shell_command(command) == command


def test_heredoc_marker_rejects_paren_terminated_delimiter() -> None:
    # ``((a << 2))``: the shift's right operand ends at a paren, which is
    # never a valid heredoc delimiter position.
    assert pip_env._parse_heredoc_marker("x << 2)); then", 2) is None
    assert pip_env._parse_heredoc_marker("x << EOF", 2) is not None


# ── de4 round-3 regressions (review 213035379) ──────────────────────


def test_here_string_does_not_swallow_following_lines(fake_venv) -> None:
    # ``<<<`` consumed whole; the trailing two ``<`` must not be mistaken
    # for a heredoc marker that hides the chained pip install.
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command = "read -r word <<< demo\npython -m pip install requests"
    assert pip_env.is_pip_mutation_command(command) is True
    rewritten = pip_env.rewrite_shell_command(command)
    lines = rewritten.splitlines()
    assert lines[0] == "read -r word <<< demo"
    assert lines[1] == f"{quoted} -m pip install requests"


def test_here_string_inline_chain_still_parsed(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    command = "cat <<< data && python -m pip install requests"
    rewritten = pip_env.rewrite_shell_command(command)
    assert rewritten.startswith("cat <<< data && ")
    assert f"{quoted} -m pip install requests" in rewritten


def test_leftover_config_only_venv_keeps_benign_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate a leftover directory that only kept pyvenv.cfg (no Scripts
    # interpreter): benign commands must run unchanged, installs fail closed.
    venv = tmp_path / "isolation_venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = /fake\n", encoding="utf-8")
    monkeypatch.setenv("JIUWENCLAW_RUNTIME_VENV", str(venv))
    monkeypatch.setattr(pip_env, "_venv_ready", None)
    monkeypatch.setattr(pip_env, "_venv_ready_stamp", None)

    command = 'python -c "print(42)"'
    assert pip_env.rewrite_shell_command(command) == command
    with pytest.raises(RuntimeError, match="pip isolation failed"):
        pip_env.ensure_isolated_shell_command("python -m pip install requests")


def _make_entry(scripts: Path, name: str) -> Path:
    path = scripts / (f"{name}.exe" if os.name == "nt" else name)
    path.write_bytes(b"")
    if os.name != "nt":
        path.chmod(0o755)
    return path


def test_entry_point_command_resolved_to_isolation_scripts(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    entry = _make_entry(_venv_scripts(_venv), "mytool")
    rewritten = pip_env.rewrite_shell_command("mytool --flag value")
    assert rewritten == f"{pip_env._quote_for_shell(entry)} --flag value"


def test_entry_point_exec_suffix_resolved(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    entry = _make_entry(_venv_scripts(_venv), "mytool")
    suffix = ".exe" if os.name == "nt" else ""
    rewritten = pip_env.rewrite_shell_command(f"mytool{suffix} --flag")
    assert rewritten.startswith(pip_env._quote_for_shell(entry))


def test_entry_point_with_project_env_selected(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    _make_entry(_venv_scripts(_venv), "mytool")
    command = "mytool --flag"
    assert pip_env.rewrite_shell_command(command, rewrite_non_mutation=False) == command


def test_entry_point_does_not_shadow_plain_commands(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    _make_entry(_venv_scripts(_venv), "mytool")
    assert pip_env.rewrite_shell_command("git status") == "git status"


def test_entry_point_in_chain_with_install(fake_venv) -> None:
    _venv, runtime_py, _site = fake_venv
    quoted = _quoted_runtime(runtime_py)
    entry = _make_entry(_venv_scripts(_venv), "mytool")
    quoted_entry = pip_env._quote_for_shell(entry)
    command = "mytool prepare && python -m pip install requests && mytool verify"
    assert pip_env.rewrite_shell_command(command) == (
        f"{quoted_entry} prepare && {quoted} -m pip install requests"
        f" && {quoted_entry} verify"
    )


def test_pip_python_env_var_rejected(fake_venv, monkeypatch: pytest.MonkeyPatch) -> None:
    _venv, _runtime_py, _site = fake_venv
    monkeypatch.setenv("PIP_PYTHON", "C:/parent/python.exe")
    with pytest.raises(RuntimeError, match="PIP_PYTHON"):
        pip_env.validate_pip_install_environment(os.environ)


def test_pip_python_explicit_map_rejected(fake_venv) -> None:
    _venv, _runtime_py, _site = fake_venv
    with pytest.raises(RuntimeError, match="PIP_PYTHON"):
        pip_env.validate_pip_install_environment({"PIP_PYTHON": "/parent/python"})


def test_pip_config_file_target_rejected(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _venv, _runtime_py, _site = fake_venv
    cfg = tmp_path / "pip.conf"
    cfg.write_text("[install]\ntarget = /parent/site-packages\n", encoding="utf-8")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(cfg))
    with pytest.raises(RuntimeError, match="redirects the install destination"):
        pip_env.validate_pip_install_environment(os.environ)


def test_pip_config_benign_index_allowed(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _venv, _runtime_py, _site = fake_venv
    cfg = tmp_path / "pip.conf"
    cfg.write_text(
        "[global]\nindex-url = https://pypi.example.com/simple\n", encoding="utf-8"
    )
    monkeypatch.setenv("PIP_CONFIG_FILE", str(cfg))
    pip_env.validate_pip_install_environment(os.environ)


def test_pip_config_dir_form_prefix_rejected(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _venv, _runtime_py, _site = fake_venv
    cfg_dir = tmp_path / "cfgdir"
    cfg_dir.mkdir()
    (cfg_dir / "pip.conf").write_text("[install]\nprefix = /parent\n", encoding="utf-8")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(cfg_dir))
    with pytest.raises(RuntimeError, match=r"\[install\] prefix"):
        pip_env.validate_pip_install_environment(os.environ)


def test_unparseable_pip_config_fails_closed(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _venv, _runtime_py, _site = fake_venv
    cfg = tmp_path / "broken.conf"
    cfg.write_text("just text, no ini section\n", encoding="utf-8")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(cfg))
    with pytest.raises(RuntimeError, match="unreadable"):
        pip_env.validate_pip_install_environment(os.environ)


@pytest.mark.parametrize(
    "cfg_dir_env_key, cfg_relpath",
    [
        ("APPDATA", os.path.join("pip", "pip.ini")),
        ("USERPROFILE", os.path.join("pip", "pip.ini")),
        ("PROGRAMDATA", os.path.join("pip", "pip.ini")),
    ],
)
def test_windows_default_pip_config_target_rejected(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cfg_dir_env_key, cfg_relpath
) -> None:
    if os.name != "nt":
        pytest.skip("Windows default config locations")
    base = tmp_path / cfg_dir_env_key.lower()
    base.mkdir()
    cfg = base / cfg_relpath
    cfg.parent.mkdir(parents=True)
    cfg.write_text("[install]\ntarget = /parent/site\n", encoding="utf-8")
    monkeypatch.setenv(cfg_dir_env_key, str(base))
    monkeypatch.delenv("PIP_CONFIG_FILE", raising=False)
    with pytest.raises(RuntimeError, match="redirects the install destination"):
        pip_env.validate_pip_install_environment(os.environ)


def test_posix_default_pip_config_target_rejected(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX default config locations")
    home = tmp_path / "home"
    (home / ".config" / "pip").mkdir(parents=True)
    (home / ".config" / "pip" / "pip.conf").write_text(
        "[install]\ntarget = /parent/site\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("PIP_CONFIG_FILE", raising=False)
    with pytest.raises(RuntimeError, match="redirects the install destination"):
        pip_env.validate_pip_install_environment(os.environ)


@pytest.mark.skipif(os.name != "nt", reason="Windows default config locations")
def test_default_pip_config_paths_follow_explicit_env_map(fake_venv, tmp_path: Path) -> None:
    """Default locations are derived from env maps, not only the host env."""
    _venv, _runtime_py, _site = fake_venv
    override = tmp_path / "overridden"
    paths = pip_env._default_pip_config_paths(
        {"USERPROFILE": str(override), "APPDATA": str(override / "roaming")}
    )
    assert (override / "pip" / "pip.ini") in paths
    assert (override / "roaming" / "pip" / "pip.ini") in paths


def test_default_pip_config_paths_follow_home_override(fake_venv, tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX home-derived config locations")
    _venv, _runtime_py, _site = fake_venv
    override = tmp_path / "home"
    paths = pip_env._default_pip_config_paths({"HOME": str(override)})
    assert Path("/etc/pip.conf") in paths
    assert (override / ".config" / "pip" / "pip.conf") in paths
    assert (override / ".pip" / "pip.conf") in paths


def test_default_pip_config_paths_follow_xdg_override(fake_venv, tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX xdg-derived config locations")
    _venv, _runtime_py, _site = fake_venv
    override = tmp_path / "xdg"
    paths = pip_env._default_pip_config_paths({"XDG_CONFIG_HOME": str(override)})
    assert (override / "pip" / "pip.conf") in paths


@pytest.mark.skipif(os.name != "nt", reason="Windows profile-derived config location")
def test_explicit_profile_override_config_is_scanned(fake_venv, tmp_path: Path) -> None:
    """Regression: a USERPROFILE override must not bypass the config scan."""
    _venv, _runtime_py, _site = fake_venv
    override = tmp_path / "fakehome"
    (override / "pip").mkdir(parents=True)
    (override / "pip" / "pip.ini").write_text(
        "[install]\ntarget = /parent/site\n", encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="redirects the install destination"):
        pip_env.validate_pip_install_environment({"USERPROFILE": str(override)})


def test_explicit_home_override_config_is_scanned(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a HOME override must not bypass the config scan."""
    if os.name == "nt":
        pytest.skip("POSIX home-derived config locations")
    _venv, _runtime_py, _site = fake_venv
    home = tmp_path / "fakehome"
    (home / ".pip").mkdir(parents=True)
    (home / ".pip" / "pip.conf").write_text(
        "[install]\ntarget = /parent/site\n", encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="redirects the install destination"):
        pip_env.validate_pip_install_environment({"HOME": str(home)})


def test_pip_config_gbk_encoding_fails_closed(fake_venv, tmp_path: Path) -> None:
    """Regression: a GBK pip.ini must be reported unreadable, not crash."""
    _venv, _runtime_py, _site = fake_venv
    cfg = tmp_path / "pip.ini"
    cfg.write_bytes(
        "[global]\r\nindex-url = https://pypi.example.com/simple\r\n"
        "# 中文镜像注释\r\n".encode("gbk")
    )
    offender = pip_env._scan_pip_config_file(cfg)
    assert offender is not None
    assert "UnicodeDecodeError" in offender


def test_pip_config_gbk_encoding_rejected_not_raised(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the umbrella validation rejects GBK configs via RuntimeError."""
    _venv, _runtime_py, _site = fake_venv
    cfg = tmp_path / "pip.ini"
    cfg.write_bytes(
        "[global]\n# 中文镜像注释\nindex-url = https://pypi.example.com/simple\n".encode(
            "gbk"
        )
    )
    monkeypatch.setenv("PIP_CONFIG_FILE", str(cfg))
    with pytest.raises(RuntimeError, match=r"unreadable \(UnicodeDecodeError\)"):
        pip_env.validate_pip_install_environment(os.environ)


def test_pip_config_permission_denied_fails_closed(
    fake_venv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: parser.read swallowed OSError; explicit open surfaces it."""
    _venv, _runtime_py, _site = fake_venv
    cfg = tmp_path / "pip.ini"
    cfg.write_text(
        "[global]\nindex-url = https://pypi.example.com/simple\n", encoding="utf-8"
    )

    def denied_open(self, *args, **kwargs):
        raise PermissionError(13, "permission denied")

    monkeypatch.setattr(Path, "open", denied_open)
    offender = pip_env._scan_pip_config_file(cfg)
    assert offender is not None
    assert "PermissionError" in offender
