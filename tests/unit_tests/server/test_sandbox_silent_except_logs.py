# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Silent except blocks in sandbox helpers must leave an observable debug log."""

from __future__ import annotations

import ctypes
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
