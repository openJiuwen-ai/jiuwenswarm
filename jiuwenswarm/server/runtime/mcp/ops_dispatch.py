# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Dispatch mcp.* marketplace and connection methods to marketplace_ops / connection_ops."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.mcp import connection_ops, marketplace_ops

# Shared set for HTTP handler, facade short-circuit, and this dispatcher.
MCP_PLAZA_METHODS: frozenset[ReqMethod] = frozenset(
    {
        ReqMethod.MCP_SOURCES_PROVIDERS,
        ReqMethod.MCP_LIST,
        ReqMethod.MCP_SHOW,
        ReqMethod.MCP_INSTALL,
        ReqMethod.MCP_UNINSTALL,
        ReqMethod.MCP_CONNECT,
        ReqMethod.MCP_WAIT_AUTH,
        ReqMethod.MCP_CANCEL_CONNECT,
        ReqMethod.MCP_DISCONNECT,
        ReqMethod.MCP_SAVE_CREDENTIALS,
        ReqMethod.MCP_REGISTER_CUSTOM,
        ReqMethod.MCP_DELETE_CUSTOM,
        ReqMethod.MCP_IMPORT_LOCAL,
        ReqMethod.MCP_RESCAN,
    }
)

_Op = Callable[..., Awaitable[tuple[bool, dict[str, Any]]]]


async def execute_mcp_method(
    method: ReqMethod,
    *,
    services: Any,
    params: dict[str, Any] | None,
    metadata: dict[str, Any] | None = None,
    manager: Any | None = None,
    request: Any | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Run one mcp.* marketplace or connection op. Returns ``(ok, payload)``."""
    if method not in MCP_PLAZA_METHODS:
        return False, {
            "type": "bad_request",
            "error": f"unsupported mcp method: {method}",
            "code": "MCP_BAD_REQUEST",
        }

    params = params or {}

    if method == ReqMethod.MCP_SOURCES_PROVIDERS:
        return await marketplace_ops.execute_sources_providers(
            manager=manager,
            request=request,
            metadata=metadata,
        )
    if method == ReqMethod.MCP_LIST:
        return await marketplace_ops.execute_list(
            params, metadata=metadata, manager=manager, request=request
        )
    if method == ReqMethod.MCP_SHOW:
        return await marketplace_ops.execute_show(
            params, metadata=metadata, manager=manager, request=request
        )
    if method == ReqMethod.MCP_INSTALL:
        return await marketplace_ops.execute_install(
            services, params, metadata=metadata, manager=manager, request=request
        )
    if method == ReqMethod.MCP_UNINSTALL:
        return await marketplace_ops.execute_uninstall(
            services, params, request=request
        )
    if method == ReqMethod.MCP_IMPORT_LOCAL:
        return await marketplace_ops.execute_import_local(params)
    if method == ReqMethod.MCP_RESCAN:
        return await marketplace_ops.execute_rescan(params)

    params_only: dict[ReqMethod, _Op] = {
        ReqMethod.MCP_CANCEL_CONNECT: connection_ops.execute_cancel_connect,
        ReqMethod.MCP_SAVE_CREDENTIALS: connection_ops.execute_save_credentials,
    }
    if method in params_only:
        return await params_only[method](params)

    with_services: dict[ReqMethod, _Op] = {
        ReqMethod.MCP_CONNECT: connection_ops.execute_connect,
        ReqMethod.MCP_WAIT_AUTH: connection_ops.execute_wait_auth,
        ReqMethod.MCP_DISCONNECT: connection_ops.execute_disconnect,
        ReqMethod.MCP_DELETE_CUSTOM: connection_ops.execute_delete_custom,
    }
    if method == ReqMethod.MCP_REGISTER_CUSTOM:
        return await connection_ops.execute_register_custom(
            services, params, request=request
        )
    return await with_services[method](services, params)


__all__ = ["MCP_PLAZA_METHODS", "execute_mcp_method"]
