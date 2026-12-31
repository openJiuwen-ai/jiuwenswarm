# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Silent except blocks in sandbox helpers must leave an observable debug log."""

from __future__ import annotations

import ctypes
import logging
import sys

from jiuwenswarm.server.sandbox import jiuwenbox_runner


class _CaptureLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg, *args, **kwargs) -> None:
        self.messages.append(msg % args if args else msg)

    warning = debug
    info = debug


def test_try_set_pdeathsig_logs_debug_on_ctypes_failure(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(jiuwenbox_runner, "logger", capture)
    monkeypatch.setattr(sys, "platform", "linux")

    def _boom(*args, **kwargs):
        raise OSError("libc unavailable")

    monkeypatch.setattr(ctypes, "CDLL", _boom)
    jiuwenbox_runner._try_set_pdeathsig()
    assert any(
        "jiuwenbox_runner._try_set_pdeathsig ignored error: OSError" in msg
        for msg in capture.messages
    )


def test_adopted_listener_close_error_logs_debug(monkeypatch):
    from jiuwenbox.supervisor import sandbox_daemon

    capture = _CaptureLogger()
    monkeypatch.setattr(sandbox_daemon, "logger", capture)
    monkeypatch.setenv(sandbox_daemon.LISTENER_FD_ENV, "7")

    class _FakeListener:
        def settimeout(self, _timeout):
            pass

        def close(self):
            raise OSError("already closed")

    monkeypatch.setattr(sandbox_daemon.socket, "socket", lambda *a, **k: _FakeListener())
    monkeypatch.setattr(sandbox_daemon.socket, "AF_UNIX", 1, raising=False)
    with sandbox_daemon._adopted_listener() as listener:
        assert listener is not None
    assert any(
        "sandbox_daemon._adopted_listener ignored close error: OSError" in msg
        for msg in capture.messages
    )


def test_daemon_log_level_override_enables_debug(monkeypatch):
    from jiuwenbox.supervisor import sandbox_daemon

    assert sandbox_daemon._resolve_log_level("") == logging.INFO
    assert sandbox_daemon._resolve_log_level("debug") == logging.DEBUG
    assert sandbox_daemon._resolve_log_level("bogus") == logging.INFO

    previous = sandbox_daemon.logger.level
    monkeypatch.setenv(sandbox_daemon.LOG_LEVEL_ENV, "DEBUG")
    try:
        sandbox_daemon._apply_env_log_level()
        assert sandbox_daemon.logger.level == logging.DEBUG
    finally:
        sandbox_daemon.logger.setLevel(previous)
