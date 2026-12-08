"""Proxy management routes report that the service is not started."""

import httpx
import pytest
from fastapi import FastAPI

from jiuwenbox.proxy.inference_privacy_proxy_manager import InferencePrivacyProxyManager
from jiuwenbox.server.routes import proxy as proxy_routes


@pytest.mark.asyncio
async def test_proxy_routes_report_service_not_started(monkeypatch):
    manager = InferencePrivacyProxyManager()
    monkeypatch.setattr(proxy_routes, "get_proxy_manager", lambda: manager)
    app = FastAPI()
    app.include_router(proxy_routes.router, prefix="/api/v1")
    body = {"path_prefix": "/openai", "target_endpoint": "https://api.openai.com"}
    calls = (
        ("GET", "/api/v1/proxies", None),
        ("GET", "/api/v1/proxies/openai", None),
        ("POST", "/api/v1/proxies", body),
        ("PUT", "/api/v1/proxies/openai", body),
        ("DELETE", "/api/v1/proxies/openai", None),
        ("POST", "/api/v1/proxies/openai/start", None),
        ("POST", "/api/v1/proxies/openai/stop", None),
        ("GET", "/api/v1/proxies/openai/logs", None),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for method, path, payload in calls:
            response = await client.request(method, path, json=payload)
            assert response.status_code == 503, (method, path, response.text)
            assert response.json()["detail"] == "Proxy service is not started"
