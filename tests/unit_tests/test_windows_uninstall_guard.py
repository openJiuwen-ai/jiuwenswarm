# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Windows installer guard and cleanup contract tests."""

from __future__ import annotations

import builtins
import importlib.util
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import uuid

import psutil
import pytest


ROOT = Path(__file__).resolve().parents[2]
ENTRY_PATH = ROOT / "scripts" / "jiuwenswarm_exe_entry.py"
INSTALLER_PATH = ROOT / "scripts" / "installer.iss"


@pytest.fixture
def exe_entry():
    spec = importlib.util.spec_from_file_location(
        "jiuwenswarm_exe_entry_uninstall_test",
        ENTRY_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_uninstall_worker_cli_passes_pid_and_timeout(exe_entry, monkeypatch):
    from jiuwenswarm.server.supervisor import shutdown

    stop = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(shutdown, "shutdown_resident_worker", stop)
    monkeypatch.setattr(sys, "argv", [
        "workswarm.exe", "--desktop-run-worker-lifecycle", "--shutdown-worker",
        "--legacy-worker-pid", "1234", "--timeout", "30",
    ])

    assert exe_entry._dispatch() is None
    stop.assert_awaited_once_with(legacy_worker_pid=1234, timeout=30.0)


@pytest.mark.skipif(os.name != "nt", reason="Windows kernel API")
def test_inaccessible_mutex_preserves_shared_settings(exe_entry, monkeypatch):
    kernel = Mock()
    kernel.OpenMutexW.return_value = None
    monkeypatch.setattr(exe_entry.ctypes, "WinDLL", Mock(return_value=kernel))
    monkeypatch.setattr(exe_entry.ctypes, "get_last_error", lambda: 5)
    assert exe_entry._windows_app_running()


def test_mixed_restore_arguments_cannot_dispatch_init(exe_entry, monkeypatch):
    init_main = Mock()
    monkeypatch.setitem(sys.modules, "jiuwenswarm.init_workspace", SimpleNamespace(main=init_main))
    monkeypatch.setattr(sys, "argv", ["workswarm.exe", "init", "--force", "--desktop-restore-upgrade-config"])
    with pytest.raises(ValueError, match="restore does not accept arguments"):
        exe_entry._dispatch()
    init_main.assert_not_called()


@pytest.mark.parametrize(
    "arguments, expected_on_windows",
    [
        (["jiuwenswarm.exe"], True),
        (["jiuwenswarm.exe", "--desktop-run-app"], True),
        (["jiuwenswarm.exe", "--desktop-run-web"], True),
        (["jiuwenswarm.exe", "--desktop-run-agent"], True),
        (["jiuwenswarm.exe", "--desktop-run-gateway"], True),
        (["jiuwenswarm.exe", "--desktop-install-update"], False),
    ],
)
def test_mutex_covers_desktop_process_tree(
    exe_entry,
    monkeypatch,
    arguments: list[str],
    expected_on_windows: bool,
):
    monkeypatch.setattr(exe_entry.sys, "frozen", True, raising=False)
    monkeypatch.setattr(exe_entry.sys, "argv", arguments)

    monkeypatch.setattr(exe_entry, "os", SimpleNamespace(name="nt"))
    assert exe_entry._should_hold_windows_app_mutex() is expected_on_windows


@pytest.mark.parametrize("outcome", ["exited", "access_denied", "timeout"])
def test_uninstall_email_mcp_cleanup(exe_entry, monkeypatch, tmp_path, outcome):
    backend = tmp_path / "resources" / "backend"
    node = backend / "runtime" / "node-runtime" / "node.exe"
    package = tmp_path / "npm-cache" / "node_modules"
    entry = package.joinpath(".bin", "..", "@codefuturist", "email-mcp", "dist", "main.js")

    target = Mock(info={"name": "node.exe"})
    target.exe.return_value = str(node)
    target.cmdline.return_value = [str(node), str(entry), "stdio"]
    unrelated = Mock(info={"name": "node.exe"})
    unrelated.exe.return_value = str(node)
    unrelated.cmdline.return_value = [str(node), str(tmp_path / "other.js")]
    other_install = Mock(info={"name": "node.exe"})
    other_install.exe.return_value = str(tmp_path / "other-install" / "node.exe")
    other_install.cmdline.return_value = target.cmdline.return_value

    if outcome == "access_denied":
        target.cmdline.side_effect = psutil.AccessDenied()

    wait_procs = Mock(return_value=([], [target] if outcome == "timeout" else []))
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: [unrelated, target, other_install])
    monkeypatch.setattr(psutil, "wait_procs", wait_procs)
    monkeypatch.setattr(exe_entry, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(exe_entry.sys, "frozen", True, raising=False)
    monkeypatch.setattr(exe_entry.sys, "executable", str(backend / "workswarm.exe"))

    assert exe_entry._stop_bundled_email_mcp() == (0 if outcome == "exited" else 1)
    if outcome == "access_denied":
        target.kill.assert_not_called()
        wait_procs.assert_called_once_with([], timeout=3)
    else:
        target.kill.assert_called_once_with()
        wait_procs.assert_called_once_with([target], timeout=3)
    unrelated.kill.assert_not_called()
    other_install.kill.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Windows frozen cleanup entry")
def test_cleanup_dispatch_runs_before_workspace_initialization(monkeypatch):
    original_import = builtins.__import__
    bootstrap_modules = {"jiuwenswarm.common._build_config", "jiuwenswarm.common.windows_upgrade_config"}

    def reject_application_import(name, *args, **kwargs):
        if name.startswith("jiuwenswarm") and name not in bootstrap_modules:
            pytest.fail(f"Cleanup imported application initialization: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_application_import)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["workswarm.exe", "--desktop-stop-bundled-email-mcp"])
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: [])
    monkeypatch.setattr(psutil, "wait_procs", lambda processes, timeout: ([], []))
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(ENTRY_PATH), run_name="__main__")
    assert exited.value.code == 0


def test_main_acquires_mutex_before_dispatch(exe_entry, monkeypatch):
    events: list[str] = []
    monkeypatch.setattr(
        exe_entry,
        "_acquire_windows_app_mutexes",
        lambda: events.append("acquire"),
    )
    monkeypatch.setattr(exe_entry, "_dispatch", lambda: events.append("dispatch"))

    exe_entry.main()

    assert events == ["acquire", "dispatch"]


def test_main_keeps_mutex_until_process_exit_after_failure(exe_entry, monkeypatch):
    events: list[str] = []

    def fail_dispatch() -> None:
        events.append("dispatch")
        raise RuntimeError("boom")

    monkeypatch.setattr(
        exe_entry,
        "_acquire_windows_app_mutexes",
        lambda: events.append("acquire"),
    )
    monkeypatch.setattr(exe_entry, "_dispatch", fail_dispatch)
    monkeypatch.setattr(exe_entry, "_write_child_error", lambda exc: None)

    assert exe_entry.main() == 1
    assert events == ["acquire", "dispatch"]


@pytest.mark.skipif(os.name != "nt", reason="Windows uninstall helper")
def test_uninstall_skips_shared_settings_while_another_instance_runs(exe_entry, monkeypatch):
    reset = Mock()
    remove = Mock(return_value=True)
    monkeypatch.setitem(sys.modules, "jiuwenswarm.common.config", SimpleNamespace(reset_external_cli_agents_in_config=reset))
    monkeypatch.setitem(sys.modules, "jiuwenswarm.channels.desktop.office_addins", SimpleNamespace(remove_all=remove))
    monkeypatch.setitem(sys.modules, "jiuwenswarm.common.paths", SimpleNamespace(get_user_workspace_dir=lambda: "workspace"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(exe_entry, "_ensure_stdio", Mock())
    holder = Mock(return_value=True)
    monkeypatch.setattr(exe_entry, "_windows_app_running", holder)

    def run_cleanup():
        for flag in ("--desktop-reset-external-cli-config", "--desktop-remove-office-addins"):
            monkeypatch.setattr(sys, "argv", ["workswarm.exe", flag])
            assert exe_entry._dispatch() == 0

    run_cleanup()
    reset.assert_not_called()
    remove.assert_not_called()
    holder.return_value = False
    run_cleanup()
    reset.assert_called_once_with()
    remove.assert_called_once_with("workspace")


@pytest.mark.skipif(os.name != "nt", reason="requires the Windows kernel API")
def test_windows_mutex_lifetime_follows_last_holder_process(tmp_path, exe_entry, monkeypatch):
    def start_holder(ready_path: Path, names: tuple[str, str]):
        child_code = """
import importlib.util
from pathlib import Path
import sys

entry_path = Path(sys.argv[1])
ready_path = Path(sys.argv[2])
mutex_names = tuple(sys.argv[3:])
spec = importlib.util.spec_from_file_location("mutex_holder_entry", entry_path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module._WINDOWS_APP_MUTEX_NAMES = mutex_names
module.sys.frozen = True
module.sys.argv = ["jiuwenswarm.exe"]
module._dispatch = lambda: None
module.main()
if len(module._WINDOWS_APP_MUTEX_HANDLES) != len(mutex_names):
    raise SystemExit("not all mutex handles were created")
ready_path.write_text("ready", encoding="utf-8")
sys.stdin.read(1)
"""
        process = subprocess.Popen(
            [sys.executable, "-c", child_code, str(ENTRY_PATH), str(ready_path), *names],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 10
        while not ready_path.exists() and process.poll() is None:
            if time.monotonic() >= deadline:
                process.kill()
                raise AssertionError("mutex holder did not become ready")
            time.sleep(0.05)
        if process.poll() is not None:
            error = process.stderr.read() if process.stderr else ""
            raise AssertionError(f"mutex holder exited early: {error}")
        return process

    def stop_holder(process: subprocess.Popen[str]) -> None:
        assert process.stdin is not None
        process.stdin.write("x")
        process.stdin.flush()
        process.stdin.close()
        process.wait(timeout=10)
        error = process.stderr.read() if process.stderr else ""
        assert process.returncode == 0, error

    suffix = uuid.uuid4().hex
    mutex_names = (f"JiuwenSwarm.Test.{suffix}", f"Global\\JiuwenSwarm.Test.{suffix}")
    monkeypatch.setattr(exe_entry, "_WINDOWS_APP_MUTEX_NAMES", mutex_names)
    first = start_holder(tmp_path / "first.ready", mutex_names)
    second = start_holder(tmp_path / "second.ready", mutex_names)

    try:
        assert exe_entry._windows_app_running()

        stop_holder(first)
        assert exe_entry._windows_app_running()

        stop_holder(second)
        assert not exe_entry._windows_app_running()
    finally:
        for process in (first, second):
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def test_installer_blocks_running_app_and_preserves_user_data(exe_entry):
    script = INSTALLER_PATH.read_text(encoding="utf-8")
    uninstall_delete = script.split("[UninstallDelete]", maxsplit=1)[1].split(
        "[Run]",
        maxsplit=1,
    )[0]

    assert exe_entry._WINDOWS_APP_MUTEX_NAMES == (
        "JiuwenSwarm.App",
        r"Global\JiuwenSwarm.App",
        "WorkSwarm.App",
        r"Global\WorkSwarm.App",
    )
    app_mutex = next(
        line.removeprefix("AppMutex=")
        for line in script.splitlines()
        if line.startswith("AppMutex=")
    ).split(",")
    assert set(exe_entry._LEGACY_WINDOWS_APP_MUTEX_NAMES) <= set(app_mutex)
    assert "{#MyAppName}.App" in app_mutex
    assert "Global\\{#MyAppName}.App" in app_mutex
    assert "CloseApplications=yes" in script
    assert "CloseApplications=force" not in script
    assert 'Name: "{app}\\_internal"' in uninstall_delete
    assert 'Name: "{app}\\runtime"' in uninstall_delete
    assert 'Name: "{app}\\{#MyAppExeName}"' in uninstall_delete
    assert 'Type: dirifempty; Name: "{app}"' in uninstall_delete
    assert 'Type: filesandordirs; Name: "{app}"' not in uninstall_delete
    assert "{userappdata}" not in uninstall_delete
    assert "{userprofile}" not in uninstall_delete


def test_installer_cleans_only_confirmed_stale_openjiuwen_descriptions():
    script = INSTALLER_PATH.read_text(encoding="utf-8")

    assert "PrivilegesRequired=lowest" in script
    assert "procedure CleanupStaleOpenJiuwenDescriptions();" in script
    assert "function HasNestedDescriptionReplacement" in script
    assert "CompareText(FindRec.Name, 'fragments') <> 0" in script
    assert "AddBackslash(LanguageDirectory) + '*.md'" in script
    assert "Unable to remove stale OpenJiuwen description" in script

    step_handler = script.index("procedure CurStepChanged")
    post_install_guard = script.index("CurStep <> ssPostInstall", step_handler)
    cleanup_call = script.index(
        "  CleanupStaleOpenJiuwenDescriptions();",
        post_install_guard,
    )
    assert post_install_guard < cleanup_call

    for removed_doctor_marker in (
        "DoctorPassed",
        "DoctorSucceeded",
        "ExecAsOriginalUser",
        "--doctor --doctor-output",
    ):
        assert removed_doctor_marker not in script
