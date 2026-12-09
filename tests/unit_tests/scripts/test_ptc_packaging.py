"""Regression tests for the Windows PTC packaging switch."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[3]
PTC_BUILD_MODULE = PROJECT_ROOT / "scripts" / "build-ptc-v8.psm1"
PTC_ENV_VAR = "JIUWENSWARM_PTC_ENABLED"


def _powershell() -> str:
    return shutil.which("pwsh") or shutil.which("powershell") or ""


def _resolve_ptc_switch(value: str | None) -> subprocess.CompletedProcess[str]:
    powershell = _powershell()
    if not powershell:
        pytest.skip("PowerShell is required to verify the Windows packaging helper")
    env = os.environ.copy()
    if value is None:
        env.pop(PTC_ENV_VAR, None)
    else:
        env[PTC_ENV_VAR] = value
    command = (
        "$ErrorActionPreference = 'Stop'; "
        f"Import-Module -Name '{PTC_BUILD_MODULE}' -Force; "
        "if (Get-PtcBuildEnabled) { 'true' } else { 'false' }"
    )
    return subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "false"),
        ("false", "false"),
        ("0", "false"),
        ("true", "true"),
        ("1", "true"),
        (" enabled ", "true"),
    ],
)
def test_packaging_switch_matches_ptc_runtime_values(value: str | None, expected: str) -> None:
    result = _resolve_ptc_switch(value)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == expected


def test_packaging_switch_falls_back_to_disabled_for_unknown_values() -> None:
    result = _resolve_ptc_switch("sometimes")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "false"


def test_both_windows_builds_use_the_shared_ptc_switch() -> None:
    build_script = (PROJECT_ROOT / "scripts" / "build.ps1").read_text(encoding="utf-8")
    build_exe_script = (PROJECT_ROOT / "scripts" / "build-exe.ps1").read_text(encoding="utf-8")
    native_script = (PROJECT_ROOT / "scripts" / "build-ptc-v8.psm1").read_text(encoding="utf-8")
    electron_script = (PROJECT_ROOT / "scripts" / "build-electron-exe.ps1").read_text(
        encoding="utf-8"
    )
    spec = (PROJECT_ROOT / "scripts" / "jiuwenswarm.spec").read_text(encoding="utf-8")

    assert "Get-PtcBuildEnabled" in build_script
    assert "Invoke-PtcNativeBuild" in build_script
    assert "Get-PtcBuildEnabled" in build_exe_script
    assert "Invoke-PtcNativeBuild" in build_exe_script
    assert "uv run --no-sync pyinstaller" in build_exe_script
    assert native_script.count("| Out-Host") == 3
    assert "Get-PtcBuildEnabled" in electron_script
    assert "Invoke-PtcNativeBuild" in electron_script
    assert "uv run --no-sync pyinstaller" in electron_script
    assert "jiuwenswarm_ptc_v8" in spec
    assert "_ptc_package_dir" in spec
    assert ".pyd" in spec
    assert "sys.platform == \"win32\"" in spec
    assert "upx_exclude" in spec
