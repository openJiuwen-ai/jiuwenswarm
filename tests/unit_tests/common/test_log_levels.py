# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The level of each log file can be set in config.yaml.

A log takes its own level when one is written for it, otherwise ``level``. A log's level is written in the
section of its directory, under its file name without suffix. The levels decide which lines reach the file;
the console keeps following ``console_level``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common import paths, utils

_REPO = Path(__file__).resolve().parents[3]
_TEMPLATES = (
    "jiuwenswarm/resources/config.yaml",
    "jiuwenswarm/resources/config.team.distributed.leader.yaml",
    "jiuwenswarm/resources/config.team.distributed.teammate.yaml",
    "deploy/adx/conf/gateway-config.template.yaml",
)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A data directory of this test's own; the levels are read from its config.yaml."""
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("AGENTOS_GATEWAY_LOG_DIR", raising=False)
    monkeypatch.setattr(paths, "get_config_file", lambda: tmp_path / "config" / "config.yaml")
    paths.reset_path_caches()
    yield tmp_path
    paths.reset_path_caches()


def _write_logging(text: str, data_dir) -> None:
    config = data_dir / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "config.yaml").write_text(f"logging:\n{text}", encoding="utf-8")
    paths.reset_path_caches()


def _level(directory: str, name: str) -> int:
    return paths.configured_log_levels().of(directory, name)


# ---------- reading the levels ----------


def test_a_log_without_a_level_of_its_own_uses_level(data_dir) -> None:
    _write_logging("  level: WARNING\n", data_dir)

    assert _level("worker", "llm") == logging.WARNING
    assert _level("channel", "ws-dev") == logging.WARNING
    levels = utils._resolve_logging_levels(None)
    assert (levels.gateway, levels.channel, levels.agent_server, levels.permissions) == (logging.WARNING,) * 4


def test_the_level_written_for_one_log_applies_to_that_log_only(data_dir) -> None:
    _write_logging("  level: INFO\n  worker:\n    llm: ERROR\n  server:\n    agent_server: WARNING\n", data_dir)

    assert _level("worker", "llm") == logging.ERROR
    assert _level("worker", "session") == logging.INFO
    levels = utils._resolve_logging_levels(None)
    assert (levels.gateway, levels.channel) == (logging.INFO, logging.INFO)
    assert levels.agent_server == logging.WARNING
    assert levels.permissions == logging.WARNING, "permissions follows agent_server when it has no level of its own"
    assert levels.permissions_own is False


def test_permissions_can_have_a_level_of_its_own(data_dir) -> None:
    _write_logging("  level: INFO\n  server:\n    permissions: ERROR\n", data_dir)

    levels = utils._resolve_logging_levels(None)
    assert (levels.agent_server, levels.permissions, levels.permissions_own) == (logging.INFO, logging.ERROR, True)


def test_permissions_debug_reaches_file_before_and_after_level_update(data_dir, capsys) -> None:
    _write_logging("  level: INFO\n  console_level: INFO\n  server:\n    permissions: DEBUG\n", data_dir)
    root = utils.setup_logger()
    logger = logging.getLogger("jiuwenswarm.agents.harness.common.rails.permissions.logqa")
    try:
        logger.debug("permissions startup marker")
        utils.update_log_levels(agent_server="ERROR")
        logger.debug("permissions hot update marker")
        logs = paths.get_server_logs_dir()
        permissions = (logs / "permissions.log").read_text(encoding="utf-8")
        assert "permissions startup marker" in permissions
        assert "permissions hot update marker" in permissions
        assert not (logs / "agent_server.log").read_bytes()
        assert "permissions startup marker" not in capsys.readouterr().err
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers.clear()


def test_the_levels_written_at_the_outside_still_apply(data_dir) -> None:
    """gateway, channel and agent_server used to be written directly under logging."""
    _write_logging("  level: INFO\n  gateway: WARNING\n  channel: ERROR\n  agent_server: DEBUG\n", data_dir)

    levels = utils._resolve_logging_levels(None)

    assert (levels.gateway, levels.channel, levels.agent_server) == (logging.WARNING, logging.ERROR, logging.DEBUG)


def test_file_names_need_no_allowlist_and_invalid_levels_fall_back(data_dir, capsys) -> None:
    _write_logging(
        "  level: INFO\n  worker:\n    level: ERROR\n    dir: custom\n"
        "    max_bytes: 512\n    llm: NOT_A_LEVEL\n    files:\n      future-tool.log: WARNING\n",
        data_dir,
    )
    assert _level("worker", "future-tool") == logging.WARNING
    assert _level("worker", "llm") == logging.ERROR
    assert _level("channel", "ws-dev") == logging.INFO
    assert "logging.worker.llm" in capsys.readouterr().err


def test_each_log_file_takes_the_level_of_its_own_directory_and_name(data_dir) -> None:
    _write_logging("  level: INFO\n  channel:\n    ws-dev: ERROR\n", data_dir)

    logs = data_dir / "logs"

    assert paths.log_level_for_file(logs / "channel" / "web" / "ws-dev.log") == logging.ERROR
    assert paths.log_level_for_file(logs / "worker" / "ws-dev.log") == logging.INFO, "another directory, another setting"
    assert paths.log_level_for_file(logs / "server" / "jiuwen.log") == logging.INFO, "a file that cannot be set uses level"
    assert paths.log_level_for_file(data_dir / "elsewhere" / "x.log") is None, "not a log file"


# ---------- the console does not depend on the levels of the log files ----------


def test_the_console_is_not_restricted_by_the_levels_of_the_log_files(data_dir) -> None:
    _write_logging("  level: WARNING\n  console_level: INFO\n", data_dir)

    assert utils._resolve_logging_levels(None).logger == logging.INFO

    _write_logging("  level: INFO\n  console_level: ERROR\n", data_dir)

    assert utils._resolve_logging_levels(None).logger == logging.INFO


def test_info_lines_still_reach_the_console_when_the_log_files_take_warning_only(data_dir, capfd) -> None:
    _write_logging("  level: WARNING\n  console_level: INFO\n", data_dir)
    try:
        utils.setup_logger()
        logging.getLogger("jiuwenswarm.app.sample").info("sample info line")
        logging.getLogger("jiuwenswarm.app.sample").warning("sample warning line")
    finally:
        utils.setup_logger("INFO")

    console = capfd.readouterr().err
    assert "sample info line" in console
    assert "sample warning line" in console


def test_changing_agent_server_at_runtime_also_changes_permissions_log(data_dir) -> None:
    """permissions.log follows agent_server when config.yaml gives it no level of its own."""
    _write_logging("  level: INFO\n", data_dir)
    try:
        utils.update_log_levels(agent_server="ERROR")
        assert utils._jiuwen_log_levels["permissions"] == logging.ERROR

        _write_logging("  level: INFO\n  server:\n    permissions: WARNING\n", data_dir)
        utils.update_log_levels(agent_server="ERROR")
        assert utils._jiuwen_log_levels["permissions"] == logging.WARNING, "the level written for permissions itself"
    finally:
        utils.setup_logger("INFO")


# ---------- openjiuwen's own logs ----------


def _file_handler(core_logger) -> logging.Handler:
    handler = utils._file_handler_of(core_logger)
    assert handler is not None, "the logger has a file handler"
    return handler


@pytest.fixture
def advancing_rotation_time(monkeypatch) -> None:
    from openjiuwen.core.common.logging.default import default_impl

    seconds = count()

    class RotationTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 22, 9, tzinfo=tz) + timedelta(seconds=next(seconds))

    monkeypatch.setattr(default_impl, "datetime", RotationTime)


def test_main_logs_use_configured_rotation(data_dir, advancing_rotation_time) -> None:
    from openjiuwen.core.common.logging import LogManager
    from openjiuwen.core.common.logging.log_config import configure_log_config, get_log_config_snapshot

    previous_config = get_log_config_snapshot()
    _write_logging(
        "  max_bytes: 4096\n  backup_count: 4\n"
        "  server:\n    max_bytes: 256\n    backup_count: 2\n"
        "  worker:\n    max_bytes: 256\n    backup_count: 2\n",
        data_dir,
    )
    try:
        utils.setup_logger()
        utils.configure_openjiuwen_logging(paths.get_worker_logs_dir())
        app_logger = logging.getLogger("jiuwenswarm.server.front.rotation_test")
        sdk_logger = LogManager.get_logger("llm")
        for index in range(4):
            app_logger.info("app record %d %s", index, "x" * 200)
            sdk_logger.info("sdk record %d %s", index, "x" * 200)

        logs = (
            (paths.get_server_logs_dir() / "agent_server.log", "app"),
            (paths.get_worker_logs_dir() / "llm.log", "sdk"),
        )
        for active, prefix in logs:
            archives = sorted(active.parent.glob(f"{active.stem}_*.log"))
            assert len(archives) == 2
            for index, archive in enumerate(archives, start=1):
                assert f"{prefix} record {index}" in archive.read_text(encoding="utf-8")
            assert f"{prefix} record 3" in active.read_text(encoding="utf-8")
    finally:
        configure_log_config(previous_config)


def test_sdk_and_application_use_the_same_rotation_when_sharing_a_file(
    data_dir, monkeypatch, advancing_rotation_time,
) -> None:
    from openjiuwen.core.common.logging import LogManager
    from openjiuwen.core.common.logging.log_config import configure_log_config, get_log_config_snapshot

    previous_config = get_log_config_snapshot()
    _write_logging("  max_bytes: 256\n  backup_count: 2\n", data_dir)
    monkeypatch.setattr(paths, "get_config_dir", lambda: data_dir / "config")
    log_dir = paths.get_server_logs_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    (paths.get_config_dir() / "logging.yaml").write_text(
        "logging:\n"
        "  backend: default\n"
        "  level: INFO\n"
        f"  log_path: '{log_dir.as_posix()}/'\n"
        "  log_file: agent_server.log\n"
        "  output: [file]\n"
        "  max_bytes: 4096\n"
        "  backup_count: 6\n"
        "  backup_file_pattern: '{baseFilename}.{index}'\n",
        encoding="utf-8",
    )
    legacy = log_dir / "agent_server.log.1"
    legacy.write_text("old archive", encoding="utf-8")
    try:
        utils.setup_logger()
        assert utils.configure_openjiuwen_logging(log_dir, log_file="agent_server.log", output=("file",))
        app = logging.getLogger("jiuwenswarm.server.front.rotation_test")
        common = LogManager.get_logger("common")
        payload = "x" * 200
        app.info(f"record 0 {payload}")
        common.info(f"record 1 {payload}")
        app.info(f"record 2 {payload}")
        common.info(f"record 3 {payload}")

        archives = sorted(log_dir.glob("agent_server_*.log"))
        assert len(archives) == 2
        assert "record 1" in archives[0].read_text(encoding="utf-8")
        assert "record 2" in archives[1].read_text(encoding="utf-8")
        assert "record 3" in (log_dir / "agent_server.log").read_text(encoding="utf-8")
        assert legacy.read_text(encoding="utf-8") == "old archive"
        assert list(log_dir.glob("agent_server.log.*")) == [legacy]

        sdk_only = _file_handler(LogManager.get_logger("llm"))
        assert (sdk_only.maxBytes, sdk_only.backupCount) == (256, 2)
        assert sdk_only.backup_file_pattern is None
    finally:
        configure_log_config(previous_config)


def test_openjiuwen_loggers_take_the_level_of_their_file(data_dir) -> None:
    from openjiuwen.core.common.logging import LogManager

    _write_logging("  level: WARNING\n  worker:\n    llm: ERROR\n", data_dir)
    try:
        utils.configure_openjiuwen_logging(paths.get_worker_logs_dir())

        llm = _file_handler(LogManager.get_logger("llm"))
        session = _file_handler(LogManager.get_logger("session"))
        common = _file_handler(LogManager.get_logger("common"))
        assert Path(llm.baseFilename) == paths.get_worker_logs_dir() / "llm.log"
        assert llm.level == logging.ERROR
        assert session.level == logging.WARNING, "no level of its own: level"
        assert Path(common.baseFilename) == paths.get_worker_logs_dir() / "jiuwen.log"
        assert common.level == logging.WARNING
    finally:
        LogManager.reset()


@pytest.mark.parametrize(
    ("owner", "expected_level", "expected_rotation"),
    [
        ("worker", logging.DEBUG, (1536, 3)),
        ("server", logging.ERROR, (1024, 1)),
        ("channel", logging.WARNING, (1400, 2)),
    ],
)
def test_core_logs_use_the_owner_policy_when_sharing_a_file(
    data_dir, monkeypatch, advancing_rotation_time, owner, expected_level, expected_rotation,
) -> None:
    from openjiuwen.core.common.logging import LogManager
    from openjiuwen.core.common.logging.log_config import configure_log_config, get_log_config_snapshot
    from jiuwenswarm.server.front.sdk_logging import _configure_openjiuwen_logging

    _write_logging(
        "  level: INFO\n  max_bytes: 1400\n  backup_count: 2\n"
        "  server:\n    dir: shared\n    max_bytes: 1024\n    backup_count: 1\n    level: ERROR\n"
        "  worker:\n    dir: shared\n    max_bytes: 1536\n    backup_count: 3\n"
        "    files:\n      llm.log: DEBUG\n"
        "  channel:\n    dir: shared\n    level: WARNING\n",
        data_dir,
    )
    previous_config = get_log_config_snapshot()
    directory = data_dir / "shared" / owner
    log_file = directory / "llm.log"
    config_dir = data_dir / "config"
    monkeypatch.setattr(paths, "get_config_dir", lambda: config_dir)
    payload = "x" * 800
    _, backup_count = expected_rotation
    try:
        # The owning process uses the standard path. The other process can
        # explicitly point the Core category at that same existing file.
        if owner != "worker":
            (config_dir / "logging.yaml").write_text(
                f"logging:\n  output: [file]\n  log_path: '{paths.get_worker_logs_dir().as_posix()}/'\n"
                f"  loggers:\n    llm:\n      log_file: '{log_file.as_posix()}'\n"
                "      level: CRITICAL\n      max_bytes: 9999\n      backup_count: 9\n",
                encoding="utf-8",
            )
        utils.configure_openjiuwen_core_logging()
        sdk = LogManager.get_logger("llm")
        handler = _file_handler(sdk)
        assert handler.level == expected_level
        assert (handler.maxBytes, handler.backupCount) == expected_rotation
        assert Path(handler.baseFilename) == log_file
        sdk.log(expected_level - 10, "filtered worker record")
        for sequence in range(4):
            sdk.log(expected_level, "rotation record %d %s", sequence, payload)

        if owner == "server":
            (config_dir / "logging.yaml").unlink()
        else:
            (config_dir / "logging.yaml").write_text(
                f"logging:\n  output: [file]\n  log_path: '{paths.get_server_logs_dir().as_posix()}/'\n"
                f"  loggers:\n    llm:\n      log_file: '{log_file.as_posix()}'\n"
                "      level: CRITICAL\n      max_bytes: 9999\n      backup_count: 9\n",
                encoding="utf-8",
            )
        _configure_openjiuwen_logging()
        sdk = LogManager.get_logger("llm")
        handler = _file_handler(sdk)
        assert handler.level == expected_level
        assert (handler.maxBytes, handler.backupCount) == expected_rotation
        assert Path(handler.baseFilename) == log_file
        sdk.log(expected_level - 10, "filtered front record")
        sdk.log(expected_level, "rotation record 4 %s", payload)

        archives = sorted(directory.glob("llm_*.log"))
        assert len(archives) == backup_count
        for sequence, output in enumerate([*archives, log_file], start=4 - backup_count):
            contents = output.read_text(encoding="utf-8")
            assert f"rotation record {sequence}" in contents
            assert "filtered" not in contents
    finally:
        configure_log_config(previous_config)


def test_service_file_handler_uses_the_closest_log_directory(data_dir) -> None:
    _write_logging(
        "  server:\n    dir: shared\n    level: ERROR\n    max_bytes: 1024\n    backup_count: 1\n"
        "  worker:\n    dir: shared/server\n    max_bytes: 2048\n    backup_count: 3\n"
        "    files:\n      custom.log: DEBUG\n",
        data_dir,
    )
    path = data_dir / "shared" / "server" / "worker" / "nested" / "custom.log"
    handler = utils.create_service_log_handler(path, "server")
    try:
        assert Path(handler.baseFilename) == path
        assert handler.level == logging.DEBUG
        assert (handler.maxBytes, handler.backupCount) == (2048, 3)
    finally:
        handler.close()


def test_the_loggers_that_write_a_file_of_their_own_take_the_level_of_their_file(data_dir) -> None:
    """security, moa_jev and moa_reference are categories openjiuwen writes into a file of their own."""
    from openjiuwen.core.common.logging import LogManager

    _write_logging("  level: INFO\n  worker:\n    security: ERROR\n    moa_jev: WARNING\n", data_dir)
    try:
        utils.configure_openjiuwen_logging(paths.get_worker_logs_dir())

        security = _file_handler(LogManager.get_logger("security"))
        assert Path(security.baseFilename) == paths.get_worker_logs_dir() / "security.log"
        assert security.level == logging.ERROR
        assert _file_handler(LogManager.get_logger("moa_jev")).level == logging.WARNING
        assert _file_handler(LogManager.get_logger("moa_reference")).level == logging.INFO, "no level of its own: level"
    finally:
        LogManager.reset()


def test_the_same_category_uses_the_setting_of_the_file_it_writes_in_this_process(data_dir) -> None:
    """In the AgentServer the common category writes agent_server.log, not jiuwen.log."""
    from openjiuwen.core.common.logging import LogManager

    _write_logging("  level: INFO\n  server:\n    agent_server: ERROR\n", data_dir)
    try:
        utils.configure_openjiuwen_logging(paths.get_server_logs_dir(), log_file="agent_server.log", output=("file",))

        common = _file_handler(LogManager.get_logger("common"))
        session = _file_handler(LogManager.get_logger("session"))
        assert Path(common.baseFilename) == paths.get_server_logs_dir() / "agent_server.log"
        assert common.level == logging.ERROR, "the level of agent_server.log"
        assert Path(session.baseFilename) == paths.get_server_logs_dir() / "session.log"
        assert session.level == logging.INFO, "this file cannot be set: level"
    finally:
        LogManager.reset()


def test_a_logger_that_exists_already_gets_the_level_of_its_file(data_dir) -> None:
    from openjiuwen.core.common.logging import LogManager

    _write_logging("  level: INFO\n  worker:\n    team: ERROR\n", data_dir)
    try:
        utils.configure_openjiuwen_logging(paths.get_worker_logs_dir())
        team = LogManager.get_logger("team")
        _file_handler(team).setLevel(logging.INFO)

        utils._set_openjiuwen_file_settings("team", team)

        assert _file_handler(team).level == logging.ERROR
    finally:
        LogManager.reset()


def test_installing_the_guard_does_not_initialize_openjiuwen_with_its_default_configuration(tmp_path) -> None:
    """openjiuwen's default configuration writes its files relative to the working directory of the process."""
    import os
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(
        """
        import os
        from jiuwenswarm.common import utils
        from openjiuwen.core.common.logging.manager import LogManager

        utils._install_jiuwen_log_reset_guard()
        assert not os.path.exists("logs"), os.listdir(".")
        assert not LogManager._initialized
        print("OK")
        """
    )
    working = tmp_path / "working"
    working.mkdir()
    env = {**os.environ, "JIUWENSWARM_DATA_DIR": str(tmp_path / "data")}
    env["PYTHONPATH"] = os.pathsep.join(part for part in (str(_REPO), env.get("PYTHONPATH")) if part)

    result = subprocess.run(
        [sys.executable, "-B", "-c", code], cwd=working, env=env, capture_output=True, text=True, timeout=180
    )

    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_the_level_is_set_on_the_file_handler_only(data_dir) -> None:
    """Lines below the level are kept away from the file; the logger and the console handler keep their level."""
    from openjiuwen.core.common.logging import LogManager

    _write_logging("  level: INFO\n  worker:\n    llm: ERROR\n", data_dir)
    try:
        utils.configure_openjiuwen_logging(paths.get_worker_logs_dir())
        core_logger = LogManager.get_logger("llm")

        console = [h for h in core_logger.logger().handlers if h is not _file_handler(core_logger)]
        assert core_logger.logger().level == logging.INFO
        assert console and all(h.level == logging.NOTSET for h in console)
    finally:
        LogManager.reset()


# ---------- the other logs that carry a level ----------


def test_ws_dev_log_takes_the_level_configured_for_it(data_dir, tmp_path) -> None:
    from jiuwenswarm.channels.web import app_web

    _write_logging("  level: INFO\n  channel:\n    ws-dev: ERROR\n", data_dir)
    logger = app_web._setup_logger(tmp_path, None)
    try:
        file_handler = next(h for h in logger.handlers if isinstance(h, logging.FileHandler))
        assert file_handler.level == logging.ERROR
        assert logger.level == logging.INFO, "the console keeps its level"

        _write_logging("  level: INFO\n  channel:\n    ws-dev: DEBUG\n", data_dir)
        logger = app_web._setup_logger(tmp_path, None)
        logger.debug("web yaml debug")
        assert "web yaml debug" in (tmp_path / "ws-dev.log").read_text(encoding="utf-8")

        logger = app_web._setup_logger(tmp_path, "DEBUG")
        file_handler = next(h for h in logger.handlers if isinstance(h, logging.FileHandler))
        assert (file_handler.level, logger.level) == (logging.DEBUG, logging.DEBUG), "the startup argument decides"
    finally:
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(logging.NOTSET)


def test_jiuwen_memory_log_takes_the_level_configured_for_it(data_dir) -> None:
    from jiuwenswarm.agents.harness.common.memory.external_memory_builder import _build_jiuwen_sdk_config_dict

    _write_logging("  level: WARNING\n", data_dir)
    assert _build_jiuwen_sdk_config_dict({})["globals"]["log_level"] == "WARNING"

    _write_logging("  level: INFO\n  worker:\n    jiuwen_memory: ERROR\n", data_dir)
    assert _build_jiuwen_sdk_config_dict({})["globals"]["log_level"] == "ERROR"

    _write_logging("  level: INFO\n", data_dir)
    assert _build_jiuwen_sdk_config_dict({"log_level": "debug"})["globals"]["log_level"] == "DEBUG", "the memory feature's own setting"


def test_jiuwen_memory_keeps_its_process_handler(data_dir, monkeypatch) -> None:
    from jiuwenswarm.agents.harness.common.memory import external_memory_builder as builder

    monkeypatch.setattr(builder, "_memory_log_handler", None)
    path = data_dir / "worker" / "jiuwen_memory.log"
    other = path.with_name("other.log")
    handler = builder._jiuwen_memory_log_handler(path, "WARNING")
    try:
        assert builder._jiuwen_memory_log_handler(path, "WARN") is handler
        with pytest.raises(ValueError, match="Restart"):
            builder._jiuwen_memory_log_handler(other, "WARNING")
        with pytest.raises(ValueError, match="Restart"):
            builder._jiuwen_memory_log_handler(path, "DEBUG")
        assert not other.exists()
        assert builder._jiuwen_memory_log_handler(path, "WARNING") is handler
        assert handler.level == logging.WARNING
    finally:
        handler.close()


@pytest.mark.parametrize(
    ("service", "level_settings", "expected_level"),
    [
        ("server", "    level: WARNING\n", "WARNING"),
        ("worker", "    level: ERROR\n    files:\n      runtime.log: DEBUG\n", "DEBUG"),
        ("worker", "", "INFO"),
    ],
)
def test_runtime_sdk_uses_its_service_file_settings(data_dir, service, level_settings, expected_level) -> None:
    import os
    import subprocess
    import sys

    _write_logging(
        "  level: INFO\n  max_bytes: 10000\n"
        f"  {service}:\n    dir: custom\n    max_bytes: 1400\n    backup_count: 2\n"
        f"{level_settings}"
        "  runtime:\n    dir: old-runtime\n    level: ERROR\n    max_bytes: 150\n    backup_count: 7\n"
        "    files:\n      openjiuwen_runtime.log: CRITICAL\n",
        data_dir,
    )
    script = """
import logging
import sys
from e2a import AgentResponse, encode_agent_response_for_wire
from jiuwenswarm.common.background_logging import enable_background_logging, stop_background_logging
from jiuwenswarm.common.utils import configure_openjiuwen_runtime_logging
from openjiuwen_runtime.foundation.log import get_logger
from openjiuwen.core.common.logging.default.default_impl import SafeRotatingFileHandler

configure_openjiuwen_runtime_logging(service=sys.argv[1])
(handler,) = logging.getLogger('openjiuwen_runtime').handlers
assert isinstance(handler, SafeRotatingFileHandler)
assert (handler.maxBytes, handler.backupCount) == (1400, 2)
assert logging.getLogger('e2a').handlers == [handler]
if sys.argv[1] == 'worker':
    enable_background_logging()
logger = get_logger('openjiuwen_runtime.test')
logger.debug('sdk debug')
logger.info('sdk info')
logger.warning('sdk warning')
response = AgentResponse(request_id='e2a-probe', channel_id='web', ok=True, payload={'content': 'probe'})
encode_agent_response_for_wire(response, response_id='reply')
e2a = logging.getLogger('e2a.wire_codec')
e2a.debug('e2a debug')
e2a.warning('e2a warning')
logging.getLogger('other_library').warning('other warning')
if sys.argv[1] == 'worker':
    assert stop_background_logging(timeout=10)
"""
    env = {**os.environ, "JIUWENSWARM_DATA_DIR": str(data_dir)}
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, service],
        env=env, cwd=_REPO, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    text = (data_dir / "custom" / service / "runtime.log").read_text(encoding="utf-8")
    assert "sdk warning" in text and "other warning" not in text
    assert text.count("e2a warning") == 1
    assert ("sdk debug" in text) == (expected_level == "DEBUG")
    assert ("e2a debug" in text) == (expected_level == "DEBUG")
    info_enabled = expected_level in ("DEBUG", "INFO")
    assert ("sdk info" in text) == info_enabled
    assert ("[E2A][wire][out] unary request_id=e2a-probe" in text) == info_enabled
    assert "[E2A][wire][out] unary request_id=e2a-probe" in result.stdout
    assert not (data_dir / "old-runtime").exists()
    assert "sdk debug" not in result.stdout
    assert not list((data_dir / "custom").rglob("*.lock"))
    assert not list((data_dir / "log-locks").glob("runtime.log-*.lock"))
    assert not list((data_dir / "run").rglob("*.log*.lock"))


# ---------- the configuration templates ----------


@pytest.mark.parametrize("relative", _TEMPLATES)
def test_a_template_names_only_the_default_levels(relative) -> None:
    """The other settings are written only when they are needed, so that the file stays short."""
    template = yaml.safe_load((_REPO / relative).read_text(encoding="utf-8"))

    assert template["logging"] == {"level": "INFO", "console_level": "INFO"}
