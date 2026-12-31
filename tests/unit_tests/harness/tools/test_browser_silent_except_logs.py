# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Silent except blocks in browser tooling must leave an observable debug log."""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.agents.harness.common.tools import browser_tools


class _CaptureLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg, *args, **kwargs) -> None:
        self.messages.append(msg % args if args else msg)

    warning = debug
    info = debug
    exception = debug


def test_close_slot_log_handles_logs_debug_and_clears_slot(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(browser_tools, "logger", capture)

    class _BadHandle:
        def close(self):
            raise OSError("already closed")

    slot = SimpleNamespace(stdout_handle=_BadHandle(), stderr_handle=None)
    browser_tools._close_slot_log_handles(slot)
    assert slot.stdout_handle is None
    assert any(
        "browser_tools._close_slot_log_handles ignored Exception: OSError" in msg
        for msg in capture.messages
    )
