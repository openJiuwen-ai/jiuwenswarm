# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cancelling a CLI login must stop that login's processes, and only those.

These tests start real processes. For sandboxed logins only the transport is
replaced: the scripts ``cli_sandbox`` generates run in a local shell instead of
the sandbox exec API, so ``start_detached``, the pending-auth registry and
``cancel_connect`` are the production code. Races are pinned by hooking the
function a competing request would interleave with, not by timing.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psutil
import pytest

from jiuwenswarm.common import owned_subprocess
from jiuwenswarm.server.runtime.mcp import cli_driver, cli_sandbox, registry
from jiuwenswarm.server.runtime.mcp.cli_driver import (
    CliDriver,
    CliManifest,
    CommandResult,
    InstallResult,
)

_posix_only = pytest.mark.skipif(os.name == "nt", reason="sandbox scripts need a POSIX shell")

_NAMES = ("connector-a", "connector-b")
_AUTH_DOMAIN = "accounts.example.com"
_EXIT_TIMEOUT_S = 5.0

# Records its pid under its own tag, prints an auth URL carrying that tag unless
# told to stay silent, then waits for the user like a real CLI.
_LOGIN_SOURCE = f"""
import os, pathlib, sys, time
tag = pathlib.Path(sys.argv[1])
tag.write_text(str(os.getpid()))
if "silent" not in sys.argv:
    print("open https://{_AUTH_DOMAIN}/" + tag.name, flush=True)
time.sleep(60)
"""

# npm bin wrappers run the native binary through ``execFileSync``: the wrapper
# is the recorded pid and the login is its child.
_WRAPPER_SOURCE = """
import subprocess, sys
subprocess.run([sys.executable, *sys.argv[1:]])
"""

# setsid(1) ships with util-linux; macOS only has the system call.
_SETSID_SOURCE = f"""#!{sys.executable}
import os, sys
os.setsid()
os.execvp(sys.argv[1], sys.argv[1:])
"""

# cat(1) that holds back the first read of a pid file until ``resume`` exists.
_HELD_CAT_SOURCE = """#!/bin/sh
case "$*" in
*.pid)
    if mkdir {held} 2>/dev/null; then
        n=0
        while [ ! -e {resume} ] && [ $n -lt 200 ]; do sleep 0.05; n=$((n + 1)); done
    fi ;;
esac
exec {cat} "$@"
"""


class _LocalShell:
    """Stand-in for the sandbox shell: runs the script in a local shell."""

    def __init__(self, shell: str, path_env: str) -> None:
        self._shell = shell
        self._path_env = path_env

    async def execute_cmd(
        self, command: str, *, timeout: int, environment: dict[str, str] | None,
    ) -> SimpleNamespace:
        done = subprocess.run(
            [self._shell, "-c", command],
            capture_output=True,
            text=True,
            timeout=min(timeout, 30),
            env={"PATH": self._path_env, **(environment or {})},
            start_new_session=True,
        )
        return SimpleNamespace(
            data=SimpleNamespace(
                exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr,
            ),
        )


class _Logins:
    """Builds login commands and tracks the login processes they start."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.started: list[psutil.Process] = []
        (directory / "login.py").write_text(_LOGIN_SOURCE)
        (directory / "wrapper.py").write_text(_WRAPPER_SOURCE)

    def command(self, tag: str, form: str = "single") -> str:
        """Return the shell command of a login that is found again by *tag*."""
        python = shlex.quote(sys.executable)
        script, wrapper, pid_file, release = (
            shlex.quote(str(self.directory / name))
            for name in ("login.py", "wrapper.py", tag, "release")
        )
        forms = {
            "single": f"{python} {script} {pid_file}",
            "silent": f"{python} {script} {pid_file} silent",
            "pipeline": f"{python} {script} {pid_file} | cat",
            "npm-wrapper": f"{python} {wrapper} {script} {pid_file}",
            # The shell exits once the test creates ``release``; the login stays.
            "background": (
                f"{python} {script} {pid_file} & "
                f"while [ ! -e {release} ]; do sleep 0.05; done"
            ),
        }
        return forms[form]

    def process(self, tag: str) -> psutil.Process:
        """Wait for the login started under *tag* and return its process."""
        pid_file = self.directory / tag
        assert _eventually(lambda: pid_file.exists() and pid_file.read_text() != "")
        process = psutil.Process(int(pid_file.read_text()))
        self.started.append(process)
        return process


def _auth_files() -> set[Path]:
    """Return the pid and log files of all sandboxed logins."""
    return set((cli_sandbox._runtime_dir() / "auth").glob("*"))


def _auth_url(tag: str) -> str:
    return f"https://{_AUTH_DOMAIN}/{tag}"


def _eventually(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + _EXIT_TIMEOUT_S
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def _is_running(process: psutil.Process) -> bool:
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _exits_in_time(process: psutil.Process) -> bool:
    return _eventually(lambda: not _is_running(process))


def _driver(name: str, *commands: str) -> CliDriver:
    """Return a driver with one login step per command, not authenticated."""
    manifest = CliManifest(
        auth_steps=[
            {
                "command": command,
                "authWaitForExit": True,
                "authUrlDomain": _AUTH_DOMAIN,
            }
            for command in commands
        ],
        status_cmd="status",
    )
    driver = CliDriver(name, manifest, lambda cmd: CommandResult(cmd, 1))
    driver._sandbox_runner = lambda cmd: CommandResult(cmd, 1)
    driver.install = lambda: InstallResult(
        name=name, installed=True, version="1.0.0", min_version="1.0.0", version_ok=True,
    )
    return driver


def _start(logins: _Logins, name: str, form: str) -> psutil.Process:
    step = _driver(name, logins.command(name, form)).auth_step(0)
    assert step.auth_url == _auth_url(name)
    login = logins.process(name)
    assert _is_running(login)
    return login


def _write_executable(path: Path, source: str) -> None:
    path.write_text(source)
    path.chmod(0o755)


class _Reconnect:
    """Drives request A into its second login step and lets the user reconnect.

    A resumes through ``complete_cli_auth`` once its first step is authorized.
    ``mcp.wait_auth`` holds no lock, so the user can cancel and connect again
    (request B, which starts at the first step) while A is anywhere in there.
    """

    name = "connector-a"

    def __init__(self, logins: _Logins, monkeypatch: pytest.MonkeyPatch) -> None:
        self._logins = logins
        self._cancelled = False
        self.result: dict = {}
        monkeypatch.setattr(
            registry, "_resolve_package", lambda n: SimpleNamespace(integration_type="cli"),
        )
        monkeypatch.setattr(cli_driver, "CliDriver", self._make_driver)

    def _make_driver(self, name: str) -> CliDriver:
        driver = _driver(
            name, self._logins.command("login-b"), self._logins.command("login-a"),
        )
        # Authorized for A; the cancel sends the user back to the first step.
        driver._runner = lambda cmd: CommandResult(cmd, 1 if self._cancelled else 0)
        return driver

    def cancel(self) -> None:
        registry.cancel_connect(self.name)
        self._cancelled = True

    def connect(self) -> None:
        self.result = registry.connect_mcp(self.name)
        self._logins.process("login-b")

    def assert_only_the_new_login_is_left(self, result_a: dict) -> None:
        """A is cancelled and gone; B is running, registered and cancellable."""
        login_b = self._logins.started[-1]
        assert _is_running(login_b)
        assert result_a == {"type": "cancelled", "name": self.name, "integration_type": "cli"}
        for login_a in self._logins.started[:-1]:
            assert _exits_in_time(login_a)
        pending = cli_driver._PENDING_AUTH_PROCS[self.name]
        assert pending.pid == os.getpgid(login_b.pid)
        assert _auth_files() == {pending.log_path}
        assert self.result["auth_required"] is True
        assert self.result["auth_url"] == _auth_url("login-b")

        registry.cancel_connect(self.name)
        assert _exits_in_time(login_b)
        assert _auth_files() == set()


@pytest.fixture
def logins(tmp_path) -> Iterator[_Logins]:
    """Login factory that leaves neither processes nor registrations behind."""
    tracked = _Logins(tmp_path)
    with patch("jiuwenswarm.server.runtime.mcp.state_store.get_mcp_record", return_value=None):
        yield tracked
        for name in _NAMES:
            # Also drops the owned_subprocess entry of a login still pending.
            cli_driver.cancel_pending_auth_proc(name)
            registry.clear_connect_cancel(name)
    for process in tracked.started:
        try:
            process.kill()  # Only matters after a failed test.
        except psutil.NoSuchProcess:
            pass


@pytest.fixture(params=["bash", "dash"])
def local_sandbox(request, tmp_path, monkeypatch) -> Path:
    """Route sandbox execs to a local shell.

    Providers run commands with bash or with ``/bin/sh`` (dash on Debian).

    Returns:
        A directory the sandbox shell searches first for its commands.
    """
    shell = shutil.which(request.param)
    if shell is None:
        pytest.skip(f"{request.param} is not installed")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if shutil.which("setsid") is None:
        _write_executable(bin_dir / "setsid", _SETSID_SOURCE)
    path_env = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
    operation = SimpleNamespace(shell=lambda: _LocalShell(shell, path_env))
    monkeypatch.setattr(cli_sandbox, "_get_sys_operation", lambda: operation)
    monkeypatch.setattr(cli_sandbox, "_runtime_dir", lambda: tmp_path / "runtime")
    return bin_dir


@_posix_only
@pytest.mark.parametrize("form", ["single", "pipeline", "npm-wrapper"])
def test_cancel_connect_stops_the_login_process(local_sandbox, logins, form) -> None:
    login = _start(logins, "connector-a", form)

    registry.cancel_connect("connector-a")

    assert _exits_in_time(login)


@_posix_only
def test_cancel_connect_keeps_other_logins_in_the_shared_sandbox(local_sandbox, logins) -> None:
    cancelled = _start(logins, "connector-a", "pipeline")
    other = _start(logins, "connector-b", "pipeline")

    registry.cancel_connect("connector-a")

    assert _exits_in_time(cancelled)
    assert _is_running(other)


@_posix_only
def test_cancel_after_a_poll_stops_a_login_that_outlived_its_shell(
    local_sandbox, logins, monkeypatch,
) -> None:
    """Polling must not drop the handle while the login's group has members."""
    name = "connector-a"
    login = _start(logins, name, "background")
    shell = psutil.Process(cli_driver._PENDING_AUTH_PROCS[name].pid)
    assert os.getpgid(login.pid) == shell.pid
    (logins.directory / "release").touch()
    assert _exits_in_time(shell)
    assert _is_running(login)
    monkeypatch.setattr(cli_driver, "CliDriver", lambda n: _driver(n, "unused"))

    assert registry.complete_cli_auth(name, 0)["auth_pending"] is True
    registry.cancel_connect(name)

    assert _exits_in_time(login)


@_posix_only
def test_poll_releases_the_login_once_its_whole_group_exited(local_sandbox, logins) -> None:
    name = "connector-a"
    login = _start(logins, name, "pipeline")
    leader = cli_driver._PENDING_AUTH_PROCS[name].pid
    driver = _driver(name, "unused")
    assert driver.auth_proc_done() is False

    login.terminate()

    assert _eventually(lambda: driver.auth_proc_done() is True)
    assert name not in cli_driver._PENDING_AUTH_PROCS
    assert leader not in owned_subprocess._OWNED
    assert _auth_files() == set()


@_posix_only
def test_a_login_that_reports_no_pid_fails_and_leaves_no_files(local_sandbox, logins) -> None:
    _write_executable(local_sandbox / "setsid", "#!/bin/sh\nexit 1\n")

    step = _driver("connector-a", logins.command("login-a")).auth_step(0)

    assert step.succeeded is False
    assert "connector-a" not in cli_driver._PENDING_AUTH_PROCS
    assert _auth_files() == set()


@_posix_only
def test_kill_process_is_idempotent_after_the_login_is_gone(local_sandbox, logins) -> None:
    login = _start(logins, "connector-a", "pipeline")
    leader = cli_driver._PENDING_AUTH_PROCS["connector-a"].pid

    cli_sandbox.kill_process(leader)
    assert _exits_in_time(login)

    cli_sandbox.kill_process(leader)  # Must not raise.


@_posix_only
def test_cancel_while_the_login_is_starting_stops_it_at_once(
    local_sandbox, logins, monkeypatch,
) -> None:
    """The cancel lands after the process exists but before it is registered,
    so ``cancel_connect`` finds nothing to kill. The login prints no URL: the
    connect flow must stop it without sitting out the URL wait first."""
    name = "connector-a"
    real_start = cli_sandbox.start_detached
    cancelled_at: list[float] = []

    def _start_then_cancel(command: str, **kwargs) -> int | None:
        pid = real_start(command, **kwargs)
        logins.process(name)
        assert name not in cli_driver._PENDING_AUTH_PROCS
        registry.cancel_connect(name)
        cancelled_at.append(time.monotonic())
        return pid

    monkeypatch.setattr(cli_sandbox, "start_detached", _start_then_cancel)
    monkeypatch.setattr(
        cli_driver, "CliDriver", lambda n: _driver(n, logins.command(n, "silent")),
    )

    result = registry._connect_cli(name, 0)

    assert time.monotonic() - cancelled_at[0] < cli_driver._AUTH_URL_WAIT_S
    assert result == {"type": "cancelled", "name": name, "integration_type": "cli"}
    assert _exits_in_time(logins.started[0])
    assert name not in cli_driver._PENDING_AUTH_PROCS


@_posix_only
@pytest.mark.parametrize("moment", ["login-started", "login-being-killed", "cancel-noticed"])
def test_reconnect_while_a_cancelled_login_unwinds(
    local_sandbox, logins, monkeypatch, moment,
) -> None:
    """A is cancelled right after its login started. B completes its start at
    *moment*, on A's own way from there to its ``cancelled`` result."""
    reconnect = _Reconnect(logins, monkeypatch)
    real_start = cli_sandbox.start_detached
    real_kill = cli_sandbox.kill_process
    real_cancelled = CliDriver.auth_cancelled
    reached: list[str] = []

    def _reach(point: str) -> None:
        if point == moment and not reached:
            reached.append(point)
            reconnect.connect()

    def _started(command: str, **kwargs) -> int | None:
        pid = real_start(command, **kwargs)
        if "login-a" in command:
            logins.process("login-a")
            assert reconnect.name not in cli_driver._PENDING_AUTH_PROCS
            reconnect.cancel()
            _reach("login-started")
        return pid

    def _being_killed(pid: int) -> None:
        _reach("login-being-killed")
        real_kill(pid)

    def _noticed(driver: CliDriver) -> bool:
        cancelled = real_cancelled(driver)
        if cancelled:
            _reach("cancel-noticed")
        return cancelled

    monkeypatch.setattr(cli_sandbox, "start_detached", _started)
    monkeypatch.setattr(cli_sandbox, "kill_process", _being_killed)
    monkeypatch.setattr(CliDriver, "auth_cancelled", _noticed)

    result = registry.complete_cli_auth(reconnect.name, 0)

    assert reached == [moment]
    reconnect.assert_only_the_new_login_is_left(result)


@_posix_only
def test_reconnect_before_a_cancelled_login_reported_its_pid(
    local_sandbox, logins, monkeypatch,
) -> None:
    """A's login has written its pid, but the sandbox script has not read it
    back yet. B's start must not replace what A is about to read."""
    held, resume = logins.directory / "held", logins.directory / "resume"
    _write_executable(
        local_sandbox / "cat",
        _HELD_CAT_SOURCE.format(
            held=shlex.quote(str(held)),
            resume=shlex.quote(str(resume)),
            cat=shlex.quote(shutil.which("cat")),
        ),
    )
    reconnect = _Reconnect(logins, monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request_a = pool.submit(registry.complete_cli_auth, reconnect.name, 0)
        try:
            assert _eventually(held.exists)
            login_a = logins.process("login-a")
            assert _is_running(login_a)
            assert reconnect.name not in cli_driver._PENDING_AUTH_PROCS

            reconnect.cancel()
            reconnect.connect()
            assert not request_a.done()
        finally:
            resume.touch()
        result = request_a.result(timeout=30)

    reconnect.assert_only_the_new_login_is_left(result)


@_posix_only
def test_reconnect_before_the_next_step_of_a_cancelled_login(
    local_sandbox, logins, monkeypatch,
) -> None:
    """A has just seen that it is not cancelled and moves on to its next step;
    B is complete before that step begins, so the step must not start."""
    reconnect = _Reconnect(logins, monkeypatch)
    real_cancelled = CliDriver.auth_cancelled
    seen: list[bool] = []

    def _checked(driver: CliDriver) -> bool:
        cancelled = real_cancelled(driver)
        seen.append(cancelled)
        if len(seen) == 1:
            reconnect.cancel()
            reconnect.connect()
        return cancelled

    monkeypatch.setattr(CliDriver, "auth_cancelled", _checked)

    result = registry.complete_cli_auth(reconnect.name, 0)

    assert seen[0] is False
    reconnect.assert_only_the_new_login_is_left(result)
    assert not (logins.directory / "login-a").exists()


@_posix_only
def test_a_multi_step_login_continues_when_nobody_cancels(
    local_sandbox, logins, monkeypatch,
) -> None:
    reconnect = _Reconnect(logins, monkeypatch)

    result = registry.complete_cli_auth(reconnect.name, 0)

    login = logins.process("login-a")
    assert _is_running(login)
    assert result["auth_required"] is True
    assert result["step_index"] == 1
    assert result["auth_url"] == _auth_url("login-a")
    assert cli_driver._PENDING_AUTH_PROCS[reconnect.name].pid == os.getpgid(login.pid)


@_posix_only
def test_cancel_during_the_status_probe_starts_no_further_step(
    local_sandbox, logins, monkeypatch,
) -> None:
    """The first step is done; cancel and reconnect both land during the probe,
    so the cancel marker is already cleared when it returns."""
    name = "connector-a"

    def _authenticated_but_cancelled(cmd: str) -> CommandResult:
        registry.cancel_connect(name)
        registry.clear_connect_cancel(name)  # What a reconnect does first.
        return CommandResult(cmd, 0)

    def _make_driver(connector: str) -> CliDriver:
        driver = _driver(connector, "unused", logins.command("login-a"))
        driver._runner = _authenticated_but_cancelled
        return driver

    monkeypatch.setattr(cli_driver, "CliDriver", _make_driver)

    result = registry.complete_cli_auth(name, 0)

    assert result == {"type": "cancelled", "name": name, "integration_type": "cli"}
    assert not (logins.directory / "login-a").exists()


@_posix_only
def test_cancel_before_registration_stops_a_login_on_the_host(logins, monkeypatch) -> None:
    """Without a sandbox the login is a direct child; the same rule applies."""
    name = "connector-a"
    driver = _driver(name, logins.command(name))
    driver._sandbox_runner = None
    real_popen = subprocess.Popen
    started: list[subprocess.Popen] = []

    class _CancelledWhileStarting(real_popen):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            started.append(self)
            registry.cancel_connect(name)

    monkeypatch.setattr(cli_driver.subprocess, "Popen", _CancelledWhileStarting)

    step = driver.auth_step(0)

    assert _eventually(lambda: started[0].poll() is not None)
    assert step.succeeded is False
    assert name not in cli_driver._PENDING_AUTH_PROCS


@pytest.mark.parametrize("pid", [1, 0, -5])
def test_kill_process_refuses_pids_that_would_broadcast(pid) -> None:
    with patch.object(cli_sandbox, "run_in_sandbox") as run:
        cli_sandbox.kill_process(pid)
    run.assert_not_called()


def test_kill_process_tolerates_an_unreachable_sandbox() -> None:
    unreachable = CommandResult("x", -1, stderr="sandbox gone")
    with patch.object(cli_sandbox, "run_in_sandbox", return_value=unreachable) as run:
        cli_sandbox.kill_process(4242)  # Must not raise.
    # dash is not installed everywhere, so pin the form it accepts here too.
    assert " -- " not in run.call_args[0][0]
