# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Packaged OpenJiuwen logging defaults and the shipped example config."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.common import paths, utils

_RESOURCES = Path(utils.__file__).resolve().parents[1] / "resources"

# The values the three startup paths hard-coded before the defaults moved to
# resources/logging.yaml.
_COMMON_DEFAULTS = {
    "backend": "default",
    "level": "INFO",
    "log_file": "run/jiuwen.log",
    "output": ["console", "file"],
    "structured_output_format": "json",
    "interface_log_file": "interface/jiuwen_interface.log",
    "prompt_builder_interface_log_file": "interface/jiuwen_prompt_builder_interface.log",
    "performance_log_file": "performance/jiuwen_performance.log",
}


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Capture the built-in config; loading any YAML as a user file fails."""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload

    config: dict[str, Any] = {}

    def _forbid(path: str) -> None:
        raise AssertionError(f"unexpected user config: {path}")

    monkeypatch.setattr(policy_reload, "_harness_column_present", False)
    monkeypatch.setattr(paths, "get_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(paths, "get_root_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr("openjiuwen.core.common.logging.log_config.configure_log", _forbid)
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        config.update,
    )
    return config


def test_worker_bootstrap_defaults_are_unchanged(captured: dict[str, Any], tmp_path: Path) -> None:
    assert utils.configure_openjiuwen_core_logging() is False

    assert captured == {
        **_COMMON_DEFAULTS,
        "log_path": f"{tmp_path / 'logs' / 'core'}/",
        "log_file": "jiuwen.log",
    }


def test_front_defaults_are_unchanged(captured: dict[str, Any], tmp_path: Path) -> None:
    from jiuwenswarm.server.front import sdk_logging

    sdk_logging._configure_openjiuwen_logging()

    assert captured == {
        **_COMMON_DEFAULTS,
        "log_path": f"{tmp_path / 'logs' / 'core'}/",
        "output": ["file"],
    }


def test_worker_backend_defaults_are_unchanged(
    captured: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(paths, "get_env_file", lambda: tmp_path / ".env")
    monkeypatch.setattr(utils, "apply_free_search_runtime_defaults", lambda: None)
    monkeypatch.setattr(
        "jiuwenswarm.common.media_capability_config.migrate_media_capability_switches",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.manager.LogManager.get_all_loggers",
        classmethod(lambda cls: {}),
    )
    names = (
        "common",
        "openjiuwen.harness.security",
        "jiuwenswarm.agents.harness.common.rails.permissions",
    )
    saved = [(lg, lg.level, lg.propagate, list(lg.handlers)) for lg in map(logging.getLogger, names)]
    try:
        runtime_backend._configure_openjiuwen_logging()
    finally:
        for lg, level, propagate, handlers in saved:
            for handler in set(lg.handlers) - set(handlers):
                handler.close()
            lg.setLevel(level)
            lg.propagate = propagate
            lg.handlers[:] = handlers

    assert captured == {
        **_COMMON_DEFAULTS,
        "log_path": f"{tmp_path / 'home'}/.jiuwenswarm/logs/",
    }


def test_packaged_defaults_are_not_a_user_config(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An uninitialized workspace resolves the config dir to packaged resources."""
    monkeypatch.setattr(paths, "get_config_dir", lambda: _RESOURCES)

    assert utils.get_user_core_logging_yaml() is None
    assert utils.configure_openjiuwen_core_logging() is False
    assert captured["log_file"] == "jiuwen.log"


def test_user_config_is_returned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    user_yaml = tmp_path / "logging.yaml"
    user_yaml.write_text("logging: {}\n", encoding="utf-8")
    monkeypatch.setattr(paths, "get_config_dir", lambda: tmp_path)

    assert utils.get_user_core_logging_yaml() == user_yaml


def test_example_config_is_accepted_by_core() -> None:
    from openjiuwen.core.common.logging.log_config import LogConfig

    config = LogConfig(str(_RESOURCES / "logging.example.yaml"))

    def _sinks(log_type: str) -> list[str]:
        return [sink["name"] for sink in config.get_logger_config(log_type)["sinks"]]

    assert config.get_backend() == "loguru"
    assert _sinks("llm") == ["console", "app"]
    assert _sinks("performance") == ["perf"]
    assert config.get_logger_config("runner")["level"] == logging.WARNING
    assert config.get_logger_config("agent")["level"] == logging.INFO
