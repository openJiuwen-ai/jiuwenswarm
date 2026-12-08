"""One command approval covers verified literal launches, not arbitrary children."""

import os
import sys
from pathlib import Path

import pytest
from openjiuwen.harness.security.permission_engine.core import PermissionEngine

from jiuwenswarm.server.runtime.runtime_guard_policy import (
    approved_program_matches,
    approved_programs,
    evaluate_resource,
)


def operation(tmp_path, command):
    return {
        "kind": "command",
        "command": command,
        "shell_type": "powershell",
        "cwd": str(tmp_path),
    }


def test_literal_powershell_launch_keeps_exact_program_argv_and_cwd(tmp_path):
    exe = str(Path(sys.executable).resolve())
    programs = approved_programs(operation(tmp_path, f"& '{exe}' --version"))
    child = {"kind": "program", "exe": exe, "argv": ["--version"], "cwd": str(tmp_path)}
    assert child in programs
    assert not approved_program_matches(
        programs, {**child, "argv": ["-c", "print(1)"]}, "powershell", "powershell"
    )
    assert not approved_program_matches(
        programs, {**child, "cwd": str(tmp_path / "other")}, "powershell", "powershell"
    )


@pytest.mark.parametrize(
    "command", ["& $exe version", "git version; whoami", "Get-Content -LiteralPath A"]
)
def test_dynamic_compound_and_cmdlet_commands_do_not_invent_external_programs(
    tmp_path, command
):
    programs = approved_programs(operation(tmp_path, command))
    assert all(Path(p["exe"]).stem.lower() in {"powershell", "pwsh"} for p in programs)


@pytest.mark.skipif(os.name != "nt", reason="Host Git forwarding layout")
@pytest.mark.asyncio
async def test_configured_forwarder_is_exact_and_never_overrides_deny(
    tmp_path, monkeypatch
):
    root = tmp_path / "host-git"
    launcher, target = root / "cmd/git.exe", root / "mingw64/bin/git.exe"
    for path in (launcher, target):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test fixture")
    monkeypatch.setenv("CLAW_GIT_EXE", str(launcher))
    programs = approved_programs(operation(tmp_path, f"& '{launcher}' version"))
    child = {
        "kind": "program",
        "exe": str(target),
        "argv": ["version"],
        "cwd": str(tmp_path),
    }
    assert child in programs
    assert not approved_program_matches(
        programs,
        {**child, "exe": str(tmp_path / "other/git.exe")},
        "powershell",
        "powershell",
    )
    assert not approved_program_matches(
        programs, {**child, "argv": ["--version"]}, "powershell", "powershell"
    )
    engine = PermissionEngine(
        {
            "enabled": True,
            "package_builtin_rules": False,
            "rules": [
                {"tools": ["powershell"], "pattern": "git version", "action": "deny"}
            ],
        }
    )
    assert (
        await evaluate_resource(
            engine,
            child,
            command_approved=True,
            source_tool="powershell",
            source_shell="powershell",
        )
    ).is_denied
    monkeypatch.delenv("CLAW_GIT_EXE")
    assert child not in approved_programs(
        operation(tmp_path, f"& '{launcher}' version")
    )
