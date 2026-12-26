"""Windows npm preservation and path resolution regressions."""

import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import windows_cli_paths as paths
from jiuwenswarm.common import config, windows_upgrade_config


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "preserve-windows-cli.ps1"


def _append_probed_executable(path: Path, content: bytes) -> None:
    """Wait for a temporary Windows image lock before mutating a test fixture."""
    deadline = time.monotonic() + 5
    while True:
        try:
            stream = path.open("ab")
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
        else:
            with stream:
                stream.write(content)
            return


def _inno_setup_compiler() -> Path | None:
    candidates = [
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Inno Setup 7/ISCC.exe",
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Inno Setup 7/ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Inno Setup 7/ISCC.exe",
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Inno Setup 6/ISCC.exe",
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Inno Setup 6/ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Inno Setup 6/ISCC.exe",
    ]
    return next((path for path in candidates if path.is_file()), None)


@pytest.fixture
def windows_environment(tmp_path, monkeypatch):
    root = tmp_path / "data" / "runtime" / "npm"
    root.mkdir(parents=True)
    monkeypatch.setattr(paths, "windows_npm_root", lambda: root)
    # Replace the module reference, not the process-wide os.name used by pathlib.
    environment = {"PATH": str(tmp_path / "system-node"), "NPM_CONFIG_USERCONFIG": str(tmp_path / "absent.npmrc")}
    monkeypatch.setattr(paths, "os", SimpleNamespace(name="nt", environ=environment, path=os.path, pathsep=os.pathsep))
    return root, environment


def test_missing_configured_cli_maps_to_preserved_tree_only(windows_environment, tmp_path):
    root, _ = windows_environment
    old = tmp_path / "app" / "runtime" / "node-runtime"
    saved = root / "preserved" / "snapshot"
    active = root / "installed" / "snapshot" / "prefix"
    target = active / "node_modules" / ".bin" / "claude.cmd"
    target.parent.mkdir(parents=True)
    saved.mkdir(parents=True)
    target.write_text("retained entry")
    (saved / "mapping.json").write_text(json.dumps({"schema": 1, "source": str(old), "target": str(active)}))
    original = old / "node_modules" / ".bin" / "claude.cmd"
    assert paths.resolve_preserved_cli_path(str(original)) == str(target)
    assert paths.resolve_preserved_cli_path(str(tmp_path / "custom" / "claude.cmd")) == str(tmp_path / "custom" / "claude.cmd")
    original.parent.mkdir(parents=True)
    original.write_text("new user installation")
    assert paths.resolve_preserved_cli_path(str(original)) == str(original)


def test_invalid_manifests_and_traversal_do_not_redirect(windows_environment, tmp_path):
    root, _ = windows_environment
    saved = root / "preserved" / "snapshot"
    saved.mkdir(parents=True)
    manifest = saved / "mapping.json"
    original = str(tmp_path / "old" / "cli.cmd")
    for value in ([], {"schema": 99}, {"schema": 1, "source": None}):
        manifest.write_text(json.dumps(value))
        assert paths.resolve_preserved_cli_path(original) == original
    manifest.write_text("not json")
    assert paths.resolve_preserved_cli_path(original) == original
    outside = tmp_path / "unrelated"
    outside.mkdir()
    (outside / "cli.cmd").touch()
    manifest.write_text(json.dumps({"schema": 1, "source": str(tmp_path / "old"), "target": str(outside)}))
    assert paths.resolve_preserved_cli_path(original) == original


def test_preserved_commands_are_available_with_stale_parent_path(windows_environment, tmp_path):
    root, environment = windows_environment
    saved = root / "preserved" / "snapshot"
    active = root / "installed" / "snapshot" / "prefix"
    (active / "node_modules" / ".bin").mkdir(parents=True)
    saved.mkdir(parents=True)
    (saved / "mapping.json").write_text(json.dumps({"schema": 1, "source": str(tmp_path / "old"), "target": str(active)}))
    paths.configure_windows_npm_environment()
    assert str(active) in environment["PATH"].split(os.pathsep)
    assert str(active / "node_modules" / ".bin") in environment["PATH"].split(os.pathsep)


def test_managed_prefix_uses_only_npm_wrappers_before_bundled_node(windows_environment):
    root, environment = windows_environment
    (root / "global").mkdir()
    (root / "global" / "node.exe").write_bytes(b"node")
    (root / "bin").mkdir()
    system_path = environment["PATH"]
    paths.configure_windows_npm_environment()
    assert environment["NPM_CONFIG_PREFIX"] == str(root / "global")
    assert environment["PATH"].split(os.pathsep) == [str(root / "bin"), system_path, str(root / "global")]
    # Repeated process initialization is idempotent.
    environment["PATH"] = str(root / "bundled-node") + os.pathsep + environment["PATH"]
    paths.configure_windows_npm_environment()
    assert environment["PATH"].split(os.pathsep).count(str(root / "bin")) == 1
    assert environment["PATH"].split(os.pathsep)[0] == str(root / "bin")


@pytest.mark.parametrize("source", ["environment", "npmrc"])
def test_custom_external_prefix_is_preserved(windows_environment, tmp_path, source):
    root, environment = windows_environment
    (root / "global").mkdir()
    (root / "global" / "node.exe").touch()
    custom = str(tmp_path / "custom tools")
    original_path = environment["PATH"]
    if source == "environment":
        environment["NPM_CONFIG_PREFIX"] = custom
    else:
        config = tmp_path / "custom.npmrc"
        config.write_text("# keep custom prefix\nprefix  =  " + custom + "\n")
        environment["NPM_CONFIG_USERCONFIG"] = str(config)
    paths.configure_windows_npm_environment()
    assert environment["PATH"] == original_path
    assert environment.get("NPM_CONFIG_PREFIX") == (custom if source == "environment" else None)


def test_prefix_inside_electron_install_is_redirected(windows_environment, tmp_path, monkeypatch):
    root, environment = windows_environment
    (root / "global").mkdir()
    (root / "global" / "node.exe").touch()
    app = tmp_path / "app"
    monkeypatch.setattr(paths, "sys", SimpleNamespace(executable=str(app / "resources" / "backend" / "workswarm.exe")))
    environment["NPM_CONFIG_PREFIX"] = str(app / "runtime" / "node-runtime")
    paths.configure_windows_npm_environment()
    assert environment["NPM_CONFIG_PREFIX"] == str(root / "global")


def test_legacy_install_prefix_is_redirected_and_new_generation_has_priority(windows_environment, tmp_path):
    root, environment = windows_environment
    (root / "global").mkdir()
    (root / "global" / "node.exe").touch()
    old = tmp_path / "former Program Files install" / "runtime" / "node-runtime"
    generations = []
    for index in range(2):
        active = root / "installed" / str(index) / "prefix"
        active.mkdir(parents=True)
        saved = root / "preserved" / str(index) / "mapping.json"
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps({"schema": 1, "source": str(old), "target": str(active)}))
        os.utime(saved, (100 + index, 100 + index))
        generations.append(str(active))
    environment["PATH"] = os.pathsep.join(["before", generations[0], "after"])
    environment["NPM_CONFIG_PREFIX"] = str(old)
    paths.configure_windows_npm_environment()
    assert environment["NPM_CONFIG_PREFIX"] == str(root / "global")
    assert environment["PATH"].split(os.pathsep)[:5] == ["before", str(root / "global"), generations[1], generations[0], "after"]


def test_new_global_command_wins_over_preserved_copy_without_shadowing_bundled_node(windows_environment, tmp_path):
    root, environment = windows_environment
    bundled = Path(environment["PATH"])
    bundled.mkdir()
    (bundled / "node.exe").write_bytes(b"bundled node")
    prefix = root / "global"
    prefix.mkdir()
    (prefix / "node.exe").write_bytes(b"pinned node")
    (prefix / "example.cmd").write_text("@echo new global version\n")
    active = root / "installed" / "snapshot" / "prefix"
    active.mkdir(parents=True)
    (active / "example.cmd").write_text("@echo old preserved version\n")
    # POSIX shutil.which requires executable fixtures even for Windows filenames.
    for command in (bundled / "node.exe", prefix / "node.exe", prefix / "example.cmd", active / "example.cmd"):
        command.chmod(command.stat().st_mode | 0o111)
    mapping = root / "preserved" / "snapshot" / "mapping.json"
    mapping.parent.mkdir(parents=True)
    mapping.write_text(json.dumps({"schema": 1, "source": str(tmp_path / "old"), "target": str(active)}))
    environment["PATH"] += os.pathsep + str(active) + os.pathsep + str(prefix)
    paths.configure_windows_npm_environment()
    assert shutil.which("example.cmd", path=environment["PATH"]) == str(prefix / "example.cmd")
    assert shutil.which("node.exe", path=environment["PATH"]) == str(bundled / "node.exe")
    expected = environment["PATH"]
    paths.configure_windows_npm_environment()
    assert environment["PATH"] == expected


@pytest.fixture
def preservation_runner(tmp_path):
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    # Run the real script with only its registry handle replaced by an in-memory
    # object. No test writes HKCU Environment or touches the real user prefix.
    fake_registry = """
$script:registry=[pscustomobject]@{value=$env:TEST_ORIGINAL_PATH}
$script:registry | Add-Member ScriptMethod GetValue { param($n,$d,$o) $this.value }
$script:registry | Add-Member ScriptMethod GetValueNames { @('Path') }
$script:registry | Add-Member ScriptMethod GetValueKind { param($n) [Microsoft.Win32.RegistryValueKind]$env:TEST_PATH_KIND }
$script:registry | Add-Member ScriptMethod SetValue { param($n,$v,$k) $this.value=$v; [IO.File]::WriteAllText($env:TEST_PATH_RESULT,$v) }
$script:registry | Add-Member ScriptMethod Dispose { }
"""
    text = SCRIPT.read_text(encoding="utf-8")
    text = text.replace("$ErrorActionPreference = 'Stop'", "$ErrorActionPreference = 'Stop'\n" + fake_registry)
    registry_call = "[Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')"
    assert text.count(registry_call) == 1
    text = text.replace(registry_call, "$script:registry")
    script = tmp_path / "preserve.ps1"
    script.write_text(text, encoding="utf-8")
    data = tmp_path / "user data 测试"
    path_result = tmp_path / "user-path.txt"

    def run(app, *, mode="Preserve", original_path="%USERPROFILE%\\tools;;C:\\existing;C:\\existing",
            data_dir=None, progress_path=None, report_name="report.json", replacing_electron_node=False,
            prepare_overlay=False, bundled_node_layout=None, path_kind="ExpandString"):
        report = tmp_path / report_name
        env = os.environ.copy()
        env.pop("PSModulePath", None)
        env["JIUWENSWARM_DATA_DIR"] = str(data_dir or data)
        env["TEST_ORIGINAL_PATH"] = original_path
        env["TEST_PATH_KIND"] = path_kind
        env["TEST_PATH_RESULT"] = str(path_result)
        arguments = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), "-InstallDir", str(app), "-Mode", mode, "-ReportPath", str(report)]
        if progress_path is not None:
            arguments += ["-ProgressPath", str(progress_path)]
        if replacing_electron_node:
            arguments.append("-ReplacingElectronNode")
        if prepare_overlay:
            arguments.append("-PreparingElectronNodeOverlay")
        if bundled_node_layout:
            arguments += ["-BundledNodeLayout", bundled_node_layout]
        completed = subprocess.run(
            arguments,
            env=env, capture_output=True, text=True, errors="replace", timeout=60,
        )
        return completed, report, data / "runtime" / "npm", path_result

    run.script = script
    return run


def _prefix(app, layout="runtime/node-runtime"):
    prefix = app / layout
    (prefix / "node_modules" / "npm" / "bin").mkdir(parents=True)
    (prefix / "node.exe").write_bytes(b"fixture node")
    (prefix / "node_modules" / "npm" / "bin" / "npm-cli.js").write_text("npm fixture")
    (prefix / "node_modules" / "npm" / "bin" / "npx-cli.js").write_text("npx fixture")
    (prefix / "node_modules/npm/lib").mkdir()
    (prefix / "node_modules/npm/lib/cli.js").write_text("npm CLI implementation")
    (prefix / "node_modules" / "shared-dependency").mkdir()
    (prefix / "node_modules" / "shared-dependency" / "index.js").write_text("module.exports='dependency retained'")
    (prefix / "node_modules" / "@example" / "cli").mkdir(parents=True)
    (prefix / "node_modules" / "@example" / "cli" / "index.js").write_text("console.log(require('shared-dependency'))")
    (prefix / "node_modules" / ".bin").mkdir()
    (prefix / "node_modules" / ".bin" / "example.cmd").write_text(
        '@echo off\n"%~dp0..\\..\\node.exe" "%~dp0..\\@example\\cli\\index.js" %*\n'
    )
    (prefix / "example.cmd").write_text(
        '@echo off\n"%~dp0node.exe" "%~dp0node_modules\\@example\\cli\\index.js" %*\n'
    )
    (prefix / "unknown-user-file").write_text("must not be dropped")
    return prefix


@pytest.mark.parametrize("mode", ["Preserve", "Initialize"])
def test_preservation_progress_does_not_change_verified_result(tmp_path, preservation_runner, mode):
    app = tmp_path / "app"
    source = _prefix(app)
    progress = tmp_path / "progress.txt"
    result, report, root, _ = preservation_runner(app, mode=mode, progress_path=progress)
    assert result.returncode == 0, result.stderr
    record = json.loads(report.read_text(encoding="utf-8"))
    retained = Path(record["mappings"][0]["backup"]) if mode == "Preserve" else root / "global"
    assert progress.read_text(encoding="utf-8").splitlines() == ["100", "CLI environment ready.", ""]
    assert (retained / "unknown-user-file").read_bytes() == (source / "unknown-user-file").read_bytes()
    assert not progress.with_suffix(".txt.new").exists()


def test_progress_write_failure_does_not_skip_backup_verification(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    progress = tmp_path / "missing-directory" / "progress.txt"
    result, report, _, _ = preservation_runner(app, progress_path=progress)
    assert result.returncode == 0, result.stderr
    backup = Path(json.loads(report.read_text(encoding="utf-8"))["mappings"][0]["backup"])
    (backup / "unknown-user-file").write_text("corrupted backup")
    result, report, _, _ = preservation_runner(app, progress_path=progress)
    assert result.returncode != 0
    assert "incomplete or changed" in report.read_text(encoding="utf-8")
    assert (source / "unknown-user-file").read_text() == "must not be dropped"


@pytest.mark.parametrize("layout", ["runtime/external-cli", "resources/backend/runtime/external-cli"])
def test_sdk_preservation_is_complete_stable_and_repeatable(tmp_path, preservation_runner, layout):
    app = tmp_path / "old app"
    source = app / layout / "claude" / "site-packages"
    (source / "claude_agent_sdk" / "_bundled").mkdir(parents=True)
    (source / "claude_agent_sdk" / "_bundled" / "claude.exe").write_bytes(b"native fixture")
    (source / ".jiuwenswarm-runtime.json").write_text('{"agent":"claude"}')
    (source / "sdk.dist-info").mkdir()
    (source / "sdk.dist-info" / "METADATA").write_text("vendor metadata")
    result, report, npm, user_path = preservation_runner(app)
    assert result.returncode == 0, report.read_text(encoding="utf-8") + result.stderr
    record = json.loads(report.read_text(encoding="utf-8"))["sdk_mappings"][0]
    target = npm.parent / "external-cli" / "claude" / "site-packages"
    assert Path(record["target"]) == target
    assert (target / "sdk.dist-info" / "METADATA").read_text() == "vendor metadata"
    assert not user_path.exists(), "SDK imports must not modify user PATH"
    (target / "sdk.dist-info" / "METADATA").write_text("new stable installation")
    again, _, _, _ = preservation_runner(app)
    assert again.returncode == 0
    assert (target / "sdk.dist-info" / "METADATA").read_text() == "new stable installation"
    assert (Path(record["backup"]) / "sdk.dist-info" / "METADATA").read_text() == "vendor metadata"
    assert len(list((npm.parent / "external-cli-preserved").glob("*/manifest.json"))) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_upgrade_snapshot_rejects_invalid_ciphertext():
    import base64
    from jiuwenswarm.common import windows_upgrade_config

    with pytest.raises(ValueError):
        windows_upgrade_config._decrypt_snapshot("not valid base64!")
    with pytest.raises(OSError) as error:
        windows_upgrade_config._decrypt_snapshot(base64.b64encode(b"not a DPAPI blob").decode("ascii"))
    assert error.value.winerror != 0


def _run_frozen_restore(data):
    entry = ROOT / "scripts" / "jiuwenswarm_exe_entry.py"
    # Run in a fresh interpreter so the config import cannot reuse an initialized logger.
    probe = """
import runpy, sys
import pywintypes  # The source interpreter uses the venv layout before emulating frozen mode.
from pathlib import Path
entry = sys.argv[1]
sys.argv = [entry, "--desktop-restore-upgrade-config"]
sys.frozen = True
def guard(event, args):
    if event == "import" and args[0] == "jiuwenswarm.common.windows_cli_paths":
        raise AssertionError("restore initialized the npm runtime")
    if event == "os.mkdir" and Path(args[0]).name in {".logs", "logs"}:
        raise OSError(448, "restore touched an application log directory", args[0])
sys.addaudithook(guard)
runpy.run_path(entry, run_name="__main__")
"""
    env = {**os.environ, "JIUWENSWARM_DATA_DIR": str(data), "PYTHONPATH": str(ROOT)}
    result = subprocess.run([sys.executable, "-c", probe, str(entry)], cwd=ROOT, env=env,
                            capture_output=True, text=True, errors="replace", timeout=60)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Setup child process")
def test_frozen_restore_skips_app_bootstrap_and_log_directories(tmp_path):
    marker = tmp_path / "agent" / "existing-session"
    marker.parent.mkdir()
    marker.write_bytes(b"legacy")
    _run_frozen_restore(tmp_path)
    assert marker.read_bytes() == b"legacy"
    assert not (tmp_path / "profile" / "agent" / marker.name).exists()


@pytest.mark.parametrize("concurrent_change", [False, True])
def test_legacy_uninstaller_config_reset_is_recovered_without_overwriting_changes(tmp_path, preservation_runner, monkeypatch, concurrent_change):

    app = tmp_path / "old admin app"
    _, _, npm, _ = preservation_runner(app)
    data = npm.parent.parent
    config_file = data / "config/config.yaml"
    config_file.parent.mkdir()
    config_file.write_text(
        "# preserve user comments\nmodel:\n  api_key: fixture-secret-do-not-print\nmodes:\n  team:\n    jiuwen_team:\n      external_cli_agents:\n        claude:\n          enabled: true\n          cli_path: ''\n      external_transport:\n        port: 8765\n", encoding="utf-8",
    )
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", config_file)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_user_workspace_dir", lambda: data)
    original = config.load_yaml_round_trip(config_file)
    preserved, report, _, _ = preservation_runner(app, mode="PreserveConfig")
    assert preserved.returncode == 0, report.read_text(encoding="utf-8")
    pending = data / "runtime/upgrade-config/pending.json"
    assert "fixture-secret" not in pending.read_text(encoding="utf-8")
    initialized, init_report, _, _ = preservation_runner(app, mode="Initialize")
    assert initialized.returncode == 0, init_report.read_text(encoding="utf-8")
    assert not init_report.with_suffix(".json.no-config-restore").exists()
    repeated, report, _, _ = preservation_runner(app, mode="PreserveConfig")
    assert repeated.returncode == 0, report.read_text(encoding="utf-8")
    # Exercise the real old backend reset operation, without launching an app.
    config.reset_external_cli_agents_in_config()
    if concurrent_change:
        with config_file.open("a", encoding="utf-8") as stream:
            stream.write("new_setting: user change\n")
        before = config_file.read_bytes()
        with pytest.raises(RuntimeError, match="Configuration changed"):
            windows_upgrade_config.restore_legacy_upgrade_config()
        assert config_file.read_bytes() == before
        assert pending.is_file()
    else:
        _run_frozen_restore(data)
        assert config.load_yaml_round_trip(config_file) == original
        assert "# preserve user comments" in config_file.read_text(encoding="utf-8")
        assert not pending.exists()
        windows_upgrade_config.restore_legacy_upgrade_config()


def test_sdk_cli_path_mapping_requires_a_compatible_managed_target(windows_environment, tmp_path, monkeypatch):
    from jiuwenswarm.common import external_cli_runtime

    npm, _ = windows_environment
    source = tmp_path / "old/runtime/external-cli/claude/site-packages"
    target = npm.parent / "external-cli/claude/site-packages"
    executable = target / "claude_agent_sdk/_bundled/claude.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    record = npm.parent / "external-cli-preserved/snapshot/mapping.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"schema": 1, "source": str(source), "target": str(target)}))
    old = str(source / "claude_agent_sdk/_bundled/claude.exe")
    monkeypatch.setattr(external_cli_runtime, "get_external_cli_runtime_status", lambda _name: {"runtime_state": "current"})
    assert paths.resolve_preserved_cli_path(old) == str(executable)
    monkeypatch.setattr(external_cli_runtime, "get_external_cli_runtime_status", lambda _name: {"runtime_state": "update_required"})
    assert paths.resolve_preserved_cli_path(old) == old


@pytest.mark.parametrize("kind", ["npm", "sdk"])
def test_settings_detect_and_enable_a_migrated_explicit_cli(windows_environment, tmp_path, monkeypatch, kind):
    from copy import deepcopy
    from jiuwenswarm.common import custom_agent_runtime, external_cli_runtime
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers

    npm, _ = windows_environment
    monkeypatch.setattr(custom_agent_runtime, "custom_agents_root", lambda: tmp_path / "custom-agents")
    if kind == "sdk":
        source = tmp_path / "old/runtime/external-cli/claude/site-packages"
        target = npm.parent / "external-cli/claude/site-packages"
        record = npm.parent / "external-cli-preserved/snapshot/mapping.json"
        monkeypatch.setattr(external_cli_runtime, "get_external_cli_runtime_status", lambda _name: {"runtime_state": "current"})
    else:
        source = tmp_path / "old/runtime/node-runtime"
        target = npm / "installed/snapshot/prefix"
        record = npm / "preserved/snapshot/mapping.json"
    executable = target / "claude.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"schema": 1, "source": str(source), "target": str(target)}))
    requested = str(source / "claude.exe")
    raw = {"modes": {"team": {"jiuwen_team": {"external_cli_agents": [{"cli_agent": "claude", "cli_path": requested}]}}}}
    original = deepcopy(raw)
    probes = []

    def version(_agent, executable_path):
        probes.append(executable_path)
        return "2.1.999 (Claude Code)", ""

    # SDK 门控桩：结果不依赖运行环境是否装了 claude_agent_sdk（!10678 检视）。
    monkeypatch.setattr(handlers, "external_cli_reference_version", lambda _: "0.1.0")
    monkeypatch.setattr(handlers, "missing_external_cli_sdk_modules", lambda _agent: [])
    monkeypatch.setattr(handlers, "run_external_cli_version_command", version)
    flat = handlers.flatten_external_cli_agents_for_config_panel(raw)
    assert flat["external_cli_agent_claude_cli_path"] == requested
    detected = handlers.detect_external_cli_agent("claude", requested)
    assert detected["status"] == "ok"
    assert detected["path"] == str(executable)
    enabled = handlers.external_cli_agents_from_switches(raw, {"external_cli_agent_claude_enabled": "true"})
    assert enabled == [{"cli_agent": "claude", "cli_path": str(executable)}]
    assert probes == [str(executable), str(executable)]
    assert raw == original


@pytest.mark.parametrize("layout", ["runtime/external-cli", "resources/backend/runtime/external-cli"])
@pytest.mark.parametrize("process_kind", ["setup", "app", "sdk-installer"])
def test_sdk_busy_check_distinguishes_setup_target_from_runtime_use(tmp_path, preservation_runner, monkeypatch, layout, process_kind):
    app = tmp_path / "old app"
    packages = app / layout / "claude/site-packages"
    packages.mkdir(parents=True)
    (packages / "sdk.py").write_text("fixture")
    monkeypatch.setenv("TEST_APP_DIRECTORY", str(app))
    monkeypatch.setenv("TEST_SDK_PACKAGES", str(packages))
    monkeypatch.setenv("TEST_PROCESS_KIND", process_kind)
    process_fixture = r'''
function Get-CimInstance {
    param([string]$ClassName)
    $executable='C:\Downloads\setup.exe'
    $command='/VERYSILENT /DIR="'+$env:TEST_APP_DIRECTORY+'"'
    if ($env:TEST_PROCESS_KIND -eq 'app') {
        $executable=Join-Path $env:TEST_APP_DIRECTORY 'workswarm.exe'
        $command='--desktop-run-agent'
    } elseif ($env:TEST_PROCESS_KIND -eq 'sdk-installer') {
        $executable='C:\Python\python.exe'
        $command='pip install --target "'+$env:TEST_SDK_PACKAGES+'"'
    }
    [pscustomobject]@{ProcessId=($PID+10000); ExecutablePath=$executable; CommandLine=$command}
}
'''
    script = preservation_runner.script
    original = script.read_text(encoding="utf-8")
    script.write_text(original.replace("$safeRoot=$false", "$safeRoot=$false\n" + process_fixture), encoding="utf-8")
    result, report, _, _ = preservation_runner(app)
    if process_kind == "setup":
        assert result.returncode == 0, report.read_text(encoding="utf-8")
        assert len(json.loads(report.read_text(encoding="utf-8"))["sdk_mappings"]) == 1
    else:
        assert result.returncode != 0
        assert "Close the CLI process" in report.read_text(encoding="utf-8")
        assert (packages / "sdk.py").is_file()


def test_late_source_install_blocks_cleanup_after_working_copy(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    script = preservation_runner.script
    original = script.read_text(encoding="utf-8")
    copy = "Copy-Tree $prefix (Join-Path $stage 'prefix')"
    assert original.count(copy) == 1
    script.write_text(original.replace(copy, copy + "\n[IO.File]::WriteAllText((Join-Path $Source 'late-install'),'new user install')"), encoding="utf-8")
    result, report, _, user_path = preservation_runner(app)
    assert result.returncode != 0
    assert "Source changed before cleanup" in report.read_text(encoding="utf-8")
    assert (source / "late-install").read_text() == "new user install"
    assert not user_path.exists()


def test_mcp_command_arguments_and_cwd_resolve_without_rewriting_config(windows_environment, tmp_path):
    from copy import deepcopy
    from jiuwenswarm.common.mcp_config import build_mcp_server_config

    root, _ = windows_environment
    source = tmp_path / "old/runtime/node-runtime"
    active = root / "installed/snapshot/prefix"
    active.mkdir(parents=True)
    (active / "codegraph.cmd").touch()
    record = root / "preserved/snapshot/mapping.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"schema": 1, "source": str(source), "target": str(active)}))
    entry = {"name": "codegraph", "transport": "stdio", "command": "cmd.exe", "args": ["/d", "/c", f'"{source / "codegraph.cmd"}"', "serve", "--mcp"], "cwd": str(source)}
    original = deepcopy(entry)
    built = build_mcp_server_config(entry)
    assert built.params["args"][2] == f'"{active / "codegraph.cmd"}"'
    assert built.params["cwd"] == str(active)
    entry["command"] = str(source / "codegraph.cmd")
    assert build_mcp_server_config(entry).params["command"] == str(active / "codegraph.cmd")
    entry["command"] = "cmd.exe"
    assert entry == original


@pytest.mark.parametrize("layout", ["runtime/node-runtime", "resources/backend/runtime/node-runtime"])
def test_preservation_retains_complete_prefix_and_is_repeatable(tmp_path, preservation_runner, layout):
    app = tmp_path / "app with spaces"
    source = _prefix(app, layout)
    result, report, root, path_result = preservation_runner(app, original_path=f"%USERPROFILE%\\tools;;{source};C:\\existing;C:\\existing")
    assert result.returncode == 0, report.read_text(encoding="utf-8") + result.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    target = Path(data["mappings"][0]["target"])
    assert (target / "unknown-user-file").read_text() == "must not be dropped"
    assert (target / "node_modules/shared-dependency/index.js").is_file()
    assert (target / "node_modules/.bin/example.cmd").is_file()
    assert (target / "node_modules/.bin/node.exe").read_bytes() == (source / "node.exe").read_bytes()
    assert not (Path(data["mappings"][0]["backup"]) / "node_modules/.bin/node.exe").exists()
    assert (source / "unknown-user-file").is_file()
    user_path = path_result.read_text(encoding="utf-8")
    assert user_path.startswith(f"%USERPROFILE%\\tools;;{target};C:\\existing;C:\\existing")
    assert str(target / "node_modules" / ".bin") in user_path
    again, _, _, _ = preservation_runner(app, original_path=user_path)
    assert again.returncode == 0
    assert len(list((root / "preserved").glob("*/manifest.json"))) == 1
    assert path_result.read_text(encoding="utf-8") == user_path


def test_corrupt_preservation_blocks_cleanup_without_overwriting(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    first, report, _, _ = preservation_runner(app)
    assert first.returncode == 0
    mapping = json.loads(report.read_text(encoding="utf-8"))["mappings"][0]
    target = Path(mapping["backup"])
    (target / "unknown-user-file").write_text("user edited preserved copy")
    again, report, _, _ = preservation_runner(app)
    assert again.returncode != 0
    assert "incomplete or changed" in report.read_text(encoding="utf-8")
    assert (source / "unknown-user-file").read_text() == "must not be dropped"
    assert (target / "unknown-user-file").read_text() == "user edited preserved copy"


def test_cli_self_update_never_changes_recovery_copy(tmp_path, preservation_runner):
    app = tmp_path / "app"
    _prefix(app)
    first, report, _, _ = preservation_runner(app)
    assert first.returncode == 0
    mapping = json.loads(report.read_text(encoding="utf-8"))["mappings"][0]
    active = Path(mapping["target"])
    backup = Path(mapping["backup"])
    (active / "unknown-user-file").write_text("updated working installation")
    again, _, _, _ = preservation_runner(app)
    assert again.returncode == 0
    assert (active / "unknown-user-file").read_text() == "updated working installation"
    assert (backup / "unknown-user-file").read_text() == "must not be dropped"


def test_recovery_root_replaced_by_a_junction_is_not_accepted(tmp_path, preservation_runner):
    import _winapi

    app = tmp_path / "app"
    source = _prefix(app)
    first, report, _, _ = preservation_runner(app)
    assert first.returncode == 0
    backup = Path(json.loads(report.read_text(encoding="utf-8"))["mappings"][0]["backup"])
    assert backup.resolve().is_relative_to(tmp_path.resolve())
    backup.rename(backup.with_name("original-prefix"))
    _winapi.CreateJunction(str(source), str(backup))
    again, report, _, _ = preservation_runner(app)
    assert again.returncode != 0
    assert "Linked path" in report.read_text(encoding="utf-8")
    assert (source / "unknown-user-file").read_text() == "must not be dropped"


def test_data_root_junction_is_resolved_to_its_real_directory(tmp_path, preservation_runner):
    import _winapi

    app = tmp_path / "app"
    _prefix(app)
    real_data = tmp_path / "real-data"
    real_data.mkdir()
    linked_data = tmp_path / "linked-data"
    _winapi.CreateJunction(str(real_data), str(linked_data))
    result, report, _, _ = preservation_runner(app, data_dir=linked_data)
    assert result.returncode == 0, report.read_text(encoding="utf-8") + result.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["mappings"][0]["target"].startswith(str(linked_data))
    assert (real_data / "runtime" / "npm" / "preserved").is_dir()


def test_data_root_junction_into_install_dir_is_still_rejected(tmp_path, preservation_runner):
    import _winapi

    app = tmp_path / "app"
    _prefix(app)
    linked_data = tmp_path / "linked-app-data"
    _winapi.CreateJunction(str(app), str(linked_data))
    result, report, _, _ = preservation_runner(app, data_dir=linked_data)
    assert result.returncode != 0
    assert "manual preservation" in report.read_text(encoding="utf-8")


def test_later_source_installs_get_their_own_working_copy_and_path_priority(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    first, report, root, path_result = preservation_runner(app, original_path=f"before;{source};after")
    assert first.returncode == 0
    first_target = Path(json.loads(report.read_text(encoding="utf-8"))["mappings"][0]["target"])
    (first_target / "working-only.cmd").write_text("self update must survive")
    first_path = path_result.read_text(encoding="utf-8")
    (source / "newly-installed.cmd").write_text("later user install")
    second, report, _, _ = preservation_runner(app, original_path=first_path)
    assert second.returncode == 0, report.read_text(encoding="utf-8")
    second_target = Path(json.loads(report.read_text(encoding="utf-8"))["mappings"][0]["target"])
    assert second_target != first_target
    assert (second_target / "newly-installed.cmd").read_text() == "later user install"
    assert (first_target / "working-only.cmd").read_text() == "self update must survive"
    second_path = path_result.read_text(encoding="utf-8")
    assert second_path.startswith(f"before;{second_target};{first_target};after")
    assert len(list((root / "preserved").glob("*/manifest.json"))) == 2
    again, _, _, _ = preservation_runner(app, original_path=second_path)
    assert again.returncode == 0
    assert path_result.read_text(encoding="utf-8") == second_path


def test_long_nested_dependencies_are_not_omitted(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    relative = Path("node_modules") / ("deep-package-" * 7) / "node_modules" / ("nested-" * 10) / "payload.txt"
    extended = Path("\\\\?\\" + str(source / relative))
    extended.parent.mkdir(parents=True)
    extended.write_text("long path dependency")
    first, report, _, _ = preservation_runner(app)
    assert first.returncode == 0, report.read_text(encoding="utf-8")
    mapping = json.loads(report.read_text(encoding="utf-8"))["mappings"][0]
    for key in ("target", "backup"):
        copied = Path("\\\\?\\" + str(Path(mapping[key]) / relative))
        assert copied.read_text() == "long path dependency"


def test_no_runtime_does_not_change_path(tmp_path, preservation_runner):
    app = tmp_path / "fresh install"
    app.mkdir()
    result, _, _, path_result = preservation_runner(app)
    assert result.returncode == 0
    assert not path_result.exists()


def test_initialize_prioritizes_global_commands_over_prior_layout_and_retries(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    first, report, _, path_result = preservation_runner(app, original_path=f"before;{source};after")
    assert first.returncode == 0
    old = Path(json.loads(report.read_text(encoding="utf-8"))["mappings"][0]["target"])
    original_path = path_result.read_text(encoding="utf-8")
    # Exercise the real layout transition: Initialize only discovers the new
    # source, while user PATH still includes an older source's working prefix.
    source.rename(app / "removed-old-runtime")
    _prefix(app, "resources/backend/runtime/node-runtime")
    result, report, root, _ = preservation_runner(app, mode="Initialize", original_path=original_path)
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    user_path = path_result.read_text(encoding="utf-8")
    entries = user_path.split(";")
    assert entries.index(str(root / "global")) < entries.index(str(old))
    assert entries.index("before") < entries.index("after")
    again, report, _, _ = preservation_runner(app, mode="Initialize", original_path=user_path)
    assert again.returncode == 0, report.read_text(encoding="utf-8")
    assert path_result.read_text(encoding="utf-8") == user_path


def test_backup_inside_installation_is_rejected(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    result, report, _, _ = preservation_runner(app, data_dir=app / "resources" / "user-data")
    assert result.returncode != 0
    assert "outside" in report.read_text(encoding="utf-8")
    assert (source / "node.exe").is_file()


def test_junction_requires_manual_preservation(tmp_path, preservation_runner):
    import _winapi

    app = tmp_path / "app"
    source = _prefix(app)
    external = tmp_path / "outside"
    external.mkdir()
    (external / "keep.txt").write_text("outside source")
    _winapi.CreateJunction(str(external), str(source / "node_modules" / "linked"))
    result, report, _, _ = preservation_runner(app)
    assert result.returncode != 0
    assert "Linked content" in report.read_text(encoding="utf-8")
    assert (external / "keep.txt").read_text() == "outside source"


def test_source_change_during_copy_blocks_publication(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    text = preservation_runner.script.read_text(encoding="utf-8")
    text = text.replace(
        "Copy-Tree $Source $copy\n",
        "Copy-Tree $Source $copy\n        [IO.File]::AppendAllText((Join-Path $Source 'unknown-user-file'),' concurrent update')\n",
    )
    preservation_runner.script.write_text(text, encoding="utf-8")
    result, report, root, path_result = preservation_runner(app)
    assert result.returncode != 0
    assert "Source changed" in report.read_text(encoding="utf-8")
    assert "concurrent update" in (source / "unknown-user-file").read_text()
    assert not list((root / "preserved").glob("*/manifest.json"))
    assert not path_result.exists()


def test_failed_copy_keeps_source_and_incomplete_staging_for_retry(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _prefix(app)
    text = preservation_runner.script.read_text(encoding="utf-8")
    preservation_runner.script.write_text(text.replace(
        "Copy-Tree $Source $copy\n",
        "Copy-Tree $Source $copy\n        throw 'simulated disk write failure'\n",
    ), encoding="utf-8")
    result, report, root, path_result = preservation_runner(app)
    assert result.returncode != 0
    assert "simulated disk write failure" in report.read_text(encoding="utf-8")
    assert (source / "unknown-user-file").read_text() == "must not be dropped"
    pending = list((root / "preserved").glob(".pending-*"))
    assert len(pending) == 1
    (pending[0] / "mapping.json").write_text("incomplete record must not be activated")
    assert not path_result.exists()
    preservation_runner.script.write_text(text, encoding="utf-8")
    result, report, _, _ = preservation_runner(app)
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    assert (pending[0] / "prefix" / "unknown-user-file").is_file()


@pytest.mark.parametrize("layout,replacing_electron_node", [
    ("runtime/node-runtime", False),
    ("resources/backend/runtime/node-runtime", True),
])
def test_busy_cli_blocks_upgrade_without_stopping_it(tmp_path, preservation_runner, layout, replacing_electron_node):
    import time

    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node")
    app = tmp_path / "app"
    source = _prefix(app, layout)
    shutil.copyfile(node, source / "node.exe")
    ready = tmp_path / "ready.txt"
    process = subprocess.Popen([
        str(source / "node.exe"), "-e",
        "require('fs').writeFileSync(process.argv[1],'ready');setInterval(()=>{},1000)", str(ready),
    ])
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists()
        result, report, _, path_result = preservation_runner(app, replacing_electron_node=replacing_electron_node)
        assert result.returncode != 0
        assert "Close the CLI process" in report.read_text(encoding="utf-8")
        assert process.poll() is None
        assert not path_result.exists()
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.mark.parametrize("access_denied", [False, True])
def test_electron_upgrade_releases_only_its_bundled_email_mcp(tmp_path, preservation_runner, access_denied):
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node")
    app = tmp_path / "old app"
    source = _prefix(app, "resources/backend/runtime/node-runtime")
    bundled_node = source / "node.exe"
    shutil.copyfile(node, bundled_node)

    package = tmp_path / "npm cache" / "node_modules"
    (package / ".bin").mkdir(parents=True)
    entry = package / ".bin" / ".." / "@codefuturist/email-mcp/dist/main.js"
    entry.parent.mkdir(parents=True)
    entry.write_text("require('fs').writeFileSync(process.env.TEST_READY,'ready');setInterval(()=>{},1000)")

    processes = []
    try:
        for executable in (bundled_node, node):
            ready = tmp_path / f"ready-{len(processes)}"
            processes.append(subprocess.Popen([executable, entry, "stdio"], env={**os.environ, "TEST_READY": str(ready)}))
            deadline = time.monotonic() + 10
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert ready.exists()

        if access_denied:
            script = preservation_runner.script
            text = script.read_text(encoding="utf-8")
            script.write_text(text.replace(
                "$process.Kill()", "throw [System.ComponentModel.Win32Exception]::new(5)",
            ), encoding="utf-8")

        result, report, _, _ = preservation_runner(app, replacing_electron_node=True)
        assert processes[1].poll() is None
        report_text = report.read_text(encoding="utf-8")
        if access_denied:
            assert result.returncode != 0
            assert f"Close the CLI process using {source} before upgrading (PID {processes[0].pid})" in report_text
            assert processes[0].poll() is None
        else:
            assert result.returncode == 0, report_text
            assert processes[0].wait(timeout=3) != 0
            bundled_node.unlink()
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


@pytest.mark.parametrize("reference,busy", [
    ('"{source}-backup\\readme.txt"', False),
    ('"{source}.old\\readme.txt"', False),
    ('"C:\\archive{source}\\cli.js"', False),
    ('"{source}\\cli.js"', True),
    ('--prefix="{source}"', True),
    ('--prefix={source}', True),
    ('{source}', True),
    ('"{source}"', True),
])
def test_process_reference_respects_path_boundaries(tmp_path, preservation_runner, monkeypatch, reference, busy):
    app = tmp_path / "old app"
    source = _prefix(app)
    monkeypatch.setenv("TEST_PROCESS_COMMAND", reference.format(source=source).replace("\\", "/"))
    fixture = r'''
function Get-CimInstance {
    param([string]$ClassName)
    [pscustomobject]@{ProcessId=($PID+10000); ExecutablePath='C:\tools\node.exe'; CommandLine=$env:TEST_PROCESS_COMMAND}
}
'''
    script = preservation_runner.script
    text = script.read_text(encoding="utf-8")
    script.write_text(text.replace("$safeRoot=$false", "$safeRoot=$false\n" + fixture), encoding="utf-8")
    result, report, _, _ = preservation_runner(app)
    assert (result.returncode != 0) == busy, report.read_text(encoding="utf-8")
    if busy:
        assert "Close the CLI process" in report.read_text(encoding="utf-8")


def test_real_sibling_process_does_not_block_preservation(tmp_path, preservation_runner):
    import time

    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node")
    app = tmp_path / "app"
    source = _prefix(app)
    sibling = source.with_name(source.name + "-backup")
    sibling.mkdir()
    readme = sibling / "readme.txt"
    readme.write_text("unrelated sibling")
    ready = tmp_path / "ready.txt"
    process = subprocess.Popen([
        node, "-e", "require('fs').readFileSync(process.argv[1]);"
        "require('fs').writeFileSync(process.argv[2],'ready');setInterval(()=>{},1000)",
        str(readme), str(ready),
    ], creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists()
        result, report, _, _ = preservation_runner(app)
        assert result.returncode == 0, report.read_text(encoding="utf-8")
        assert process.poll() is None
        mapping = json.loads(report.read_text(encoding="utf-8"))["mappings"][0]
        assert (Path(mapping["target"]) / "unknown-user-file").read_text() == "must not be dropped"
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.mark.parametrize("mode", ["Preserve", "Initialize"])
@pytest.mark.parametrize("operation", ["open", "write"])
def test_user_path_permission_denial_keeps_verified_environment(tmp_path, preservation_runner, mode, operation):
    app = tmp_path / "app"
    source = _prefix(app)
    script = preservation_runner.script
    text = script.read_text(encoding="utf-8")
    if operation == "open":
        text = text.replace("$key=$script:registry", "$key=$(throw [UnauthorizedAccessException]::new('registry denied'))")
    else:
        text = text.replace("$key.SetValue('Path',$updated,$kind)", "throw [Security.SecurityException]::new('registry denied')")
    script.write_text(text, encoding="utf-8")
    result, report, root, user_path = preservation_runner(app, mode=mode)
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    record = json.loads(report.read_text(encoding="utf-8"))
    assert record["success"] and "process environment" in record["path_warning"]
    target = Path(record["mappings"][0]["target"]) if mode == "Preserve" else root / "global"
    assert (target / "unknown-user-file").read_text() == "must not be dropped"
    assert (source / "unknown-user-file").read_text() == "must not be dropped"
    assert not user_path.exists()


def test_unexpected_path_failure_is_not_permission_fallback(tmp_path, preservation_runner):
    app = tmp_path / "app"
    _prefix(app)
    script = preservation_runner.script
    text = script.read_text(encoding="utf-8")
    script.write_text(text.replace("$key.SetValue('Path',$updated,$kind)", "throw [IO.IOException]::new('unexpected registry failure')"), encoding="utf-8")
    result, report, _, user_path = preservation_runner(app)
    assert result.returncode != 0
    assert "unexpected registry failure" in report.read_text(encoding="utf-8")
    assert not user_path.exists()


@pytest.mark.parametrize("mode,statement,layout", [
    ("Preserve", "[IO.Directory]::Move((Long-Path $stage),(Long-Path $target))", "runtime/node-runtime"),
    ("Preserve", "[IO.Directory]::Move((Long-Path $stage),(Long-Path $activeDirectory))", "runtime/node-runtime"),
    ("Initialize", "[IO.Directory]::Move((Long-Path $stage),(Long-Path $globalPrefix))", "runtime/node-runtime"),
    ("Preserve", "[IO.Directory]::Move((Long-Path $stage),(Long-Path $active))", "runtime/external-cli/claude/site-packages"),
])
def test_directory_move_denied_never_allows_cleanup(tmp_path, preservation_runner, mode, statement, layout):
    app = tmp_path / "app"
    source = _prefix(app, layout)
    script = preservation_runner.script
    text = script.read_text(encoding="utf-8")
    assert statement in text
    script.write_text(text.replace(statement, "throw [UnauthorizedAccessException]::new('directory move denied')"), encoding="utf-8")
    result, report, root, user_path = preservation_runner(app, mode=mode)
    assert result.returncode != 0
    assert "directory move denied" in report.read_text(encoding="utf-8")
    assert (source / "unknown-user-file").read_text() == "must not be dropped"
    assert list(root.parent.rglob("unknown-user-file")), "Recovery material must remain available"
    assert not user_path.exists()


@pytest.mark.parametrize("path_denied", [False, True])
def test_pinned_runtime_and_migrated_dependency_work_after_old_app_is_removed(tmp_path, preservation_runner, monkeypatch, path_denied):
    import importlib

    from jiuwenswarm.common import external_cli_runtime as runtime

    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node for end-to-end launcher verification")
    app = tmp_path / "app"
    if path_denied:
        script = preservation_runner.script
        text = script.read_text(encoding="utf-8")
        script.write_text(text.replace("$key.SetValue('Path',$updated,$kind)", "throw [UnauthorizedAccessException]::new('registry denied')"), encoding="utf-8")
    source = _prefix(app)
    sdk_source = app / "runtime/external-cli/claude/site-packages"
    sdk_source.mkdir(parents=True)
    (sdk_source / "preservation_fixture_sdk.py").write_text("def probe(): return 'preserved SDK loaded'\n")
    (sdk_source / ".jiuwenswarm-runtime.json").write_text(json.dumps({
        "agent": "claude", "platform": "windows-x86_64",
        "packages": [{"name": "fixture-sdk", "version": "1.0"}],
    }))
    shutil.copyfile(node, source / "node.exe")
    (source / "node_modules/npm/bin/npm-cli.js").write_text("require('fs').writeFileSync(process.env.TEST_NPM_RESULT,JSON.stringify({prefix:process.env.NPM_CONFIG_PREFIX,node:process.execPath}))")
    migrated, report, _, _ = preservation_runner(app)
    assert migrated.returncode == 0, report.read_text(encoding="utf-8")
    target = Path(json.loads(report.read_text(encoding="utf-8"))["mappings"][0]["target"])
    result, report, root, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    # Delete only this test's synthetic installation, after checking containment.
    assert app.resolve().is_relative_to(tmp_path.resolve())
    shutil.rmtree(app)
    sdk_target = root.parent / "external-cli/claude/site-packages"
    monkeypatch.setattr(runtime, "_is_frozen_windows", lambda: True)
    monkeypatch.setattr(runtime, "_runtime_platform_key", lambda: "windows-x86_64")
    monkeypatch.setattr(runtime, "_runtime_site_packages", lambda _agent: sdk_target)
    monkeypatch.setattr(runtime, "_load_manifest", lambda: {"agents": {"claude": {
        "required_modules": ["preservation_fixture_sdk"],
        "platforms": {"windows-x86_64": [{"name": "fixture-sdk", "version": "1.0"}]},
    }}})
    monkeypatch.setattr(sys, "path", list(sys.path))
    # Use the real compatibility check and import hook, not a global PYTHONPATH.
    assert runtime.get_external_cli_runtime_status("claude")["runtime_state"] == "current"
    runtime.activate_external_cli_runtime_paths()
    try:
        sdk = importlib.import_module("preservation_fixture_sdk")
        assert sdk.probe() == "preserved SDK loaded"
        assert Path(sdk.__file__).parent == sdk_target
    finally:
        sys.modules.pop("preservation_fixture_sdk", None)
    run = subprocess.run([str(target / "node.exe"), str(target / "node_modules/@example/cli/index.js")], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0 and "dependency retained" in run.stdout
    env = os.environ.copy()
    env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    env["NPM_CONFIG_USERCONFIG"] = str(tmp_path / "absent.npmrc")
    env.pop("NPM_CONFIG_PREFIX", None)
    env.pop("npm_config_prefix", None)
    monkeypatch.setattr(paths, "windows_npm_root", lambda: root)
    monkeypatch.setattr(paths, "os", SimpleNamespace(name="nt", environ=env, path=os.path, pathsep=os.pathsep))
    paths.configure_windows_npm_environment()
    assert env["NPM_CONFIG_PREFIX"] == str(root / "global")
    assert shutil.which("example.cmd", path=env["PATH"]) == str(root / "global" / "example.cmd")
    env["TEST_NPM_RESULT"] = str(tmp_path / "npm-result.json")
    for launcher in (target / "example.cmd", target / "node_modules/.bin/example.cmd"):
        env["TEST_CLI_LAUNCHER"] = str(launcher)
        run = subprocess.run(
            f'"{os.environ["COMSPEC"]}" /d /c call "%TEST_CLI_LAUNCHER%"',
            env=env, capture_output=True, text=True, timeout=15,
        )
        assert run.returncode == 0 and "dependency retained" in run.stdout, run.stderr
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    run = subprocess.run([
        str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Restricted", "-Command",
        "$ErrorActionPreference='Stop'; npm --version; exit $LASTEXITCODE",
    ], env=env, capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, run.stderr
    actual = json.loads((tmp_path / "npm-result.json").read_text(encoding="utf-8"))
    assert actual["prefix"] == str(root / "global")
    assert Path(actual["node"]) == root / "global" / "node.exe"


def test_installers_preserve_before_delete_and_old_uninstall():
    for name in ("installer.iss", "installer-electron.iss"):
        source = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert '#include "windows-cli-preservation.iss"' in source
        assert 'Source: ' in source and 'preserve-windows-cli.ps1"; Flags: dontcopy' in source
        assert "PreserveWindowsCli(ExpandConstant('{app}'), 'Preserve')" in source
        assert "PreserveWindowsCli(ExpandConstant('{app}'), 'Initialize')" in source
        last_uninstall = source.index("Result := RunBoundedLegacyUninstall(")
        assert source.rfind("'Preserve')", 0, last_uninstall) > source.rfind("MsgBox(", 0, last_uninstall)
        assert 'Name: "{app}\\resources"' in source
        assert "ChangesEnvironment=yes" in source


@pytest.mark.skipif(sys.platform != "win32", reason="requires the Windows installer compiler")
@pytest.mark.parametrize("name", ["installer.iss", "installer-electron.iss"])
def test_inno_compiles_preservation_hooks(tmp_path, monkeypatch, name):
    compiler = _inno_setup_compiler()
    if compiler is None:
        pytest.skip("Inno Setup is not installed")
    monkeypatch.setenv("PROCESSOR_ARCHITECTURE", "AMD64")
    import platform

    assert platform.machine() == "AMD64"
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    for filename in (name, "windows-cli-preservation.iss", "preserve-windows-cli.ps1"):
        shutil.copyfile(ROOT / "scripts" / filename, scripts / filename)
    license_dir = ROOT / "scripts" / "license"
    if license_dir.is_dir():
        shutil.copytree(license_dir, scripts / "license")
    icon = project / "jiuwenswarm/channels/web/frontend/public/logo.ico"
    icon.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "jiuwenswarm/channels/web/frontend/public/logo.ico", icon)
    for dist in ("workswarm", "WorkSwarm-Electron"):
        payload = project / "dist" / dist
        payload.mkdir(parents=True)
        (payload / "fixture.txt").write_text("compile-only fixture; never installed")
    command = [str(compiler), "/Qp", f"/O{tmp_path / 'compiled'}", "/DBuildDisplayName=WorkSwarm",
        "/DBuildVersion=0.0.0", "/DBuildExecutableNameWindows=workswarm.exe",
        "/DBuildDistDirName=workswarm", "/DBuildSetupBaseName=issue5338-test"]
    if name == "installer-electron.iss":
        version = subprocess.run([str(compiler), "--version"], capture_output=True, text=True, errors="replace", timeout=15)
        banner = version.stdout + "\n" + version.stderr
        major = re.search(r"^\s*(\d+)\.|Inno Setup\s+(\d+)\b", banner, re.MULTILINE)
        assert major, banner
        if int(major.group(1) or major.group(2)) < 7:
            missing = subprocess.run(
                [*command, str(scripts / name)], cwd=scripts, capture_output=True, text=True, errors="replace", timeout=60,
            )
            assert missing.returncode != 0
            assert "MaxPayloadRelativePath is required for Inno Setup 6" in missing.stdout + missing.stderr
            command.append(f"/DMaxPayloadRelativePath={len('fixture.txt')}")
    result = subprocess.run(
        [*command, str(scripts / name)],
        cwd=scripts, capture_output=True, text=True, errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert list((tmp_path / "compiled").glob("*.exe"))


@pytest.mark.parametrize("mode", ["Preserve", "Initialize"])
def test_absent_runtime_skips_file_inventory(tmp_path, preservation_runner, mode):
    script = preservation_runner.script
    script.write_text(script.read_text(encoding="utf-8").replace(
        "function Inventory([string]$Root, [switch]$Verify) {", "function Inventory([string]$Root, [switch]$Verify) { throw 'unexpected inventory'"
    ), encoding="utf-8")
    result, report, _, path_result = preservation_runner(tmp_path / "empty-app", mode=mode)
    assert result.returncode == 0, result.stderr + report.read_text()
    assert not path_result.exists()
    if mode == "Initialize":
        assert report.with_suffix(".json.no-config-restore").is_file()


@pytest.mark.parametrize("with_manifest", [False, True])
def test_bundled_node_only_initialization_uses_verified_digest(tmp_path, preservation_runner, with_manifest):
    app = tmp_path / "app"
    source = app / "runtime/node-runtime"
    _write_stock_node_fixture(source)
    if with_manifest:
        _describe_bundle(source, preservation_runner)
    script = preservation_runner.script
    trace = tmp_path / "inventory.txt"
    script.write_text(script.read_text(encoding="utf-8").replace(
        "function Inventory([string]$Root, [switch]$Verify) {",
        "function Inventory([string]$Root, [switch]$Verify) {\n[IO.File]::AppendAllText('" + str(trace) + "',$Root+[Environment]::NewLine)"
    ), encoding="utf-8")
    result, report, root, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, result.stderr + report.read_text()
    for file in source.rglob("*"):
        if file.is_file():
            assert (root / "global" / file.relative_to(source)).read_bytes() == file.read_bytes()
    scans = trace.read_text().splitlines()
    assert scans.count(str(source)) == (1 if with_manifest else 2)
    assert sum(Path(scan).name.startswith(".global-pending-") for scan in scans) == 1
    assert len(scans) == (2 if with_manifest else 3)
    timings = json.loads(report.read_text(encoding="utf-8"))["timings"]
    assert (timings["inventory_ms"] == 0) == with_manifest
    assert timings["copy_ms"] > 0 and timings["verification_ms"] > 0
    assert "verification_ms=" in Path(str(report) + ".timing").read_text(encoding="utf-8")


@pytest.mark.parametrize("with_manifest", [False, True])
def test_global_copy_corruption_is_rejected_against_original_digest(tmp_path, preservation_runner, with_manifest):
    app = tmp_path / "app"
    source = _prefix(app)
    if with_manifest:
        _describe_bundle(source, preservation_runner)
    script = preservation_runner.script
    script.write_text(script.read_text(encoding="utf-8").replace(
        "Copy-Tree $selected.source $stage",
        "Copy-Tree $selected.source $stage\n[IO.File]::WriteAllText((Join-Path $stage 'node.exe'),'corrupt')"
    ), encoding="utf-8")
    result, report, root, path_result = preservation_runner(app, mode="Initialize")
    assert result.returncode != 0
    assert "Managed npm prefix verification failed" in report.read_text()
    assert not (root / "global").exists()
    assert not list(root.glob(".global-pending-*"))
    assert not path_result.exists()
    assert (source / "node.exe").read_bytes() == b"fixture node"


@pytest.mark.parametrize("interrupted", [False, True])
def test_initialize_repairs_incomplete_global_prefix_and_keeps_user_packages(tmp_path, preservation_runner, interrupted):
    app = tmp_path / "app"
    source = _prefix(app)
    _describe_bundle(source, preservation_runner)
    result, report, root, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    prefix = root / "global"
    implementation = Path("node_modules/npm/lib/cli.js")
    (prefix / implementation).unlink()
    (prefix / "custom.cmd").write_text("user CLI")
    previous = {file.relative_to(prefix): file.read_bytes() for file in prefix.rglob("*") if file.is_file()}

    if interrupted:
        script = preservation_runner.script
        original_script = script.read_text(encoding="utf-8")
        move = "try { [IO.Directory]::Move((Long-Path $stage),(Long-Path $globalPrefix)) }"
        assert original_script.count(move) == 1
        script.write_text(original_script.replace(move, move[:-1] + "; throw 'Interrupted after switching.' }"), encoding="utf-8")
    result, report, _, user_path = preservation_runner(app, mode="Initialize", original_path=str(prefix))
    if interrupted:
        assert result.returncode != 0 and "Interrupted after switching." in report.read_text(encoding="utf-8")
        script.write_text(original_script, encoding="utf-8")
        result, report, _, _ = preservation_runner(app, mode="Initialize", original_path=user_path.read_text(encoding="utf-8"))
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    record, = (root / "preserved").glob("*/mapping.json")
    backup = record.parent / "prefix"
    active = Path(json.loads(record.read_text(encoding="utf-8"))["target"])
    assert {file.relative_to(backup): file.read_bytes() for file in backup.rglob("*") if file.is_file()} == previous
    assert (active / "custom.cmd").read_text() == "user CLI"
    assert (prefix / implementation).read_bytes() == (source / implementation).read_bytes()
    paths = user_path.read_text(encoding="utf-8").split(";")
    assert paths.index(str(prefix)) < paths.index(str(active))


def test_overlay_preserves_literal_directory_with_percent_variables(tmp_path, preservation_runner, monkeypatch):
    monkeypatch.setenv("WORKSWARM_TEST_PATH", "expanded")
    app = tmp_path / "%WORKSWARM_TEST_PATH%" / "app"
    source = _stock_prefix(app)
    other = _stock_prefix(tmp_path / "expanded" / "app")
    (source / "literal.txt").write_text("actual installation")
    (other / "decoy.txt").write_text("different directory")

    result, report, _, path_result = preservation_runner(app, prepare_overlay=True, original_path=str(source), path_kind="String")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    assert report.with_suffix(".json.node-overlay").read_text(encoding="utf-8") == str(source)
    mapping, = json.loads(report.read_text(encoding="utf-8"))["mappings"]
    assert (Path(mapping["backup"]) / "literal.txt").is_file()
    assert not (Path(mapping["backup"]) / "decoy.txt").exists()
    assert path_result.read_text(encoding="utf-8").split(";")[0] == mapping["target"]


def test_python_initialize_uses_current_package_with_old_electron_layout(tmp_path, preservation_runner):
    app = tmp_path / "app"
    current = app / "runtime/node-runtime"
    _write_stock_node_fixture(current)
    previous = _stock_prefix(app)
    (previous / "old-electron.txt").touch()
    _describe_bundle(current, preservation_runner)
    _describe_bundle(previous, preservation_runner)

    result, report, root, _ = preservation_runner(app, mode="Initialize", bundled_node_layout="Python")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    global_prefix = root / "global"
    marker = json.loads((global_prefix / ".workswarm-prefix.json").read_text(encoding="utf-8"))
    assert marker["source"] == str(current)
    assert not (global_prefix / "old-electron.txt").exists()
    assert len(list((root / "bundled-node").glob("*.json"))) == 1


def _stock_prefix(app):
    source = app / "resources/backend/runtime/node-runtime"
    _write_stock_node_fixture(source)
    return source


def _write_stock_node_fixture(source):
    (source / "node_modules/npm/bin").mkdir(parents=True)
    (source / "node_modules/npm/lib").mkdir()
    for name in ("node.exe", "node_modules/npm/bin/npm-cli.js", "node_modules/npm/bin/npx-cli.js", "node_modules/npm/lib/cli.js"):
        (source / name).write_bytes(name.encode())


def _describe_bundle(source, runner):
    result, report, _, _ = runner(source, mode="DescribeBundle")
    assert result.returncode == 0, result.stderr
    manifest = Path(str(source) + ".manifest.json")
    shutil.copyfile(report, manifest)
    return manifest


@pytest.mark.parametrize("change", [
    "stock", "without-replacement", "same-size-edit", "late-file", "record-mismatch", "record-corrupt",
])
def test_029_bundle_fallback_only_skips_unchanged_unregistered_electron_tree(tmp_path, preservation_runner, change):
    app = tmp_path / "app"
    source = _stock_prefix(app)
    digest = json.loads(_describe_bundle(source, preservation_runner).read_text(encoding="utf-8"))["digest"]
    script = preservation_runner.script
    text, replaced = re.subn(r"\$electron029Digest='[a-f0-9]{64}'", f"$electron029Digest='{digest}'", script.read_text(encoding="utf-8"))
    assert replaced == 1
    if change == "same-size-edit":
        node = source / "node.exe"
        old_stat = node.stat()
        node.write_bytes(b"X" * old_stat.st_size)
        os.utime(node, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    elif change == "late-file":
        text = text.replace(
            "$bundledChecks += $mapping",
            "$bundledChecks += $mapping\n[IO.File]::WriteAllText((Join-Path $mapping.source 'late-cli'),'user data')",
        )
    has_record = change in {"record-mismatch", "record-corrupt"}
    if has_record:
        result, report, root, _ = preservation_runner(app, mode="Initialize")
        assert result.returncode == 0, report.read_text(encoding="utf-8")
        record_path, = (root / "bundled-node").glob("*.json")
        old_record = json.loads(record_path.read_text(encoding="utf-8"))
        old_record["digest"] = "0" * 64
        record_path.write_text(json.dumps(old_record) if change == "record-mismatch" else "{", encoding="utf-8")
    script.write_text(text, encoding="utf-8")

    result, report, root, path_result = preservation_runner(app, replacing_electron_node=change != "without-replacement")

    assert (root / "bundled-node").exists() == has_record
    if change == "late-file":
        assert result.returncode != 0 and "Source changed before cleanup" in report.read_text(encoding="utf-8")
        assert (source / "late-cli").read_text(encoding="utf-8") == "user data"
        assert not path_result.exists()
        return
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    record = json.loads(report.read_text(encoding="utf-8"))
    if change == "stock":
        assert record["mappings"] == [] and len(record["unchanged_bundles"]) == 1
        assert record["timings"]["copy_ms"] == 0
        assert not list((root / "preserved").glob("*/manifest.json"))
    else:
        assert record["unchanged_bundles"] == [] and len(record["mappings"]) == 1
        mapping = record["mappings"][0]
        for original in source.rglob("*"):
            if original.is_file():
                for destination in (mapping["backup"], mapping["target"]):
                    assert (Path(destination) / original.relative_to(source)).read_bytes() == original.read_bytes()


def test_stock_upgrade_skips_recovery_copies_and_reuses_user_environment(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _stock_prefix(app)
    _describe_bundle(source, preservation_runner)
    result, report, root, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    user_cli = root / "global/node_modules/my-cli/index.js"
    user_cli.parent.mkdir(parents=True)
    user_cli.write_bytes(b"user self-update")
    # The next pre-install pass may check the replaceable source, but must not
    # inventory any independently mutable user runtime or recovery directory.
    script = preservation_runner.script
    script.write_text(script.read_text(encoding="utf-8").replace(
        "function Inventory([string]$Root, [switch]$Verify) {",
        "function Inventory([string]$Root, [switch]$Verify) {\nif ($Root -ne '" + str(source) + "') { throw 'unexpected user environment inventory' }"
    ), encoding="utf-8")
    result, report, _, _ = preservation_runner(app)
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    record = json.loads(report.read_text(encoding="utf-8"))
    assert record["mappings"] == [] and len(record["unchanged_bundles"]) == 1
    assert not list((root / "preserved").glob("*/manifest.json"))
    assert not (root / "installed").exists()
    # Existing managed npm initialization must not scan any file tree at all.
    script.write_text(script.read_text(encoding="utf-8").replace(
        "function Inventory([string]$Root, [switch]$Verify) {", "function Inventory([string]$Root, [switch]$Verify) { throw 'unexpected initialization inventory'"
    ), encoding="utf-8")
    result, report, _, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    assert user_cli.read_bytes() == b"user self-update"


@pytest.mark.parametrize("change", ["extra-cli", "same-size-edit", "missing-baseline", "corrupt-baseline"])
def test_stock_fast_path_falls_back_without_losing_user_files(tmp_path, preservation_runner, change):
    app = tmp_path / "app"
    source = _stock_prefix(app)
    _describe_bundle(source, preservation_runner)
    result, report, root, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    baseline = next((root / "bundled-node").glob("*.json"))
    if change == "extra-cli":
        (source / "manual-cli.cmd").write_bytes(b"manually installed CLI")
    elif change == "same-size-edit":
        node = source / "node.exe"
        old_stat = node.stat()
        node.write_bytes(b"X" * old_stat.st_size)
        os.utime(node, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    elif change == "missing-baseline":
        baseline.unlink()
    else:
        baseline.write_text('{"schema":1,"digest":"invalid"}')
    result, report, _, _ = preservation_runner(app)
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    mapping = json.loads(report.read_text(encoding="utf-8"))["mappings"][0]
    for original in source.rglob("*"):
        if original.is_file():
            for destination in (mapping["backup"], mapping["target"]):
                assert (Path(destination) / original.relative_to(source)).read_bytes() == original.read_bytes()


def test_stock_fast_path_rechecks_late_user_changes_before_cleanup(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _stock_prefix(app)
    _describe_bundle(source, preservation_runner)
    result, report, _, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    script = preservation_runner.script
    script.write_text(script.read_text(encoding="utf-8").replace(
        "$bundledChecks += $mapping", "$bundledChecks += $mapping\n[IO.File]::WriteAllText((Join-Path $mapping.source 'late-cli'),'user data')"
    ), encoding="utf-8")
    result, report, _, path_result = preservation_runner(app)
    assert result.returncode != 0 and "Source changed before cleanup" in report.read_text(encoding="utf-8")
    assert (source / "late-cli").read_text(encoding="utf-8") == "user data"


@pytest.mark.parametrize("change_during_copy", [False, True])
def test_initialize_rejects_changed_bundle_and_keeps_source(tmp_path, preservation_runner, change_during_copy):
    app = tmp_path / "app"
    source = _stock_prefix(app)
    _describe_bundle(source, preservation_runner)
    user_file = source / "user-file"
    untouched = tmp_path / "user data 测试/runtime/npm/.global-pending-existing"
    untouched.mkdir(parents=True)
    (untouched / "keep.txt").write_text("earlier failure")
    if change_during_copy:
        script = preservation_runner.script
        script.write_text(script.read_text(encoding="utf-8").replace(
            "Copy-Tree $selected.source $stage",
            "Copy-Tree $selected.source $stage\n[IO.File]::WriteAllText((Join-Path $selected.source 'user-file'),'must remain')",
        ), encoding="utf-8")
        diagnostic = "changed during initialization"
    else:
        user_file.write_text("must remain")
        user_file.chmod(stat.S_IREAD)
        diagnostic = "differs from its package manifest"
    try:
        for _ in range(1 if change_during_copy else 2):
            result, report, root, path_result = preservation_runner(app, mode="Initialize")
            assert result.returncode != 0 and diagnostic in report.read_text(encoding="utf-8")
            assert user_file.read_text(encoding="utf-8") == "must remain"
            assert not (root / "global").exists() and not path_result.exists()
            assert list(root.glob(".global-pending-*")) == [untouched]
            assert (untouched / "keep.txt").read_text() == "earlier failure"
    finally:
        if not change_during_copy:
            assert not user_file.stat().st_mode & stat.S_IWRITE
            user_file.chmod(stat.S_IWRITE)


def test_initialize_leaves_migrated_sdk_and_recovery_files_untouched(tmp_path, preservation_runner):
    app = tmp_path / "app"
    source = _stock_prefix(app)
    _describe_bundle(source, preservation_runner)
    result, report, root, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    sdk = root.parent / "external-cli/agent/site-packages/custom.py"
    sdk.parent.mkdir(parents=True)
    sdk.write_text("user SDK")
    recovery = root.parent / "external-cli-preserved/saved/prefix/custom.py"
    recovery.parent.mkdir(parents=True)
    recovery.write_text("original recovery")
    result, report, _, _ = preservation_runner(app, mode="Initialize")
    assert result.returncode == 0, report.read_text(encoding="utf-8")
    assert sdk.read_text(encoding="utf-8") == "user SDK" and recovery.read_text(encoding="utf-8") == "original recovery"


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows PowerShell")
@pytest.mark.parametrize("mutate_payload", [False, True])
def test_runtime_bundle_build_emits_identity_for_only_distributed_files(tmp_path, preservation_runner, mutate_payload):
    node = shutil.which("node")
    if not node:
        pytest.skip("requires a real Node executable")
    source = tmp_path / "tool-cache"
    (source / "node_modules/npm/bin").mkdir(parents=True)
    shutil.copyfile(node, source / "node.exe")
    for name in ("npm.cmd", "npx.cmd", "node_modules/npm/bin/npm-cli.js", "node_modules/npm/bin/npx-cli.js"):
        (source / name).write_text("fixture")
    (source / "do-not-bundle.txt").write_text("cache-local data")
    dist = tmp_path / "dist"
    dist.mkdir()
    module = ROOT / "scripts/build-runtimes.psm1"
    command = "Import-Module '" + str(module) + "'; Copy-NodeRuntime -SourceDir '" + str(source) + "' -DistDir '" + str(dist) + "'"
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command], capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    bundled = dist / "runtime/node-runtime"
    assert not Path(str(bundled) + ".manifest.json").exists()
    result, report, _, _ = preservation_runner(bundled, mode="DescribeBundle")
    assert result.returncode == 0, result.stderr
    before = json.loads(report.read_text(encoding="utf-8"))
    if mutate_payload:
        # Signing changes PE bytes after copying; no certificate is needed to
        # exercise the identity boundary with an equivalent byte mutation.
        _append_probed_executable(bundled / "node.exe", b"post-copy-signature-fixture")
    command = "Import-Module '" + str(module) + "'; Write-NodeRuntimeManifest -DistDir '" + str(dist) + "'"
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command], capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    identity = json.loads(Path(str(bundled) + ".manifest.json").read_text(encoding="utf-8"))
    assert (identity != before) == mutate_payload
    assert not (bundled / "do-not-bundle.txt").exists()
    result, report, _, _ = preservation_runner(bundled, mode="DescribeBundle")
    assert result.returncode == 0, result.stderr
    assert identity == json.loads(report.read_text(encoding="utf-8"))


@pytest.mark.parametrize("entrypoint,dist", [("build-exe.ps1", "$FrozenDir"), ("build-electron-exe.ps1", "$BackendDir")])
def test_bundle_identity_is_finalized_after_signed_and_unsigned_payloads(entrypoint, dist):
    script = (ROOT / "scripts" / entrypoint).read_text(encoding="utf-8")
    finalizer = script.index("Write-NodeRuntimeManifest -DistDir " + dist)
    signing = script.index("    Invoke-CodeSigning", script.index("Copy-NodeRuntime -SourceDir"))
    unsigned_branch = script.index("Skipping PE signing (unsigned local build).", signing)
    assert signing < unsigned_branch < finalizer < script.index("Building installer (Inno Setup)", finalizer)
    assert "}\n" in script[unsigned_branch:finalizer]


def _windows_powershell() -> Path:
    return Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def test_device_path_probe_reports_existence_beyond_net_limits(tmp_path):
    """The Win32 probe must see long directories that .NET normalization may hide."""
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    existing = tmp_path / ("probe-fixture-" + "y" * 240)
    Path("\\\\?\\" + str(existing)).mkdir(parents=True)
    missing = tmp_path / "definitely-absent"
    extraction = """
$ast=[System.Management.Automation.Language.Parser]::ParseFile('{script}',[ref]$null,[ref]$null)
$fn=$ast.FindAll({{ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $args[0].Name -eq 'Test-DevicePathExists' }},$true)
if ($fn.Count -ne 1) {{ Write-Output ('EXTRACT-FAIL ' + $fn.Count); exit 1 }}
Invoke-Expression $fn[0].Extent.Text
$script:NativePathProbe=$null
Write-Output ((Test-DevicePathExists '{long}').ToString() + '/' + (Test-DevicePathExists '{missing}').ToString())
""".format(script=SCRIPT, long=existing, missing=missing)
    result = subprocess.run(
        [str(_windows_powershell()), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", extraction],
        capture_output=True, text=True, errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "True/False"


def test_degraded_runtime_aborts_on_existing_max_path_cli_root(tmp_path, preservation_runner):
    """A legacy runtime must not mistake an existing boundary-length CLI root for absence.

    Only the host-dependent link (the plain-path layer going blind) is simulated,
    at the attribute read itself; the guard decision, the Win32 re-probe, and the
    real 260-character directory all execute for real, so the protective abort is
    exercised on every Windows host.
    """
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    app = tmp_path / "app"
    source = app / "runtime" / "node-runtime"
    pad = 260 - len(str(source))
    assert 0 < pad < 200, "unexpected tmp_path depth for the boundary fixture"
    app = tmp_path / ("app" + "x" * pad)
    source = app / "runtime" / "node-runtime"
    assert len(str(source)) == 260
    extended_source = Path("\\\\?\\" + str(source))
    extended_source.mkdir(parents=True)
    (extended_source / "node.exe").write_bytes(b"fixture node")
    text = preservation_runner.script.read_text(encoding="utf-8")
    probe_call = r"try { [void][IO.File]::GetAttributes('\\?\'+$env:SystemRoot) }"
    assert text.count(probe_call) == 1
    text = text.replace(probe_call, r"try { throw (New-Object ArgumentException('simulated legacy runtime rejects device paths')) }")
    attribute_read = r"try { $attributes=[IO.File]::GetAttributes((Long-Path $Source)) }"
    assert text.count(attribute_read) == 1
    blind = r"try { if (-not $script:DevicePathSupported -and $Source.Length -ge 250) { throw (New-Object IO.DirectoryNotFoundException('simulated plain-path blindness')) }; $attributes=[IO.File]::GetAttributes((Long-Path $Source)) }"
    text = text.replace(attribute_read, blind)
    preservation_runner.script.write_text(text, encoding="utf-8")
    completed, report, _, _ = preservation_runner(app)
    assert completed.returncode != 0
    # The outer catch writes the abort reason to the report file (not stderr).
    report_text = report.read_text(encoding="utf-8")
    assert "Existing CLI directory is unreachable through plain paths" in report_text
    # Nothing was cleaned up: the unbacked-up CLI tree is still intact.
    assert (extended_source / "node.exe").read_bytes() == b"fixture node"


def test_device_path_probe_error_discrimination(tmp_path):
    """Every probe decision branch is deterministic on a plain Windows host.

    exists -> True (attribute read); missing leaf -> errno 2 -> False; missing
    intermediate directory -> errno 3 -> False; invalid name syntax -> errno 123
    (any non-2/3 error) -> conservative True so the guard aborts, never skips;
    UNC form conversion executes; an unresolvable UNC host yields errno 53 (not 2/3) and keeps the conservative exists verdict.
    The double call also exercises the compiled-handle reuse path.
    """
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    existing = tmp_path / "exists-dir"
    Path("\\\\?\\" + str(existing)).mkdir()
    missing_leaf = tmp_path / "no-such-leaf"
    missing_middle = tmp_path / "no-such-middle" / "nested"
    invalid_syntax = "C:\\foo<bar"
    dead_unc = "\\\\nonexistent-host-xyz.invalid\\share\\dir"
    extraction = """
$ast=[System.Management.Automation.Language.Parser]::ParseFile('{script}',[ref]$null,[ref]$null)
$fn=$ast.FindAll({{ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $args[0].Name -eq 'Test-DevicePathExists' }},$true)
if ($fn.Count -ne 1) {{ Write-Output ('EXTRACT-FAIL ' + $fn.Count); exit 1 }}
Invoke-Expression $fn[0].Extent.Text
$script:NativePathProbe=$null
Write-Output ((Test-DevicePathExists '{exists}').ToString() + '/' + (Test-DevicePathExists '{exists}').ToString())
Write-Output (Test-DevicePathExists '{leaf}').ToString()
Write-Output (Test-DevicePathExists '{middle}').ToString()
Write-Output (Test-DevicePathExists '{syntax}').ToString()
Write-Output (Test-DevicePathExists '{unc}').ToString()
""".format(script=SCRIPT, exists=existing, leaf=missing_leaf, middle=missing_middle, syntax=invalid_syntax, unc=dead_unc)
    result = subprocess.run(
        [str(_windows_powershell()), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", extraction],
        capture_output=True, text=True, errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-5:] == ["True/True", "False", "False", "True", "True"]


def test_not_supported_probe_engages_degrade_and_skips_absent_dirs(tmp_path, preservation_runner):
    """NotSupportedException engages plain-path degrade; first install stays healthy.

    Exercises the second named catch, the Long-Path degrade branch, and both
    guards' degrade-plus-absent outcomes (return $null / continue): absent CLI
    and SDK directories must still be skipped so a fresh install succeeds.
    """
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    app = tmp_path / "fresh install"
    app.mkdir()
    text = preservation_runner.script.read_text(encoding="utf-8")
    probe_call = r"try { [void][IO.File]::GetAttributes('\\?\'+$env:SystemRoot) }"
    assert text.count(probe_call) == 1
    simulated = r"try { throw (New-Object NotSupportedException('simulated legacy runtime')) }"
    text = text.replace(probe_call, simulated)
    preservation_runner.script.write_text(text, encoding="utf-8")
    completed, report, _, path_result = preservation_runner(app)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["success"] is True
    assert payload["mappings"] == []
    assert payload["sdk_mappings"] == []
    assert not path_result.exists()


def test_unknown_probe_exception_keeps_device_paths_and_first_install(tmp_path, preservation_runner):
    """Any other probe exception keeps the supported default; behavior unchanged.

    Exercises the fallback catch: an IOException neither names a capability
    verdict nor degrades anything, so a fresh install behaves exactly like the
    unmodified script.
    """
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    app = tmp_path / "fresh install"
    app.mkdir()
    text = preservation_runner.script.read_text(encoding="utf-8")
    probe_call = r"try { [void][IO.File]::GetAttributes('\\?\'+$env:SystemRoot) }"
    assert text.count(probe_call) == 1
    simulated = r"try { throw (New-Object System.IO.IOException('simulated unknown failure')) }"
    text = text.replace(probe_call, simulated)
    preservation_runner.script.write_text(text, encoding="utf-8")
    completed, report, _, path_result = preservation_runner(app)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["success"] is True
    assert payload["mappings"] == []
    assert not path_result.exists()


def test_degraded_runtime_aborts_on_existing_max_path_sdk_dir(tmp_path, preservation_runner):
    """An existing boundary-length SDK directory must also abort, never vanish.

    Both CLI candidates are genuinely absent (fresh install), so the Preserve
    loop skips them for real; the SDK scan then meets its boundary-length
    external-cli directory and must abort instead of dropping it silently.
    """
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    app = tmp_path / "app"
    sdk_source = app / "runtime" / "external-cli"
    pad = 260 - len(str(sdk_source))
    assert 0 < pad < 200, "unexpected tmp_path depth for the boundary fixture"
    app = tmp_path / ("app" + "x" * pad)
    sdk_source = app / "runtime" / "external-cli"
    assert len(str(sdk_source)) == 260
    extended_sdk = Path("\\\\?\\" + str(sdk_source))
    extended_sdk.mkdir(parents=True)
    text = preservation_runner.script.read_text(encoding="utf-8")
    probe_call = r"try { [void][IO.File]::GetAttributes('\\?\'+$env:SystemRoot) }"
    assert text.count(probe_call) == 1
    text = text.replace(probe_call, r"try { throw (New-Object ArgumentException('simulated legacy runtime rejects device paths')) }")
    attribute_read = r"try { $sdkAttributes=[IO.File]::GetAttributes((Long-Path $sdkSource)) }"
    assert text.count(attribute_read) == 1
    blind = r"try { if (-not $script:DevicePathSupported -and $sdkSource.Length -ge 250) { throw (New-Object IO.DirectoryNotFoundException('simulated plain-path blindness')) }; $sdkAttributes=[IO.File]::GetAttributes((Long-Path $sdkSource)) }"
    text = text.replace(attribute_read, blind)
    preservation_runner.script.write_text(text, encoding="utf-8")
    completed, report, _, _ = preservation_runner(app)
    assert completed.returncode != 0
    report_text = report.read_text(encoding="utf-8")
    assert "Existing SDK directory is unreachable through plain paths" in report_text
    assert extended_sdk.exists()


def test_degraded_initialize_aborts_on_existing_max_path_bundle(tmp_path, preservation_runner):
    """Initialize must not report success while skipping an unreadable Node bundle.

    Initialize runs before the Preserve loop and seeds the managed CLI from the
    bundled runtime; a boundary-length bundle directory that the plain-path layer
    cannot see must abort with an explicit report, never a success=true JSON.
    """
    if sys.platform != "win32":
        pytest.skip("requires Windows PowerShell")
    app = tmp_path / "app"
    bundle = app / "runtime" / "node-runtime"
    pad = 260 - len(str(bundle))
    assert 0 < pad < 200, "unexpected tmp_path depth for the boundary fixture"
    app = tmp_path / ("app" + "x" * pad)
    bundle = app / "runtime" / "node-runtime"
    assert len(str(bundle)) == 260
    extended_bundle = Path("\\\\?\\" + str(bundle))
    extended_bundle.mkdir(parents=True)
    (extended_bundle / "node.exe").write_bytes(b"fixture node")
    text = preservation_runner.script.read_text(encoding="utf-8")
    probe_call = r"try { [void][IO.File]::GetAttributes('\\?\'+$env:SystemRoot) }"
    assert text.count(probe_call) == 1
    text = text.replace(probe_call, r"try { throw (New-Object ArgumentException('simulated legacy runtime rejects device paths')) }")
    candidate_read = r"try { $candidateIsDirectory=(([IO.File]::GetAttributes((Long-Path $candidate)) -band [IO.FileAttributes]::Directory) -ne 0) }"
    assert text.count(candidate_read) == 1
    blind = r"try { if (-not $script:DevicePathSupported -and $candidate.Length -ge 250) { throw (New-Object IO.DirectoryNotFoundException('simulated plain-path blindness')) }; $candidateIsDirectory=(([IO.File]::GetAttributes((Long-Path $candidate)) -band [IO.FileAttributes]::Directory) -ne 0) }"
    text = text.replace(candidate_read, blind)
    preservation_runner.script.write_text(text, encoding="utf-8")
    completed, report, _, _ = preservation_runner(app, mode="Initialize")
    assert completed.returncode != 0
    report_text = report.read_text(encoding="utf-8")
    assert "Existing bundled Node runtime is unreachable through plain paths" in report_text
    assert (extended_bundle / "node.exe").read_bytes() == b"fixture node"
