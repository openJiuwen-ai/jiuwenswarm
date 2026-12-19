"""Web file logs must use the paths contract's ``logs/agent`` bucket.

The legacy implementation wrote ``ws-dev.log`` under
``<data root>/profile/agent/.logs``. Layout convergence merges that directory
into ``logs/agent`` and prunes it, so opening the legacy path can raise
``FileNotFoundError`` and silently drop web file logs. Regression points:

1. ``_get_logs_dir()`` equals ``paths.get_agent_logs_dir()``;
2. ``_setup_logger()`` writes ``ws-dev.log`` into the target bucket;
3. pruning between mkdir and open is recovered by one retry;
4. a second failure propagates so the caller can fall back to console logs.
"""

from __future__ import annotations

import logging

import pytest

from jiuwenswarm.channels.web import app_web
from jiuwenswarm.common.paths import get_agent_logs_dir, get_user_workspace_dir


def _drop_added_handlers(logger: logging.Logger, before: list[logging.Handler]) -> None:
    """Remove file handlers installed by ``_setup_logger`` after the test."""
    for handler in logger.handlers[:]:
        if handler in before:
            continue
        handler.close()
        logger.removeHandler(handler)


def test_get_logs_dir_follows_agent_logs_contract() -> None:
    logs_dir = app_web._get_logs_dir()

    assert logs_dir == get_agent_logs_dir()
    assert logs_dir == get_user_workspace_dir() / "logs" / "agent"
    # The legacy profile/agent/.logs bucket must no longer hold web logs.
    assert logs_dir != app_web._get_agent_root_dir() / ".logs"


def test_setup_logger_writes_ws_dev_log_into_bucket(tmp_path) -> None:
    logs_root = tmp_path / "logs" / "agent"
    logger = logging.getLogger(app_web.__name__)
    before = list(logger.handlers)

    try:
        result = app_web._setup_logger(logs_root, "INFO")
        assert result is logger
        logger.info("web log probe")
        for handler in logger.handlers:
            handler.flush()
        written = (logs_root / "ws-dev.log").read_text(encoding="utf-8")
        assert written.strip().endswith("web log probe")
    finally:
        _drop_added_handlers(logger, before)


def test_setup_logger_retries_once_when_directory_is_pruned(tmp_path, monkeypatch) -> None:
    """Rebuild once when concurrent migration prunes the directory."""

    logs_root = tmp_path / "logs" / "agent"
    real_file_handler = logging.FileHandler
    calls = {"count": 0}

    class _PrunedOnceHandler(real_file_handler):
        def __init__(self, filename, *args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise FileNotFoundError(2, "No such file or directory", str(filename))
            super().__init__(filename, *args, **kwargs)

    monkeypatch.setattr(logging, "FileHandler", _PrunedOnceHandler)
    logger = logging.getLogger(app_web.__name__)
    before = list(logger.handlers)

    try:
        app_web._setup_logger(logs_root, "INFO")
        assert calls["count"] == 2, "ENOENT must trigger one rebuild and retry"
        assert (logs_root / "ws-dev.log").is_file()
    finally:
        _drop_added_handlers(logger, before)


def test_setup_logger_propagates_when_retry_also_fails(tmp_path, monkeypatch) -> None:
    """Propagate a repeated failure so the caller can fall back."""

    def _always_missing(filename, *args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", str(filename))

    monkeypatch.setattr(logging, "FileHandler", _always_missing)
    logger = logging.getLogger(app_web.__name__)
    before = list(logger.handlers)

    try:
        with pytest.raises(FileNotFoundError):
            app_web._setup_logger(tmp_path / "logs" / "agent", "INFO")
    finally:
        _drop_added_handlers(logger, before)
