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
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from jiuwenbox import perf_trace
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
_POLICIES = "/api/v1/policies"
_TIMEOUT = "/api/v1/timeout"
_PROXIES = "/api/v1/proxies"
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Workers finish their own startup (warm pool included) before they listen.
# The public socket must not accept creates until every worker answers /health.
_WORKER_READY_TIMEOUT_S = 120.0
_WORKER_READY_INTERVAL_S = 0.05
ENV_ROUTER_PROCS = "JIUWENBOX_ROUTER_PROCS"
ENV_ROUTER_INDEX = "JIUWENBOX_ROUTER_INDEX"
ENV_WORKER_BASE_PORT = "JIUWENBOX_WORKER_BASE_PORT"
DEFAULT_ROUTER_PROCS = 4
DEFAULT_WORKER_BASE_PORT = 8330
# Present only when the caller chose a sandbox id. Other create bodies skip JSON.
_SANDBOX_ID_MARK = b'"sandbox_id"'


def split_count(total: int, workers: int, index: int) -> int:
    """Share ``total`` across ``workers`` so the parts add back up."""
    if workers <= 0:
        return total
    base, extra = divmod(max(0, total), workers)
    return base + (1 if index < extra else 0)


def router_proc_count() -> int:
    """How many processes share the public listen socket. Unset means 4."""
    raw = os.environ.get(ENV_ROUTER_PROCS, "").strip()
    if not raw:
        return DEFAULT_ROUTER_PROCS
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", ENV_ROUTER_PROCS, raw)
        return DEFAULT_ROUTER_PROCS
    return max(1, value)


def router_index() -> int:
    """This router process's place in the group. Unset means 0."""
    raw = os.environ.get(ENV_ROUTER_INDEX, "").strip()
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", ENV_ROUTER_INDEX, raw)
        return 0


def round_robin_origin(worker_count: int) -> int:
    """First worker this process should hand a create to.

    Processes step through the same workers. Starting them apart keeps the
    first wave from all landing on worker 0.
    """
    if worker_count <= 0:
        return 0
    return (router_index() * worker_count) // router_proc_count()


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
    # Bind the public socket before workers are up. Waiting here deletes the
    # socket (stale unlink) and only recreates it after the wait, so clients
    # see "No such file or directory" for the whole startup.
    perf_trace.configure_from_env()
    # Prewarm and forwarding would otherwise log one httpx line per upstream call.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    application.state.worker_ready = [asyncio.Event() for _ in application.state.worker_bases]
    application.state.workers_deadline = time.perf_counter() + _WORKER_READY_TIMEOUT_S
    watcher = asyncio.create_task(_wait_for_workers(application))
    try:
        yield
    finally:
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass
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
    app.state.round_robin = round_robin_origin(len(bases))

    @app.get("/health")
    async def health(request: Request) -> Response:
        return await _health(request)

    @app.api_route(_COLLECTION, methods=["GET", "HEAD", "POST"])
    async def collection(request: Request) -> Response:
        if request.method == "POST":
            with perf_trace.span("router.recv", "-"):
                body = await request.body()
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
        body = await request.body()
        sandbox_id = _policy_sandbox_id(request.url.path)
        if sandbox_id:
            return await _proxy(request, _owner(app, sandbox_id), body)
        if _is_cluster_write(request.method, request.url.path):
            return await _broadcast(request, body)
        return await _proxy(request, 0, body)

    return app


def _owner(app: FastAPI, sandbox_id: str) -> int:
    return worker_for_sandbox_id(sandbox_id, len(app.state.worker_bases))


def _policy_sandbox_id(path: str) -> str | None:
    """Sandbox id in ``/api/v1/policies/{id}``. The collection path is not one."""
    prefix = _POLICIES + "/"
    if not path.startswith(prefix):
        return None
    sandbox_id = path[len(prefix):]
    if not sandbox_id or "/" in sandbox_id:
        return None
    return sandbox_id


def _is_cluster_write(method: str, path: str) -> bool:
    """Default policy, timeout, and proxy changes must land on every worker."""
    if method in _READ_METHODS:
        return False
    if path in (_POLICIES, _TIMEOUT):
        return True
    return path == _PROXIES or path.startswith(_PROXIES + "/")


def _create_target(app: FastAPI, body: bytes) -> int:
    count = len(app.state.worker_bases)
    if _SANDBOX_ID_MARK in body:
        sandbox_id = _custom_sandbox_id(body)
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


def _pool_client(app: FastAPI, index: int) -> httpx.AsyncClient:
    shared = app.state.client
    if shared is not None:
        return shared
    return app.state.worker_clients[index]


def _client(request: Request, index: int) -> httpx.AsyncClient:
    return _pool_client(request.app, index)


def _mark_worker_ready(app: FastAPI, index: int) -> None:
    events = getattr(app.state, "worker_ready", None)
    if events is not None:
        events[index].set()


async def _ensure_worker(app: FastAPI, index: int) -> None:
    """Wait until this worker has answered /health, but not past the startup deadline."""
    events = getattr(app.state, "worker_ready", None)
    if not events or events[index].is_set():
        return
    remaining = getattr(app.state, "workers_deadline", 0.0) - time.perf_counter()
    if remaining <= 0:
        return
    try:
        await asyncio.wait_for(events[index].wait(), remaining)
    except TimeoutError:
        return


async def _worker_ready(app: FastAPI, index: int) -> bool:
    base = app.state.worker_bases[index].rstrip("/")
    try:
        response = await _pool_client(app, index).get(f"{base}/health")
    except httpx.HTTPError:
        return False
    return response.status_code == 200


async def _wait_for_workers(app: FastAPI) -> None:
    """Poll until every worker accepts connections. Requests stop waiting on their own deadline."""
    count = len(app.state.worker_bases)
    if count == 0:
        return
    pending = set(range(count))
    started = time.perf_counter()
    deadline = started + _WORKER_READY_TIMEOUT_S
    next_log = started + 5.0
    logger.info("[router] waiting for %d workers to accept requests", count)
    while pending:
        indexes = tuple(pending)
        ready = await asyncio.gather(*(_worker_ready(app, index) for index in indexes))
        ready_now = [index for index, ok in zip(indexes, ready) if ok]
        for index in ready_now:
            pending.discard(index)
        if app.state.client is None and ready_now:
            await asyncio.gather(*(_prewarm_worker(app, index) for index in ready_now))
        for index in ready_now:
            _mark_worker_ready(app, index)
            logger.info("[router] worker %s is accepting requests", index)
        if not pending:
            return
        now = time.perf_counter()
        if now >= deadline:
            still = ", ".join(str(index) for index in sorted(pending))
            logger.error(
                "[router] workers still not accepting requests after %.0fs: %s",
                _WORKER_READY_TIMEOUT_S,
                still,
            )
            # Keep polling. Requests stop blocking at workers_deadline, and a
            # worker that comes up later is still marked ready.
            deadline = now + _WORKER_READY_TIMEOUT_S
        if now >= next_log:
            still = ", ".join(str(index) for index in sorted(pending))
            logger.info("[router] still waiting for workers %s", still)
            next_log = now + 5.0
        await asyncio.sleep(_WORKER_READY_INTERVAL_S)


def _without_hop(headers) -> dict[str, str]:
    """Copy headers, dropping hop-by-hop names.

    Starlette and httpx already yield lowercase names. ``islower`` avoids
    allocating a second string on that path.
    """
    kept: dict[str, str] = {}
    for key, value in headers.items():
        folded = key if key.islower() else key.lower()
        if folded not in _HOP_HEADERS:
            kept[key] = value
    return kept


def _forward_headers(request: Request) -> dict[str, str]:
    return _without_hop(request.headers)


def _response_headers(response: httpx.Response) -> dict[str, str]:
    return _without_hop(response.headers)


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
    await _ensure_worker(request.app, index)
    client = _client(request, index)
    try:
        with perf_trace.span("router.forward", "-"):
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


def _merge_policy_updates(replies: list[httpx.Response]) -> JSONResponse:
    """Combine each worker's batch policy result into one response."""
    updated: list[str] = []
    skipped: list[object] = []
    failed: list[object] = []
    default_updated = False
    default_policy: dict[str, object] | None = None
    for reply in replies:
        try:
            body = reply.json()
        except json.JSONDecodeError:
            continue
        if not isinstance(body, dict):
            continue
        ids = body.get("updated")
        if isinstance(ids, list):
            updated.extend(item for item in ids if isinstance(item, str))
        extra_skipped = body.get("skipped")
        if isinstance(extra_skipped, list):
            skipped.extend(extra_skipped)
        extra_failed = body.get("failed")
        if isinstance(extra_failed, list):
            failed.extend(extra_failed)
        if body.get("default_updated") and not default_updated:
            default_updated = True
            candidate = body.get("default_policy")
            if isinstance(candidate, dict):
                default_policy = candidate
    return JSONResponse(
        status_code=200,
        content={
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
            "default_updated": default_updated,
            "default_policy": default_policy,
        },
    )


async def _broadcast(request: Request, body: bytes) -> Response:
    """Send one cluster-wide change to every worker and keep a single reply."""
    app = request.app
    count = len(app.state.worker_bases)
    headers = _forward_headers(request)

    async def one(index: int) -> httpx.Response | None:
        await _ensure_worker(app, index)
        try:
            return await _client(request, index).request(
                request.method,
                _target_url(request, index),
                content=body,
                headers=headers,
            )
        except httpx.HTTPError:
            logger.warning(
                "Worker %s failed for %s %s",
                index,
                request.method,
                request.url.path,
                exc_info=True,
            )
            return None

    replies = list(await asyncio.gather(*(one(index) for index in range(count))))
    missing = [index for index, reply in enumerate(replies) if reply is None or reply.status_code >= 500]
    if missing:
        detail = "workers " + ", ".join(str(index) for index in missing) + " did not apply the update"
        return JSONResponse(status_code=503, content={"error": "worker_unavailable", "detail": detail})
    answered = [reply for reply in replies if reply is not None]
    rejected = next((reply for reply in answered if reply.status_code >= 400), None)
    if rejected is not None:
        return Response(
            content=rejected.content,
            status_code=rejected.status_code,
            headers=_response_headers(rejected),
        )
    if request.method == "PUT" and request.url.path == _POLICIES:
        return _merge_policy_updates(answered)
    first = answered[0]
    return Response(content=first.content, status_code=first.status_code, headers=_response_headers(first))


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


def worker_bases(count: int, base_port: int = DEFAULT_WORKER_BASE_PORT) -> list[str]:
    """Local HTTP addresses for ``count`` workers starting at ``base_port``."""
    return [f"http://127.0.0.1:{base_port + index}" for index in range(count)]


def _worker_base_port() -> int:
    raw = os.environ.get(ENV_WORKER_BASE_PORT, "").strip()
    if not raw:
        return DEFAULT_WORKER_BASE_PORT
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", ENV_WORKER_BASE_PORT, raw)
        return DEFAULT_WORKER_BASE_PORT


def router_app() -> FastAPI:
    """Build one router process. Pools and the create cursor stay private to it."""
    from jiuwenbox.models.sandbox import configured_worker_count

    return create_router_app(worker_bases(configured_worker_count(), _worker_base_port()))


async def _prewarm_worker(app: FastAPI, index: int) -> None:
    """Open the keepalive pool so the first create wave does not dial."""
    slots = forward_connection_limit()
    base = app.state.worker_bases[index].rstrip("/")
    client = _pool_client(app, index)

    async def one() -> None:
        try:
            await client.get(f"{base}/health")
        except httpx.HTTPError:
            return

    await asyncio.gather(*(one() for _ in range(slots)))
    logger.info("[router] worker %s keepalive pool warmed (%d)", index, slots)
