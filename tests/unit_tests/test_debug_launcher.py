# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Unit tests for ``jiuwenswarm-start debug`` and ``jiuwenswarm-stop``."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from jiuwenswarm import debug_launcher
from jiuwenswarm.debug_launcher import (
    DebugState,
    build_debug_log_path,
    clear_debug_state,
    get_debug_state_path,
    is_debug_service_alive,
    read_debug_state,
    run_debug,
    stop_debug_service,
    write_debug_state,
)
from jiuwenswarm.start_services import _parse_args, _validate_args


@pytest.fixture
def debug_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point REPO_ROOT at a scratch checkout with the layout debug mode needs."""
    frontend = tmp_path / "jiuwenswarm" / "channels" / "web" / "frontend"
    frontend.mkdir(parents=True)
    (frontend / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

    monkeypatch.setattr(debug_launcher, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(debug_launcher, "WEB_DEV_DIR", frontend)
    # Keep the developer's real config.yaml out of the uv sync extras.
    monkeypatch.setattr(debug_launcher, "get_config_file", lambda: tmp_path / "config.yaml")
    return tmp_path


def _state(pid: int = 4242, log_file: str = "/tmp/swarm.log") -> DebugState:
    """Build legacy state; CLI tests patch verification separately."""
    return DebugState(
        pid=pid,
        started_at=0.0,
        log_file=log_file,
        command=[sys.executable, "-m", "jiuwenswarm.start_services", "all"],
        cwd="/tmp",
    )


@pytest.fixture
def verified_debug_identity(monkeypatch):
    monkeypatch.setattr(debug_launcher, "_debug_process_identity", lambda state: 1_000_000.0)


# --------------------------------------------------------------------------
# State file round-trip
# --------------------------------------------------------------------------


def test_state_roundtrip(debug_root: Path):
    state = _state(pid=1234)
    write_debug_state(state)

    assert get_debug_state_path() == debug_root / "logs" / "debug_service.json"
    loaded = read_debug_state()
    assert loaded is not None
    assert loaded.pid == 1234
    assert loaded.log_file == state.log_file
    assert loaded.command == state.command


def test_read_debug_state_missing(debug_root: Path):
    assert read_debug_state() is None


def test_read_debug_state_corrupt(debug_root: Path):
    path = get_debug_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all", encoding="utf-8")
    assert read_debug_state() is None


def test_read_debug_state_rejects_bad_pid(debug_root: Path):
    path = get_debug_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": 0, "log_file": "x"}), encoding="utf-8")
    assert read_debug_state() is None


def test_clear_debug_state(debug_root: Path):
    write_debug_state(_state())
    assert clear_debug_state() is True
    assert clear_debug_state() is False


def test_write_debug_state_leaves_no_temp_files(debug_root: Path):
    write_debug_state(_state(pid=111))
    write_debug_state(_state(pid=222))
    state_path = get_debug_state_path()
    assert [path.name for path in state_path.parent.iterdir()] == [state_path.name]
    assert read_debug_state().pid == 222


def test_write_debug_state_keeps_previous_state_when_replace_fails(
    debug_root: Path, monkeypatch: pytest.MonkeyPatch
):
    """Unlinking before renaming lost the file when the rename failed."""
    write_debug_state(_state(pid=111))
    state_path = get_debug_state_path()
    previous = state_path.read_text(encoding="utf-8")

    def fail_replace(source, target):
        raise PermissionError(13, "file is locked")

    monkeypatch.setattr(debug_launcher.os, "replace", fail_replace)
    with pytest.raises(PermissionError):
        write_debug_state(_state(pid=222))
    assert state_path.read_text(encoding="utf-8") == previous
    assert [path.name for path in state_path.parent.iterdir()] == [state_path.name]


# --------------------------------------------------------------------------
# Log file naming
# --------------------------------------------------------------------------


def test_build_debug_log_path_timestamp_suffix(debug_root: Path):
    now = datetime(2025, 8, 5, 14, 30, 0)
    path = build_debug_log_path(now)
    assert path.name == "swarm-20250805-143000.log"
    assert path.parent == debug_root / "logs"


def test_build_debug_log_path_avoids_collision(debug_root: Path):
    now = datetime(2025, 8, 5, 14, 30, 0)
    log_dir = debug_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "swarm-20250805-143000.log").write_text("", encoding="utf-8")

    path = build_debug_log_path(now)
    assert path.name == "swarm-20250805-143000-2.log"


# --------------------------------------------------------------------------
# Access-URL banner relay
# --------------------------------------------------------------------------


# Real shape of start_services._print_port_banner output, including the partial
# banner it prints first and the refreshed one once everything is reachable.
_PARTIAL_BANNER = """\
[start_services] ✓ Web UI ready (port 6173)

================================================================
  服务启动中，端口信息如下：
  ✓ Web UI                 http://localhost:6173
  … Gateway HTTP           http://localhost:20001
================================================================

"""

_READY_BANNER = """\
[start_services] ✓ Gateway HTTP ready (port 20001)

================================================================
  服务已启动，端口信息如下：
  ✓ Web UI                 http://localhost:6173
  ✓ Gateway HTTP           http://localhost:20001
================================================================

2026-08-05 11:48:17.399 INFO gateway: something else
"""


def test_extract_port_banners_finds_each_block():
    banners = debug_launcher._extract_port_banners(_PARTIAL_BANNER + _READY_BANNER)

    assert len(banners) == 2
    assert "服务启动中" in banners[0][0]
    assert "服务已启动" in banners[1][0]
    # Rows are kept, separators and trailing log lines are not.
    assert banners[1][1:] == [
        "  ✓ Web UI                 http://localhost:6173",
        "  ✓ Gateway HTTP           http://localhost:20001",
    ]


def test_extract_port_banners_ignores_unrelated_log():
    assert debug_launcher._extract_port_banners("just some log lines\n") == []


def test_wait_for_port_banner_returns_ready_banner(tmp_path: Path):
    log_path = tmp_path / "swarm.log"
    log_path.write_text(_PARTIAL_BANNER + _READY_BANNER, encoding="utf-8")

    with patch.object(debug_launcher, "is_process_alive", return_value=True):
        banner = debug_launcher._wait_for_port_banner(log_path, 4242, timeout=1.0)

    assert banner is not None
    assert "服务已启动" in banner[0]
    assert any("6173" in line for line in banner)


def test_wait_for_port_banner_appears_after_a_delay(tmp_path: Path):
    """The banner is written while we are already polling."""
    log_path = tmp_path / "swarm.log"
    log_path.write_text("starting...\n", encoding="utf-8")

    polls = {"count": 0}

    def _sleep(_seconds: float) -> None:
        polls["count"] += 1
        if polls["count"] == 3:
            log_path.write_text(_PARTIAL_BANNER + _READY_BANNER, encoding="utf-8")

    with patch.object(debug_launcher, "is_process_alive", return_value=True):
        with patch.object(debug_launcher.time, "sleep", side_effect=_sleep):
            banner = debug_launcher._wait_for_port_banner(log_path, 4242, timeout=30.0)

    assert banner is not None
    assert "服务已启动" in banner[0]


def test_wait_for_port_banner_stops_when_service_dies(tmp_path: Path):
    """A crashed service must not keep us waiting for a banner that never comes."""
    log_path = tmp_path / "swarm.log"
    log_path.write_text("boom\n", encoding="utf-8")

    clock = MagicMock(time=debug_launcher.time.time, sleep=MagicMock())
    with patch.object(debug_launcher, "is_process_alive", return_value=False):
        with patch.object(debug_launcher, "time", clock):
            banner = debug_launcher._wait_for_port_banner(log_path, 4242, timeout=30.0)

    assert banner is None
    clock.sleep.assert_not_called()


def test_wait_for_port_banner_falls_back_to_partial(tmp_path: Path):
    """If only the "starting" banner ever lands, report it rather than nothing."""
    log_path = tmp_path / "swarm.log"
    log_path.write_text(_PARTIAL_BANNER, encoding="utf-8")

    alive = iter([True, False])
    with patch.object(debug_launcher, "is_process_alive", side_effect=lambda _p: next(alive)):
        with patch.object(debug_launcher.time, "sleep", return_value=None):
            banner = debug_launcher._wait_for_port_banner(log_path, 4242, timeout=30.0)

    assert banner is not None
    assert "服务启动中" in banner[0]


def test_wait_for_port_banner_handles_missing_log(tmp_path: Path):
    with patch.object(debug_launcher, "is_process_alive", return_value=False):
        assert (
            debug_launcher._wait_for_port_banner(tmp_path / "nope.log", 4242, timeout=1.0)
            is None
        )


# --------------------------------------------------------------------------
# PID-reuse guard
# --------------------------------------------------------------------------


def test_is_debug_service_alive_false_when_dead(debug_root: Path):
    with patch.object(debug_launcher, "is_process_alive", return_value=False):
        assert is_debug_service_alive(_state()) is False


@pytest.mark.parametrize(
    ("create_time", "expected"),
    [
        # PID was recycled: the live process was created long after our spawn.
        pytest.param(1_500_000.0, False, id="recycled-pid"),
        # Create time matches the recorded spawn: the process is ours.
        pytest.param(1_000_000.4, True, id="matching-create-time"),
    ],
)
def test_is_debug_service_alive_checks_process_create_time(
    debug_root: Path, create_time: float, expected: bool
):
    state = DebugState(
        pid=4242,
        started_at=1_000_000.0,
        log_file="/tmp/swarm.log",
        command=["python"],
        cwd="/tmp",
    )
    fake_proc = MagicMock()
    fake_proc.create_time.return_value = create_time
    with patch.object(debug_launcher, "is_process_alive", return_value=True):
        with patch("psutil.Process", return_value=fake_proc):
            assert is_debug_service_alive(state) is expected


# --------------------------------------------------------------------------
# run_debug pipeline
# --------------------------------------------------------------------------


def _patch_pipeline(*, run_codes: list[int], spawn_pid: int | None = 9999):
    """Patch every external effect of run_debug and record the executed steps.

    Args:
        run_codes: Exit codes returned by consecutive subprocess.run calls.
        spawn_pid: PID of the fake background process, None to fail the spawn.

    Returns:
        Tuple of (context-manager list, recorded-calls list).
    """
    calls: list[tuple[list[str], str]] = []
    codes = iter(run_codes)

    def _fake_run(cmd, cwd=None, check=False):
        calls.append((list(cmd), str(cwd)))
        result = MagicMock()
        result.returncode = next(codes)
        return result

    def _fake_popen(cmd, **kwargs):
        calls.append((list(cmd), str(kwargs.get("cwd"))))
        if spawn_pid is None:
            raise OSError("spawn failed")
        proc = MagicMock()
        proc.pid = spawn_pid
        return proc

    patches = [
        patch.object(debug_launcher.subprocess, "run", side_effect=_fake_run),
        patch.object(debug_launcher.subprocess, "Popen", side_effect=_fake_popen),
        patch.object(debug_launcher.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"),
        patch.object(debug_launcher.platform, "system", return_value="Linux"),
        patch.object(debug_launcher, "is_process_alive", return_value=True),
        patch.object(debug_launcher.time, "sleep", return_value=None),
        # Real banner tailing polls the clock; short-circuit it here.
        patch.object(
            debug_launcher,
            "_wait_for_port_banner",
            return_value=["  服务已启动，端口信息如下：", "  ✓ Web UI  http://localhost:6173"],
        ),
    ]
    return patches, calls


def _enter(patches):
    """Enter every patch and return them for teardown."""
    for item in patches:
        item.start()
    return patches


def _exit(patches):
    """Stop every patch."""
    for item in patches:
        item.stop()


def test_run_debug_happy_path(debug_root: Path, caplog: pytest.LogCaptureFixture):
    patches, calls = _patch_pipeline(run_codes=[0, 0, 0])
    _enter(patches)
    try:
        with caplog.at_level("INFO"):
            assert run_debug() == 0
    finally:
        _exit(patches)

    # The resolved access URLs must reach the terminal, not just the log file:
    # start_services shifts the whole port group when 5173 is taken.
    assert any("http://localhost:6173" in record.message for record in caplog.records)

    executed = [cmd for cmd, _cwd in calls]
    assert executed[0] == ["/usr/bin/npm", "install"]
    assert executed[1] == ["/usr/bin/npm", "run", "build"]
    assert executed[2] == ["/usr/bin/uv", "sync"]
    expected_executable = getattr(sys, "_base_executable", sys.executable)
    if os.name != "nt" or not Path(expected_executable).is_file():
        expected_executable = sys.executable
    expected_service_command = [
        expected_executable,
        "-m",
        "jiuwenswarm.start_services",
        "all",
    ]
    assert executed[3] == expected_service_command

    # npm steps run inside the frontend project, uv sync at the repo root.
    assert calls[0][1] == str(debug_launcher.WEB_DEV_DIR)
    assert calls[1][1] == str(debug_launcher.WEB_DEV_DIR)
    assert calls[2][1] == str(debug_root)

    state = read_debug_state()
    assert state is not None
    assert state.pid == 9999
    log_path = Path(state.log_file)
    assert log_path.exists()
    assert log_path.name.startswith("swarm-")
    assert log_path.suffix == ".log"


def test_run_debug_stops_when_npm_install_fails(debug_root: Path):
    patches, calls = _patch_pipeline(run_codes=[1])
    _enter(patches)
    try:
        assert run_debug() == 1
    finally:
        _exit(patches)

    assert len(calls) == 1
    assert read_debug_state() is None


def test_run_debug_stops_when_build_fails(debug_root: Path):
    patches, calls = _patch_pipeline(run_codes=[0, 2])
    _enter(patches)
    try:
        assert run_debug() == 2
    finally:
        _exit(patches)

    assert len(calls) == 2
    assert read_debug_state() is None


def test_run_debug_stops_when_uv_sync_fails(debug_root: Path):
    patches, calls = _patch_pipeline(run_codes=[0, 0, 3])
    _enter(patches)
    try:
        assert run_debug() == 3
    finally:
        _exit(patches)

    assert len(calls) == 3
    assert read_debug_state() is None


def test_run_debug_reports_immediate_child_exit(debug_root: Path):
    patches, _calls = _patch_pipeline(run_codes=[0, 0, 0])
    _enter(patches)
    try:
        with patch.object(debug_launcher, "is_process_alive", return_value=False):
            with patch.object(
                debug_launcher, "_stop_process_tree", return_value=True
            ) as sweeper:
                assert run_debug() == 1
    finally:
        _exit(patches)

    # A dead child must not leave a state file behind for jiuwenswarm-stop,
    # and its half-started sub-services must not be left orphaned either.
    assert read_debug_state() is None
    sweeper.assert_called_once()


def test_run_debug_skip_build_omits_npm_steps(debug_root: Path):
    """--skip-build must drop both npm steps but keep uv sync and the launch."""
    (debug_launcher.WEB_DEV_DIR / "dist").mkdir()
    (debug_launcher.WEB_DEV_DIR / "dist" / "index.html").write_text("x", encoding="utf-8")

    patches, calls = _patch_pipeline(run_codes=[0])
    _enter(patches)
    try:
        assert run_debug(skip_build=True) == 0
    finally:
        _exit(patches)

    executed = [cmd for cmd, _cwd in calls]
    assert executed[0] == ["/usr/bin/uv", "sync"]
    expected_executable = getattr(sys, "_base_executable", sys.executable)
    if os.name != "nt" or not Path(expected_executable).is_file():
        expected_executable = sys.executable
    expected_service_command = [
        expected_executable,
        "-m",
        "jiuwenswarm.start_services",
        "all",
    ]
    assert executed[1] == expected_service_command
    assert not any("npm" in part for cmd in executed for part in cmd)
    assert read_debug_state() is not None


@pytest.mark.parametrize("enabled", [False, True])
def test_ptc_native_build_uses_shared_runtime_switch(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
):
    monkeypatch.setattr(debug_launcher, "is_ptc_enabled", lambda: enabled)

    assert debug_launcher._ptc_native_build_enabled() is enabled


def test_run_debug_syncs_extras_for_enabled_external_cli_agents(debug_root: Path):
    """Enabled external CLI agents keep their SDK extras across uv sync."""
    (debug_root / "config.yaml").write_text(
        "modes:\n"
        "  team:\n"
        "    jiuwen_team:\n"
        "      external_cli_agents:\n"
        "        - cli_agent: codex\n"
        "          cli_path: /opt/homebrew/bin/codex\n"
        "        - claude\n"
        "    other_team:\n"
        "      external_cli_agents:\n"
        "        - cli_agent: claude\n",
        encoding="utf-8",
    )
    (debug_launcher.WEB_DEV_DIR / "dist").mkdir()
    (debug_launcher.WEB_DEV_DIR / "dist" / "index.html").write_text("x", encoding="utf-8")

    patches, calls = _patch_pipeline(run_codes=[0])
    _enter(patches)
    try:
        assert run_debug(skip_build=True) == 0
    finally:
        _exit(patches)

    assert calls[0][0] == ["/usr/bin/uv", "sync", "--extra", "claude", "--extra", "codex"]


@pytest.mark.parametrize(
    "content",
    [
        "modes:\n  team:\n    jiuwen_team:\n      display_name: team\n",
        "modes:\n  team:\n    jiuwen_team:\n      external_cli_agents:\n        - cli_agent: unknown\n",
        "modes: [",
        "- not a mapping\n",
    ],
)
def test_resolve_sync_extras_ignores_configs_without_known_agents(debug_root: Path, content: str):
    (debug_root / "config.yaml").write_text(content, encoding="utf-8")

    assert debug_launcher._resolve_sync_extras() == []


def test_resolve_sync_extras_without_config_file(debug_root: Path):
    assert debug_launcher._resolve_sync_extras() == []


def test_run_debug_skip_build_requires_existing_dist(debug_root: Path):
    """Skipping the build without a dist would start a web server that dies."""
    patches, calls = _patch_pipeline(run_codes=[0])
    _enter(patches)
    try:
        assert run_debug(skip_build=True) == 1
    finally:
        _exit(patches)

    assert calls == []
    assert read_debug_state() is None


def test_run_debug_skip_build_rejects_empty_dist(debug_root: Path):
    """An empty dist directory is as unusable as a missing one."""
    (debug_launcher.WEB_DEV_DIR / "dist").mkdir()

    patches, calls = _patch_pipeline(run_codes=[0])
    _enter(patches)
    try:
        assert run_debug(skip_build=True) == 1
    finally:
        _exit(patches)

    assert calls == []


def test_run_debug_default_still_builds(debug_root: Path):
    """Without the flag the frontend is rebuilt even when a dist already exists."""
    (debug_launcher.WEB_DEV_DIR / "dist").mkdir()
    (debug_launcher.WEB_DEV_DIR / "dist" / "index.html").write_text("x", encoding="utf-8")

    patches, calls = _patch_pipeline(run_codes=[0, 0, 0])
    _enter(patches)
    try:
        assert run_debug() == 0
    finally:
        _exit(patches)

    executed = [cmd for cmd, _cwd in calls]
    assert executed[0] == ["/usr/bin/npm", "install"]
    assert executed[1] == ["/usr/bin/npm", "run", "build"]


def test_run_debug_requires_source_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(debug_launcher, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(debug_launcher, "WEB_DEV_DIR", tmp_path / "missing")
    assert run_debug() == 1


def test_run_debug_requires_npm(debug_root: Path):
    with patch.object(debug_launcher.shutil, "which", return_value=None):
        with patch.object(debug_launcher.platform, "system", return_value="Linux"):
            assert run_debug() == 1


def test_run_debug_requires_uv(debug_root: Path):
    def _which(name: str) -> str | None:
        return None if name == "uv" else f"/usr/bin/{name}"

    patches, calls = _patch_pipeline(run_codes=[0, 0])
    # Override the which stub so only uv is missing.
    patches[2] = patch.object(debug_launcher.shutil, "which", side_effect=_which)
    _enter(patches)
    try:
        assert run_debug() == 1
    finally:
        _exit(patches)

    assert len(calls) == 2
    assert read_debug_state() is None


def test_run_debug_refuses_when_already_running(debug_root: Path, verified_debug_identity):
    write_debug_state(_state(pid=777))
    with patch.object(debug_launcher, "is_process_alive", return_value=True):
        assert run_debug() == 1
    # The live record must survive the refusal.
    assert read_debug_state().pid == 777


def test_run_debug_clears_stale_state(debug_root: Path):
    write_debug_state(_state(pid=777))
    patches, _calls = _patch_pipeline(run_codes=[0, 0, 0])
    # Stale check needs a dead PID; every check after the spawn needs a live one.
    checks = {"count": 0}

    def _alive(_pid: int) -> bool:
        checks["count"] += 1
        return checks["count"] > 1

    patches[4] = patch.object(debug_launcher, "is_process_alive", side_effect=_alive)
    _enter(patches)
    try:
        assert run_debug() == 0
    finally:
        _exit(patches)

    assert read_debug_state().pid == 9999


# --------------------------------------------------------------------------
# stop_debug_service
# --------------------------------------------------------------------------


def test_stop_without_state_is_noop(debug_root: Path):
    with patch.object(debug_launcher, "_stop_resident_worker") as worker_stopper:
        assert stop_debug_service() == 0

    worker_stopper.assert_not_called()


def test_stop_terminates_recorded_process(debug_root: Path, verified_debug_identity):
    write_debug_state(_state(pid=5555))
    alive = iter([True, False])
    with patch.object(debug_launcher, "is_process_alive", side_effect=lambda _pid: next(alive)):
        with patch.object(debug_launcher, "_stop_process_tree", return_value=True) as stopper:
            with patch.object(debug_launcher, "_stop_resident_worker", return_value=True) as worker_stopper:
                assert stop_debug_service(timeout=1.0) == 0

    stopper.assert_called_once_with(5555, timeout=1.0, expected_created=1_000_000.0)
    worker_stopper.assert_called_once_with(timeout=1.0)
    assert read_debug_state() is None


def test_stop_fails_when_resident_worker_survives(debug_root: Path, verified_debug_identity):
    write_debug_state(_state(pid=5555))
    alive = iter([True, False])
    with patch.object(debug_launcher, "is_process_alive", side_effect=lambda _pid: next(alive)):
        with patch.object(debug_launcher, "_stop_process_tree", return_value=True):
            with patch.object(debug_launcher, "_stop_resident_worker", return_value=False):
                assert stop_debug_service(timeout=1.0) == 1


def test_stop_clears_state_when_already_dead(debug_root: Path):
    write_debug_state(_state(pid=5555))
    with patch.object(debug_launcher, "is_process_alive", return_value=False):
        with patch.object(debug_launcher, "_stop_process_tree") as stopper:
            with patch.object(debug_launcher, "_stop_resident_worker", return_value=True) as worker_stopper:
                assert stop_debug_service() == 0

    stopper.assert_not_called()
    worker_stopper.assert_called_once()
    assert read_debug_state() is None


def test_stop_keeps_state_when_process_survives(debug_root: Path, verified_debug_identity):
    write_debug_state(_state(pid=5555))
    with patch.object(debug_launcher, "is_process_alive", return_value=True):
        with patch.object(debug_launcher, "_stop_process_tree", return_value=False):
            with patch.object(debug_launcher, "_stop_resident_worker") as worker_stopper:
                assert stop_debug_service() == 1

    worker_stopper.assert_not_called()
    assert read_debug_state().pid == 5555


@pytest.mark.parametrize("legacy_pid", [None, 7777])
@pytest.mark.parametrize(
    ("timeout", "worker_timeout", "expected_front", "expected_worker"),
    [
        (None, None, 15.0, 35.0),
        (1.0, None, 1.0, 1.0),
        (15.0, None, 15.0, 15.0),
        (None, 45.0, 15.0, 45.0),
        (1.0, 45.0, 1.0, 45.0),
    ],
)
def test_stop_uses_separate_phase_budgets(
    debug_root: Path,
    verified_debug_identity,
    *,
    legacy_pid: int | None,
    timeout: float | None,
    worker_timeout: float | None,
    expected_front: float,
    expected_worker: float,
) -> None:
    """Keep explicit shared timeouts compatible while allowing independent Worker cleanup."""
    write_debug_state(_state(pid=5555))
    with (
        patch.object(debug_launcher, "is_process_alive", side_effect=[True, False]),
        patch.object(debug_launcher, "_stop_process_tree", return_value=True) as front,
        patch.object(debug_launcher, "_stop_resident_worker", return_value=True) as worker,
    ):
        assert stop_debug_service(timeout, worker_timeout=worker_timeout, legacy_worker_pid=legacy_pid) == 0
    front.assert_called_once_with(5555, timeout=expected_front, expected_created=1_000_000.0)
    if legacy_pid is None:
        worker.assert_called_once_with(timeout=expected_worker)
    else:
        worker.assert_called_once_with(timeout=expected_worker, legacy_worker_pid=legacy_pid)
    assert read_debug_state() is None


def test_stop_selected_legacy_worker_without_debug_state(debug_root: Path) -> None:
    """Explicit legacy recovery still works after the debug state has disappeared."""
    with patch.object(debug_launcher, "_stop_resident_worker", return_value=True) as worker:
        assert stop_debug_service(legacy_worker_pid=7777) == 0
    worker.assert_called_once_with(timeout=35.0, legacy_worker_pid=7777)


# --------------------------------------------------------------------------
# Resident runtime worker teardown
# --------------------------------------------------------------------------


def _patch_worker_shutdown(result: dict | Exception):
    async def _fake(**kwargs):
        assert kwargs["include_legacy"] is True
        if isinstance(result, Exception):
            raise result
        return result

    return patch("jiuwenswarm.server.supervisor.shutdown.shutdown_resident_worker", side_effect=_fake)


@pytest.mark.parametrize("result", [{"ok": True, "absent": True}, {"ok": True, "pid": 7777}])
def test_stop_resident_worker_accepts_confirmed_shutdown(result):
    with _patch_worker_shutdown(result):
        assert debug_launcher._stop_resident_worker(timeout=1.0) is True


@pytest.mark.parametrize("result", [{"ok": False}, RuntimeError("Worker forced to exit; persistence incomplete")])
def test_stop_resident_worker_reports_incomplete_shutdown(result):
    with _patch_worker_shutdown(result):
        assert debug_launcher._stop_resident_worker(timeout=1.0) is False


# --------------------------------------------------------------------------
# Process-group teardown
# --------------------------------------------------------------------------


def _patch_process_tree_clock():
    """Advance the wait loop without burning wall clock.

    These tests patch ``os.killpg`` globally. A real 0.5s busy-wait leaves a
    window where unrelated killpg traffic (other fixtures/threads) can be
    recorded and flake the assertion. A synthetic clock keeps the loop tight.
    """
    clock = {"t": 0.0}

    def _time() -> float:
        return clock["t"]

    def _sleep(seconds: float) -> None:
        clock["t"] += float(seconds)

    return (
        patch.object(debug_launcher.time, "time", side_effect=_time),
        patch.object(debug_launcher.time, "sleep", side_effect=_sleep),
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups only")
def test_stop_process_tree_signals_whole_group():
    """The group, not just the leader, must receive SIGTERM."""
    import signal

    target_pgid = 7000
    signalled: list[tuple[int, int]] = []
    # killpg(pgid, 0) probes: alive once, then gone.
    probes = iter([True, False])

    def _fake_killpg(pgid: int, sig: int) -> None:
        if pgid != target_pgid:
            # Ignore stray process-group signals from other activity in-process.
            if sig == 0:
                raise ProcessLookupError()
            return
        if sig == 0:
            if not next(probes):
                raise ProcessLookupError()
            return
        signalled.append((pgid, sig))

    time_patch, sleep_patch = _patch_process_tree_clock()
    with patch.object(debug_launcher.platform, "system", return_value="Linux"):
        with patch.object(debug_launcher.os, "getpgid", return_value=target_pgid):
            with patch.object(debug_launcher.os, "killpg", side_effect=_fake_killpg):
                with time_patch, sleep_patch:
                    assert debug_launcher._stop_process_tree(target_pgid, timeout=1.0) is True

    assert signalled == [(target_pgid, signal.SIGTERM)]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups only")
def test_stop_process_tree_escalates_to_sigkill():
    """A group that ignores SIGTERM gets SIGKILL before we report success."""
    import signal

    target_pgid = 7000
    signalled: list[tuple[int, int]] = []
    # Stays alive through the SIGTERM window, dies after SIGKILL.
    state = {"killed": False}

    def _fake_killpg(pgid: int, sig: int) -> None:
        if pgid != target_pgid:
            # Ignore stray process-group signals from other activity in-process.
            if sig == 0:
                raise ProcessLookupError()
            return
        if sig == 0:
            if state["killed"]:
                raise ProcessLookupError()
            return
        signalled.append((pgid, sig))
        if sig == signal.SIGKILL:
            state["killed"] = True

    time_patch, sleep_patch = _patch_process_tree_clock()
    with patch.object(debug_launcher.platform, "system", return_value="Linux"):
        with patch.object(debug_launcher.os, "getpgid", return_value=target_pgid):
            with patch.object(debug_launcher.os, "killpg", side_effect=_fake_killpg):
                with time_patch, sleep_patch:
                    assert debug_launcher._stop_process_tree(target_pgid, timeout=0.5) is True

    assert signalled == [(target_pgid, signal.SIGTERM), (target_pgid, signal.SIGKILL)]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups only")
def test_stop_process_tree_falls_back_when_not_group_leader():
    """A PID that does not lead its own group must not have the group killed."""
    with patch.object(debug_launcher.platform, "system", return_value="Linux"):
        with patch.object(debug_launcher.os, "getpgid", return_value=1):
            with patch.object(debug_launcher.os, "killpg") as killpg:
                with patch.object(
                    debug_launcher, "stop_process_by_pid", return_value=True
                ) as single:
                    assert debug_launcher._stop_process_tree(7000, timeout=1.0) is True

    killpg.assert_not_called()
    single.assert_called_once_with(7000, timeout=1.0)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups only")
def test_stop_process_tree_handles_already_gone():
    with patch.object(debug_launcher.platform, "system", return_value="Linux"):
        with patch.object(debug_launcher.os, "getpgid", side_effect=ProcessLookupError()):
            assert debug_launcher._stop_process_tree(7000, timeout=1.0) is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups only")
def test_stop_process_tree_sweeps_group_of_dead_leader():
    """A dead leader still gets its group swept, so children are not orphaned."""
    import signal

    target_pgid = 7000
    signalled: list[tuple[int, int]] = []
    probes = iter([True, False])

    def _fake_killpg(pgid: int, sig: int) -> None:
        if pgid != target_pgid:
            if sig == 0:
                raise ProcessLookupError()
            return
        if sig == 0:
            if not next(probes):
                raise ProcessLookupError()
            return
        signalled.append((pgid, sig))

    time_patch, sleep_patch = _patch_process_tree_clock()
    with patch.object(debug_launcher.platform, "system", return_value="Linux"):
        # getpgid on a dead PID would raise; assume_group_leader must skip it.
        with patch.object(debug_launcher.os, "getpgid", side_effect=ProcessLookupError()):
            with patch.object(debug_launcher.os, "killpg", side_effect=_fake_killpg):
                with time_patch, sleep_patch:
                    assert (
                        debug_launcher._stop_process_tree(
                            target_pgid, timeout=1.0, assume_group_leader=True
                        )
                        is True
                    )

    assert signalled == [(target_pgid, signal.SIGTERM)]


def test_stop_process_tree_preserves_workers_on_windows():
    """The IPC lifecycle, rather than taskkill, must retire resident Workers."""
    from jiuwenswarm.common import process_supervision

    with patch.object(debug_launcher.platform, "system", return_value="Windows"), \
         patch.object(process_supervision, "terminate_service_tree") as tree, \
         patch.object(debug_launcher, "stop_process_by_pid") as single:
        assert debug_launcher._stop_process_tree(7000, timeout=2.0) is True
    tree.assert_called_once_with(7000, timeout=2.0, expected_created=None)
    single.assert_not_called()


# --------------------------------------------------------------------------
# CLI wiring
# --------------------------------------------------------------------------


def test_debug_is_a_valid_mode(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "argv", ["jiuwenswarm-start", "debug"])
    args = _parse_args()
    assert args.mode == "debug"
    assert _validate_args(args) is None


def test_debug_rejects_name(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "argv", ["jiuwenswarm-start", "debug", "--name", "dev"])
    args = _parse_args()
    assert _validate_args(args) == 1


def test_dispatch_routes_debug_mode(monkeypatch: pytest.MonkeyPatch):
    from jiuwenswarm.start_services import _dispatch_action

    monkeypatch.setattr(sys, "argv", ["jiuwenswarm-start", "debug"])
    args = _parse_args()
    with patch.object(debug_launcher, "run_debug", return_value=0) as runner:
        assert _dispatch_action(args) == 0
    runner.assert_called_once_with(skip_build=False)


def test_dispatch_passes_skip_build(monkeypatch: pytest.MonkeyPatch):
    from jiuwenswarm.start_services import _dispatch_action

    monkeypatch.setattr(sys, "argv", ["jiuwenswarm-start", "debug", "--skip-build"])
    args = _parse_args()
    assert _validate_args(args) is None
    with patch.object(debug_launcher, "run_debug", return_value=0) as runner:
        assert _dispatch_action(args) == 0
    runner.assert_called_once_with(skip_build=True)


def test_skip_build_rejected_outside_debug_mode(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "argv", ["jiuwenswarm-start", "all", "--skip-build"])
    args = _parse_args()
    assert _validate_args(args) == 1


def test_stop_arg_parsing_default_timeout():
    from jiuwenswarm.debug_launcher import DEFAULT_STOP_TIMEOUT, _parse_stop_args

    assert _parse_stop_args([]) == DEFAULT_STOP_TIMEOUT
    assert _parse_stop_args(["--timeout", "3.5"]) == 3.5


@pytest.mark.parametrize("option", ["--timeout", "--worker-timeout"])
@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_stop_rejects_invalid_timeout(option: str, value: str) -> None:
    """Invalid budgets must fail before any process cleanup is attempted."""
    with pytest.raises(SystemExit) as error:
        debug_launcher._parse_stop_options([option, value])
    assert error.value.code == 2


@pytest.mark.parametrize(
    ("options", "timeout", "worker_timeout", "legacy_pid"),
    [
        ([], None, None, None),
        (["--timeout", "3.5"], 3.5, None, None),
        (["--worker-timeout", "45", "--legacy-worker-pid", "7777"], None, 45.0, 7777),
    ],
)
def test_stop_cli_forwards_phase_budgets(
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
    timeout: float | None,
    worker_timeout: float | None,
    legacy_pid: int | None,
) -> None:
    """The console entrypoint must preserve omitted versus explicit timeout values."""
    monkeypatch.setattr(sys, "argv", ["jiuwenswarm-stop", *options])
    with patch.object(debug_launcher, "stop_debug_service", return_value=0) as stop:
        with pytest.raises(SystemExit) as error:
            debug_launcher.main()
    assert error.value.code == 0
    stop.assert_called_once_with(timeout, worker_timeout=worker_timeout, legacy_worker_pid=legacy_pid)
