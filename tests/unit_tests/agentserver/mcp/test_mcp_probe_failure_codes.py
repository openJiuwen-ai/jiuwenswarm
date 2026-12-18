# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for ``mcp_config.classify_probe_failure``.

The probe/preflight layer already distinguishes the failure causes; the
classifier is what turns them into a stable code + safe message for the
frontend. Raw reasons (server bodies, tokens) must never reach the payload.
"""

from __future__ import annotations

import sys

import pytest

from jiuwenswarm.common import mcp_config
from jiuwenswarm.common.mcp_config import (
    classify_probe_failure,
    stdio_command_missing_reason,
)


@pytest.mark.parametrize(
    ("reason", "code", "extra"),
    [
        ("auth rejected (HTTP 401)", "MCP_AUTH_REJECTED", {}),
        ("auth rejected (HTTP 403)", "MCP_AUTH_REJECTED", {}),
        ("http 502 from server: bad gateway", "MCP_HTTP_ERROR", {"status": "502"}),
        (
            "http probe timed out after 10s (server not responding): ReadTimeout",
            "MCP_CONNECT_TIMEOUT",
            {},
        ),
        (
            "MCP connect probe stalled >120s (server spawn or handshake never completed)",
            "MCP_CONNECT_TIMEOUT",
            {},
        ),
        ("stdio spawn failed: handshake timeout", "MCP_CONNECT_TIMEOUT", {}),
        (
            "unreachable: ConnectError: [Errno -2] Name or service not known",
            "MCP_UNREACHABLE",
            {},
        ),
        (
            "command 'test' not found on PATH (install it or add to PATH)",
            "MCP_COMMAND_NOT_FOUND",
            {"command": "test"},
        ),
        (
            "command 'python3' not found on PATH "
            "(Windows app alias does not resolve; install it or add to PATH)",
            "MCP_COMMAND_NOT_FOUND",
            {"command": "python3"},
        ),
        # Runner failure reasons embed the server config; timeout assignments
        # in the dumped config must not become MCP_CONNECT_TIMEOUT.
        (
            "mcp server connect failed, server_config=McpServerConfig("
            "name='overleaf-latex-mcp', client_type='stdio', "
            "params={'command': 'python3', 'args': ['scripts/overleaf_mcp.py'], "
            "'timeout_s': 30000}), error='McpError: Connection closed'",
            "MCP_CONNECT_FAILED",
            {},
        ),
        (
            "mcp server connect failed, server_config={'timeout': 30000, "
            "'command': 'node'}, error='Connection closed'",
            "MCP_CONNECT_FAILED",
            {},
        ),
        ("invalid url: empty", "MCP_INVALID_CONFIG", {}),
        (
            "MCP server 'x' connect rejected (no runner reason)",
            "MCP_HANDSHAKE_FAILED",
            {},
        ),
        (
            "MCP server 'x' connect/register cancelled (anyio task-group teardown)",
            "MCP_CONNECT_FAILED",
            {},
        ),
    ],
)
def test_classify_probe_failure(reason: str, code: str, extra: dict[str, str]) -> None:
    failure = classify_probe_failure(reason)
    assert failure["code"] == code
    for key, value in extra.items():
        assert failure[key] == value
    assert failure["error"]


def test_classify_never_echoes_the_raw_reason() -> None:
    """A server body embedded in the reason must not reach the payload."""
    failure = classify_probe_failure(
        "http 400 from server: {'env': {'HUAWEI_ACCESS_KEY': 'AK-SENTINEL'}}"
    )
    assert failure == {
        "code": "MCP_HTTP_ERROR",
        "status": "400",
        "error": "Server returned HTTP 400",
    }


def test_stdio_command_missing_reason_accepts_usable_commands() -> None:
    assert stdio_command_missing_reason(sys.executable) is None
    assert stdio_command_missing_reason("") is None


def test_stdio_command_missing_reason_reports_a_missing_command() -> None:
    assert stdio_command_missing_reason("jiuwen-no-such-command") == (
        "command 'jiuwen-no-such-command' not found on PATH "
        "(install it or add to PATH)"
    )


def test_stdio_command_missing_reason_reports_a_dead_windows_alias(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_config.shutil, "which",
        lambda cmd: r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\python3.EXE",
    )
    monkeypatch.setattr(mcp_config, "_is_windows_app_alias", lambda path: True)
    monkeypatch.setattr(mcp_config, "_windows_alias_runs", lambda cmd: False)
    reason = stdio_command_missing_reason("python3")
    assert reason is not None
    assert reason.startswith("command 'python3' not found on PATH")
    assert "alias" in reason
