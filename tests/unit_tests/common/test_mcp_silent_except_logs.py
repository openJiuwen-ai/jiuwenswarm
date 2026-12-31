# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Silent except blocks in MCP modules must leave an observable debug log."""

from __future__ import annotations

from jiuwenswarm.common import mcp_call_timeout_patch, mcp_server_registry
from jiuwenswarm.server.runtime.mcp import cli_driver


class _CaptureLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg, *args, **kwargs) -> None:
        self.messages.append(msg % args if args else msg)

    warning = debug
    info = debug
    exception = debug


def test_registry_settings_logs_debug_on_invalid_env(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(mcp_server_registry, "logger", capture)
    monkeypatch.setenv("MCP_REGISTRY_SCAN_INTERVAL_S", "not-a-number")
    settings = mcp_server_registry.get_mcp_registry_settings()
    assert settings.scan_interval_s == 600.0
    assert any(
        "mcp_server_registry._num ignored invalid env MCP_REGISTRY_SCAN_INTERVAL_S: ValueError"
        in msg
        for msg in capture.messages
    )


def test_clear_translated_stop_level_logs_debug_on_attribute_error(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(mcp_call_timeout_patch, "logger", capture)

    class _NoAttr:
        def __delattr__(self, name):
            raise AttributeError(name)

    mcp_call_timeout_patch._clear_translated_stop_level(_NoAttr())
    assert any(
        "mcp_call_timeout_patch._clear_translated_stop_level ignored AttributeError: AttributeError"
        in msg
        for msg in capture.messages
    )


def test_cleanup_stale_auth_proc_logs_debug_on_kill_error(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(cli_driver, "logger", capture)

    class _BoomProc:
        def kill(self):
            raise OSError("already exited")

    monkeypatch.setattr(cli_driver, "_PENDING_AUTH_PROCS", {"demo": _BoomProc()})
    cli_driver._cleanup_stale_auth_proc("demo")
    assert cli_driver._PENDING_AUTH_PROCS == {}
    assert any(
        "cli_driver._cleanup_stale_auth_proc ignored kill error for demo: OSError" in msg
        for msg in capture.messages
    )
