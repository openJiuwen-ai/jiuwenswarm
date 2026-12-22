# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import logging

import pytest

from jiuwenswarm.server.worker.lifecycle import _cold_load_logging_levels


@pytest.mark.asyncio
async def test_enterprise_cold_load_called(monkeypatch: pytest.MonkeyPatch) -> None:
    """企业版：worker 启动时调用 DB 日志级别冷加载。"""
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    calls: list[bool] = []

    async def _fake_reload() -> None:
        calls.append(True)

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.logging."
        "reload_logging_levels_from_gateway_db",
        _fake_reload,
    )

    await _cold_load_logging_levels()
    assert calls == [True]


@pytest.mark.asyncio
async def test_personal_edition_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """非企业版：不读库。"""
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    calls: list[bool] = []

    async def _fail_reload() -> None:
        calls.append(True)

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.logging."
        "reload_logging_levels_from_gateway_db",
        _fail_reload,
    )

    await _cold_load_logging_levels()
    assert calls == []


@pytest.mark.asyncio
async def test_is_enterprise_import_failure_not_fatal(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """is_enterprise 导入失败只告警，不阻断 worker 启动。"""
    monkeypatch.delattr("jiuwenswarm.enterprise.is_enterprise")

    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.server.worker.lifecycle"):
        await _cold_load_logging_levels()

    assert "logging_config cold load skipped" in caplog.text


@pytest.mark.asyncio
async def test_reload_failure_not_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    """读库失败只告警，不阻断 worker 启动。"""
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)

    async def _broken_reload() -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.logging."
        "reload_logging_levels_from_gateway_db",
        _broken_reload,
    )

    await _cold_load_logging_levels()


def test_harness_level_is_remembered_without_agent_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """core 只认 harness。agent_server 和下发缺失都不改当前记忆；缺失时回退 INFO。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload

    monkeypatch.setattr(policy_reload, "_harness_column_present", False)
    monkeypatch.setattr(policy_reload, "_harness_log_level", None)
    policy_reload._remember_harness_level({"agent_server": "DEBUG", "level": "WARNING"})
    assert policy_reload.harness_column_seen() is False
    assert policy_reload.bound_harness_log_level() == "INFO"
    policy_reload._remember_harness_level({"harness": "debug"})
    assert policy_reload.harness_column_seen() is True
    assert policy_reload.bound_harness_log_level() == "DEBUG"
    policy_reload._remember_harness_level({"harness": ""})
    assert policy_reload.explicit_harness_log_level() is None
    assert policy_reload.bound_harness_log_level() == "INFO"


def test_openjiuwen_config_uses_harness_level(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """无 logging.yaml 时，worker 装配 openjiuwen 的级别等于 harness。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", True)
    monkeypatch.setattr(policy_reload, "_harness_log_level", "DEBUG")
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_root_dir", lambda: root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: root / ".env")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(
        "jiuwenswarm.common.media_capability_config.migrate_media_capability_switches",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.apply_free_search_runtime_defaults",
        lambda: None,
    )
    captured: dict = {}

    def _capture(config: dict) -> None:
        captured.update(config)

    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _capture,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.manager.LogManager.get_all_loggers",
        classmethod(lambda cls: {}),
    )
    common = logging.getLogger("common")
    previous_level = common.level
    previous_handlers = list(common.handlers)
    try:
        runtime_backend._configure_openjiuwen_logging()
        assert captured["level"] == "DEBUG"
        assert common.level == logging.DEBUG
    finally:
        common.setLevel(previous_level)
        common.handlers[:] = previous_handlers


def test_openjiuwen_config_defaults_to_info_without_harness(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """未下发 harness 时根级别和 common 仍是 INFO。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", False)
    monkeypatch.setattr(policy_reload, "_harness_log_level", None)
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_root_dir", lambda: root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: root / ".env")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(
        "jiuwenswarm.common.media_capability_config.migrate_media_capability_switches",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.apply_free_search_runtime_defaults",
        lambda: None,
    )
    captured: dict = {}
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        captured.update,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.manager.LogManager.get_all_loggers",
        classmethod(lambda cls: {}),
    )
    common = logging.getLogger("common")
    previous_level = common.level
    previous_handlers = list(common.handlers)
    try:
        runtime_backend._configure_openjiuwen_logging()
        assert captured["level"] == "INFO"
        assert common.level == logging.INFO
    finally:
        common.setLevel(previous_level)
        common.handlers[:] = previous_handlers


def test_logging_yaml_used_only_without_harness_column(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """没有 harness 列时加载 logging.yaml。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", False)
    monkeypatch.setattr(policy_reload, "_harness_log_level", None)
    root = tmp_path / "root"
    config_dir = root / "config"
    config_dir.mkdir(parents=True)
    yaml_path = config_dir / "logging.yaml"
    yaml_path.write_text("logging:\n  level: WARNING\n", encoding="utf-8")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_root_dir", lambda: root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: root / ".env")
    monkeypatch.setattr(
        "jiuwenswarm.common.media_capability_config.migrate_media_capability_switches",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.apply_free_search_runtime_defaults",
        lambda: None,
    )
    seen: dict = {}

    def _configure(path: str) -> None:
        seen["path"] = path

    def _forbid(_config: dict) -> None:
        raise AssertionError("configure_log_config must not run when logging.yaml exists")

    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        _configure,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _forbid,
    )
    runtime_backend._configure_openjiuwen_logging()
    assert seen["path"] == str(yaml_path)


def test_harness_column_overrides_logging_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """冷加载读到 harness 列时，根级别用该列，不读 logging.yaml。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", True)
    monkeypatch.setattr(policy_reload, "_harness_log_level", "DEBUG")
    root = tmp_path / "root"
    config_dir = root / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "logging.yaml").write_text("logging:\n  level: WARNING\n", encoding="utf-8")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_root_dir", lambda: root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: root / ".env")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(
        "jiuwenswarm.common.media_capability_config.migrate_media_capability_switches",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.apply_free_search_runtime_defaults",
        lambda: None,
    )
    captured: dict = {}

    def _forbid(_path: str) -> None:
        raise AssertionError("logging.yaml must not load when harness column is present")

    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        _forbid,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        captured.update,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.manager.LogManager.get_all_loggers",
        classmethod(lambda cls: {}),
    )
    common = logging.getLogger("common")
    previous_level = common.level
    previous_handlers = list(common.handlers)
    try:
        runtime_backend._configure_openjiuwen_logging()
        assert captured["level"] == "DEBUG"
        assert common.level == logging.DEBUG
    finally:
        common.setLevel(previous_level)
        common.handlers[:] = previous_handlers


def test_empty_harness_column_keeps_logging_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """harness 列存在但为空时仍加载 logging.yaml。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", True)
    monkeypatch.setattr(policy_reload, "_harness_log_level", None)
    root = tmp_path / "root"
    config_dir = root / "config"
    config_dir.mkdir(parents=True)
    yaml_path = config_dir / "logging.yaml"
    yaml_path.write_text("logging:\n  level: WARNING\n", encoding="utf-8")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_root_dir", lambda: root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: root / ".env")
    monkeypatch.setattr(
        "jiuwenswarm.common.media_capability_config.migrate_media_capability_switches",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.apply_free_search_runtime_defaults",
        lambda: None,
    )
    seen: dict = {}

    def _configure(path: str) -> None:
        seen["path"] = path

    def _forbid(_config: dict) -> None:
        raise AssertionError("configure_log_config must not run when an empty harness keeps yaml")

    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log",
        _configure,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        _forbid,
    )
    runtime_backend._configure_openjiuwen_logging()
    assert seen["path"] == str(yaml_path)


class _LevelProbe:
    def __init__(self) -> None:
        self.level: int | None = None

    def set_level(self, level: int) -> None:
        self.level = level


def _stub_worker_openjiuwen_config(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_root_dir", lambda: root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: root / ".env")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(
        "jiuwenswarm.common.media_capability_config.migrate_media_capability_switches",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.apply_free_search_runtime_defaults",
        lambda: None,
    )
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        lambda _config: None,
    )


def test_explicit_harness_does_not_pin_core_loggers(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """合法 harness 不把框架 logger 压到 CRITICAL。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", True)
    monkeypatch.setattr(policy_reload, "_harness_log_level", "DEBUG")
    _stub_worker_openjiuwen_config(monkeypatch, tmp_path)
    probe = _LevelProbe()
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.manager.LogManager.get_all_loggers",
        classmethod(lambda cls: {"interface": probe}),
    )
    common = logging.getLogger("common")
    previous_level = common.level
    previous_handlers = list(common.handlers)
    try:
        runtime_backend._configure_openjiuwen_logging()
        assert probe.level is None
        assert common.level == logging.DEBUG
    finally:
        common.setLevel(previous_level)
        common.handlers[:] = previous_handlers


def test_builtin_fallback_still_pins_core_loggers(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """没有 harness、也没有 logging.yaml 时，仍把框架 logger 压到 CRITICAL。"""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", False)
    monkeypatch.setattr(policy_reload, "_harness_log_level", None)
    _stub_worker_openjiuwen_config(monkeypatch, tmp_path)
    probe = _LevelProbe()
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.manager.LogManager.get_all_loggers",
        classmethod(lambda cls: {"interface": probe}),
    )
    common = logging.getLogger("common")
    previous_level = common.level
    previous_handlers = list(common.handlers)
    try:
        runtime_backend._configure_openjiuwen_logging()
        assert probe.level == logging.CRITICAL
        assert common.level == logging.INFO
    finally:
        common.setLevel(previous_level)
        common.handlers[:] = previous_handlers


def test_broken_logging_yaml_falls_back_to_builtin_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path, caplog: pytest.LogCaptureFixture,
) -> None:
    """A malformed logging.yaml warns and applies the built-in worker defaults."""
    from jiuwenswarm.enterprise.capabilities.logging import policy_reload
    from jiuwenswarm.server.worker import runtime_backend

    monkeypatch.setattr(policy_reload, "_harness_column_present", False)
    monkeypatch.setattr(policy_reload, "_harness_log_level", None)
    _stub_worker_openjiuwen_config(monkeypatch, tmp_path)
    from jiuwenswarm.common.paths import get_root_dir

    config_dir = get_root_dir() / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    # The real loader rejects the unknown key.
    (config_dir / "logging.yaml").write_text(
        "logging:\n  backend: default\n  unknown_key: 1\n", encoding="utf-8",
    )
    captured: dict = {}
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        captured.update,
    )
    probe = _LevelProbe()
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.manager.LogManager.get_all_loggers",
        classmethod(lambda cls: {"interface": probe}),
    )
    common = logging.getLogger("common")
    previous_level = common.level
    previous_handlers = list(common.handlers)
    try:
        with caplog.at_level(logging.WARNING, logger=runtime_backend.__name__):
            runtime_backend._configure_openjiuwen_logging()
    finally:
        common.setLevel(previous_level)
        common.handlers[:] = previous_handlers

    assert "logging.yaml config failed" in caplog.text
    assert captured["level"] == "INFO"
    assert captured["log_file"] == "run/jiuwen.log"
    assert probe.level == logging.CRITICAL
