"""Shared fixtures for jiuwenbox performance tests."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import sys
import time
import uuid

import httpx
import pytest
import pytest_asyncio

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def random_stdio_paths() -> dict[str, str]:
    """Absolute stdout/stderr paths directly under the server log directory.

    Each call uses a new file pair. The directory must be the server's
    ``JIUWENBOX_RUNTIME_LOG_DIR`` (default ``/opt/adx/logs/runtime``).
    """
    root = os.environ.get("JIUWENBOX_RUNTIME_LOG_DIR", "/opt/adx/logs/runtime").rstrip("/")
    token = uuid.uuid4().hex
    return {
        "stdout": f"{root}/perf-{token}.stdout",
        "stderr": f"{root}/perf-{token}.stderr",
    }


def process_create_body() -> dict:
    """Create body used by process-runtime performance tests.

    Appended onto the server default policy: run as user and group ``app``,
    and bind the two host build directories read-write. The host must already
    contain ``/app/build`` and ``/app/dist``. Each call also sets a fresh
    stdout/stderr pair so creation exercises redirected warm-pool checkout.
    """
    return {
        **random_stdio_paths(),
        "policy_mode": "append",
        "policy": {
            "process": {
                "run_as_user": "app",
                "run_as_group": "app",
            },
            "filesystem_policy": {
                "read_write": ["/app/docker", "/app/src"],
                "bind_mounts": [
                    {
                        "host_path": "/app/docker",
                        "sandbox_path": "/app/docker",
                        "mode": "rw",
                    },
                    {
                        "host_path": "/app/src",
                        "sandbox_path": "/app/src",
                        "mode": "rw",
                    },
                ],
            },
            "cgroup": {
                "memory_max": 536870912,
                "cpu_max": [100000, 100000],
            },
            "environment": {
                "CPU_COUNT": "1",
                "MEMORY_SIZE": "536870912",
            },
            "namespace": {
                "user": True,
            }
        },
    }


def _normalize_endpoint(endpoint: str) -> str:
    # http:// is used for local performance test server; use https:// for production
    return endpoint if "://" in endpoint else f"http://{endpoint}"


def _perf_client_kwargs(endpoint: str, timeout: httpx.Timeout, limits: httpx.Limits) -> dict:
    """TCP uses base_url. ``unix:///abs/path`` uses a Unix socket transport."""
    if endpoint.startswith("unix://"):
        uds_path = endpoint[len("unix://"):]
        if not uds_path.startswith("/"):
            raise ValueError(f"unix endpoint requires absolute path: {endpoint!r}")
        return {
            "transport": httpx.AsyncHTTPTransport(uds=uds_path, limits=limits, trust_env=False),
            "base_url": "http://jiuwenbox",
            "timeout": timeout,
        }
    return {
        "base_url": _normalize_endpoint(endpoint),
        "timeout": timeout,
        "limits": limits,
        "trust_env": False,
    }


def dedicated_perf_limits() -> httpx.Limits:
    """One connection. Another create cannot sit behind this response."""
    return httpx.Limits(max_connections=1, max_keepalive_connections=1)


def _perf_timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=10.0, read=180.0, write=180.0, pool=180.0)


def open_dedicated_perf_client(endpoint: str) -> "AsyncSandboxTrackingClient":
    """One already-owned connection. Callers prime it before measuring.

    A shared pool would send the next POST on a connection that is still
    waiting for the previous response. Cleanup stays with the caller so a
    finished create does not delete while other creates are still running.
    """
    external = httpx.AsyncClient(
        **_perf_client_kwargs(endpoint, _perf_timeout(), dedicated_perf_limits())
    )
    return AsyncSandboxTrackingClient(external)


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw_value = os.environ.get(name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r; using %s", name, raw_value, default)
        return default
    return max(minimum, value)


@pytest.fixture(scope="session")
def perf_sandbox_count() -> int:
    """Number of sandboxes to create for the performance workload."""
    return _env_int("JIUWENBOX_PERF_SANDBOX_COUNT", 1)


@pytest.fixture(scope="session")
def perf_concurrency() -> int:
    """Number of concurrent tasks to run inside each sandbox."""
    return _env_int("JIUWENBOX_PERF_CONCURRENCY", 4)


@pytest.fixture(scope="session")
def perf_loop() -> int:
    """Number of workload loops each concurrent task runs."""
    return _env_int("JIUWENBOX_PERF_LOOP", 8)


@pytest.fixture(scope="session")
def perf_exec_timeout_seconds() -> int:
    """Timeout for each in-sandbox office edit command."""
    return _env_int("JIUWENBOX_PERF_EXEC_TIMEOUT_SECONDS", 180)


TRANSIENT_HTTP_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ReadError,
    httpx.ReadTimeout,
    httpx.RemoteProtocolError,
    httpx.WriteError,
    httpx.WriteTimeout,
)


class AsyncSandboxTrackingClient:
    """Track sandboxes created during a performance test and clean them up."""

    def __init__(self, client: httpx.AsyncClient):
        self._client = client
        self._created_ids: list[str] = []

    def __getattr__(self, name: str):
        return getattr(self._client, name)

    async def _request(self, method: str, url, *args, **kwargs):
        retry_count = 3
        for attempt in range(retry_count + 1):
            try:
                return await self._client.request(method, url, *args, **kwargs)
            except TRANSIENT_HTTP_ERRORS:
                if attempt >= retry_count:
                    raise
                await asyncio.sleep(0.1 * (2 ** attempt))

        raise RuntimeError("unreachable retry state")

    async def post(self, url, *args, **kwargs):
        is_create_sandbox = str(url).rstrip("/") == "/api/v1/sandboxes"
        if is_create_sandbox:
            response = await self._client.post(url, *args, **kwargs)
        else:
            response = await self._request("POST", url, *args, **kwargs)
        if is_create_sandbox and response.status_code == 201:
            try:
                sandbox_id = response.json().get("id")
            except Exception as exc:
                logger.debug("Failed to parse sandbox create response: %s", exc)
                sandbox_id = None
            if sandbox_id:
                self._created_ids.append(sandbox_id)
        return response

    async def delete(self, url, *args, **kwargs):
        response = await self._request("DELETE", url, *args, **kwargs)
        sandbox_id = self._sandbox_id_from_delete_url(url)
        if sandbox_id and response.status_code in (200, 202, 204, 404):
            self._created_ids = [item for item in self._created_ids if item != sandbox_id]
        return response

    async def get(self, url, *args, **kwargs):
        return await self._request("GET", url, *args, **kwargs)

    async def cleanup_sandboxes(self) -> None:
        for sandbox_id in reversed(self._created_ids):
            try:
                await self._client.delete(f"/api/v1/sandboxes/{sandbox_id}")
            except Exception as exc:
                logger.warning("Failed to cleanup sandbox %s: %s", sandbox_id, exc)
        self._created_ids.clear()

    @staticmethod
    def _sandbox_id_from_delete_url(url) -> str | None:
        path = str(url).split("?", 1)[0].rstrip("/")
        prefix = "/api/v1/sandboxes/"
        if not path.startswith(prefix):
            return None
        suffix = path[len(prefix):]
        if "/" in suffix:
            return None
        return suffix or None


# One probe must finish even when the peer accepts and then never answers.
_HEALTH_PROBE_TIMEOUT_S = 8.0
# A listener that stays gone is a crashed server, not a server still booting.
# Missing socket and HTTP 503 keep the longer startup wait.
_REFUSED_TIMEOUT_S = 5.0
_READY_FAILURE: str | None = None


def _is_connection_refused(exc: BaseException) -> bool:
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ConnectionRefusedError):
            return True
        if getattr(current, "errno", None) == errno.ECONNREFUSED:
            return True
        current = current.__cause__ or current.__context__
    text = str(exc).lower()
    return "connection refused" in text or "errno 111" in text


async def _probe_health(endpoint: str) -> httpx.Response:
    timeout = httpx.Timeout(connect=2.0, read=5.0, write=5.0, pool=5.0)
    limits = httpx.Limits(max_connections=1, max_keepalive_connections=1)
    async with httpx.AsyncClient(**_perf_client_kwargs(endpoint, timeout, limits)) as client:
        return await client.get("/health")


def _note_not_ready(endpoint: str, detail: str, reported: str | None) -> str:
    if detail == reported:
        return reported or detail
    message = f"jiuwenbox at {endpoint} is not ready: {detail}"
    print(message, file=sys.stderr, flush=True)
    return detail


async def _wait_until_server_ready(
    endpoint: str,
    timeout_s: float = 150.0,
    *,
    refused_timeout_s: float = _REFUSED_TIMEOUT_S,
) -> None:
    """Block until the perf server accepts /health.

    The router creates the Unix socket only after its process is up, and
    /health stays 503 until the workers listen. Connecting before either
    point raises ``No such file or directory``, which keeps waiting.

    Connection refused means nothing is listening on a socket that already
    exists. That is a dead server, so the wait fails after a few seconds
    and prints the error instead of retrying in silence.
    """
    deadline = time.perf_counter() + timeout_s
    refused_since: float | None = None
    last_error = "not tried"
    reported: str | None = None
    while True:
        try:
            response = await asyncio.wait_for(
                _probe_health(endpoint),
                timeout=_HEALTH_PROBE_TIMEOUT_S,
            )
        except TimeoutError:
            last_error = f"health probe timed out after {_HEALTH_PROBE_TIMEOUT_S:.0f}s"
        except httpx.HTTPError as exc:
            last_error = str(exc)
            if _is_connection_refused(exc) and refused_since is None:
                refused_since = time.perf_counter()
        else:
            if response.status_code == 200:
                return
            last_error = f"HTTP {response.status_code}: {response.text}"
            refused_since = None
        reported = _note_not_ready(endpoint, last_error, reported)
        now = time.perf_counter()
        if refused_since is not None and now - refused_since >= refused_timeout_s:
            pytest.fail(
                f"jiuwenbox at {endpoint} is not accepting connections ({last_error})"
            )
        if now >= deadline:
            pytest.fail(f"jiuwenbox at {endpoint} did not become ready ({last_error})")
        await asyncio.sleep(0.2)


@pytest_asyncio.fixture(autouse=True)
async def _perf_server_ready(server_endpoint):
    global _READY_FAILURE
    if _READY_FAILURE is not None:
        pytest.exit(_READY_FAILURE, returncode=1)
    try:
        await _wait_until_server_ready(server_endpoint)
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        _READY_FAILURE = str(exc)
        pytest.exit(_READY_FAILURE, returncode=1)


@pytest_asyncio.fixture
async def perf_client(server_endpoint, perf_sandbox_count, perf_concurrency):
    timeout = httpx.Timeout(connect=10.0, read=180.0, write=180.0, pool=180.0)
    # One in-flight POST holds its connection until the response returns.
    # The pool must be able to open at least one socket per concurrent create.
    max_connections = max(perf_concurrency, perf_sandbox_count * perf_concurrency * 4, 16)
    limits = httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_connections,
    )
    async with httpx.AsyncClient(**_perf_client_kwargs(server_endpoint, timeout, limits)) as external:
        tracking = AsyncSandboxTrackingClient(external)
        try:
            yield tracking
        finally:
            await tracking.cleanup_sandboxes()
