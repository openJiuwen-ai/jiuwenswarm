"""Verify enterprise_backend proxies workspace-assets directly to Manager, bypassing agent-gateway."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy import URL

from jiuwenswarm.channels.web.enterprise_web_server import enterprise_backend


def _json_stream(payload: dict) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "application/json"},
        stream=httpx.ByteStream(json.dumps(payload).encode("utf-8")),
    )


@pytest.mark.asyncio
async def test_workspace_assets_proxies_to_manager_and_blocks_admin_and_internal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("JIUWENSWARM_LINK_MTLS_MODE", raising=False)

    manager_calls: list[str] = []
    gateway_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "manager.test":
            manager_calls.append(f"{request.method} {request.url.path}")
            return _json_stream({"proxied_to": "manager", "path": request.url.path})
        if request.url.host == "gateway.test":
            gateway_calls.append(f"{request.method} {request.url.path}")
            return _json_stream({"proxied_to": "gateway"})
        return httpx.Response(404)

    settings = enterprise_backend.Settings(
        database=URL.create("sqlite+aiosqlite", database=str(tmp_path / "catalog.db")),
        schema=None,
        identity="http://identity.test",
        manager="http://manager.test",
        default_http="http://gateway.test",
        default_ws="ws://gateway.test",
    )
    app = enterprise_backend.create_app(settings)
    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app.state.upstream = mock_client
    app.state.identity = mock_client

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://user-web.test",
        ) as client:
            r1 = await client.get("/api/v1/workspace-assets/catalog")
            assert r1.status_code == 200
            assert r1.json()["proxied_to"] == "manager"

            r2 = await client.get("/manager-api/v1/workspace-assets/catalog")
            assert r2.status_code == 200
            assert r2.json()["proxied_to"] == "manager"

            # Strictly block admin & internal control-plane endpoints on user surface
            assert (await client.get("/api/v1/workspace-assets/admin/presets")).status_code == 404
            assert (await client.get("/manager-api/v1/workspace-assets/admin/presets")).status_code == 404
            assert (await client.get("/api/v1/workspace-assets/internal/declarations")).status_code == 404
            assert (await client.get("/manager-api/v1/workspace-assets/internal/declarations")).status_code == 404
            # Also block path traversal attempts targeting admin/internal
            assert (await client.get("/manager-api/v1/workspace-assets/catalog/%2e%2e/admin/presets")).status_code == 404
            assert (await client.get("/api/v1/workspace-assets/%2e%2e/internal/declarations")).status_code == 404
    finally:
        await mock_client.aclose()

    assert manager_calls == [
        "GET /api/v1/workspace-assets/catalog",
        "GET /api/v1/workspace-assets/catalog",
    ]
    assert gateway_calls == []
