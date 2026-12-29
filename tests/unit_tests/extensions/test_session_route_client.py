# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""HTTP status fallback and explicit error precedence for session routing."""

from __future__ import annotations

import httpx
import pytest

from jiuwenswarm.common.security.link_mtls import LinkMTLSConfig, LinkMTLSMode
from jiuwenswarm.extensions.runtime_management_extension.session_route_client import (
    FatalRouteError,
    RetryableRouteError,
    RouteError,
    RuntimeSessionRouteClient,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "error_type", "expected_code"),
    [
        (429, b"", RetryableRouteError, "TRANSPORT"),
        (429, b'{"message":"busy"}', RetryableRouteError, "TRANSPORT"),
        (429, b'{"error_code":"VALIDATION"}', FatalRouteError, "VALIDATION"),
        (503, b'{"error_code":"CONFIG_NOT_FOUND"}', FatalRouteError, "CONFIG_NOT_FOUND"),
        (503, b"", RetryableRouteError, "TRANSPORT"),
        (400, b"", FatalRouteError, "VALIDATION"),
    ],
)
async def test_route_error_classification(
    status: int,
    body: bytes,
    error_type: type[RouteError],
    expected_code: str,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/session/route"
        return httpx.Response(status, content=body, headers={"Retry-After": "3"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = RuntimeSessionRouteClient(
            base_url="http://runtime.test",
            http_client=http,
            link_mtls_config=LinkMTLSConfig(mode=LinkMTLSMode.OFF),
        )
        with pytest.raises(error_type) as caught:
            await client.route(session_id="s", group_id="g", bot_id="b", request_id="r")

    assert caught.value.code == expected_code
    assert caught.value.status_code == status
    assert caught.value.retry_after == 3
