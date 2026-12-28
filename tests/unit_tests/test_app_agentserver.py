# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common import paths, utils
from jiuwenswarm.server import app_agentserver
from jiuwenswarm.server.lifecycle import Readiness


class _FakeFront:
    def __init__(self, host: str, port: int, **_kwargs) -> None:
        self.host = host
        self.port = port
        self.readiness = Readiness()
        self.forwarder = object()
        self.router = object()
        self.events: list[str] = []

    async def start(self) -> None:
        self.events.append("front_start")
        self.activate_control()

    def activate_control(self) -> None:
        self.readiness.mark_transport_ready()
        self.readiness.mark_control_ready()
        self.readiness.mark_runtime_warming()
        self.events.append("activate_control")

    async def stop(self) -> None:
        self.events.append("front_stop")

    def attach_runtime_backend(self, backend: object) -> None:
        self.events.append("attach")
        _ = backend


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("edition", "mtls_mode", "websocket_enabled", "should_listen"),
    [
        ("personal", "off", False, False),
        ("personal", "off", True, True),
        ("personal", "enforce", True, True),
        ("enterprise", "off", True, True),
        ("enterprise", "enforce", True, False),
    ],
)
async def test_run_does_not_delete_agent_teams_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    edition: str,
    mtls_mode: str,
    websocket_enabled: bool,
    should_listen: bool,
) -> None:
    fake_front = _FakeFront("127.0.0.1", 18092)
    http_enabled = edition == "enterprise" and mtls_mode == "enforce"
    start_http = AsyncMock(return_value=http_enabled)
    monkeypatch.setattr("jiuwenswarm.server.agent_http_server.start_http_if_enabled", start_http)
    events = []
    caller = asyncio.current_task()
    info = Mock(wraps=app_agentserver.logger.info)
    monkeypatch.setattr(app_agentserver.logger, "info", info)
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mtls_mode)
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    team_dir = paths.get_agent_teams_dir()
    team_dir.mkdir(parents=True, exist_ok=True)
    saved_team = team_dir / "saved-team.txt"
    saved_team.write_text("existing team", encoding="utf-8")
    monkeypatch.setattr(app_agentserver, "_start_team_store_before_traffic", lambda: None)
    monkeypatch.setattr("jiuwenswarm.server.startup_switches.resolve_websocket_enabled",
                        lambda **_kwargs: websocket_enabled)

    class _NoopSupervisor:
        def __init__(self, *args, **kwargs):
            pass

        async def run_until_ipc_ready(self):
            events.append("worker_started")
            asyncio.get_running_loop().call_later(.05, caller.cancel)

        async def stop(self):
            events.append("detached")

        async def abort_startup(self):
            events.append("aborted")

    monkeypatch.setattr("jiuwenswarm.server.supervisor.runtime_supervisor.RuntimeSupervisor", _NoopSupervisor)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.server.AgentServerFront",
        lambda host, port, **kwargs: fake_front,
    )
    # Logging config would import openjiuwen; this case only cares about Front/Supervisor ordering.
    monkeypatch.setattr(app_agentserver, "_configure_openjiuwen_logging", lambda: None)

    await app_agentserver._run("127.0.0.1", 18092)

    start_http.assert_awaited_once_with(fake_front.router)
    assert fake_front.events.count("activate_control") == int(should_listen or http_enabled)
    assert events == ["worker_started", "detached"]
    assert "attach" in fake_front.events
    assert "front_stop" in fake_front.events
    assert ("front_start" in fake_front.events) is should_listen
    if should_listen:
        assert fake_front.events.index("attach") < fake_front.events.index("front_start")
    messages = [call.args[0] % call.args[1:] if len(call.args) > 1 else call.args[0]
                for call in info.call_args_list]
    assert any("port listening:" in message for message in messages) is should_listen
    assert any("startup stage=agent_ws_listening" in message for message in messages) is should_listen
    assert saved_team.read_text(encoding="utf-8") == "existing team"


@pytest.mark.asyncio
async def test_supervisor_attaches_before_waiting_for_worker_ipc(monkeypatch):
    from jiuwenswarm.server.supervisor import runtime_supervisor

    events = []
    front = _FakeFront("127.0.0.1", 18092)

    class Supervisor:
        def __init__(self, readiness, *, forwarder, host, port, recorder=None):
            assert readiness is front.readiness
            assert forwarder is front.forwarder
            assert (host, port) == (front.host, front.port)
            self.worker_pid = 123
            events.append("construct")

        async def run_until_ipc_ready(self):
            assert front.events == ["attach"]
            events.append("ipc_ready")

    monkeypatch.setattr(runtime_supervisor, "RuntimeSupervisor", Supervisor)

    supervisor = await app_agentserver._start_supervisor(front, front.host, front.port)

    assert isinstance(supervisor, Supervisor)
    assert events == ["construct", "ipc_ready"]


def test_configure_openjiuwen_logging_uses_writable_workspace_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default log path must resolve under the AgentServer log directory logs/server.

    OpenJiuwen's own logs of this process go into the AgentServer's own log, ``agent_server.log``.
    """
    captured: dict[str, Any] = {}

    def _fake_configure_log_config(config: dict[str, Any]) -> None:
        captured.update(config)

    home = tmp_path / "home"
    monkeypatch.setattr("jiuwenswarm.common.paths.get_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_server_logs_dir", lambda: tmp_path / "infra" / "logs" / "server"
    )
    monkeypatch.setenv("JIUWENSWARM_HOME", str(home))
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _fake_configure_log_config,
    )

    app_agentserver._configure_openjiuwen_logging()

    assert Path(captured["log_path"]) == tmp_path / "infra" / "logs" / "server"
    assert captured["log_file"] == "agent_server.log"
    # OpenJiuwen's common category and the AgentServer's own log must be the same file: this directory,
    # and the file name of the AgentServer's own log.
    assert captured["log_file"] == utils._jiuwen_log_files()["agent_server"].name
    # Control-plane errors must stay visible: the fallback must not silence
    # OpenJiuwen loggers after configuring them.
    assert captured["level"] == "INFO"


def test_configure_openjiuwen_logging_prefers_workspace_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    logging_yaml = config_dir / "logging.yaml"
    logging_yaml.write_text("logging: {}\n", encoding="utf-8")
    called: dict[str, str] = {}

    def _fake_configure_log(path: str) -> None:
        called["path"] = path

    monkeypatch.setattr("jiuwenswarm.common.paths.get_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_server_logs_dir", lambda: tmp_path / "infra" / "logs" / "server"
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        _fake_configure_log,
    )

    app_agentserver._configure_openjiuwen_logging()

    assert called["path"] == str(logging_yaml)


def test_configure_openjiuwen_logging_failure_is_non_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Front must still start when the log dir is unwritable (sandbox read-only-root fallback)."""

    def _boom(config: dict[str, Any]) -> None:
        _ = config
        raise RuntimeError("Read-only file system: '/logs'")

    monkeypatch.setattr("jiuwenswarm.common.paths.get_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_server_logs_dir", lambda: tmp_path / "infra" / "logs" / "server"
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _boom,
    )

    app_agentserver._configure_openjiuwen_logging()


def test_configure_openjiuwen_logging_falls_back_when_yaml_config_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When logging.yaml exists but configure_log raises, fall back to the workspace config."""
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "logging.yaml").write_text("logging: {}\n", encoding="utf-8")

    captured: dict[str, Any] = {}

    def _broken_configure_log(path: str) -> None:
        _ = path
        raise RuntimeError("invalid logging.yaml")

    def _capture_configure_log_config(config: dict[str, Any]) -> None:
        captured.update(config)

    monkeypatch.setattr("jiuwenswarm.common.paths.get_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_server_logs_dir", lambda: tmp_path / "infra" / "logs" / "server"
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        _broken_configure_log,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _capture_configure_log_config,
    )

    app_agentserver._configure_openjiuwen_logging()

    assert captured.get("log_file") == "agent_server.log"
    assert Path(captured["log_path"]) == tmp_path / "infra" / "logs" / "server"


def test_configure_openjiuwen_logging_uses_harness_and_keeps_front_log_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enterprise harness overrides YAML. Front log dir and other loggers stay."""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload

    monkeypatch.setattr(policy_reload, "_harness_column_present", True)
    monkeypatch.setattr(policy_reload, "_harness_log_level", "DEBUG")
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "logging.yaml").write_text("logging:\n  level: WARNING\n", encoding="utf-8")
    captured: dict[str, Any] = {}

    def _forbid_yaml(_path: str) -> None:
        raise AssertionError("logging.yaml must not load when harness column is present")

    monkeypatch.setattr("jiuwenswarm.common.paths.get_config_dir", lambda: config_dir)
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_server_logs_dir", lambda: tmp_path / "infra" / "logs" / "server"
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        _forbid_yaml,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        captured.update,
    )

    app_agentserver._configure_openjiuwen_logging()

    assert captured["level"] == "DEBUG"
    assert Path(captured["log_path"]) == tmp_path / "infra" / "logs" / "server"
    assert captured["output"] == ["file"]


def test_configure_openjiuwen_logging_keeps_yaml_when_harness_column_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty harness column does not replace Front's logging.yaml."""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload

    monkeypatch.setattr(policy_reload, "_harness_column_present", True)
    monkeypatch.setattr(policy_reload, "_harness_log_level", None)
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    logging_yaml = config_dir / "logging.yaml"
    logging_yaml.write_text("logging:\n  level: WARNING\n", encoding="utf-8")
    called: dict[str, str] = {}

    def _forbid_fallback(_config: dict[str, Any]) -> None:
        raise AssertionError("empty harness must keep logging.yaml")

    monkeypatch.setattr("jiuwenswarm.common.paths.get_config_dir", lambda: config_dir)
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        lambda path: called.__setitem__("path", path),
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _forbid_fallback,
    )

    app_agentserver._configure_openjiuwen_logging()

    assert called["path"] == str(logging_yaml)


def test_configure_openjiuwen_logging_ignores_harness_memory_without_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No harness column keeps the standalone YAML path, even if a level was remembered."""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload

    monkeypatch.setattr(policy_reload, "_harness_column_present", False)
    monkeypatch.setattr(policy_reload, "_harness_log_level", "DEBUG")
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    logging_yaml = config_dir / "logging.yaml"
    logging_yaml.write_text("logging:\n  level: WARNING\n", encoding="utf-8")
    called: dict[str, str] = {}

    def _forbid_fallback(_config: dict[str, Any]) -> None:
        raise AssertionError("fallback must not run")

    monkeypatch.setattr("jiuwenswarm.common.paths.get_config_dir", lambda: config_dir)
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        lambda path: called.__setitem__("path", path),
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _forbid_fallback,
    )

    app_agentserver._configure_openjiuwen_logging()

    assert called["path"] == str(logging_yaml)
