# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Routeless E2A methods reach the default Server HTTP base without routing."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from e2a.models import E2AEnvelope
from jiuwenswarm.extensions.runtime_management_extension.runtime_routed_client import RuntimeRoutedAgentClient


@pytest.mark.asyncio
async def test_routeless_runtime_uses_default_http_without_routing(monkeypatch):
    monkeypatch.setenv("GATEWAY_RUNTIME_DEFAULT_HTTP_BASE", "http://management-server:8766/")
    route = SimpleNamespace(route=AsyncMock(), touch=AsyncMock())
    response = SimpleNamespace(ok=True, payload={})
    http = SimpleNamespace(send_request=AsyncMock(return_value=response))
    client = RuntimeRoutedAgentClient(route_client=route, http_client=http)
    await client.connect("")
    envelope = E2AEnvelope(request_id="reload", channel="gateway", method="agent.reload_config", params={})
    assert await client.send_request(envelope) is response
    http.send_request.assert_awaited_once_with(envelope, base_url="http://management-server:8766")
    route.route.assert_not_awaited()
    route.touch.assert_not_awaited()
