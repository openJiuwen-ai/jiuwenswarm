"""Generic desktop hybrid-execution routes on the enterprise user backend (E14).

Zero business-specific hardcoding: all plugin-specific calls flow through the
generic E5 application-plugin HTTP RPC endpoint with deterministic tenant/user/
desktop-session scoping.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from . import desktop_mcp, desktop_model

_MAX_REDEEM_BODY_BYTES = 16 * 1024
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def desktop_session_key(routing: dict[str, Any], cluster_id: str, session_id: Any) -> str:
    """Derive a collision-free desktop-scoped session identifier isolated from cloud sessions."""
    if not isinstance(session_id, str) or not _SESSION_ID_RE.fullmatch(session_id):
        raise HTTPException(400, "Invalid desktop session")
    scope = [
        str(cluster_id or ""),
        str(routing.get("group_id") or ""),
        str(routing.get("bot_id") or ""),
        str(routing.get("user_id") or ""),
        session_id,
    ]
    return "desktop:" + hashlib.sha256(json.dumps(scope).encode("utf-8")).hexdigest()


def register(
    app,
    identity: str,
    authorize: Callable,
    gateway_ws_origin: Callable,
    gateway_http_origin: Callable | None = None,
    *,
    websocket_enabled: bool,
) -> None:
    router = APIRouter(prefix="/desktop/v1")

    async def auth(method: str, path: str, body: dict | None = None) -> Response:
        try:
            result = await app.state.identity.request(
                method,
                f"{identity}/v1/auth/{path}",
                headers={"X-Jiuwen-Web-Surface": "user"},
                **({"json": body} if body is not None else {}),
            )
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Identity service unavailable") from exc
        if not result.is_success:
            status = result.status_code if result.status_code in (400, 401, 403, 429) else 503
            raise HTTPException(status, "Desktop login unavailable")
        return Response(
            result.content,
            media_type=result.headers.get("content-type"),
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/auth/public-key")
    async def public_key():
        return await auth("GET", "public_key")

    @router.post("/auth/redeem")
    async def redeem(request: Request):
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > _MAX_REDEEM_BODY_BYTES:
                raise HTTPException(413, "Desktop key payload too large")
        try:
            data = json.loads(chunks)
        except ValueError as exc:
            raise HTTPException(400, "Invalid desktop key") from exc
        key = data.get("key") if isinstance(data, dict) else None
        if not isinstance(key, str) or not 0 < len(key) <= 8192:
            raise HTTPException(400, "Invalid desktop key")
        return await auth("POST", "desktop-key", {"key": key})

    @router.post("/chat/completions")
    async def completions(request: Request):
        routing, _, _ = await authorize(request)
        return await desktop_model.complete(
            request, routing, allow_selection=True, client=app.state.upstream
        )

    @router.post("/plugins/{plugin_id}/rpc")
    async def plugin_rpc(request: Request, plugin_id: str):
        """Forward desktop local-session plugin RPC through generic E5 Gateway HTTP RPC."""
        if not _PLUGIN_ID_RE.fullmatch(plugin_id):
            raise HTTPException(404, "Unknown application plugin")
        routing, context, target = await authorize(request)
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "Invalid plugin RPC payload") from exc
        if not isinstance(body, dict) or not isinstance(body.get("method"), str):
            raise HTTPException(400, "Invalid plugin RPC payload")
        params = dict(body.get("params") or {}) if isinstance(body.get("params"), dict) else {}
        if "session_id" in body and body["session_id"] is not None:
            params["session_id"] = desktop_session_key(
                routing, str(context.get("cluster_id") or ""), body["session_id"]
            )
        http_origin = (
            gateway_http_origin(target)
            if gateway_http_origin is not None
            else gateway_ws_origin(target)
        )
        headers = {
            "X-Group-Id": routing["group_id"],
            "X-Bot-Id": routing["bot_id"],
            "X-User-Id": routing["user_id"],
        }
        if request.headers.get("authorization"):
            headers["Authorization"] = request.headers["authorization"]
        try:
            upstream_resp = await app.state.upstream.post(
                f"{http_origin.rstrip('/')}/api/application-plugins/{plugin_id}/rpc",
                headers=headers,
                json={"method": body["method"], "params": params},
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Gateway plugin RPC unavailable") from exc
        return Response(
            upstream_resp.content,
            status_code=upstream_resp.status_code,
            media_type=upstream_resp.headers.get("content-type", "application/json"),
            headers={"Cache-Control": "no-store"},
        )

    async def tools(request: Request, name: str | None = None):
        routing, _, target = await authorize(request)
        if not websocket_enabled:
            raise HTTPException(503, "Desktop tools require a WebSocket gateway")
        return await desktop_mcp.dispatch(
            request,
            routing,
            gateway_ws_origin(target),
            name,
            authorization=request.headers.get("authorization"),
        )

    @router.post("/skills")
    async def skills(request: Request):
        return await tools(request)

    @router.post("/connectors/{name}")
    async def connector(request: Request, name: str):
        if not desktop_mcp.NAME.fullmatch(name):
            raise HTTPException(404, "Unknown connector")
        return await tools(request, name)

    app.include_router(router)
