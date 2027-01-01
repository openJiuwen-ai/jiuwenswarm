# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise Web adapter for the SkillHub browser OAuth handoff."""

from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from jiuwenswarm.channels.web import hub_oauth

_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_MAX_BODY_BYTES = 4096


async def _payload(request: Request) -> dict[str, Any]:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "expected JSON")
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length.strip())
        except ValueError:
            raise HTTPException(400, "invalid request") from None
        if declared < 0:
            raise HTTPException(400, "invalid request")
        if declared > _MAX_BODY_BYTES:
            raise HTTPException(413, "request too large")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > _MAX_BODY_BYTES:
            raise HTTPException(413, "request too large")
        chunks.append(chunk)
    try:
        data = json.loads(b"".join(chunks))
    except (ValueError, RecursionError):
        raise HTTPException(400, "invalid request") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "invalid request")
    return data


def _field(data: dict[str, Any], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value or not value.isascii():
        raise HTTPException(400, "invalid request")
    return value


def register(
    app: FastAPI,
    current_user: Callable[[Request], Awaitable[Any]],
    *,
    callback_url: str | None = None,
) -> None:
    """Register per-user isolated SkillHub OAuth handoff routes on the enterprise app."""
    router = APIRouter()

    @router.post("/marketplace-oauth/hub/start")
    async def start(request: Request) -> JSONResponse:
        user = await current_user(request)
        data = await _payload(request)
        configured_callback = (
            callback_url
            if callback_url is not None
            else os.getenv("SKILLHUB_OAUTH_CALLBACK_URL", "").strip() or None
        )
        host = request.headers.get("host", "")
        status, body = hub_oauth.start(
            _field(data, "provider"),
            host,
            owner=user.user_id,
            callback_url=configured_callback,
        )
        return JSONResponse(body, status_code=status, headers=_HEADERS)

    @router.post("/marketplace-oauth/hub/result")
    async def result(request: Request) -> JSONResponse:
        user = await current_user(request)
        data = await _payload(request)
        status, body = hub_oauth.result(
            _field(data, "flow"),
            _field(data, "claim"),
            owner=user.user_id,
        )
        return JSONResponse(body, status_code=status, headers=_HEADERS)

    @router.get("/oauth/hub/callback")
    async def callback(request: Request) -> Response:
        query = dict(request.query_params)
        request.scope["query_string"] = b""
        status, _ = await run_in_threadpool(hub_oauth.complete, query)
        if status != 200:
            return Response(status_code=status, headers=_HEADERS)
        return Response(status_code=303, headers={**_HEADERS, "Location": "/oauth/hub/done"})

    @router.get("/oauth/hub/done")
    async def done() -> HTMLResponse:
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Return to WorkSwarm</title>'
            "<script>window.close()</script><p>Authentication complete. You may close this tab.</p></html>",
            headers=_HEADERS,
        )

    app.include_router(router)
