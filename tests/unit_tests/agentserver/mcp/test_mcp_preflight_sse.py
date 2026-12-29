# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the SSE branch of ``preflight_mcp_server_reachable``.

Legacy SSE MCP servers handshake GET-only (``GET /sse`` → ``event: endpoint``):
they answer 405 to the POSTed initialize the streamable-http probe uses. The
sse transport therefore probes with a streamed GET and judges by status code
only (a healthy SSE endpoint answers 2xx plus an endless event stream, so the
body is never fully read). Real-world reference: Baidu Netdisk MCP
``https://mcp-pan.baidu.com/sse`` — 200 event-stream without token, 400 +
``auth fail:token fail`` with a bad one, 405 to POST.
"""

from __future__ import annotations

import ssl
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import truststore

from openjiuwen.core.foundation.tool import McpServerConfig
from jiuwenswarm.common.mcp_config import build_mcp_server_config, preflight_mcp_server_reachable


class _ClientFactory:
    """Build real ``httpx.AsyncClient``s wrapping a shared MockTransport."""

    def __init__(self, handler: Any) -> None:
        self._transport = httpx.MockTransport(handler)
        # Capture the real class at construction time — the factory is
        # installed via patch("httpx.AsyncClient", ...), so looking the class
        # up inside __call__ would recurse into the patch itself.
        self._real = httpx.AsyncClient

    def __call__(self, **kwargs: Any) -> httpx.AsyncClient:
        return self._real(transport=self._transport, **kwargs)


def _cfg(
    transport: str = "sse",
    url: str = "https://mcp-pan.baidu.com/sse",
    headers: dict[str, str] | None = None,
    auth_query_params: dict[str, str] | None = None,
) -> McpServerConfig:
    params: dict[str, Any] = {"timeout_s": 5}
    if headers:
        params["headers"] = headers
    return McpServerConfig(
        server_name="test",
        client_type=transport,
        server_path=url,
        params=params,
        auth_query_params=auth_query_params or {},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["sse", "streamable-http"])
@pytest.mark.parametrize(("params", "expected"), [
    ({}, True),
    ({"ssl_verify": False}, True),
    ({"server_tls_verify": False}, False),
    ({"server_tls_verify": True}, True),
    ({"server_tls_verify": "false"}, True),
])
async def test_preflight_uses_endpoint_tls_policy(transport, params, expected):
    cfg = _cfg(transport=transport, url="https://example.test/mcp")
    cfg.params.update(params)
    factory = _ClientFactory(lambda request: httpx.Response(200))
    with patch("httpx.AsyncClient", side_effect=factory) as create:
        ok, reason = await preflight_mcp_server_reachable(cfg)
    assert ok, reason
    create.assert_called_once()
    assert create.call_args.kwargs.get("verify", True) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["sse", "streamable-http", "streamable_http", "http"])
@pytest.mark.parametrize("profile", ["", "agentos"])
async def test_preflight_uses_system_truststore(monkeypatch, transport: str, profile: str) -> None:
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", profile)
    cfg = build_mcp_server_config({
        "name": "demo", "transport": transport, "url": "https://example.test/mcp",
    })
    assert cfg is not None and cfg.use_system_truststore
    factory = _ClientFactory(lambda request: httpx.Response(200))
    with patch("httpx.AsyncClient", side_effect=factory) as create:
        ok, reason = await preflight_mcp_server_reachable(cfg)
    assert ok, reason
    ctx = create.call_args.kwargs["verify"]
    assert isinstance(ctx, truststore.SSLContext)
    assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.asyncio
async def test_truststore_failure_stops_preflight(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    cfg = build_mcp_server_config({"name": "demo", "transport": "sse", "url": "https://example.test/sse"})
    with patch("truststore.SSLContext", side_effect=RuntimeError("unavailable")), patch("httpx.AsyncClient") as create:
        ok, reason = await preflight_mcp_server_reachable(cfg)
    assert not ok and "unavailable" in reason
    create.assert_not_called()


@pytest.mark.asyncio
async def test_sse_healthy_endpoint_probes_with_get() -> None:
    """A healthy SSE endpoint answers 200 + event stream to a GET probe —
    reachable, and the request must be GET (POST would 405 on real servers)."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["accept"] = request.headers.get("Accept")
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b"event: endpoint\ndata: /message?sessionId=x\n\n",
        )

    with patch("httpx.AsyncClient", _ClientFactory(handler)):
        ok, reason = await preflight_mcp_server_reachable(
            _cfg(headers={"Authorization": "Bearer valid-token"})
        )
    assert ok is True
    assert reason == "ok (http 200)"
    assert seen["method"] == "GET"
    assert seen["accept"] == "text/event-stream"
    assert seen["auth"] == "Bearer valid-token"


@pytest.mark.asyncio
async def test_sse_bad_token_surfaces_auth_failure_snippet() -> None:
    """An invalid token makes the real server answer 400 + an ``auth fail``
    JSON body. The probe must fail (never report a bad token reachable) and
    surface the server's message so the connect rollback path can wipe the
    stale token and re-prompt for credentials."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"errno": 2003, "show_msg": "auth fail:token fail"},
        )

    with patch("httpx.AsyncClient", _ClientFactory(handler)):
        ok, reason = await preflight_mcp_server_reachable(
            _cfg(headers={"Authorization": "Bearer bad-token"})
        )
    assert ok is False
    assert "http 400" in reason
    assert "auth fail" in reason


@pytest.mark.asyncio
async def test_sse_401_is_auth_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="unauthorized")

    with patch("httpx.AsyncClient", _ClientFactory(handler)):
        ok, reason = await preflight_mcp_server_reachable(_cfg())
    assert ok is False
    assert "auth rejected (HTTP 401)" in reason


@pytest.mark.asyncio
async def test_streamable_http_still_probes_with_post() -> None:
    """Regression guard: the streamable-http probe must keep POSTing the
    initialize body (GitHub Copilot-style gateways answer 2xx to that)."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = request.read().decode("utf-8")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 0, "result": {}})

    with patch("httpx.AsyncClient", _ClientFactory(handler)):
        ok, reason = await preflight_mcp_server_reachable(
            _cfg(transport="streamable-http", url="https://api.example.com/mcp/")
        )
    assert ok is True
    assert reason == "ok (http 200)"
    assert seen["method"] == "POST"
    assert '"method": "initialize"' in seen["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["sse", "streamable-http"])
async def test_probe_preserves_query_in_configured_url(transport: str) -> None:
    """#6836: a ``?appId=`` configured in ``server_path`` must reach the server.

    ``McpServerConfig`` defaults ``auth_query_params`` to ``{}``. httpx treats a
    ``params=`` argument as a query *replacement* (``URL(url, params={})`` has no
    query at all), so forwarding that empty dict silently stripped the URL's own
    query from the probe. Both transports must probe exactly the configured URL.
    """
    url = "https://mcp.example.com/mcp/agent/sse?appId=2120763488500129793"
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 0, "result": {}})

    with patch("httpx.AsyncClient", _ClientFactory(handler)):
        ok, reason = await preflight_mcp_server_reachable(
            _cfg(transport=transport, url=url, auth_query_params={})
        )
    assert ok is True
    assert reason == "ok (http 200)"
    assert seen["url"] == url


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["sse", "streamable-http"])
async def test_probe_merges_auth_query_params_into_url_query(transport: str) -> None:
    """#6836: non-empty ``auth_query_params`` must be *merged* into the URL.

    The real connect path adds them through ``URL.copy_merge_params`` (the auth
    provider), keeping the URL's own query. The probe must mirror that instead
    of replacing the query, otherwise enabling auth params would drop ``appId``.
    """
    url = "https://mcp.example.com/mcp/agent/sse?appId=2120763488500129793"
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 0, "result": {}})

    with patch("httpx.AsyncClient", _ClientFactory(handler)):
        ok, reason = await preflight_mcp_server_reachable(
            _cfg(transport=transport, url=url, auth_query_params={"token": "abc"})
        )
    assert ok is True
    assert reason == "ok (http 200)"
    probed = httpx.URL(seen["url"])
    assert probed.params["appId"] == "2120763488500129793"
    assert probed.params["token"] == "abc"
