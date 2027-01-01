# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The four jiuwenswarm logs: one file per log, under the directory of the service that writes it.

The file handlers are created by openjiuwen's LogManager, and the lines use
the format shared by all main logs.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from jiuwenswarm.common import paths, utils
from jiuwenswarm.common.log_context import bind_log_request, unbind_log_request

# Category -> file, relative to the workspace of the test.
_LOG_FILE = {
    "gateway": Path("logs") / "gateway" / "gateway.log",
    "channel": Path("logs") / "channel" / "channel.log",
    "agent_server": Path("logs") / "server" / "agent_server.log",
    "permissions": Path("logs") / "server" / "permissions.log",
}
# Category -> a logger name whose lines belong to that log.
_LOGGER_NAME = {
    "gateway": "gateway.web",
    "channel": "jiuwenswarm.channels.web.sample",
    "agent_server": "jiuwenswarm.server.front.sample",
    "permissions": "jiuwenswarm.agents.harness.common.rails.permissions.engine",
}


def _workspace() -> Path:
    return paths.get_logs_dir().parent


def _read(category: str) -> str:
    path = _workspace() / _LOG_FILE[category]
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _write_to_files() -> None:
    for handler in utils._jiuwen_file_handlers.values():
        handler.flush()


@pytest.fixture
def log_files():
    """Give this test its own four log files, written in the workspace of the test."""
    utils.setup_logger("INFO")
    logging.getLogger("jiuwenswarm.app").info("first line of the test")
    _write_to_files()
    assert set(utils._jiuwen_file_handlers) == set(_LOG_FILE), "the four logs have no file handlers"
    yield
    utils.update_log_levels()


def test_each_log_goes_to_its_own_file_and_no_other(log_files) -> None:
    for category, logger_name in _LOGGER_NAME.items():
        logging.getLogger(logger_name).warning("entry-of-%s", category)
    _write_to_files()

    for category, logger_name in _LOGGER_NAME.items():
        lines = [line for line in _read(category).splitlines() if "entry-of-" in line]
        expected = ["agent_server", "permissions"] if category == "agent_server" else [category]
        assert [line.rsplit("entry-of-", 1)[1] for line in lines] == expected, category


def test_swarm_defaults_and_gateway_namespaces_write_to_separate_files(log_files) -> None:
    swarm = ("jiuwenswarm", "jiuwenswarm.app", "jiuwenswarm.common.sample", "jiuwenswarm.enterprise.sample",
             "jiuwenswarm.extensions.sample", "jiuwenswarm.new_module")
    gateway = ("gateway", "gateway.web", "agent_gateway", "agent_gateway.routing.sample")
    for name in swarm + gateway:
        logging.getLogger(name).error("routing-probe:%s", name)
    _write_to_files()

    for category, expected in (("agent_server", swarm), ("gateway", gateway), ("permissions", ()), ("channel", ())):
        records = [line.split("routing-probe:")[-1] for line in _read(category).splitlines() if "routing-probe:" in line]
        assert records == list(expected), category


def test_logs_are_not_created_directly_under_logs(log_files) -> None:
    names = sorted(path.name for path in paths.get_logs_dir().iterdir())
    assert "full.log" not in names
    # server.log is the compatibility symlink to server/agent_server.log, not a log file.
    allowed = {"gateway", "channel", "server", "link_inventory.txt"}
    legacy_alias = paths.get_logs_dir() / "server.log"
    if legacy_alias.is_symlink():
        assert Path(os.readlink(legacy_alias)) == Path("server") / "agent_server.log"
        allowed.add("server.log")
    # link_inventory.txt is not a log: it lists the compatibility links of the data directory.
    assert names == [name for name in names if name in allowed]


def test_lines_use_the_format_shared_by_the_main_logs(log_files) -> None:
    logger = logging.getLogger("jiuwenswarm.server.front.sample")
    context = bind_log_request("web_1a20", "fetch-1")
    logger.warning("hello | world")
    unbind_log_request(context)
    logger.warning("outside any request")
    _write_to_files()

    inside, outside = [line for line in _read("agent_server").splitlines() if "hello | world" in line or "outside" in line]
    time_text, level, logger_name, keys, message = inside.split(" | ", 4)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}", time_text), "time with milliseconds"
    assert (level, logger_name, keys, message) == (
        "WARNING", "jiuwenswarm.server.front.sample", "session_id=web_1a20 request_id=fetch-1", "hello | world",
    )
    assert outside.split(" | ", 4)[3] == "", "the correlation keys are empty outside a request"


def test_permission_logs_of_three_origins_reach_permissions_log(log_files) -> None:
    openjiuwen_common = logging.getLogger("common")
    previous_level = openjiuwen_common.level
    openjiuwen_common.setLevel(logging.INFO)
    try:
        logging.getLogger("jiuwenswarm.agents.harness.common.rails.permissions.engine").warning("swarm permission line")
        logging.getLogger("openjiuwen.harness.security.engine").warning("openjiuwen permission line")
        openjiuwen_common.warning("[PermissionEngine] decision=allow")
        openjiuwen_common.warning("ordinary line of the openjiuwen common logger")
        _write_to_files()
    finally:
        openjiuwen_common.setLevel(previous_level)

    permissions = _read("permissions")
    assert "swarm permission line" in permissions
    assert "openjiuwen permission line" in permissions
    assert "[PermissionEngine] decision=allow" in permissions
    assert "ordinary line of the openjiuwen common logger" not in permissions
    # Permission lines are also part of agent_server.log, as before.
    agent_server = _read("agent_server")
    assert "swarm permission line" in agent_server
    assert "openjiuwen permission line" in agent_server


def test_level_chosen_in_the_log_panel_applies_to_the_log_files(log_files) -> None:
    logger = logging.getLogger("agent_gateway.routing")
    utils.update_log_levels(gateway="ERROR")
    logger.warning("hidden warning")
    logger.error("kept error")
    _write_to_files()

    gateway = _read("gateway")
    assert "hidden warning" not in gateway
    assert "kept error" in gateway


def test_reconfiguring_openjiuwen_keeps_the_four_logs(log_files, tmp_path) -> None:
    from openjiuwen.core.common.logging import LogManager
    from openjiuwen.core.common.logging.log_config import configure_log_config

    # Another package may configure openjiuwen's logging without knowing the
    # four logs; the gateway package does this in the gateway process.
    configure_log_config({
        "backend": "default", "level": "INFO", "log_path": f"{tmp_path}/", "output": ["console"],
        "interface_output": [], "performance_output": [],
    })
    logging.getLogger("jiuwenswarm.app").warning("after a configuration from elsewhere")
    _write_to_files()
    assert _read("agent_server").count("after a configuration from elsewhere") == 1

    utils.configure_openjiuwen_logging(tmp_path / "openjiuwen")
    LogManager.get_logger("llm").warning("openjiuwen's own line")
    logging.getLogger("jiuwenswarm.app").warning("after the shared configuration")
    _write_to_files()
    assert _read("agent_server").count("after the shared configuration") == 1
    assert "openjiuwen's own line" in (tmp_path / "openjiuwen" / "llm.log").read_text(encoding="utf-8")
    assert not (tmp_path / "interface").exists(), "the interface category has no file"
    assert not (tmp_path / "performance").exists(), "the performance category has no file"

    # openjiuwen clears the handlers of the logger named ``common`` whenever it builds its own logger of
    # that name. Its permission checks are logged on that logger and must keep reaching the file.
    openjiuwen_common = logging.getLogger("common")
    previous_level = openjiuwen_common.level
    openjiuwen_common.setLevel(logging.INFO)
    try:
        openjiuwen_common.warning("[PermissionEngine] after the shared configuration")
        _write_to_files()
    finally:
        openjiuwen_common.setLevel(previous_level)
    assert _read("permissions").count("[PermissionEngine] after the shared configuration") == 1


def test_importing_the_utils_module_does_not_load_openjiuwen(tmp_path) -> None:
    """The AgentServer front imports this module without using openjiuwen."""
    script = (
        "import sys\n"
        "import jiuwenswarm.common.utils\n"
        "loaded = [name for name in sys.modules if name == 'openjiuwen' or name.startswith('openjiuwen.')]\n"
        "sys.exit('loaded ' + ','.join(sorted(loaded)[:5]) if loaded else 0)\n"
    )
    env = dict(
        os.environ,
        JIUWENSWARM_DATA_DIR=str(tmp_path / "data"),
        JIUWENSWARM_HOME=str(tmp_path / "home"),
        JIUWENSWARM_RUNTIME_WORKSPACE_READY="1",
        PYTHONPATH=str(Path(__file__).resolve().parents[3]),
    )
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120)

    assert result.returncode == 0, result.stderr


def test_application_logs_write_without_creating_lock_files(log_files) -> None:
    handlers = list(utils._jiuwen_file_handlers.values())
    if not all(hasattr(handler, "lock_file") for handler in handlers):
        pytest.skip("this openjiuwen version has no rotation lock")
    assert all(handler.lock_file == handler.baseFilename for handler in handlers)
    assert not list(paths.get_logs_dir().rglob("*.lock"))
    assert not list((paths.get_user_workspace_dir() / "log-locks").glob("*.log-*.lock"))
    assert not list(paths.get_run_dir().rglob("*.log*.lock"))


def test_log_files_set_up_by_two_threads_at_once_are_written_once(tmp_path) -> None:
    """A service configures openjiuwen's logging from one thread while another thread writes its first line."""
    utils.setup_logger("INFO")
    building = threading.Event()
    release = threading.Event()
    overlapped: list[str] = []
    build_file_handler = utils._jiuwen_file_handler

    def build_one_log(sink: str):
        thread = threading.current_thread()
        if thread.name == "configuring":
            if not building.is_set():
                building.set()
                assert release.wait(30)
        elif building.is_set() and not release.is_set():
            overlapped.append(thread.name)
        return build_file_handler(sink)

    # The configuring thread is held in the middle of building the four file handlers.
    utils._jiuwen_file_handler = build_one_log
    try:
        configuring = threading.Thread(
            target=utils.configure_openjiuwen_logging, args=(tmp_path / "openjiuwen",), name="configuring",
        )
        configuring.start()
        assert building.wait(30), "the configuring thread did not start building the file handlers"
        first_line = threading.Thread(
            target=lambda: logging.getLogger("jiuwenswarm.app").info("first line, written during a configuration"),
            name="first-line",
        )
        first_line.start()
        first_line.join(1.0)
        release.set()
        configuring.join(30)
        first_line.join(30)
    finally:
        utils._jiuwen_file_handler = build_file_handler

    assert overlapped == [], "the first line's thread built the log files while the other thread was building them"
    assert set(utils._jiuwen_file_handlers) == set(_LOG_FILE)
    assert not [handler for handler in utils._jiuwen_file_handlers.values() if getattr(handler, "_closed", False)]
    on_logger = [h for h in logging.getLogger("jiuwenswarm").handlers if isinstance(h, utils._JiuwenLogFileHandler)]
    assert sorted(handler.category for handler in on_logger) == sorted(_LOG_FILE)

    logging.getLogger("jiuwenswarm.app").warning("one launcher line after both threads finished")
    logging.getLogger("jiuwenswarm.channels.web.sample").warning("one channel line after both threads finished")
    _write_to_files()
    assert _read("agent_server").count("first line, written during a configuration") == 1
    assert _read("agent_server").count("one launcher line after both threads finished") == 1
    assert _read("channel").count("one channel line after both threads finished") == 1

    # The configuration of the service stays; the one built at the first log line does not replace it.
    from openjiuwen.core.common.logging import LogManager

    LogManager.get_logger("llm").warning("openjiuwen's own line")
    assert "openjiuwen's own line" in (tmp_path / "openjiuwen" / "llm.log").read_text(encoding="utf-8")


def test_lines_written_while_openjiuwen_logging_is_configured_again_are_kept(log_files, tmp_path) -> None:
    """openjiuwen's logging is configured again while another thread writes a line.

    Services do this when they start: openjiuwen drops its loggers, and with them the file handlers
    of the four jiuwenswarm logs, before the new file handlers exist.
    """
    building = threading.Event()
    release = threading.Event()
    build_file_handler = utils._jiuwen_file_handler

    def build_one_log(sink: str):
        # Hold the configuring thread after openjiuwen dropped its loggers and before the new file handlers exist.
        if threading.current_thread().name == "configuring" and not building.is_set():
            building.set()
            assert release.wait(30)
        return build_file_handler(sink)

    def write_one_line() -> None:
        logging.getLogger("jiuwenswarm.app").info("written during the configuration")

    utils._jiuwen_file_handler = build_one_log
    try:
        configuring = threading.Thread(
            target=utils.configure_openjiuwen_logging, args=(tmp_path / "openjiuwen",), name="configuring",
        )
        configuring.start()
        assert building.wait(30), "the configuring thread did not reach the build"
        writing = threading.Thread(target=write_one_line, name="writing")
        writing.start()
        try:
            # Writing a line does not wait for the configuration: the line is written while the
            # configuring thread is still held, by the file handlers that were there before.
            writing.join(5)
            assert not writing.is_alive(), "writing a line waited for openjiuwen's logging to be configured"
        finally:
            release.set()
        configuring.join(30)
        writing.join(30)
    finally:
        utils._jiuwen_file_handler = build_file_handler

    _write_to_files()
    assert _read("agent_server").count("written during the configuration") == 1


def test_lines_written_while_the_first_line_builds_the_log_files_are_kept(tmp_path) -> None:
    """The first line of a process loads openjiuwen; lines of other threads written meanwhile are kept."""
    utils.setup_logger("INFO")
    building = threading.Event()
    release = threading.Event()
    build_file_handler = utils._jiuwen_file_handler

    def build_one_log(sink: str):
        # Hold the thread of the first line while it builds the file handlers.
        if threading.current_thread().name == "first-line" and not building.is_set():
            building.set()
            assert release.wait(30)
        return build_file_handler(sink)

    def write(text: str) -> None:
        logging.getLogger("jiuwenswarm.app").info(text)

    utils._jiuwen_file_handler = build_one_log
    try:
        first_line = threading.Thread(target=write, args=("first line of the process",), name="first-line")
        first_line.start()
        assert building.wait(30), "the first line did not start building the file handlers"
        writing = threading.Thread(target=write, args=("written while the first line builds",), name="writing")
        writing.start()
        writing.join(0.5)
        # There is nothing to write to yet, so this line waits until the file handlers exist.
        assert writing.is_alive()
        release.set()
        first_line.join(30)
        writing.join(30)
    finally:
        release.set()
        utils._jiuwen_file_handler = build_file_handler

    _write_to_files()
    assert _read("agent_server").count("first line of the process") == 1
    assert _read("agent_server").count("written while the first line builds") == 1


def test_reconfiguring_replaces_the_file_handlers_as_one_set(log_files) -> None:
    """A line takes the file handlers of one moment, so they are never changed in place."""
    before = utils._jiuwen_file_handlers
    utils.configure_openjiuwen_logging(paths.get_channel_logs_dir() / "web")
    after = utils._jiuwen_file_handlers

    assert after is not before
    assert sorted(before) == sorted(after) == sorted(_LOG_FILE)
    logging.getLogger("jiuwenswarm.app").info("written after the file handlers were replaced")
    _write_to_files()
    assert _read("agent_server").count("written after the file handlers were replaced") == 1


def test_permission_lines_written_while_openjiuwen_logging_is_configured_again_are_kept(log_files, tmp_path) -> None:
    """openjiuwen rebuilds the logger named ``common`` while its permission checks keep logging on it."""
    building = threading.Event()
    release = threading.Event()
    build_file_handler = utils._jiuwen_file_handler
    held = []

    def build_one_log(sink: str):
        file_handler, sink_logger = build_file_handler(sink)
        # Hold the configuring thread after openjiuwen dropped and rebuilt its loggers, among them the one
        # named ``common``, and before the four jiuwenswarm logs have their new file handlers.
        if threading.current_thread().name == "configuring" and not held:
            held.append(sink)
            building.set()
            assert release.wait(30)
        return file_handler, sink_logger

    def write_one_line() -> None:
        logging.getLogger("common").warning("[PermissionEngine] written during the configuration")

    openjiuwen_common = logging.getLogger("common")
    previous_level = openjiuwen_common.level
    openjiuwen_common.setLevel(logging.INFO)
    utils._jiuwen_file_handler = build_one_log
    try:
        configuring = threading.Thread(
            target=utils.configure_openjiuwen_logging, args=(tmp_path / "openjiuwen",), name="configuring",
        )
        configuring.start()
        assert building.wait(30), "the configuring thread did not reach the build"
        writing = threading.Thread(target=write_one_line, name="writing")
        writing.start()
        try:
            writing.join(5)
            assert not writing.is_alive(), "writing a line waited for openjiuwen's logging to be configured"
        finally:
            release.set()
        configuring.join(30)
        writing.join(30)
    finally:
        release.set()
        utils._jiuwen_file_handler = build_file_handler
        openjiuwen_common.setLevel(previous_level)

    _write_to_files()
    assert _read("permissions").count("written during the configuration") == 1


def test_permission_lines_reach_their_log_also_when_common_does_not_propagate(log_files) -> None:
    """A configuration may keep the lines of the common category from reaching the logger above it."""
    openjiuwen_common = logging.getLogger("common")
    previous_level = openjiuwen_common.level
    previous_propagate = openjiuwen_common.propagate
    openjiuwen_common.setLevel(logging.INFO)
    try:
        openjiuwen_common.propagate = False
        utils._attach_jiuwen_file_handlers()
        openjiuwen_common.warning("[PermissionEngine] without propagation")

        openjiuwen_common.propagate = True
        utils._attach_jiuwen_file_handlers()
        openjiuwen_common.warning("[PermissionEngine] with propagation again")
        _write_to_files()
    finally:
        openjiuwen_common.propagate = previous_propagate
        openjiuwen_common.setLevel(previous_level)
        utils._attach_jiuwen_file_handlers()

    permissions = _read("permissions")
    assert permissions.count("[PermissionEngine] without propagation") == 1
    assert permissions.count("[PermissionEngine] with propagation again") == 1


def _entries(directory: Path) -> list[str]:
    """What is below a directory; nothing when the directory does not exist."""
    return sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*")) if directory.exists() else []


def test_console_only_output_leaves_no_file_of_openjiuwen_in_the_directory(log_files) -> None:
    """The launcher and its recovery page configure openjiuwen's logs for the console only: no line is written through it."""
    from openjiuwen.core.common.logging import LogManager

    launcher = paths.get_launcher_logs_dir()

    utils.configure_openjiuwen_logging(launcher, output=("console",))
    LogManager.get_logger("common").info("a line of openjiuwen's common category")
    logging.getLogger("jiuwenswarm.app").info("a line of the launcher")
    _write_to_files()

    assert _entries(launcher) == []
    assert _read("agent_server").count("a line of the launcher") == 1


def test_recovery_page_entry_creates_no_log_file_in_the_launcher_directory(log_files, monkeypatch, capsys) -> None:
    """The recovery page configures openjiuwen's logs before anything else; ``--help`` ends it before it serves."""
    from jiuwenswarm.common import system_plugin_recovery_sidecar
    from openjiuwen.core.common.logging import LogManager

    monkeypatch.setattr(sys, "argv", ["system_plugin_recovery_sidecar", "--help"])
    with pytest.raises(SystemExit) as stopped:
        system_plugin_recovery_sidecar.main()
    capsys.readouterr()
    # The page reads its configuration through openjiuwen, which builds its loggers at that point.
    LogManager.get_logger("common").info("a line written through openjiuwen while the page runs")

    assert stopped.value.code == 0
    assert _entries(paths.get_launcher_logs_dir()) == []
