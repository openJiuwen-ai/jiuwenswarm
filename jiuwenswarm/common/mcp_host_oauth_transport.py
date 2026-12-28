# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Credential-scoped MCP transport guards; other authentication is unchanged."""

from functools import wraps

import httpx


def install_host_oauth_transport() -> None:
    """Guard the SDK's HTTP/SSE factory only for host-managed OAuth providers."""
    from mcp.client import sse, streamable_http
    from mcp.shared._httpx_utils import create_mcp_http_client

    def wrap(original):
        @wraps(original)
        def guarded(*args, **kwargs):
            auth = kwargs.get("auth")
            if getattr(auth, "host_oauth", False):
                original_factory = kwargs.get("httpx_client_factory", create_mcp_http_client)

                def factory(*factory_args, **factory_kwargs):
                    client = original_factory(*factory_args, **factory_kwargs)
                    client.follow_redirects = False

                    async def request_guard(request):
                        auth.validate_url(request.url)

                    async def response_guard(response):
                        if response.is_redirect:
                            raise httpx.RequestError("OAuth MCP redirects are not followed", request=response.request)

                    client.event_hooks["request"].append(request_guard)
                    client.event_hooks["response"].append(response_guard)
                    return client

                kwargs["httpx_client_factory"] = factory
            return original(*args, **kwargs)

        guarded.jiuwen_host_oauth_guard = True
        return guarded

    for module, name in ((sse, "sse_client"), (streamable_http, "streamablehttp_client")):
        original = getattr(module, name, None)
        if original is None:
            raise RuntimeError("Installed MCP transport lacks the host OAuth HTTP client factory")
        if not getattr(original, "jiuwen_host_oauth_guard", False):
            setattr(module, name, wrap(original))
