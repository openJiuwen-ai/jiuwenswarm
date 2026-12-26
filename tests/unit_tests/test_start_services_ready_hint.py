# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Unit tests for jiuwenswarm-start ready / access-url hints (issue #1059)."""

from __future__ import annotations

import logging
import os
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import jiuwenswarm.start_services as start_services
from jiuwenswarm.start_services import (
    _resolve_runtime_ports,
    _start_process,
    _wait_for_services_ready,
)
from jiuwenswarm.common.python_process import (
    HEADLESS_PROCESS_ENV_VAR,
    resolve_python_command,
)


def _open_ports(*open_ports: int):
    """Patch socket so only the given ports accept connections."""
    open_set = set(open_ports)

    class _Sock:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def settimeout(self, _t):
            return None

        def connect(self, addr):
            _host, port = addr[0], addr[1]
            if port in open_set:
                return None
            raise OSError("refused")

    return patch("socket.socket", side_effect=lambda *a, **k: _Sock())


def test_resolve_runtime_ports_defaults(monkeypatch: pytest.MonkeyPatch):
    for key in ("AGENT_SERVER_PORT", "WEB_PORT", "GATEWAY_PORT", "FRONTEND_PORT"):
        monkeypatch.delenv(key, raising=False)
    ports = _resolve_runtime_ports()
    assert ports["frontend"] == 5173
    assert ports["gateway"] == 19001
    assert ports["web"] == 19000
    assert ports["agent_server"] == 18092


def test_resolve_runtime_ports_env_override(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FRONTEND_PORT", "6173")
    monkeypatch.setenv("GATEWAY_PORT", "29001")
    ports = _resolve_runtime_ports()
    assert ports["frontend"] == 6173
    assert ports["gateway"] == 29001


def test_resolve_runtime_ports_invalid_env_keeps_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FRONTEND_PORT", "not-a-port")
    monkeypatch.setenv("GATEWAY_PORT", "12.5")
    ports = _resolve_runtime_ports()
    assert ports["frontend"] == 5173
    assert ports["gateway"] == 19001


def test_resolve_runtime_ports_out_of_range_env_keeps_default(
    monkeypatch: pytest.MonkeyPatch,
):
    """PR #3936 review: reject ports outside 1–65535 to avoid OverflowError."""
    monkeypatch.setenv("FRONTEND_PORT", "-1")
    monkeypatch.setenv("AGENT_SERVER_PORT", "99999")
    monkeypatch.setenv("WEB_PORT", "0")
    ports = _resolve_runtime_ports()
    assert ports["frontend"] == 5173
    assert ports["agent_server"] == 18092
    assert ports["web"] == 19000


def test_start_process_passes_resolved_ports_to_child(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
):
    from jiuwenswarm.dotenv_early import CLI_PORTS_ENV_FLAG

    captured: dict[str, object] = {}

    def fake_popen(cmd, *, cwd, env, **kwargs):
        captured.update({"cmd": cmd, "cwd": cwd, "env": env})
        return MagicMock()

    monkeypatch.setattr("jiuwenswarm.start_services.subprocess.Popen", fake_popen)
    monkeypatch.setenv("AGENT_SERVER_URL", "ws://127.0.0.1:18092")
    ports = {
        "agent_server": 19092,
        "web": 20000,
        "gateway": 20001,
        "frontend": 6173,
    }

    _start_process("web-dev", ["npm", "run", "dev"], tmp_path, ports=ports)

    child_env = captured["env"]
    assert isinstance(child_env, dict)
    assert child_env[CLI_PORTS_ENV_FLAG] == "1"
    assert child_env["AGENT_SERVER_PORT"] == "19092"
    assert child_env["AGENT_PORT"] == "19092"
    assert child_env["WEB_PORT"] == "20000"
    assert child_env["GATEWAY_PORT"] == "20001"
    assert child_env["FRONTEND_PORT"] == "6173"
    # Stale URL from parent shell must not override the remapped agent port.
    assert "AGENT_SERVER_URL" not in child_env


def test_start_process_hides_windows_python_service_console(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
):
    captured: dict[str, object] = {}

    def fake_popen(cmd, *, cwd, env, **kwargs):
        captured.update({"cmd": cmd, "cwd": cwd, "env": env, **kwargs})
        return MagicMock()

    monkeypatch.setattr(start_services.sys, "platform", "win32")
    monkeypatch.setattr(start_services.subprocess, "Popen", fake_popen)
    monkeypatch.setenv(HEADLESS_PROCESS_ENV_VAR, "1")

    _start_process("app", ["python.exe", "-m", "jiuwenswarm.app"], tmp_path)

    assert captured["creationflags"] == getattr(
        start_services.subprocess, "CREATE_NO_WINDOW", 0
    )


def test_start_process_keeps_foreground_windows_python_console(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
):
    captured: dict[str, object] = {}

    def fake_popen(cmd, *, cwd, env, **kwargs):
        captured.update({"cmd": cmd, "cwd": cwd, "env": env, **kwargs})
        return MagicMock()

    monkeypatch.setattr(start_services.sys, "platform", "win32")
    monkeypatch.setattr(start_services.subprocess, "Popen", fake_popen)
    monkeypatch.delenv(HEADLESS_PROCESS_ENV_VAR, raising=False)

    _start_process("app", ["python.exe", "-m", "jiuwenswarm.app"], tmp_path)

    assert "creationflags" not in captured


def test_resolve_python_launcher_preserves_virtualenv(tmp_path):
    launcher = tmp_path / "Scripts" / "python.exe"
    base = tmp_path / "uv-python.exe"
    launcher.parent.mkdir()
    launcher.write_bytes(b"launcher")
    base.write_bytes(b"base")
    env: dict[str, str] = {}

    command = resolve_python_command(
        [str(launcher), "-m", "jiuwenswarm.app"],
        env,
        windows=True,
        executable=str(launcher),
        base_executable=str(base),
    )

    assert command == [str(base), "-m", "jiuwenswarm.app"]
    assert env["__PYVENV_LAUNCHER__"] == str(launcher)


def test_service_stop_uses_the_existing_worker_preserving_service_helper(monkeypatch):
    stopped = []
    monkeypatch.setattr(start_services, "_GRACEFUL_STOP_SECONDS", 0.0)
    monkeypatch.setattr(start_services, "terminate_service_tree", lambda pid, **kwargs: stopped.append(pid))
    start_services._terminate_processes({
        "app": SimpleNamespace(pid=100, poll=lambda: None),
        "web": SimpleNamespace(pid=200, poll=lambda: 0),
    })
    assert stopped == [100]


@pytest.mark.parametrize("os_name", [
    pytest.param("nt", id="windows"),
    pytest.param("posix", id="macos-and-linux"),
])
def test_application_worker_is_retired_only_after_front_cleanup(tmp_path, monkeypatch, os_name):
    from jiuwenswarm.server.supervisor import shutdown

    order = []
    monkeypatch.setattr(start_services, "os", SimpleNamespace(name=os_name))
    monkeypatch.setattr(start_services, "_terminate_processes", lambda processes: order.append("services-stopped"))
    def retire(*, workspace, timeout=None):
        order.append(("worker-retired", workspace, timeout))
        return True

    monkeypatch.setattr(shutdown, "shutdown_application_worker", retire)
    assert start_services._shutdown_services({}, [("app", [], tmp_path)], tmp_path)
    assert order == [
        "services-stopped", (
            "worker-retired", tmp_path,
            start_services._WINDOWS_WORKER_SHUTDOWN_TIMEOUT if os_name == "nt" else None,
        ),
    ]


def test_failed_front_cleanup_prevents_worker_retirement(tmp_path, monkeypatch):
    from jiuwenswarm.server.supervisor import shutdown

    calls = []

    def stop(processes):
        raise RuntimeError("Front is still attached")

    monkeypatch.setattr(start_services, "_terminate_processes", stop)
    monkeypatch.setattr(shutdown, "shutdown_application_worker", lambda **kwargs: calls.append(True))
    assert not start_services._shutdown_services({}, [("app", [], tmp_path)], tmp_path)
    assert calls == []


def test_wait_for_services_ready_prints_access_url_for_web_dev(caplog: pytest.LogCaptureFixture):
    frontend = MagicMock()
    frontend.poll.return_value = None
    ports = {
        "agent_server": 18092,
        "web": 19000,
        "gateway": 19001,
        "frontend": 5173,
    }
    processes = {"web-dev": frontend}

    with _open_ports(5173):
        with caplog.at_level(logging.INFO):
            _wait_for_services_ready(ports, processes, overall_timeout=2.0)

    joined = "\n".join(caplog.messages)
    assert "服务已启动，端口信息如下：" in joined
    assert "✓ Web UI" in joined
    assert "http://localhost:5173" in joined
    assert "Web UI ready (port 5173)" in joined


def test_wait_for_services_ready_prints_full_port_summary(caplog: pytest.LogCaptureFixture):
    app = MagicMock()
    app.poll.return_value = None
    frontend = MagicMock()
    frontend.poll.return_value = None
    ports = {
        "agent_server": 18092,
        "web": 19000,
        "gateway": 19001,
        "frontend": 5173,
    }
    processes = {"app": app, "web-dev": frontend}

    with _open_ports(5173, 18092, 19000, 19001):
        with caplog.at_level(logging.INFO):
            _wait_for_services_ready(ports, processes, overall_timeout=2.0)

    joined = "\n".join(caplog.messages)
    assert "服务已启动，端口信息如下：" in joined
    assert "✓ Web UI" in joined
    assert "✓ AgentServer WebSocket" in joined
    assert "✓ Gateway HTTP" in joined
    assert "✓ WebChannel WebSocket" in joined
    assert "http://localhost:5173" in joined
    assert "http://localhost:19001" in joined
    assert "ws://localhost:19000/ws" in joined
    assert "ws://localhost:18092" in joined


def test_port_open_tries_ipv6_when_ipv4_fails():
    """Vite on Windows may listen on ::1 only; probe must still succeed."""
    frontend = MagicMock()
    frontend.poll.return_value = None
    ports = {"frontend": 5173}
    processes = {"web-dev": frontend}

    calls: list[tuple[str, int]] = []

    class _Sock:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def settimeout(self, _t):
            return None

        def connect(self, addr):
            host, port = addr[0], addr[1]
            calls.append((host, port))
            if host == "127.0.0.1":
                raise OSError("refused")
            if host == "::1":
                return None
            raise OSError("unexpected")

    with patch("socket.socket", side_effect=lambda *a, **k: _Sock()):
        with patch("logging.Logger.info"):
            _wait_for_services_ready(ports, processes, overall_timeout=2.0)

    assert ("127.0.0.1", 5173) in calls
    assert ("::1", 5173) in calls


def test_port_open_falls_back_when_ipv6_unavailable(caplog: pytest.LogCaptureFixture):
    """PR #3936 P3: IPv6 socket creation failure must not block IPv4 success."""
    import socket

    frontend = MagicMock()
    frontend.poll.return_value = None
    ports = {"frontend": 5173}
    processes = {"web-dev": frontend}

    class _Sock:
        def __init__(self, family, *_a, **_k):
            if family == socket.AF_INET6:
                raise OSError("Address family not supported")
            self.family = family

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def settimeout(self, _t):
            return None

        def connect(self, addr):
            host, _port = addr[0], addr[1]
            if host == "127.0.0.1":
                return None
            raise OSError("unexpected")

    with patch("socket.socket", side_effect=lambda *a, **k: _Sock(*a, **k)):
        with caplog.at_level(logging.INFO):
            _wait_for_services_ready(ports, processes, overall_timeout=2.0)

    assert "✓ Web UI" in "\n".join(caplog.messages)


def test_web_ui_banner_prints_before_backends_ready(caplog: pytest.LogCaptureFixture):
    """CR-001: Web UI URL banner must appear as soon as frontend is reachable."""
    app = MagicMock()
    app.poll.return_value = None
    frontend = MagicMock()
    frontend.poll.return_value = None
    ports = {
        "agent_server": 18092,
        "web": 19000,
        "gateway": 19001,
        "frontend": 5173,
    }
    processes = {"app": app, "web-dev": frontend}

    open_set = {5173}

    class _Sock:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def settimeout(self, _t):
            return None

        def connect(self, addr):
            _host, port = addr[0], addr[1]
            if port in open_set:
                return None
            raise OSError("refused")

    def _sleep(_seconds: float) -> None:
        # After the first wait tick, backends come up (Web UI already bannered).
        open_set.update({18092, 19000, 19001})

    with patch("socket.socket", side_effect=lambda *a, **k: _Sock()):
        with patch("jiuwenswarm.start_services.time.sleep", side_effect=_sleep):
            with caplog.at_level(logging.INFO):
                _wait_for_services_ready(ports, processes, overall_timeout=3.0)

    msgs = list(caplog.messages)
    early_idx = next(i for i, m in enumerate(msgs) if "服务启动中，端口信息如下：" in m)
    assert "http://localhost:5173" in "\n".join(msgs[early_idx : early_idx + 8])
    # Final refresh should flip to fully started once backends catch up.
    assert any("服务已启动，端口信息如下：" in m for m in msgs[early_idx + 1 :])


def test_timeout_shows_ellipsis_and_starting_copy(caplog: pytest.LogCaptureFixture):
    """CR-003/CR-004: unpaid ports keep … and '启动中' wording."""
    app = MagicMock()
    app.poll.return_value = None
    ports = {
        "agent_server": 18092,
        "web": 19000,
        "gateway": 19001,
        "frontend": 5173,
    }
    processes = {"app": app}

    with _open_ports():
        with caplog.at_level(logging.INFO):
            _wait_for_services_ready(ports, processes, overall_timeout=0.5)

    joined = "\n".join(caplog.messages)
    assert "服务启动中，端口信息如下：" in joined
    assert "…" in joined
    assert "starting..." in joined
    assert "服务已启动，端口信息如下：" not in joined


def test_process_death_ends_wait_early(caplog: pytest.LogCaptureFixture):
    """CR-002: crashed subprocess must not burn the full overall_timeout."""
    app = MagicMock()
    # Target build sees alive; wait-loop death check sees exit.
    app.poll.side_effect = [None, 1] + [1] * 20
    frontend = MagicMock()
    frontend.poll.return_value = None
    ports = {
        "agent_server": 18092,
        "web": 19000,
        "gateway": 19001,
        "frontend": 5173,
    }
    processes = {"app": app, "web-dev": frontend}

    started = time.monotonic()
    with _open_ports():
        with caplog.at_level(logging.INFO):
            _wait_for_services_ready(ports, processes, overall_timeout=30.0)
    elapsed = time.monotonic() - started

    joined = "\n".join(caplog.messages)
    assert "required process exited during startup wait" in joined
    assert elapsed < 3.0
    assert "服务启动中，端口信息如下：" in joined


def test_cli_injected_ports_survive_stale_dotenv_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
):
    """Issue #2749: banner ports and Gateway bind ports must stay aligned.

    jiuwenswarm-start injects index-0 defaults into the child env and prints
    them in the access banner, but app/gateway historically re-loaded a stale
    .env (GATEWAY_PORT=20001 from a prior fallback) with override=True and
    rebound to 20001. The CLI_PORTS flag must keep the injected group.
    """
    from jiuwenswarm.dotenv_early import CLI_PORTS_ENV_FLAG, load_dotenv_runtime

    captured: dict[str, object] = {}

    def fake_popen(cmd, *, cwd, env):
        captured["env"] = env
        return MagicMock()

    monkeypatch.setattr("jiuwenswarm.start_services.subprocess.Popen", fake_popen)

    banner_ports = {
        "agent_server": 18092,
        "web": 19000,
        "gateway": 19001,
        "frontend": 5173,
    }
    _start_process("app", ["python", "-m", "jiuwenswarm.app"], tmp_path, ports=banner_ports)

    child_env = captured["env"]
    assert isinstance(child_env, dict)

    # Simulate the child process environment after spawn.
    monkeypatch.delenv("JIUWENSWARM_DESKTOP", raising=False)
    for key, value in child_env.items():
        monkeypatch.setenv(key, value)

    stale_env = tmp_path / ".env"
    stale_env.write_text(
        "AGENT_SERVER_PORT=19092\n"
        "WEB_PORT=20000\n"
        "GATEWAY_PORT=20001\n"
        "FRONTEND_PORT=6173\n",
        encoding="utf-8",
    )

    load_dotenv_runtime(stale_env, override=True)

    assert os.environ.get(CLI_PORTS_ENV_FLAG) == "1"
    assert os.environ["GATEWAY_PORT"] == "19001"
    assert os.environ["WEB_PORT"] == "19000"
    assert os.environ["AGENT_SERVER_PORT"] == "18092"
    assert os.environ["FRONTEND_PORT"] == "5173"


@pytest.mark.parametrize("frontend_host", [
    "localhost",
    "LOCALHOST",
    "127.0.0.1",
    "127.5.4.3",
    "::1",
    " 127.0.0.1 ",
])
def test_lan_origin_hint_stays_silent_for_loopback_web_ui(frontend_host):
    """A Web UI only this machine can reach never needs a LAN allowlist entry."""
    lines = start_services._lan_origin_allowlist_hint(
        frontend_host, True, {"127.0.0.1", "localhost", "none"},
    )
    assert lines is None


def test_lan_origin_hint_stays_silent_when_origin_check_is_off():
    """Installs upgraded from before 0.2.10 keep the check off: nothing to configure."""
    assert start_services._lan_origin_allowlist_hint(
        "0.0.0.0", False, {"127.0.0.1", "localhost", "none"},
    ) is None


def test_lan_origin_hint_stays_silent_once_a_lan_host_is_allowlisted():
    assert start_services._lan_origin_allowlist_hint(
        "0.0.0.0", True, {"127.0.0.1", "localhost", "none", "192.168.31.155"},
    ) is None


@pytest.mark.parametrize("frontend_host", ["0.0.0.0", "::", "", "192.168.31.155", "myhost.local"])
def test_lan_origin_hint_explains_allowlist_for_lan_bound_web_ui(frontend_host):
    """The fresh-install allowlist is loopback-only, so a LAN-bound Web UI cannot chat."""
    lines = start_services._lan_origin_allowlist_hint(
        frontend_host, True, {"127.0.0.1", "localhost", "none"},
    )
    assert lines is not None
    joined = "\n".join(lines)
    assert "局域网访问提示" in joined
    assert "LAN access notice" in joined


def test_lan_origin_hint_covers_an_empty_allowlist():
    """Origin check on with no allowlisted host rejects every browser, LAN included."""
    assert start_services._lan_origin_allowlist_hint("0.0.0.0", True, set()) is not None


def _set_lan_origin_env(monkeypatch: pytest.MonkeyPatch, allowed_hosts: str) -> None:
    monkeypatch.setenv("FRONTEND_HOST", "0.0.0.0")
    monkeypatch.setenv("JIUWENSWARM_ENABLE_ORIGIN_CHECK", "1")
    monkeypatch.delenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", raising=False)
    monkeypatch.setenv("JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS", allowed_hosts)
    monkeypatch.delenv("AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS", raising=False)


def test_lan_origin_hint_logs_env_file_and_setting(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
):
    _set_lan_origin_env(monkeypatch, "127.0.0.1,localhost,none")
    env_file = tmp_path / "config" / ".env"
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: None)
    monkeypatch.setattr(start_services, "get_env_file", lambda: env_file)

    with caplog.at_level(logging.INFO):
        start_services._log_lan_origin_allowlist_hint(
            {"web": SimpleNamespace(poll=lambda: None)},
        )

    joined = "\n".join(caplog.messages)
    assert "LAN access notice" in joined
    assert f"文件 / file: {env_file}" in joined
    assert (
        "JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS=127.0.0.1,localhost,none,<IP 或主机名 / IP or hostname>"
        in joined
    )


def test_lan_origin_hint_names_the_named_instance_env_file(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
):
    """A named instance reads its own bootstrap .env, not the default one."""
    _set_lan_origin_env(monkeypatch, "127.0.0.1,localhost,none")
    bootstrap_env = tmp_path / "lan" / ".env"
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: bootstrap_env)
    monkeypatch.setattr(
        start_services, "get_env_file",
        lambda: pytest.fail("default .env path must not be used for a named instance"),
    )

    with caplog.at_level(logging.INFO):
        start_services._log_lan_origin_allowlist_hint(
            {"web": SimpleNamespace(poll=lambda: None)},
        )

    assert f"文件 / file: {bootstrap_env}" in "\n".join(caplog.messages)


@pytest.mark.parametrize("case", ["origin-check-off", "lan-host-allowlisted", "loopback-bind"])
def test_lan_origin_hint_logs_nothing_when_lan_access_already_works(
    case,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
):
    """The gateway's own resolution decides: new-style AGENT_GATEWAY_* wins over .env."""
    _set_lan_origin_env(monkeypatch, "127.0.0.1,localhost,none")
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: None)
    monkeypatch.setattr(start_services, "get_env_file", lambda: tmp_path / ".env")
    if case == "origin-check-off":
        monkeypatch.setenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", "0")
    elif case == "lan-host-allowlisted":
        monkeypatch.setenv("AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS", "127.0.0.1,localhost,none,192.168.31.155")
    else:
        monkeypatch.setenv("FRONTEND_HOST", "localhost")

    with caplog.at_level(logging.INFO):
        start_services._log_lan_origin_allowlist_hint(
            {"web": SimpleNamespace(poll=lambda: None)},
        )

    # The gateway also warns once that both name styles are set; only the hint must be absent.
    assert "LAN access notice" not in "\n".join(caplog.messages)


@pytest.mark.parametrize("processes", [{}, {"web-dev": SimpleNamespace(poll=lambda: None)}, {"web": SimpleNamespace(poll=lambda: 0)}])
def test_lan_origin_hint_logs_nothing_without_a_running_web_process(
    processes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """Only the static Web server binds FRONTEND_HOST; Vite dev and dead processes are skipped."""
    _set_lan_origin_env(monkeypatch, "127.0.0.1,localhost,none")

    with caplog.at_level(logging.INFO):
        start_services._log_lan_origin_allowlist_hint(processes)

    assert caplog.messages == []


def test_run_processes_prints_lan_origin_hint_after_the_ready_banner(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
):
    """The hint must follow the port banner so the user reads the address first."""
    _set_lan_origin_env(monkeypatch, "127.0.0.1,localhost,none")
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: None)
    monkeypatch.setattr(start_services, "get_env_file", lambda: tmp_path / ".env")
    monkeypatch.setattr(start_services, "application_shutdown", nullcontext)
    monkeypatch.setattr(
        start_services, "_start_process",
        lambda name, cmd, cwd, ports=None: SimpleNamespace(poll=lambda: None),
    )
    monkeypatch.setattr(
        start_services, "_wait_for_services_ready",
        lambda ports, processes: logging.info("服务已启动，端口信息如下："),
    )
    monkeypatch.setattr(start_services, "_wait_for_process_exit", lambda processes: 0)
    monkeypatch.setattr(start_services, "_shutdown_services", lambda processes, commands, workspace: True)

    with caplog.at_level(logging.INFO):
        exit_code = start_services._run_processes([("web", [], tmp_path)], {})

    assert exit_code == 0
    banner_index = caplog.messages.index("服务已启动，端口信息如下：")
    assert banner_index < len(caplog.messages) - 1
    assert any("LAN access notice" in message for message in caplog.messages[banner_index + 1 :])


def _write_instance_env_file(tmp_path, text: str):
    env_file = tmp_path / "config" / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(text, encoding="utf-8")
    return env_file


def test_lan_origin_hint_reads_the_origin_settings_from_the_default_instance_env_file(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
):
    """A fresh install turns the check on in ~/.jiuwenswarm/config/.env, not in the shell."""
    monkeypatch.setenv("FRONTEND_HOST", "0.0.0.0")
    monkeypatch.delenv("JIUWENSWARM_ENABLE_ORIGIN_CHECK", raising=False)
    monkeypatch.delenv("JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS", raising=False)
    monkeypatch.delenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", raising=False)
    monkeypatch.delenv("AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS", raising=False)
    env_file = _write_instance_env_file(
        tmp_path,
        "JIUWENSWARM_ENABLE_ORIGIN_CHECK=1\n"
        "JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS=127.0.0.1,localhost,none\n",
    )
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: None)
    monkeypatch.setattr(start_services, "get_env_file", lambda: env_file)

    with caplog.at_level(logging.INFO):
        start_services._log_lan_origin_allowlist_hint(
            {"web": SimpleNamespace(poll=lambda: None)},
        )

    assert "LAN access notice" in "\n".join(caplog.messages)
    # The services already run on the launcher's environment: the lookup must leave it alone.
    assert "JIUWENSWARM_ENABLE_ORIGIN_CHECK" not in os.environ
    assert "JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS" not in os.environ


@pytest.mark.parametrize(
    ("shell_setting", "expects_hint"),
    [
        pytest.param(
            {"JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS": "127.0.0.1,localhost,none,192.168.31.155"},
            True,
            id="env-file-overrides-legacy-shell-allowlist",
        ),
        pytest.param(
            {"AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS": "127.0.0.1,localhost,none,192.168.31.155"},
            False,
            id="gateway-prefers-the-new-shell-name",
        ),
        pytest.param(
            {"JIUWENSWARM_ENABLE_ORIGIN_CHECK": "0"},
            True,
            id="env-file-overrides-legacy-shell-switch",
        ),
    ],
)
def test_lan_origin_hint_resolves_settings_like_the_gateway_child(
    shell_setting,
    expects_hint,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
):
    """The gateway child loads the instance .env over the launcher's environment."""
    for key in (
        "JIUWENSWARM_ENABLE_ORIGIN_CHECK",
        "JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS",
        "AGENT_GATEWAY_ENABLE_ORIGIN_CHECK",
        "AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("FRONTEND_HOST", "0.0.0.0")
    for key, value in shell_setting.items():
        monkeypatch.setenv(key, value)
    env_file = _write_instance_env_file(
        tmp_path,
        "JIUWENSWARM_ENABLE_ORIGIN_CHECK=1\n"
        "JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS=127.0.0.1,localhost,none\n",
    )
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: None)
    monkeypatch.setattr(start_services, "get_env_file", lambda: env_file)
    launcher_env = dict(os.environ)

    with caplog.at_level(logging.INFO):
        start_services._log_lan_origin_allowlist_hint(
            {"web": SimpleNamespace(poll=lambda: None)},
        )

    assert ("LAN access notice" in "\n".join(caplog.messages)) is expects_hint
    # The services already run on the launcher's environment: the lookup must leave it alone.
    assert dict(os.environ) == launcher_env, "launcher environment changed"


def test_lan_origin_hint_restores_the_launcher_environment_when_the_lookup_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
):
    monkeypatch.setenv("FRONTEND_HOST", "0.0.0.0")
    monkeypatch.delenv("JIUWENSWARM_ENABLE_ORIGIN_CHECK", raising=False)
    env_file = _write_instance_env_file(tmp_path, "JIUWENSWARM_ENABLE_ORIGIN_CHECK=1\n")
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: None)
    monkeypatch.setattr(start_services, "get_env_file", lambda: env_file)

    with patch(
        "agent_gateway.common.security.ws_origin.is_origin_check_enabled",
        side_effect=RuntimeError("boom"),
    ):
        start_services._log_lan_origin_allowlist_hint(
            {"web": SimpleNamespace(poll=lambda: None)},
        )

    assert "JIUWENSWARM_ENABLE_ORIGIN_CHECK" not in os.environ


def test_run_processes_stays_up_when_the_lan_origin_hint_fails(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
):
    """The hint is diagnostics only: a broken lookup must not take the services down."""
    _set_lan_origin_env(monkeypatch, "127.0.0.1,localhost,none")
    monkeypatch.setattr(start_services, "get_parsed_dotenv", lambda: None)
    monkeypatch.setattr(start_services, "get_env_file", lambda: tmp_path / ".env")
    monkeypatch.setattr(start_services, "application_shutdown", nullcontext)
    monkeypatch.setattr(
        start_services, "_start_process",
        lambda name, cmd, cwd, ports=None: SimpleNamespace(poll=lambda: None),
    )
    monkeypatch.setattr(start_services, "_wait_for_services_ready", lambda ports, processes: None)
    monkeypatch.setattr(start_services, "_wait_for_process_exit", lambda processes: 0)
    monkeypatch.setattr(start_services, "_shutdown_services", lambda processes, commands, workspace: True)

    def _fail(env_file):
        raise ImportError("agent_gateway.common.security.ws_origin is unavailable")

    monkeypatch.setattr(start_services, "_resolve_gateway_origin_settings", _fail)

    with caplog.at_level(logging.DEBUG):
        exit_code = start_services._run_processes([("web", [], tmp_path)], {})

    assert exit_code == 0
    assert not any("LAN access notice" in message for message in caplog.messages)
    # The failure stays diagnosable without reaching the user as a startup error.
    assert "ImportError: agent_gateway.common.security.ws_origin is unavailable" in caplog.text
