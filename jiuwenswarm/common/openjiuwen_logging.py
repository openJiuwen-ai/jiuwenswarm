# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Bootstrap openjiuwen file logging under ``agent/.logs/openjiuwen``.

Call after workspace is ready and before importing modules that may trigger
openjiuwen loggers (otherwise default ``./logs`` is created under the process
cwd, often ``~/.jiuwenswarm/logs``).
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def _pin_openjiuwen_log_path(log_root) -> None:
    """Pin openjiuwen log files under ``log_root`` (compat across openjiuwen versions)."""
    from openjiuwen.core.common.logging.log_config import (
        configure_log_config,
        get_log_config_snapshot,
    )

    target = str(log_root)
    try:
        from openjiuwen.core.common.logging.log_config import set_log_path

        set_log_path(log_root)
        return
    except ImportError:
        pass

    config = get_log_config_snapshot()
    if config.get("log_path") == target:
        return
    config["log_path"] = target
    configure_log_config(config)


def bootstrap_openjiuwen_logging() -> bool:
    """Optionally load logging.yaml, pin log_path, and set default levels.

    Personal edition keeps the previous behavior: without ``logging.yaml``,
    every logger is INFO. Enterprise hot-reload applies the manager level
    later via :func:`apply_openjiuwen_log_level`.

    Returns:
        True if ``config/logging.yaml`` was loaded; False otherwise.
    """
    from openjiuwen.core.common.logging import LogManager
    from openjiuwen.core.common.logging.log_config import configure_log

    from jiuwenswarm.common.utils import get_logs_dir, get_root_dir

    logging_yaml = get_root_dir() / "config" / "logging.yaml"
    loaded_yaml = logging_yaml.is_file()
    if loaded_yaml:
        configure_log(str(logging_yaml))

    # Always override path so hosts never depend on cwd-relative ./logs/
    log_root = get_logs_dir() / "openjiuwen"
    log_root.mkdir(parents=True, exist_ok=True)
    _pin_openjiuwen_log_path(log_root)

    if not loaded_yaml:
        for openjiuwen_logger in LogManager.get_all_loggers().values():
            openjiuwen_logger.set_level(logging.INFO)

    _prime_logging_snapshots()
    return loaded_yaml


def _prime_logging_snapshots() -> None:
    """在启动期（同步上下文）固化依赖 logging 配置的进程内快照。

    ``log_preview`` 与 ``request_summary_log`` 的读路径都在事件循环线程上，
    为避免同步读配置造成主循环死锁，它们只读快照。快照的 writable 入口原本
    只有「配置热更」与「企业库 reload」两条，个人版进程两者都不会走到，
    导致 ``config.yaml`` 里的 ``logging.preview_user_content`` /
    ``logging.request_summary.*`` 升级后完全不生效（其中预览开关关乎用户
    原文是否落日志）。

    本函数在模块导入期、事件循环启动前执行，此时 ``get_config()`` 读内存中
    的 config.yaml 段是安全的。
    """
    try:
        from jiuwenswarm.gateway.config.logging.access import (
            get_logging_config_section_sync,
        )

        logging_config = get_logging_config_section_sync()
    except ImportError:
        # 配置层不可导入（精简部署）：保持默认快照，不视为错误。
        return
    except Exception:  # noqa: BLE001
        # 启动期配置不可用不应阻断日志初始化，但需留痕以便排查。
        logger.debug(
            "[logging_config] snapshot priming skipped: config read failed",
            exc_info=True,
        )
        return
    try:
        from jiuwenswarm.common.log_preview import refresh_preview_snapshot
        from jiuwenswarm.server.request_summary_log import (
            refresh_request_summary_snapshot,
        )

        refresh_preview_snapshot(logging_config)
        refresh_request_summary_snapshot(logging_config)
    except Exception:  # noqa: BLE001
        # 快照刷新失败不得影响日志系统初始化本身，但必须留下证据。
        logger.warning("[logging_config] snapshot priming failed", exc_info=True)


def apply_openjiuwen_log_level(level: int) -> None:
    """Set every openjiuwen logger to ``level``.

    Writes the level into the in-memory log config so loggers created later
    inherit it, and updates loggers that already exist. Does not recreate
    handlers. Per-logger level overrides are cleared so the managed level
    is the one that takes effect.

    ``level`` is the resolved AgentServer level from the manager logging
    config (``agent_server``, falling back to ``level``).
    """
    from openjiuwen.core.common.logging.log_config import (
        get_log_config_snapshot,
        log_config,
    )
    from openjiuwen.core.common.logging.manager import LogManager

    normalized = int(level)
    config = get_log_config_snapshot()
    _stamp_managed_level(config, normalized)
    log_config.load_from_dict(config)

    # Skip live updates when the manager is not yet initialized. Prefer the
    # public probe (G.CLS.11); older openjiuwen falls through to get_all_loggers.
    is_initialized = getattr(LogManager, "is_initialized", None)
    if callable(is_initialized) and not is_initialized():
        return
    for openjiuwen_logger in LogManager.get_all_loggers().values():
        set_level = getattr(openjiuwen_logger, "set_level", None)
        if callable(set_level):
            set_level(normalized)


def _stamp_managed_level(config: dict[str, Any], level: int) -> None:
    """Make ``level`` the only effective level in a logging config snapshot."""
    config["level"] = level
    defaults = config.get("defaults")
    if isinstance(defaults, dict):
        defaults["level"] = level
    loggers = config.get("loggers")
    if isinstance(loggers, dict):
        for logger_cfg in loggers.values():
            if isinstance(logger_cfg, dict):
                logger_cfg.pop("level", None)
    sinks = config.get("sinks")
    if isinstance(sinks, dict):
        sink_items = sinks.values()
    elif isinstance(sinks, list):
        sink_items = sinks
    else:
        return
    for sink_cfg in sink_items:
        if isinstance(sink_cfg, dict) and "level" in sink_cfg:
            sink_cfg["level"] = level
