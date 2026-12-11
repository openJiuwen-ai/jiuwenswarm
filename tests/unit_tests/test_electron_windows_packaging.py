"""Windows Electron frozen validation and upgrade ordering regressions."""

import ast
import json
import logging
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.update_shutdown import (
    complete_shutdown_receipt,
    create_shutdown_receipt,
    require_clean_shutdown,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(sys.platform != "win32", reason="executes PowerShell installer discovery")
@pytest.mark.parametrize("scenario, expected", [
    ("existing7", "compiler ready"),
    ("existing6", "compiler ready"),
    ("install", "compiler ready"),
    ("install-failed", "installation failed"),
    ("absent", "ISCC.exe was not found"),
])
def test_inno_setup_bootstrap_reuses_shared_installer(tmp_path, scenario, expected):
    source = (ROOT / "scripts/build-electron-exe.ps1").read_text(encoding="utf-8")
    start = source.index("$Iscc = Resolve-InnoSetupCompiler")
    # Payload construction has separate helpers and is not part of compiler discovery.
    fragment = source[start:source.index("$PayloadRoot =", start)]
    assert "Install-InnoSetup7" in fragment
    script = tmp_path / "bootstrap.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()\n"
        f"$scenario = '{scenario}'\n"
        "$script:installCalls = 0\n"
        "function Resolve-InnoSetupCompiler {\n"
        "if ($scenario -eq 'existing7') { return 'C:\\Program Files\\Inno Setup 7\\ISCC.exe' }\n"
        "if ($scenario -eq 'existing6') { return 'C:\\Program Files (x86)\\Inno Setup 6\\ISCC.exe' }\n"
        "if (($scenario -eq 'install') -and ($script:installCalls -gt 0)) {\n"
        "return 'C:\\Program Files\\Inno Setup 7\\ISCC.exe'\n"
        "}\n"
        "return $null\n"
        "}\n"
        "function Install-InnoSetup7 {\n"
        "$script:installCalls++\n"
        "if ($scenario -eq 'install-failed') { throw 'Inno Setup 7.1.1 installation failed (exit code 7).' }\n"
        "}\n"
        "function Test-InnoSetup7OrNewer { param($IsccPath) return $true }\n"
        "try {\n" + fragment +
        "\nif (-not $Iscc) { throw 'missing compiler' }\n"
        "if (($scenario -eq 'existing7') -and ($Iscc -notmatch 'Inno Setup 7')) { throw 'did not prefer Inno Setup 7' }\n"
        "if (($scenario -eq 'existing6') -and ($Iscc -notmatch 'Inno Setup 6')) { throw 'did not fall back to Inno Setup 6' }\n"
        "if (($scenario -eq 'existing7' -or $scenario -eq 'existing6') -and $script:installCalls -ne 0) { throw 'unnecessary install' }\n"
        "if (($scenario -eq 'install' -or $scenario -eq 'absent') -and $script:installCalls -ne 1) { throw 'installer not invoked once' }\n"
        "Write-Output 'compiler ready'\n"
        "} catch { Write-Output $_.Exception.Message; exit 1 }\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [shutil.which("pwsh") or "powershell", "-NoProfile", "-File", str(script)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == (0 if scenario in {"existing7", "existing6", "install"} else 1), result.stdout + result.stderr
    assert expected in result.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="executes a PowerShell build gate")
@pytest.mark.parametrize("exit_code", [0, 7])
def test_gateway_build_gate_runs_frozen_exe_and_stops_on_failure(tmp_path, exit_code):
    source = (ROOT / "scripts/build-electron-exe.ps1").read_text(encoding="utf-8")
    start = source.index("    $GatewayVerifier =")
    end = source.index("    $A2UIVerifier =", start)
    assert source.index("if (-not $FrontendOnly) {", source.index("$ShellExeName =")) < start
    assert end < source.index("# ── 5.")
    script = tmp_path / "verify.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()\n"
        "$ProjectRoot = 'C:\\build with spaces'\n"
        "$FrozenExe = 'C:\\frozen backend\\workswarm.exe'\n"
        "$BuildErrorLogName = 'error.log'\n"
        "function uv {\n"
        "if ($args.Count -ne 6) { throw 'bad argument count' }\n"
        "if (($args[0..2] -join ' ') -cne 'run --no-sync python') { throw 'bad launcher' }\n"
        "if ($args[3] -cne 'C:\\build with spaces\\scripts\\verify_gateway_adapter_bundle.py') { throw 'split verifier path' }\n"
        "if ($args[4] -cne '--executable' -or $args[5] -cne $FrozenExe) { throw 'split executable path' }\n"
        f"$global:LASTEXITCODE = {exit_code}\n"
        "}\ntry {\n" + source[start:end] +
        "\nWrite-Output 'gate passed'\n} catch { Write-Output $_; exit 1 }\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [shutil.which("pwsh") or "powershell", "-NoProfile", "-File", str(script)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == (1 if exit_code else 0), result.stdout + result.stderr
    assert ("Frozen Gateway adapter bundle verification failed" if exit_code else "gate passed") in result.stdout


def test_only_legacy_admin_migration_waits_until_install_confirmation():
    source = (ROOT / "scripts/installer-electron.iss").read_text(encoding="utf-8")
    assert "function InitializeSetup" not in source
    prepare = source[source.index("function PrepareToInstall"):]
    assert "RunLegacyAdminUninstaller(AdminUninstaller)" in prepare
    assert "GetLegacyUserUninstaller" not in source
    assert "UserUninstaller" not in source
    assert "Result := '';" in prepare
    assert "Result := False" not in prepare
    admin = source[source.index("function RunLegacyAdminUninstaller("):source.index("function PrepareToInstall(")]
    assert admin.index("ShellExec('runas', ExePath") < admin.index("WaitForLegacyAdminUninstall(ExePath)")
    wait = source[source.index("function WaitForLegacyAdminUninstall("):source.index("function RunLegacyAdminUninstaller(")]
    assert "LegacyAdminUninstallEntryExists()" in wait
    assert "not FileExists(ExePath)" in wait


def test_legacy_user_upgrade_reuses_app_id_and_previous_install_location():
    old = (ROOT / "scripts/installer.iss").read_text(encoding="utf-8")
    electron = (ROOT / "scripts/installer-electron.iss").read_text(encoding="utf-8")
    old_app_id = next(line for line in old.splitlines() if line.startswith("AppId="))
    setup = electron.split("[Setup]", 1)[1]
    app_ids = setup.split("#ifdef BuildInstallerId", 1)[1].split("#endif", 1)[0]
    branded, standard = app_ids.split("#else")
    assert branded.strip() == "AppId={#BuildInstallerId}"
    assert standard.strip() == old_app_id
    assert "DefaultDirName={localappdata}\\Programs\\{#MyAppName}" in electron
    assert "UsePreviousAppDir=yes" in electron
    assert "LegacyUserInstallDir" not in electron


@pytest.mark.parametrize("installer_id", [None, "com.openjiuwen.mindagent.desktop"])
def test_release_installation_id_for_each_packager(tmp_path, monkeypatch, capsys, installer_id):
    from scripts.mindagent.prepare_release import main

    release = json.loads((ROOT / "scripts/mindagent/desktop-release-plain.json").read_text(encoding="utf-8"))
    if installer_id is not None:
        release["installationId"] = installer_id
    manifest = tmp_path / "release.json"
    manifest.write_text(json.dumps(release), encoding="utf-8")
    release_args = ["--release", str(manifest)]
    monkeypatch.setattr(sys, "argv", ["prepare_release", str(tmp_path), str(tmp_path / "win"), *release_args])
    main()
    metadata = json.loads(capsys.readouterr().out)
    if installer_id is None:
        assert "installationId" not in metadata
    else:
        assert metadata["installationId"] == installer_id
    monkeypatch.setattr(sys, "argv", [
        "prepare_release", str(tmp_path), str(tmp_path / "mac"), *release_args, "--emit-shell",
    ])
    main()
    assert f"installation_id={installer_id or 'com.workswarm.desktop'}" in capsys.readouterr().out.splitlines()


@pytest.mark.skipif(not (shutil.which("pwsh") or shutil.which("powershell")), reason="requires PowerShell")
@pytest.mark.parametrize("overrides, expected", [
    ({}, []),
    ({"installationId": "com.openjiuwen.mindagent.desktop"}, ["/DBuildInstallerId=com.openjiuwen.mindagent.desktop"]),
    ({"installationId": "invalid id"}, None),
    ({"installationId": None}, None),
])
def test_windows_packager_passes_only_explicit_valid_installer_ids(tmp_path, overrides, expected):
    source = (ROOT / "scripts/build-electron-exe.ps1").read_text(encoding="utf-8")
    metadata_block = source[source.index("$ProductMetadata = $null"):source.index("[Console]::OutputEncoding")]
    start = source.index("$IsccArguments = @(")
    arguments_block = source[start:source.index("if ($DoSign)", start)]
    metadata_file = tmp_path / "product.json"
    metadata = {"name": "WorkSwarm", "windowsIcon": "logo.ico", **overrides}
    metadata_file.write_text(json.dumps(metadata), encoding="utf-8")
    script = tmp_path / "installer-id.ps1"
    script.write_text(
        "param([string]$ProductMetadataFile)\n" + metadata_block + arguments_block +
        "\n$IsccArguments -like '/DBuildInstallerId=*'\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [shutil.which("pwsh") or "powershell", "-NoProfile", "-File", str(script), str(metadata_file)],
        capture_output=True, text=True, errors="replace", check=False,
    )
    if expected is None:
        assert result.returncode != 0
        assert "Invalid Windows installer ID" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == expected


def test_electron_upgrade_replaces_stale_resources_and_matches_legacy_close_policy():
    old = (ROOT / "scripts/installer.iss").read_text(encoding="utf-8")
    electron = (ROOT / "scripts/installer-electron.iss").read_text(encoding="utf-8")
    assert 'Type: filesandordirs; Name: "{app}\\resources"' in old
    for app_path in ("resources", "_internal", "runtime"):
        assert (
            f'Type: filesandordirs; Name: "{{app}}\\{app_path}"; '
            "Check: IsExistingPerUserInstallDir"
        ) in electron
    cleanup_check = electron[
        electron.index("function IsExistingPerUserInstallDir("):
        electron.index("function TryFallbackUninstaller(")
    ]
    assert "TryRegUninstaller(HKCU" in cleanup_check
    assert "'InstallLocation'" in cleanup_check
    assert "ExpandConstant('{app}')" in cleanup_check
    assert "HKLM" not in cleanup_check
    assert "CloseApplications=yes" in old and "CloseApplications=yes" in electron


def test_normal_upgrade_does_not_run_uninstall_config_cleanup():
    old = (ROOT / "scripts/installer.iss").read_text(encoding="utf-8")
    electron = (ROOT / "scripts/installer-electron.iss").read_text(encoding="utf-8")
    assert '--desktop-reset-external-cli-config' in old
    assert "BackupLegacyUserConfig" not in electron
    assert "RestoreLegacyUserConfig" not in electron
    assert "WaitForLegacyUserUninstall" not in electron
    uninstall_run = electron[electron.index("[UninstallRun]"):electron.index("[Icons]")]
    old_uninstall_run = old[old.index("[UninstallRun]"):old.index("[Icons]")]
    assert 'Filename: "{app}\\resources\\backend\\{#BackendExecutableName}"' in uninstall_run
    assert 'Filename: "{app}\\{#MyAppExeName}"' not in uninstall_run
    assert '--desktop-reset-external-cli-config' in uninstall_run
    assert 'RunOnceId: "ResetExternalCliConfig"' in old_uninstall_run
    assert 'RunOnceId: "ResetExternalCliConfig"' in uninstall_run
    prepare = electron[electron.index("function PrepareToInstall"):]
    assert '--desktop-reset-external-cli-config' not in prepare


def test_uninstall_takes_the_office_add_ins_back_out():
    old = (ROOT / "scripts/installer.iss").read_text(encoding="utf-8")
    electron = (ROOT / "scripts/installer-electron.iss").read_text(encoding="utf-8")
    entry = (ROOT / "scripts/jiuwenswarm_exe_entry.py").read_text(encoding="utf-8")
    for script in (old, electron):
        uninstall_run = script[script.index("[UninstallRun]"):script.index("[Icons]")]
        assert "--desktop-remove-office-addins" in uninstall_run
        assert 'RunOnceId: "RemoveOfficeAddins"' in uninstall_run
    prepare = electron[electron.index("function PrepareToInstall"):]
    assert "--desktop-remove-office-addins" not in prepare
    assert "_pop_flag(_DESKTOP_REMOVE_OFFICE_ADDINS)" in entry and "remove_all(get_user_workspace_dir())" in entry


@pytest.mark.parametrize("receipt_state", ["ok", "missing", "pending", "failed"])
def test_windows_update_helper_waits_then_launches_interactive_installer(tmp_path, receipt_state):
    # Isolate the real helper function from optional GUI imports.
    source = (ROOT / "jiuwenswarm/channels/desktop/desktop_app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_launch_windows_installer_helper")
    events = []

    def port_released(_host, port, **_kwargs):
        events.append(("port", port))
        return True

    env = {
        "Path": Path, "logger": logging.getLogger(__name__),
        "BACKEND_PORT": 19000, "FRONTEND_PORT": 5173,
        "BACKEND_HOST": "127.0.0.1", "FRONTEND_HOST": "127.0.0.1",
        "wait_for_pid_exit": lambda pid: events.append(("parent", pid)),
        "require_clean_shutdown": require_clean_shutdown,
        "_shutdown_runtime_before_update": lambda: events.append(("worker", "closed")),
        "_wait_for_port_release": port_released,
        "subprocess": SimpleNamespace(DEVNULL=-3, Popen=lambda args, **kw: events.append(("launch", args, kw))),
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), "helper", "exec"), env)
    target = tmp_path / "WorkSwarm setup.exe"
    receipt = tmp_path / "missing.result"
    if receipt_state != "missing":
        receipt = create_shutdown_receipt(tmp_path)
        if receipt_state in {"ok", "failed"}:
            complete_shutdown_receipt(receipt, ok=receipt_state == "ok")
    if receipt_state != "ok":
        with pytest.raises(RuntimeError, match="Update refused"):
            env[function.name](str(target), "WorkSwarm.exe", 123, 19001, 5174,
                               shutdown_receipt=str(receipt))
        assert events == [("parent", 123)]
        return
    env[function.name](str(target), "WorkSwarm.exe", 123, 19001, 5174,
                       shutdown_receipt=str(receipt))
    assert events[:4] == [("parent", 123), ("worker", "closed"), ("port", 19001), ("port", 5174)]
    assert events[4] == ("launch", [str(target.resolve())], {"stdout": -3, "stderr": -3})
