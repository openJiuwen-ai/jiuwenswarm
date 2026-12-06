# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""HTTP router in front of several independent jiuwenbox server processes.

Each worker is a full server with its own GIL. This process only forwards
requests. It does not create sandboxes, mount filesystems, or install
firewall rules.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from jiuwenbox.models.sandbox import worker_for_sandbox_id

logger = logging.getLogger(__name__)

_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "host",
}
_COLLECTION = "/api/v1/sandboxes"


def split_count(total: int, workers: int, index: int) -> int:
    """Share ``total`` across ``workers`` so the parts add back up."""
    if workers <= 0:
        return total
    base, extra = divmod(max(0, total), workers)
    return base + (1 if index < extra else 0)


def forward_connection_limit() -> int:
    """How many creates one worker may have in flight. Matches its create gate."""
    from jiuwenbox.server.sandbox_manager import create_concurrency

    return create_concurrency()


def _open_worker_client() -> httpx.AsyncClient:
    """One pool per worker, wide enough that a second create does not wait on the first."""
    slots = forward_connection_limit()
    timeout = httpx.Timeout(connect=2.0, read=180.0, write=180.0, pool=10.0)
    limits = httpx.Limits(max_connections=slots, max_keepalive_connections=slots)
    return httpx.AsyncClient(timeout=timeout, limits=limits, trust_env=False)


@asynccontextmanager
async def _router_lifespan(application: FastAPI):
    try:
        yield
    finally:
        for client in application.state.worker_clients:
            await client.aclose()


def create_router_app(bases: list[str], client: httpx.AsyncClient | None = None) -> FastAPI:
    """Forward sandbox calls to ``bases`` (``http://127.0.0.1:8330`` ...).

    Each worker has its own connection pool. A create that is still running does
    not block the next create for that same worker: the next one uses another
    connection. ``client`` replaces every pool, for tests.
    """
    app = FastAPI(lifespan=_router_lifespan)
    app.state.worker_bases = list(bases)
    app.state.client = client
    app.state.worker_clients = [] if client is not None else [_open_worker_client() for _ in bases]
    app.state.round_robin = 0

    @app.get("/health")
    async def health(request: Request) -> Response:
        return await _health(request)

    @app.api_route(_COLLECTION, methods=["GET", "HEAD", "POST"])
    async def collection(request: Request) -> Response:
        body = await request.body()
        if request.method == "POST":
            index = _create_target(app, body)
            return await _proxy(request, index, body)
        return await _list_sandboxes(request)

    @app.api_route("/api/v1/sandboxes/{sandbox_id}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
    async def one_sandbox(request: Request, sandbox_id: str) -> Response:
        return await _proxy(request, _owner(app, sandbox_id), await request.body())

    @app.api_route(
        "/api/v1/sandboxes/{sandbox_id}/{rest:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
    )
    async def sandbox_action(request: Request, sandbox_id: str, rest: str) -> Response:
        del rest
        return await _proxy(request, _owner(app, sandbox_id), await request.body())

    @app.api_route("/{rest:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def other(request: Request) -> Response:
        return await _proxy(request, 0, await request.body())

    return app


def _owner(app: FastAPI, sandbox_id: str) -> int:
    return worker_for_sandbox_id(sandbox_id, len(app.state.worker_bases))


def _create_target(app: FastAPI, body: bytes) -> int:
    sandbox_id = _custom_sandbox_id(body)
    count = len(app.state.worker_bases)
    if sandbox_id:
        return worker_for_sandbox_id(sandbox_id, count)
    index = app.state.round_robin % count
    app.state.round_robin = index + 1
    return index


def _custom_sandbox_id(body: bytes) -> str | None:
    if not body:
        return None
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    raw = payload.get("sandbox_id")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.strip()


def _client(request: Request, index: int) -> httpx.AsyncClient:
    shared = request.app.state.client
    if shared is not None:
        return shared
    return request.app.state.worker_clients[index]


def _forward_headers(request: Request) -> dict[str, str]:
    return {key: value for key, value in request.headers.items() if key.lower() not in _HOP_HEADERS}


def _response_headers(response: httpx.Response) -> dict[str, str]:
    return {key: value for key, value in response.headers.items() if key.lower() not in _HOP_HEADERS}


def _target_url(request: Request, index: int) -> str:
    base = request.app.state.worker_bases[index].rstrip("/")
    url = base + request.url.path
    if request.url.query:
        url = f"{url}?{request.url.query}"
    return url


def _unavailable(index: int) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"error": "worker_unavailable", "detail": f"worker {index} is not accepting requests"},
    )


async def _proxy(request: Request, index: int, body: bytes) -> Response:
    client = _client(request, index)
    try:
        upstream = await client.request(
            request.method,
            _target_url(request, index),
            content=body,
            headers=_forward_headers(request),
        )
    except httpx.HTTPError:
        logger.warning("Worker %s failed for %s %s", index, request.method, request.url.path, exc_info=True)
        return _unavailable(index)
    return Response(content=upstream.content, status_code=upstream.status_code, headers=_response_headers(upstream))


async def _list_sandboxes(request: Request) -> Response:
    headers = _forward_headers(request)

    async def one(index: int) -> httpx.Response | None:
        try:
            return await _client(request, index).request("GET", _target_url(request, index), headers=headers)
        except httpx.HTTPError:
            logger.warning("Worker %s failed to list sandboxes", index, exc_info=True)
            return None

    replies = await asyncio.gather(*(one(index) for index in range(len(request.app.state.worker_bases))))
    merged: list[object] = []
    ok = False
    for reply in replies:
        if reply is None or reply.status_code >= 500:
            continue
        if reply.status_code != 200:
            return Response(content=reply.content, status_code=reply.status_code, headers=_response_headers(reply))
        ok = True
        try:
            payload = reply.json()
        except json.JSONDecodeError:
            continue
        if isinstance(payload, list):
            merged.extend(payload)
    if not ok:
        return JSONResponse(
            status_code=503,
            content={"error": "worker_unavailable", "detail": "no worker accepted the list"},
        )
    return JSONResponse(status_code=200, content=merged)


async def _health(request: Request) -> Response:
    headers = _forward_headers(request)

    async def one(index: int) -> httpx.Response | None:
        base = request.app.state.worker_bases[index].rstrip("/")
        try:
            return await _client(request, index).request("GET", f"{base}/health", headers=headers)
        except httpx.HTTPError:
            logger.warning("Worker %s health check failed", index, exc_info=True)
            return None

    replies = await asyncio.gather(*(one(index) for index in range(len(request.app.state.worker_bases))))
    healthy = [reply for reply in replies if reply is not None and reply.status_code == 200]
    if not healthy:
        return JSONResponse(status_code=503, content={"error": "worker_unavailable", "detail": "no worker is healthy"})
    texts = [reply for reply in healthy if "json" not in reply.headers.get("content-type", "")]
    if len(texts) == len(healthy):
        return Response(content=texts[0].content, status_code=200, media_type="text/plain")
    bodies = []
    for reply in healthy:
        try:
            body = reply.json()
        except json.JSONDecodeError:
            continue
        if isinstance(body, dict):
            bodies.append(body)
    if not bodies:
        return Response(content=healthy[0].content, status_code=200, headers=_response_headers(healthy[0]))
    first = bodies[0]
    return JSONResponse(
        status_code=200,
        content={
            "status": "ok",
            "version": first.get("version", ""),
            "runtime": first.get("runtime", "process"),
            "landlock_supported": any(bool(body.get("landlock_supported")) for body in bodies),
            "sandboxes_active": sum(int(body.get("sandboxes_active") or 0) for body in bodies),
        },
    )


def worker_bases(count: int, base_port: int = 8330) -> list[str]:
    """Local HTTP addresses for ``count`` workers starting at ``base_port``."""
    return [f"http://127.0.0.1:{base_port + index}" for index in range(count)]
