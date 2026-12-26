from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from openjiuwen.core.foundation.tool import McpServerConfig

from jiuwenswarm.common.mcp_config import preflight_mcp_server_reachable


class _FakeStreamResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb) -> None:
        return None


class _FakeAsyncClient:
    calls: list[tuple[str, str, dict]] = []
    init_kwargs: list[dict] = []
    status_code = 200

    def __init__(self, **kwargs) -> None:
        self.init_kwargs.append(kwargs)

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb) -> None:
        return None

    def stream(self, method: str, url: str, **kwargs):
        self.calls.append((method, url, kwargs))
        return _FakeStreamResponse(self.status_code)

    async def post(self, url: str, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return SimpleNamespace(status_code=self.status_code)


def _config(client_type: str) -> McpServerConfig:
    return McpServerConfig(
        server_name="demo",
        client_type=client_type,
        server_path="https://example.com/mcp",
        auth_headers={"Authorization": "Bearer token"},
    )


@pytest.fixture(autouse=True)
def _patch_http_client(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.init_kwargs = []
    _FakeAsyncClient.status_code = 200
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)


@pytest.mark.asyncio
async def test_sse_preflight_uses_get_stream_with_auth_header():
    ok, _reason = await preflight_mcp_server_reachable(_config("sse"))

    assert ok is True
    method, _url, kwargs = _FakeAsyncClient.calls[0]
    assert method == "GET"
    assert kwargs["headers"]["Accept"] == "text/event-stream"
    assert kwargs["headers"]["Authorization"] == "Bearer token"


@pytest.mark.asyncio
async def test_streamable_http_preflight_posts_initialize_payload():
    ok, _reason = await preflight_mcp_server_reachable(
        _config("streamable-http")
    )

    assert ok is True
    method, _url, kwargs = _FakeAsyncClient.calls[0]
    assert method == "POST"
    assert kwargs["json"]["method"] == "initialize"
    assert kwargs["headers"]["Authorization"] == "Bearer token"


@pytest.mark.asyncio
async def test_sse_preflight_rejects_auth_failure():
    _FakeAsyncClient.status_code = 401

    ok, reason = await preflight_mcp_server_reachable(_config("sse"))

    assert ok is False
    assert reason == "http 401 from server"


@pytest.mark.asyncio
async def test_preflight_verifies_tls_by_default():
    ok, _reason = await preflight_mcp_server_reachable(_config("streamable-http"))

    assert ok is True
    assert _FakeAsyncClient.init_kwargs[0]["verify"] is True


@pytest.mark.asyncio
async def test_preflight_skips_verification_when_server_opts_out(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_SSL_VERIFY", raising=False)

    ok, _reason = await preflight_mcp_server_reachable(
        McpServerConfig(
            server_name="gateway",
            client_type="streamable-http",
            server_path="https://gateway.internal/mcp",
            params={"verify_ssl": False},
        )
    )

    assert ok is True
    assert _FakeAsyncClient.init_kwargs[0]["verify"] is False


@pytest.mark.asyncio
async def test_preflight_honors_global_ssl_verify_switch(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SSL_VERIFY", "0")

    await preflight_mcp_server_reachable(_config("streamable-http"))

    assert _FakeAsyncClient.init_kwargs[0]["verify"] is False


@pytest.mark.asyncio
async def test_preflight_explicit_true_overrides_global_off(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SSL_VERIFY", "0")

    await preflight_mcp_server_reachable(
        McpServerConfig(
            server_name="strict-gateway",
            client_type="sse",
            server_path="https://gateway.internal/mcp",
            params={"verify_ssl": True},
        )
    )

    assert _FakeAsyncClient.init_kwargs[0]["verify"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", ["sse", "streamable-http"])
@pytest.mark.parametrize("auth_query", [{}, {"token": "auth-token", "extra": "1"}])
async def test_preflight_merges_auth_with_url_query(client_type, auth_query):
    cfg = McpServerConfig(
        server_name="demo",
        client_type=client_type,
        server_path="https://example.com/mcp?mode=sse&tag=a&tag=b&token=url-token",
        auth_query_params=auth_query,
    )

    ok, _reason = await preflight_mcp_server_reachable(cfg)

    assert ok is True
    method, url, kwargs = _FakeAsyncClient.calls[0]
    request = httpx.Request(method, url, params=kwargs.get("params"))
    expected = [("mode", "sse"), ("tag", "a"), ("tag", "b"), ("token", auth_query.get("token", "url-token"))]
    if auth_query:
        expected.append(("extra", "1"))
    assert request.url.params.multi_items() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("client_type", ["sse", "streamable-http"])
async def test_preflight_returns_invalid_url_when_merging_auth_query(client_type):
    cfg = McpServerConfig(
        server_name="demo",
        client_type=client_type,
        server_path="https://example.com/mcp\x01",
        auth_query_params={"token": "test-token"},
    )

    ok, reason = await preflight_mcp_server_reachable(cfg)

    assert ok is False
    assert reason.startswith("invalid url:")
    assert not _FakeAsyncClient.calls
