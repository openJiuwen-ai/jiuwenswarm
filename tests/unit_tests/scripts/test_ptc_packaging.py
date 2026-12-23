"""Regression tests for the Windows and macOS PTC packaging switches."""

from __future__ import annotations

import os
import shutil
import subprocess
import json
import importlib.util
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[3]
PTC_BUILD_MODULE = PROJECT_ROOT / "scripts" / "build-ptc-v8.psm1"
PTC_MACOS_HELPER = PROJECT_ROOT / "scripts" / "build-ptc-v8.sh"
MACOS_BUILD_SCRIPTS = (
    PROJECT_ROOT / "scripts" / "build-macos.sh",
    PROJECT_ROOT / "scripts" / "build-electron-exe.sh",
)
PTC_ENV_VAR = "JIUWENSWARM_PTC_ENABLED"
PTC_STORE_ENV_VAR = "JIUWENSWARM_PTC_STORE_ENABLED"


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


def _resolve_macos_ptc_switch(value: str | None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if value is None:
        env.pop(PTC_ENV_VAR, None)
    else:
        env[PTC_ENV_VAR] = value
    command = (
        f"source {PTC_MACOS_HELPER.as_posix()!r}; "
        "if ptc_build_enabled; then echo true; else echo false; fi"
    )
    return subprocess.run(
        ["bash", "-c", command],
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


@pytest.mark.parametrize(
    ("value", "expected"),
    [("TRUE", "true"), (" enabled ", "true"), (" On ", "true"), (" FALSE ", "false")],
)
def test_macos_packaging_switch_normalizes_case_and_whitespace(
    value: str, expected: str
) -> None:
    result = _resolve_macos_ptc_switch(value)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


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
    assert '_ptc_native_module = "jiuwenswarm_ptc_v8"' in spec
    assert "find_spec(_ptc_native_module)" in spec
    assert 'f"{_ptc_native_module}.{_ptc_native_module}"' in spec
    assert "find_spec(_ptc_submodule)" in spec
    assert "_ptc_binary = Path(_ptc_binary_spec.origin)" in spec
    assert "_ptc_binary = Path(_ptc_spec.origin)" not in spec
    assert "sys.platform in {\"win32\", \"darwin\"}" in spec
    assert "_ptc_spec.origin" in spec
    assert "jiuwenswarm_ptc_v8*.pyd" not in spec
    assert "upx_exclude" in spec


def test_macos_builds_use_shared_ptc_native_helper_and_enable_darwin_spec() -> None:
    helper = PTC_MACOS_HELPER.read_text(encoding="utf-8")

    assert "ptc_build_enabled()" in helper
    assert "build_ptc_native()" in helper
    assert "maturin build --release --locked" in helper
    assert "uv pip install --python" in helper
    assert "import jiuwenswarm_ptc_v8" in helper

    for script_path in MACOS_BUILD_SCRIPTS:
        source = script_path.read_text(encoding="utf-8")
        assert 'source "$PROJECT_ROOT/scripts/build-ptc-v8.sh"' in source
        assert "ptc_build_enabled" in source
        assert "build_ptc_native \"$PROJECT_ROOT\" \"$PTC_PYTHON_PATH\"" in source
        assert source.index("build_ptc_native") < source.index("pyinstaller")


def test_shell_wheel_build_uses_optional_ptc_helper() -> None:
    source = (PROJECT_ROOT / "scripts" / "build.sh").read_text(encoding="utf-8")
    assert 'source "$PROJECT_ROOT/scripts/build-ptc-v8.sh"' in source
    start = source.index("if ptc_build_enabled; then")
    assert 'build_ptc_native "$PROJECT_ROOT" "$PTC_PYTHON_PATH"' in source[start:source.index("\nfi", start)]
    assert source.index("uv sync") < start < source.index("python -m build --wheel")


def test_macos_builds_verify_ptc_inside_the_frozen_backend() -> None:
    verifier = PROJECT_ROOT / "scripts" / "verify_ptc_bundle.py"
    assert verifier.is_file()
    verifier_source = verifier.read_text(encoding="utf-8")
    assert 'import_module("jiuwenswarm_ptc_v8")' in verifier_source
    assert "NativeV8Session" in verifier_source

    for script_path in MACOS_BUILD_SCRIPTS:
        source = script_path.read_text(encoding="utf-8")
        assert "verify_ptc_bundle.py" in source
        assert "PTC_BUILD_ENABLED" in source


def test_macos_builds_write_a_runtime_ptc_marker() -> None:
    helper = PTC_MACOS_HELPER.read_text(encoding="utf-8")
    assert "write_ptc_bundle_marker()" in helper
    assert "rm -f \"$marker_path\"" in helper

    macos_script = (PROJECT_ROOT / "scripts" / "build-macos.sh").read_text(encoding="utf-8")
    assert 'write_ptc_bundle_marker "$APP_PATH/Contents/MacOS/.ptc-enabled"' in macos_script

    electron_script = (PROJECT_ROOT / "scripts" / "build-electron-exe.sh").read_text(
        encoding="utf-8"
    )
    assert 'write_ptc_bundle_marker "$BACKEND_DIR/.ptc-enabled"' in electron_script


def test_frozen_entry_applies_ptc_marker_without_overriding_explicit_values() -> None:
    entry = (PROJECT_ROOT / "scripts" / "jiuwenswarm_exe_entry.py").read_text(encoding="utf-8")
    config = (PROJECT_ROOT / "jiuwenswarm" / "common" / "ptc_config.py").read_text(
        encoding="utf-8"
    )
    assert "apply_ptc_bundle_marker(sys.executable)" in entry
    assert "marker_path = Path(executable).resolve().parent / \".ptc-enabled\"" in config
    assert "if not target.get(PTC_ENABLED_ENV_VAR, \"\").strip()" in config
    assert "if not target.get(PTC_STORE_ENABLED_ENV_VAR, \"\").strip()" in config


def test_ptc_marker_is_written_only_after_native_build_and_consumed_by_frozen_entry() -> None:
    build_exe = (PROJECT_ROOT / "scripts" / "build-exe.ps1").read_text(encoding="utf-8")
    electron = (PROJECT_ROOT / "scripts" / "build-electron-exe.ps1").read_text(encoding="utf-8")
    macos_electron = (PROJECT_ROOT / "scripts" / "build-electron-exe.sh").read_text(encoding="utf-8")
    entry = (PROJECT_ROOT / "scripts" / "jiuwenswarm_exe_entry.py").read_text(encoding="utf-8")

    for source in (build_exe, electron):
        assert '".ptc-enabled"' in source
        assert 'Set-Content -LiteralPath $PtcMarkerPath' in source
        assert 'if ($PtcBuildEnabled)' in source
        assert source.index('Invoke-PtcNativeBuild') < source.index('Set-Content -LiteralPath $PtcMarkerPath')
        assert 'Remove-Item -LiteralPath $PtcMarkerPath' in source

    assert '$PtcRuntimeEnabled = Test-Path -LiteralPath (Join-Path $BackendDist ".ptc-enabled")' in electron
    assert '$PtcRuntimeEnabled = $PtcBuildEnabled' in electron
    assert electron.index('Invoke-PtcNativeBuild') < electron.index('$PtcRuntimeEnabled = $PtcBuildEnabled')
    assert electron.index('$PtcRuntimeEnabled = $PtcBuildEnabled') < electron.index('Set-Content -LiteralPath $PtcMarkerPath')
    assert 'cp "$DESKTOP_DIR/ptc_runtime.cjs" "$APP_DIR/"' in macos_electron
    assert 'REQUIRED_FILES=(main.cjs ptc_runtime.cjs' in macos_electron
    assert 'frozen_executable.parent / ".ptc-enabled"' in entry
    assert 'if not os.environ.get(variable, "").strip()' in entry


@pytest.mark.parametrize("build_enabled", [True, False])
def test_electron_reuse_backend_preserves_packaged_ptc_capability(
    tmp_path: Path, build_enabled: bool,
) -> None:
    powershell = _powershell()
    if not powershell:
        pytest.skip("PowerShell is required to verify backend reuse")

    source = (PROJECT_ROOT / "scripts" / "build-electron-exe.ps1").read_text(encoding="utf-8")
    build_branch = source[
        source.index('$BackendDist = Join-Path'):source.index('    # Verify the actual frozen runtime')
    ] + "\n}"
    copy_branch = source[
        source.index('if (-not $FrontendOnly) {', source.index('# Create resources/backend directory')):
        source.index('    # Node/uv', source.index('# Create resources/backend directory'))
    ] + "\n}"

    backend_dist = tmp_path / "dist" / "workswarm"
    backend_dist.mkdir(parents=True)
    marker = backend_dist / ".ptc-enabled"
    if not build_enabled:
        marker.write_text("stale\n", encoding="ascii")

    env = os.environ.copy()
    env["PTC_TEST_ROOT"] = str(tmp_path)
    enabled = "$true" if build_enabled else "$false"
    command = (
        "$ErrorActionPreference = 'Stop';\n"
        "$ProjectRoot = $env:PTC_TEST_ROOT;\n"
        "$BuildDistDirName = 'workswarm';\n"
        "$BuildExecutableNameWindows = 'workswarm.exe';\n"
        "$FrontendOnly = $false;\n"
        "function uv {\n"
        "    New-Item -ItemType File -Path (Join-Path $BackendDist $BuildExecutableNameWindows) -Force | Out-Null;\n"
        "    $global:LASTEXITCODE = 0;\n"
        "}\n"
        f"$PtcBuildEnabled = {enabled};\n"
        "$PtcRuntimeEnabled = $false;\n"
        "$ReuseBackend = $false;\n"
        "$ElectronAppDir = Join-Path $ProjectRoot 'fresh';\n"
        f"{build_branch}\n{copy_branch}\n"
        "$PtcBuildEnabled = -not $PtcBuildEnabled;\n"
        "$PtcRuntimeEnabled = $false;\n"
        "$ReuseBackend = $true;\n"
        "$ElectronAppDir = Join-Path $ProjectRoot 'reused';\n"
        f"{build_branch}\n{copy_branch}\n"
        "exit 0\n"
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        check=False, capture_output=True, text=True, env=env,
    )

    assert result.returncode == 0, result.stderr
    assert marker.is_file() == build_enabled
    for output in ("fresh", "reused"):
        backend = tmp_path / output / "resources" / "backend"
        assert (backend / "workswarm.exe").is_file()
        assert (backend / ".ptc-enabled").is_file() == build_enabled


def test_electron_ptc_marker_enables_backend_environment(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to verify the Electron startup helper")

    resources = tmp_path / "resources"
    backend = resources / "backend"
    backend.mkdir(parents=True)
    (backend / ".ptc-enabled").write_text("PTC native runtime enabled\n", encoding="ascii")
    helper = PROJECT_ROOT / "jiuwenswarm" / "channels" / "desktop" / "electron" / "ptc_runtime.cjs"
    script = (
        "const { applyPackagedPtcEnvironment } = require(%s);"
        "const result = applyPackagedPtcEnvironment({}, { isPackaged: true, resourcesPath: %s });"
        "process.stdout.write(JSON.stringify(result));"
        % (json.dumps(str(helper)), json.dumps(str(resources)))
    )
    result = subprocess.run([node, "-e", script], check=False, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout == '{"JIUWENSWARM_PTC_ENABLED":"true","JIUWENSWARM_PTC_STORE_ENABLED":"true"}'


def test_electron_ptc_marker_does_not_override_explicit_environment(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to verify the Electron startup helper")

    resources = tmp_path / "resources"
    backend = resources / "backend"
    backend.mkdir(parents=True)
    (backend / ".ptc-enabled").write_text("enabled\n", encoding="ascii")
    helper = PROJECT_ROOT / "jiuwenswarm" / "channels" / "desktop" / "electron" / "ptc_runtime.cjs"
    script = (
        "const { applyPackagedPtcEnvironment } = require(%s);"
        "const result = applyPackagedPtcEnvironment(%s, { isPackaged: true, resourcesPath: %s });"
        "process.stdout.write(JSON.stringify(result));"
        % (
            json.dumps(str(helper)),
            json.dumps({PTC_ENV_VAR: "false", PTC_STORE_ENV_VAR: "false"}),
            json.dumps(str(resources)),
        )
    )
    result = subprocess.run([node, "-e", script], check=False, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout == '{"JIUWENSWARM_PTC_ENABLED":"false","JIUWENSWARM_PTC_STORE_ENABLED":"false"}'


def test_frozen_entry_ptc_marker_enables_backend_environment(tmp_path: Path, monkeypatch) -> None:
    package_dir = tmp_path / "package"
    package_dir.mkdir()
    (package_dir / ".ptc-enabled").write_text("enabled\n", encoding="ascii")
    entry_path = PROJECT_ROOT / "scripts" / "jiuwenswarm_exe_entry.py"
    spec = importlib.util.spec_from_file_location("jiuwenswarm_exe_entry_test", entry_path)
    assert spec and spec.loader
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)

    monkeypatch.delenv(PTC_ENV_VAR, raising=False)
    monkeypatch.delenv(PTC_STORE_ENV_VAR, raising=False)
    entry._apply_packaged_ptc_environment(package_dir / "workswarm.exe")

    assert os.environ[PTC_ENV_VAR] == "true"
    assert os.environ[PTC_STORE_ENV_VAR] == "true"


def test_frozen_entry_ptc_marker_replaces_blank_environment_values(tmp_path: Path, monkeypatch) -> None:
    package_dir = tmp_path / "package"
    package_dir.mkdir()
    (package_dir / ".ptc-enabled").write_text("enabled\n", encoding="ascii")
    entry_path = PROJECT_ROOT / "scripts" / "jiuwenswarm_exe_entry.py"
    spec = importlib.util.spec_from_file_location("jiuwenswarm_exe_entry_blank_test", entry_path)
    assert spec and spec.loader
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)

    monkeypatch.setenv(PTC_ENV_VAR, " \t")
    monkeypatch.setenv(PTC_STORE_ENV_VAR, "\n")
    entry._apply_packaged_ptc_environment(package_dir / "workswarm.exe")

    assert os.environ[PTC_ENV_VAR] == "true"
    assert os.environ[PTC_STORE_ENV_VAR] == "true"
