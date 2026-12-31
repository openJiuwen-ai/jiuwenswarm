# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The location of the logs can be changed in config.yaml: ``logging.unified_dir`` and the ``dir`` of a directory."""

import logging

import pytest
import yaml

from jiuwenswarm.common import config, paths, utils

# The functions that resolve each service directory under logs\.
_DIRECTORIES = {
    "launcher": paths.get_launcher_logs_dir,
    "gateway": paths.get_gateway_logs_dir,
    "server": paths.get_server_logs_dir,
    "worker": paths.get_worker_logs_dir,
    "channel": paths.get_channel_logs_dir,
    "video": paths.get_video_logs_dir,
}


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A data directory of this test's own; the locations are read from its config.yaml."""
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.delenv("AGENTOS_GATEWAY_LOG_DIR", raising=False)
    paths.reset_path_caches()
    yield tmp_path
    paths.reset_path_caches()


def _write_logging(text: str, data_dir, *, reset: bool = True) -> None:
    config = data_dir / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "config.yaml").write_text(f"models: {{description: unrelated}}\n{text}\nreact: {{}}\n", encoding="utf-8")
    if reset:
        paths.reset_path_caches()


def test_without_settings_the_directories_are_under_the_data_directory(data_dir, monkeypatch) -> None:
    def unexpected(_content):
        raise AssertionError("a config.yaml without location settings must not be parsed as YAML")

    monkeypatch.setattr(paths, "parse_logging_section", unexpected)
    _write_logging("logging:\n  level: INFO\n  gateway: INFO\n  channel: INFO\n", data_dir)

    assert paths.get_logs_dir() == data_dir / "logs"
    for name, function in _DIRECTORIES.items():
        assert function() == data_dir / "logs" / name, name
    assert paths.get_async_dump_dir() == data_dir / "logs" / "async_dump"
    assert paths.get_runtime_log_file("server") == data_dir / "logs" / "server" / "runtime.log"
    assert paths.get_runtime_log_file("worker") == data_dir / "logs" / "worker" / "runtime.log"


def test_empty_settings_as_in_the_templates_are_not_parsed_as_yaml(data_dir, monkeypatch) -> None:
    """The configuration templates ship the keys with empty values; such a file names no directory."""

    def unexpected(_content):
        raise AssertionError("a config.yaml whose location settings are empty must not be parsed as YAML")

    monkeypatch.setattr(paths, "parse_logging_section", unexpected)
    lines = ["logging:", "  level: INFO", '  unified_dir: ""', "  worker:", '    dir: ""', "  server:", "    dir: null"]

    for line_end in ("\n", "\r\n"):
        _write_logging(line_end.join(lines) + line_end, data_dir)

        assert paths.get_logs_dir() == data_dir / "logs", repr(line_end)
        assert paths.get_worker_logs_dir() == data_dir / "logs" / "worker", repr(line_end)


def test_a_logging_section_that_is_an_alias_is_read(data_dir) -> None:
    config = data_dir / "config"
    config.mkdir(parents=True)
    (config / "config.yaml").write_text(
        'defaults: &log_settings\n  level: INFO\n  unified_dir: "elsewhere"\nlogging: *log_settings\n',
        encoding="utf-8",
    )
    paths.reset_path_caches()

    assert paths.get_logs_dir() == data_dir / "elsewhere"


def test_unified_dir_moves_every_log_directory(data_dir) -> None:
    elsewhere = data_dir / "elsewhere" / "logs"
    _write_logging(f'logging:\n  level: INFO\n  unified_dir: "{elsewhere.as_posix()}"\n', data_dir)

    assert paths.get_logs_dir() == elsewhere
    for name, function in _DIRECTORIES.items():
        assert function() == elsewhere / name, name
    assert paths.get_async_dump_dir() == elsewhere / "async_dump"
    assert paths.get_gateway_log_dir() == elsewhere / "gateway"
    # The lock files and the runtime files stay in the data directory.
    assert paths.get_run_dir() == data_dir / "run"
    # A location from config.yaml is created when it is first used.
    assert elsewhere.is_dir()


def test_a_relative_path_is_relative_to_the_data_directory(data_dir) -> None:
    _write_logging("logging:\n  level: INFO\n  unified_dir: logs-elsewhere\n", data_dir)

    assert paths.get_logs_dir() == data_dir / "logs-elsewhere"


def test_the_dir_of_one_directory_moves_only_that_directory(data_dir) -> None:
    elsewhere = data_dir / "elsewhere"
    _write_logging(
        "logging:\n"
        "  level: INFO\n"
        '  unified_dir: ""\n'
        "  worker:\n"
        f'    dir: "{elsewhere.as_posix()}"\n'
        "  server:\n"
        '    dir: ""\n',
        data_dir,
    )

    assert paths.get_logs_dir() == data_dir / "logs"
    assert paths.get_worker_logs_dir() == elsewhere / "worker"
    for name, function in _DIRECTORIES.items():
        if name != "worker":
            assert function() == data_dir / "logs" / name, name


def test_the_dir_of_one_directory_wins_over_unified_dir(data_dir) -> None:
    _write_logging(
        "logging:\n"
        "  level: INFO\n"
        '  unified_dir: "all-logs"\n'
        "  worker:\n"
        '    dir: "worker-logs"\n',
        data_dir,
    )

    assert paths.get_logs_dir() == data_dir / "all-logs"
    assert paths.get_worker_logs_dir() == data_dir / "worker-logs" / "worker"
    assert paths.get_server_logs_dir() == data_dir / "all-logs" / "server"


@pytest.mark.parametrize("worker_dir", ["shared", "./shared", "shared/worker"])
def test_common_log_root_gives_each_service_its_own_directory(data_dir, worker_dir) -> None:
    _write_logging(f"logging:\n  server:\n    dir: shared\n  worker:\n    dir: {worker_dir}\n", data_dir)

    for service, get_directory in (("server", paths.get_server_logs_dir), ("worker", paths.get_worker_logs_dir)):
        directory = data_dir / "shared" / service
        assert get_directory() == directory
        assert paths.log_service_for_path(directory / "llm.log") == service
        assert paths.get_runtime_log_file(service) == directory / "runtime.log"


def test_runtime_falls_back_when_its_worker_subdirectory_is_blocked(data_dir) -> None:
    custom = data_dir / "worker-elsewhere"
    custom.mkdir()
    (custom / "worker").write_text("blocked", encoding="utf-8")
    _write_logging("logging:\n  worker:\n    dir: worker-elsewhere\n", data_dir)

    assert paths.get_worker_logs_dir() == data_dir / "logs" / "worker"
    assert paths.get_runtime_log_file("worker") == data_dir / "logs" / "worker" / "runtime.log"


@pytest.mark.parametrize("bom", ["", "\ufeff"])
def test_double_quoted_windows_paths_work_for_all_log_directories(data_dir, bom) -> None:
    directory = r"C:\Users\测试\new\temp"
    settings = ["logging:", f'  unified_dir: "{directory}"']
    for name in _DIRECTORIES:
        settings.extend((f"  {name}:", f'    dir: "{directory}\\{name}"'))
    _write_logging("\n".join(settings), data_dir)
    config_file = data_dir / "config" / "config.yaml"
    config_file.write_text(bom + config_file.read_text(encoding="utf-8"), encoding="utf-8")
    original = config_file.read_bytes()
    expected = {"unified_dir": directory, **{name: {"dir": directory + "\\" + name} for name in _DIRECTORIES}}

    assert paths.parse_logging_section(original.decode("utf-8")) == expected
    assert config._read_with_retry(config_file)["logging"] == expected
    assert config.load_yaml_round_trip(config_file)["logging"] == expected
    assert config_file.read_bytes() == original


def test_windows_log_paths_in_flow_mapping_distinguish_bare_separators_from_yaml_escapes(data_dir) -> None:
    content = r'''{logging: {unified_dir: "\\host\share\new",
      channel: {dir: "C:\\logs\\\u4e2d"},
      gateway: {dir: "C:\logs\u4e2d"},
      worker: {dir: 'logs\gateway'}, runtime: {dir: "/var/log/runtime"}},
      prompt: "C:\new\temp"}'''
    config_file = data_dir / "config" / "config.yaml"
    config_file.parent.mkdir()
    config_file.write_text(content, encoding="utf-8")

    parsed = config._read_with_retry(config_file)
    assert parsed["logging"]["unified_dir"] == r"\\host\share\new"
    assert parsed["logging"]["channel"]["dir"] == "C:\\logs\\中"
    assert parsed["logging"]["gateway"]["dir"] == r"C:\logs\u4e2d"
    assert parsed["logging"]["worker"]["dir"] == r"logs\gateway"
    assert parsed["logging"]["runtime"]["dir"] == "/var/log/runtime"
    assert parsed["prompt"] == "C:\new\temp"


def test_log_dir_compatibility_does_not_repair_other_config_values(data_dir) -> None:
    config_file = data_dir / "config" / "config.yaml"
    config_file.parent.mkdir()
    config_file.write_text(
        'logging:\n  gateway:\n    dir: "C:\\Users\\tester"\n'
        'unrelated:\n  dir: "C:\\Users\\tester"\n',
        encoding="utf-8",
    )

    with pytest.raises(yaml.YAMLError) as caught:
        config._read_with_retry(config_file, max_attempts=1)

    assert caught.value.problem_mark.line == 4


def test_a_directory_that_cannot_be_used_falls_back_to_the_default(data_dir, capsys) -> None:
    (data_dir / "blocked").write_text("a file where the directory should be", encoding="utf-8")
    _write_logging("logging:\n  level: INFO\n  server:\n    dir: blocked\n", data_dir)

    assert paths.get_server_logs_dir() == data_dir / "logs" / "server"
    assert paths.get_worker_logs_dir() == data_dir / "logs" / "worker"
    notice = capsys.readouterr().err
    assert "cannot be used" in notice and "blocked" in notice


def test_a_directory_that_cannot_be_used_is_reported_once(data_dir, capsys) -> None:
    (data_dir / "blocked").write_text("", encoding="utf-8")
    _write_logging("logging:\n  level: INFO\n  server:\n    dir: blocked\n", data_dir)

    paths.get_server_logs_dir()
    paths.get_server_logs_dir()
    paths.get_server_logs_dir()

    assert capsys.readouterr().err.count("cannot be used") == 1


def test_non_utf8_config_uses_default_log_directories_and_levels(data_dir, capsys) -> None:
    directory = data_dir / "config"
    directory.mkdir()
    config = directory / "config.yaml"
    content = "logging:\n  unified_dir: 自定义\n  level: DEBUG\n".encode("gbk")
    config.write_bytes(content)

    assert paths.get_logs_dir() == data_dir / "logs"
    assert paths.get_server_logs_dir() == data_dir / "logs" / "server"
    levels = paths.configured_log_levels()
    assert levels.of("server", "runtime") == logging.INFO
    assert levels.console == logging.INFO
    assert config.read_bytes() == content
    warning = capsys.readouterr().err
    assert "logs go to the default directories" in warning
    assert "logs use the default levels" in warning


@pytest.mark.parametrize(
    "configured_dir", ("blocked/child", r'"bad\0path"', "~jiuwenswarm-test-unknown-home/logs"),
)
def test_unusable_gateway_directory_falls_back_to_unified_dir(data_dir, capsys, configured_dir) -> None:
    (data_dir / "blocked").write_text("a file where the directory should be", encoding="utf-8")
    _write_logging(f"logging:\n  unified_dir: all-logs\n  gateway:\n    dir: {configured_dir}\n", data_dir)

    assert paths.get_gateway_logs_dir() == data_dir / "all-logs" / "gateway"
    assert "cannot be used" in capsys.readouterr().err


def test_the_settings_are_read_once_until_the_caches_are_reset(data_dir) -> None:
    _write_logging("logging:\n  level: INFO\n", data_dir)
    assert paths.get_logs_dir() == data_dir / "logs"

    _write_logging('logging:\n  level: INFO\n  unified_dir: "first"\n', data_dir, reset=False)
    assert paths.get_logs_dir() == data_dir / "logs", "the settings are read when the process starts"

    paths.reset_path_caches()
    assert paths.get_logs_dir() == data_dir / "first"


def test_a_new_data_directory_reads_its_own_settings(data_dir, tmp_path, monkeypatch) -> None:
    _write_logging('logging:\n  level: INFO\n  unified_dir: "of-the-first-data-directory"\n', data_dir)
    assert paths.get_logs_dir() == data_dir / "of-the-first-data-directory"

    other = tmp_path / "other"
    _write_logging('logging:\n  level: INFO\n  unified_dir: "of-the-second-data-directory"\n', other)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(other))
    monkeypatch.setattr(paths, "_workspace_base_dir", None)

    assert paths.get_logs_dir() == other / "of-the-second-data-directory"


def test_switching_the_data_directory_switches_the_logs_without_resetting_the_caches(data_dir, tmp_path, monkeypatch) -> None:
    _write_logging('logging:\n  level: INFO\n  unified_dir: "elsewhere"\n', data_dir)
    assert paths.get_logs_dir() == data_dir / "elsewhere"

    other = tmp_path / "other"
    monkeypatch.setattr(paths, "_workspace_base_dir", other)

    assert paths.get_logs_dir() == other / "logs"
    assert paths.get_worker_logs_dir() == other / "logs" / "worker"


def test_the_environment_variable_still_decides_where_gateway_log_goes(data_dir, monkeypatch) -> None:
    _write_logging('logging:\n  level: INFO\n  unified_dir: "all-logs"\n', data_dir)
    monkeypatch.setenv("AGENTOS_GATEWAY_LOG_DIR", str(data_dir / "from-the-environment"))

    assert paths.get_gateway_log_dir() == data_dir / "from-the-environment"
    assert paths.get_gateway_logs_dir() == data_dir / "all-logs" / "gateway"
    monkeypatch.delenv("AGENTOS_GATEWAY_LOG_DIR")
    assert paths.get_gateway_log_dir() == data_dir / "all-logs" / "gateway"


def test_the_gateway_file_override_retains_its_service_policy(data_dir, monkeypatch) -> None:
    worker_dir = paths.get_worker_logs_dir()
    monkeypatch.setenv("AGENTOS_GATEWAY_LOG_DIR", str(worker_dir))

    assert paths.log_service_for_path(worker_dir / "gateway.log") == "gateway"
    assert paths.log_service_for_path(worker_dir / "llm.log") == "worker"


def test_a_value_that_is_not_a_path_is_not_used(data_dir, capsys) -> None:
    _write_logging("logging:\n  level: INFO\n  unified_dir: 3\n  worker:\n    dir: true\n", data_dir)

    assert paths.get_logs_dir() == data_dir / "logs"
    assert paths.get_worker_logs_dir() == data_dir / "logs" / "worker"
    assert capsys.readouterr().err.count("must be a path") == 2


def test_a_logging_section_that_cannot_be_parsed_leaves_the_logs_in_the_default_directories(data_dir, capsys) -> None:
    _write_logging("logging:\n  level: INFO\n  unified_dir: [unclosed\n", data_dir)

    assert paths.get_logs_dir() == data_dir / "logs"
    assert "cannot read the logging section" in capsys.readouterr().err


def test_gateway_and_channel_are_still_read_as_levels(data_dir, monkeypatch) -> None:
    _write_logging("logging:\n  level: INFO\n  gateway: WARNING\n  channel: ERROR\n", data_dir)
    monkeypatch.setattr(paths, "get_config_file", lambda: data_dir / "config" / "config.yaml")

    levels = utils._resolve_logging_levels(None)

    assert (levels.gateway, levels.channel) == (logging.WARNING, logging.ERROR)
    assert paths.get_gateway_logs_dir() == data_dir / "logs" / "gateway"


def test_the_level_of_gateway_and_channel_is_read_from_inside_their_sections(data_dir, monkeypatch) -> None:
    """gateway and channel are the names of directories too. Written as a section, the level is inside it."""
    _write_logging(
        "logging:\n"
        "  level: INFO\n"
        "  gateway:\n"
        "    gateway: WARNING\n"
        '    dir: "gateway-elsewhere"\n'
        "  channel:\n"
        '    dir: ""\n',
        data_dir,
    )
    monkeypatch.setattr(paths, "get_config_file", lambda: data_dir / "config" / "config.yaml")

    levels = utils._resolve_logging_levels(None)

    assert levels.gateway == logging.WARNING, "the level written inside the section"
    assert levels.channel == logging.INFO, "no level inside the section: the default level"
    assert paths.get_gateway_logs_dir() == data_dir / "gateway-elsewhere" / "gateway"
    assert paths.get_channel_logs_dir() == data_dir / "logs" / "channel"


def test_a_logging_section_shown_as_one_row_keeps_the_levels(data_dir) -> None:
    section = {"level": "INFO", "gateway": {"gateway": "DEBUG", "dir": "D:/logs"}, "channel": "WARNING"}

    levels = utils._logging_config_row_to_dict(section)

    assert levels["gateway"] == "DEBUG"
    assert levels["channel"] == "WARNING"
    assert levels["agent_server"] is None
