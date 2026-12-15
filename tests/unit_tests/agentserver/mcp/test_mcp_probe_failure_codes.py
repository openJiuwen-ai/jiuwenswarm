# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for ``mcp_config.classify_probe_failure``.

The probe/preflight layer already distinguishes the failure causes; the
classifier is what turns them into a stable code + safe message for the
frontend. Raw reasons (server bodies, tokens) must never reach the payload.
"""

from __future__ import annotations

import pytest

from jiuwenswarm.common.mcp_config import classify_probe_failure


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
