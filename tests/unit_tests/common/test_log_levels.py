# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The level of each log file can be set in config.yaml.

A log takes its own level when one is written for it, otherwise ``level``. A log's level is written in the
section of its directory, under its file name without suffix. The levels decide which lines reach the file;
the console keeps following ``console_level``.
"""

from __future__ import annotations

import logging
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


def test_the_levels_written_at_the_outside_still_apply(data_dir) -> None:
    """gateway, channel and agent_server used to be written directly under logging."""
    _write_logging("  level: INFO\n  gateway: WARNING\n  channel: ERROR\n  agent_server: DEBUG\n", data_dir)

    levels = utils._resolve_logging_levels(None)

    assert (levels.gateway, levels.channel, levels.agent_server) == (logging.WARNING, logging.ERROR, logging.DEBUG)


def test_a_name_or_a_level_that_is_not_known_is_not_used(data_dir, capsys) -> None:
    _write_logging("  level: INFO\n  worker:\n    not_a_log: WARNING\n    llm: NOT_A_LEVEL\n    dir: \"\"\n", data_dir)

    assert paths.configured_log_levels().levels == {}

    err = capsys.readouterr().err
    assert "logging.worker.not_a_log" in err
    assert "logging.worker.llm" in err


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

        utils._set_openjiuwen_file_level("team", team)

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


def test_the_level_of_the_runtime_log_file_is_set_on_its_file_handler(data_dir) -> None:
    log_file = data_dir / "logs" / "runtime" / "openjiuwen_runtime.log"
    log_file.parent.mkdir(parents=True)
    handler = logging.FileHandler(log_file)
    logging.getLogger().addHandler(handler)
    try:
        utils._set_file_handlers_level(log_file, logging.ERROR)

        assert handler.level == logging.ERROR
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


# ---------- the configuration templates ----------


@pytest.mark.parametrize("relative", _TEMPLATES)
def test_a_template_names_only_the_default_levels(relative) -> None:
    """The other settings are written only when they are needed, so that the file stays short."""
    template = yaml.safe_load((_REPO / relative).read_text(encoding="utf-8"))

    assert template["logging"] == {"level": "INFO", "console_level": "INFO"}
