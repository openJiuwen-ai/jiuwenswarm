"""The personal edition's local, authenticated Agent Memory HTTP listener."""

import asyncio
import logging
import os
import sqlite3
import time
from collections.abc import Iterable
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from socket import SHUT_RDWR, socket
from threading import Condition, Event, Lock, Thread
from traceback import extract_tb
from typing import Any
from urllib.parse import urlsplit

import httpx

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.memory_portal_endpoint import PortalEndpoint, publish_portal_endpoint
from jiuwenswarm.common.utils import get_agent_root_dir
from jiuwenswarm.enterprise import is_enterprise

logger = logging.getLogger(__name__)
_HOST = "127.0.0.1"
_MAX_CONNECTIONS = 32
_READ_TIMEOUT = 5.0
_SHUTDOWN_TIMEOUT = 5.0
_REVOCATION_DB = "pending-revocations.sqlite3"
_WRITE_TICKET_HEADER = "X-Jiuwen-Memory-Write-Ticket"
_SCOPED_WRITE_PATHS = {"/v1/add", "/v1/batch_add", "/v1/edit_md_file"}


def _memory_root() -> Path:
    return get_agent_root_dir() / "memory" / "managed-http"


def _memory_identity(options: dict[str, Any]) -> tuple[str, str]:
    user = str(options.get("user_id") or "__default__")
    return str(options.get("identity_org") or "local"), "developer" if user == "__default__" else user


def _collective_owner(org: str, user: str) -> tuple[str, str, str]:
    """Use the personal listener's unspaced scope for all collective operations."""
    return org, "", user


@dataclass(eq=False)
class _WriteTicket:
    scope: tuple[str, ...]
    path: str
    token: str = field(default_factory=lambda: token_urlsafe(24), repr=False)
    completed: Future[None] = field(default_factory=Future, repr=False)
    claimed: bool = False


class _ScopedWrites:
    """Coordinate admission across plugin instances and HTTP handler threads."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._active: dict[tuple[str, ...], _WriteTicket] = {}
        self._tickets: dict[str, _WriteTicket] = {}

    async def reserve(self, scope: tuple[str, ...], path: str) -> _WriteTicket:
        while True:
            with self._lock:
                active = self._active.get(scope)
                if active is None:
                    ticket = _WriteTicket(scope, path)
                    self._active[scope] = ticket
                    self._tickets[ticket.token] = ticket
                    return ticket
            await asyncio.shield(asyncio.wrap_future(active.completed))

    def claim(self, token: str, path: str) -> _WriteTicket | None:
        with self._lock:
            ticket = self._tickets.get(token)
            if ticket is None or ticket.claimed or path != ticket.path:
                return None
            ticket.claimed = True
            return ticket

    def finish(self, ticket: _WriteTicket, *, server: bool = False) -> None:
        with self._lock:
            if self._active.get(ticket.scope) is not ticket or (ticket.claimed and not server):
                return
            del self._active[ticket.scope]
            del self._tickets[ticket.token]
        ticket.completed.set_result(None)


class _ScopedWriteClient:
    def __init__(self, client: httpx.AsyncClient, writes: _ScopedWrites) -> None:
        self._client = client
        self._writes = writes

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def coordinates_with(self, writes: _ScopedWrites) -> bool:
        return self._writes is writes

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        base = self._client.base_url
        target = base.join(url)
        if (target.scheme, target.host, target.port) != (base.scheme, base.host, base.port):
            return await self._client.post(url, **kwargs)
        payload = kwargs.get("json")
        if target.path not in _SCOPED_WRITE_PATHS or not isinstance(payload, dict):
            return await self._client.post(url, **kwargs)
        scope_container = payload.get("context") if target.path == "/v1/edit_md_file" else payload
        scope = scope_container.get("scope") if isinstance(scope_container, dict) else None
        if not isinstance(scope, dict):
            return await self._client.post(url, **kwargs)
        identity = tuple(str(scope.get(field) or "") for field in ("org", "space", "user", "agent", "session"))
        ticket = await self._writes.reserve(identity, target.path)
        try:
            headers = httpx.Headers(kwargs.get("headers"))
            headers[_WRITE_TICKET_HEADER] = ticket.token
            kwargs["headers"] = headers
            return await self._client.post(url, **kwargs)
        finally:
            # If the listener claimed the request, only its handler can release the write.
            self._writes.finish(ticket)


class _MemoryHTTPServer(ThreadingHTTPServer):
    """Bound connection handling and track workers independently of server_close."""

    daemon_threads = True
    block_on_close = False

    def __init__(self, address: tuple[str, int], handler: Any) -> None:
        self.writes = _ScopedWrites()
        self._idle = Condition()
        self._connections: set[socket] = set()
        self._management_calls = 0
        super().__init__(address, handler)

    def process_request(self, request: socket, client_address: tuple[str, int]) -> None:
        with self._idle:
            admitted = len(self._connections) < _MAX_CONNECTIONS
            if admitted:
                self._connections.add(request)
        if not admitted:
            self.shutdown_request(request)
            return
        try:
            request.settimeout(_READ_TIMEOUT)
            super().process_request(request, client_address)
        except BaseException:
            self._connection_done(request)
            raise

    def process_request_thread(self, request: socket, client_address: tuple[str, int]) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_done(request)

    def _connection_done(self, request: socket) -> None:
        with self._idle:
            self._connections.remove(request)
            self._idle.notify_all()

    def disconnect_clients(self) -> None:
        with self._idle:
            for connection in self._connections:
                try:
                    connection.shutdown(SHUT_RDWR)
                except OSError:
                    pass

    def begin_management_call(self) -> None:
        with self._idle:
            self._management_calls += 1

    def end_management_call(self) -> None:
        with self._idle:
            self._management_calls -= 1
            self._idle.notify_all()

    def wait_for_operations(self) -> None:
        with self._idle:
            self._idle.wait_for(lambda: not self._connections and not self._management_calls)


def _memory_security(key: str, org: str, user: str) -> Any:
    from jiuwen_memory import api

    if not hasattr(api, "COLLECTIVE_CONTEXT_HEADER"):
        from jiuwen_memory_entry.http_server.dev_security import build_dev_security_runtime

        return build_dev_security_runtime(identities={key: {"actor": {"org": org, "user": user}, "role": "user"}})

    security = api.build_configured_security_runtime({
        "security": {"default": {"target": "standard", "params": {"authenticator": {
            "target": "trusted", "params": {"gateway_key": key, "key_store": {"target": "memory"}},
        }}}},
    })
    api.register_trusted_principal(security.authenticator, api.Scope(org=org, user=user))
    return security


def _listener_handler(server: Any, org: str, user: str) -> Any:
    handler = server.handler_cls()
    trusted = server.authenticator.mode() == "trusted"

    class LocalMemoryHandler(handler):
        def do_post(self) -> None:
            token = self.headers.get(_WRITE_TICKET_HEADER)
            if token is None:
                super().do_POST()
                return
            ticket = self.server.writes.claim(token, urlsplit(self.path).path)
            if ticket is None:
                self.send_error(409, "Memory write is no longer admitted")
                return
            try:
                super().do_POST()
            finally:
                self.server.writes.finish(ticket, server=True)

        def parse_request(self) -> bool:
            parsed = super().parse_request()
            if trusted and parsed and self.command == "POST":
                for name, value in (("X-Org-Id", org), ("X-Principal-Type", "user"), ("X-Principal-Id", user)):
                    del self.headers[name]
                    self.headers[name] = value
            return parsed

    # BaseHTTPRequestHandler dispatches POST to this exact attribute name.
    setattr(LocalMemoryHandler, "do_POST", LocalMemoryHandler.do_post)
    return LocalMemoryHandler


def supports_managed_memory_portal() -> bool:
    from jiuwen_memory_entry.http_server.__main__ import HttpServer

    return hasattr(HttpServer, "build_personal")


def _inherits_default_model(options: dict[str, Any]) -> bool:
    sdk = options.get("sdk", {})
    globals_config = sdk.get("globals", {})
    connection_keys = ("llm_model", "llm_base_url", "llm_api_key")
    explicit = sdk.get("llm") or any(globals_config.get(key) for key in connection_keys)
    environment_keys = ("JIUWEN_MEMORY_MODEL", "JIUWEN_MEMORY_BASE_URL", "JIUWEN_MEMORY_API_KEY")
    return not explicit and not any(os.getenv(key) for key in environment_keys)


def _default_model_settings(host_config: dict[str, Any]) -> dict[str, Any]:
    from jiuwenswarm.agents.harness.common.memory.external_memory_builder import (
        _jiuwenswarm_llm_creds,
    )

    model = _jiuwenswarm_llm_creds(host_config)
    if not all(model.get(key) for key in ("model", "base_url", "api_key")):
        return {}
    return {
        "llm.default.target": model["target"],
        "llm.default.params.llm_model": model["model"],
        "llm.default.params.llm_base_url": model["base_url"],
        "llm.default.params.llm_api_key": model["api_key"],
    }


def _publish_model_defaults(server: Any, settings: dict[str, Any], org: str, user: str) -> bool:
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        _build_security_provider,
    )

    configuration = getattr(server, "configuration", None)
    if configuration is None or not hasattr(configuration, "update_defaults"):
        logger.warning("Installed memory version does not support host model updates")
        return False
    result = configuration.update_defaults(settings, security=_build_security_provider(org, user)())
    return result["applied"]


def _build_server(host_config: dict[str, Any], options: dict[str, Any], root: Path, key: str) -> Any:
    from jiuwen_memory_entry.http_server.__main__ import HttpServer, load_config
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _agent_default_config

    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        _inject_sdk_creds_and_root,
        _validate_sdk_extraction,
    )
    from jiuwenswarm.common.config import _merge_config_dict

    sdk = _agent_default_config()
    source = options.get("sdk", {})
    globals_source = source.get("globals", {})
    if "embedder_dim" in globals_source:
        sdk["globals"]["embedder_dim"] = globals_source["embedder_dim"]
    sdk["globals"].update({
        k: v for k, v in globals_source.items() if k.startswith(("llm_", "embedder_"))
    })
    for name in ("llm", "embedder", "extractor"):
        if name in source:
            _merge_config_dict(sdk, {name: source[name]})
    inherited = _default_model_settings(host_config) if _inherits_default_model(options) else {}
    if inherited:
        sdk["globals"].update({key.rsplit(".", 1)[-1]: value for key, value in inherited.items()
                               if ".params." in key})
        sdk["llm"]["default"] = {"target": inherited["llm.default.target"]}
    _validate_sdk_extraction({"sdk": sdk})
    sdk["markdown_store"]["default"]["params"]["root"] = str(root)
    sdk["kv_store"]["default"] = {"target": "sqlite", "params": {"db_path": str(root / "content.sqlite3")}}
    sdk["audit"]["default"]["params"]["db_path"] = str(root / "audit.sqlite3")
    _inject_sdk_creds_and_root(sdk, host_config)

    org, user = _memory_identity(options)
    config = load_config([{"memory_api": sdk}])
    security_runtime = _memory_security(key, org, user)
    if not supports_managed_memory_portal():
        return HttpServer.build(config, security_runtime=security_runtime)

    from jiuwen_memory.api import Scope, document_llm_instances

    owner = Scope(org=org, user=user)

    def authorize_configuration(context: Any, operation: str) -> bool:
        if context.auth.actor != owner:
            return False
        server.api.check_configuration_access(owner, security=context, write=operation == "write")
        return True

    server = HttpServer.build_personal(
        config,
        llm_instances=document_llm_instances(sdk),
        authorize=authorize_configuration,
        security_runtime=security_runtime,
    )
    return server


def _initial_model_defaults(server: Any, settings: dict[str, Any], org: str, user: str) -> dict[str, Any]:
    if settings:
        try:
            if _publish_model_defaults(server, settings, org, user):
                return settings
        except Exception as exc:  # noqa: BLE001 - Keep optional publication isolated and credentials private.
            logger.warning("Memory initial model publication failed (%s)", type(exc).__name__)
    return {}


def _try_publish_portal_endpoint(port: int) -> PortalEndpoint | None:
    try:
        return publish_portal_endpoint(port)
    except OSError as exc:
        logger.warning("Memory Portal endpoint registration failed (%s)", type(exc).__name__)
        return None


@dataclass(frozen=True)
class _Listener:
    server: Any
    httpd: _MemoryHTTPServer
    thread: Thread
    api_key: str = field(repr=False)
    identity_org: str
    identity_user: str
    inherits_model: bool = False
    model_defaults: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def url(self) -> str:
        return f"http://{_HOST}:{self.httpd.server_port}"


class ManagedMemoryHttp:
    """Own the authenticated, process-local HTTP listener for the memory plugin."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._revocation_lock = Lock()
        self._model_lock = Lock()
        self._model_queue_lock = Lock()
        self._pending_model: tuple[_Listener, dict[str, Any]] | None = None
        self._model_worker: Thread | None = None
        self._listener: _Listener | None = None
        self._portal_endpoint: PortalEndpoint | None = None
        self._starting: Future[None] | None = None
        self._closing: Future[None] | None = None

    def status(self) -> dict[str, Any]:
        listener = self._listener
        if listener is None or not listener.thread.is_alive():
            return {"running": False}
        return {"running": True, "base_url": listener.url}

    def owns_url(self, url: str) -> bool:
        return self.status().get("base_url") == url

    def coordinate_writes(self, base_url: str, client: httpx.AsyncClient | _ScopedWriteClient) -> _ScopedWriteClient:
        listener = self._listener
        if listener is None or listener.url != base_url or not listener.thread.is_alive():
            raise RuntimeError("Built-in memory HTTP listener changed during provider initialization")
        if isinstance(client, _ScopedWriteClient):
            if not client.coordinates_with(listener.httpd.writes):
                raise RuntimeError("Built-in memory HTTP listener was replaced")
            return client
        return _ScopedWriteClient(client, listener.httpd.writes)

    def connection_options(self) -> dict[str, str]:
        listener = self._listener
        if listener is None or not listener.thread.is_alive():
            raise ValueError("Built-in memory HTTP service is not running")
        return {
            "base_url": listener.url,
            "api_key": listener.api_key,
            "identity_org": listener.identity_org,
            "identity_user": listener.identity_user,
        }

    def ensure_portal_endpoint(self, base_url: str, api_key: str) -> None:
        """Retry discovery for the expected live listener, serialized with stop."""
        with self._lock:
            listener = self._listener
            if listener is None or not listener.thread.is_alive():
                raise ValueError("Built-in memory HTTP service is not running")
            if listener.url != base_url or listener.api_key != api_key:
                raise ValueError("Built-in memory HTTP service has changed")
            if self._portal_endpoint is None:
                self._portal_endpoint = _try_publish_portal_endpoint(listener.httpd.server_port)
            if self._portal_endpoint is None:
                raise ValueError("Memory Portal endpoint is unavailable")

    def collective_owner(self) -> tuple[str, str, str] | None:
        """Resolve the personal listener's identity without exposing its token."""
        listener = self._listener
        if listener is None or not listener.thread.is_alive():
            return None
        return _collective_owner(listener.identity_org, listener.identity_user)

    def schedule_default_model(self, host_config: dict[str, Any]) -> None:
        """Coalesce pending updates without waiting for Memory during chat reload."""
        settings = _default_model_settings(host_config)
        listener = self._listener
        if not settings or listener is None or not listener.inherits_model:
            return
        with self._model_queue_lock:
            self._pending_model = (listener, settings)
            if self._model_worker is None:
                self._model_worker = Thread(target=self._drain_model_updates,
                                            name="managed-memory-model", daemon=True)
                try:
                    self._model_worker.start()
                except Exception:
                    self._model_worker = None
                    self._pending_model = None
                    raise

    def _drain_model_updates(self) -> None:
        while True:
            with self._model_queue_lock:
                pending = self._pending_model
                self._pending_model = None
                if pending is None:
                    self._model_worker = None
                    return
            try:
                self._sync_model_settings(*pending)
            except Exception as exc:  # noqa: BLE001 - Isolate Memory failures and log only the exception type.
                logger.warning("Memory default model update failed (%s)", type(exc).__name__)

    def sync_default_model(self, host_config: dict[str, Any]) -> None:
        """Update only the inherited base; Portal overrides keep their priority."""
        self._sync_model_settings(self._listener, _default_model_settings(host_config))

    def _sync_model_settings(self, expected: _Listener | None, settings: dict[str, Any]) -> None:
        if not settings or expected is None:
            return
        with self._model_lock:
            with self._lock:
                listener = self._listener
                if listener is not expected or not listener.thread.is_alive():
                    return
                if not listener.inherits_model or listener.model_defaults == settings:
                    return
                listener.httpd.begin_management_call()
            try:
                if _publish_model_defaults(
                    listener.server, settings, listener.identity_org, listener.identity_user,
                ):
                    listener.model_defaults.clear()
                    listener.model_defaults.update(settings)
            finally:
                listener.httpd.end_management_call()

    def call_collective_management(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Run host-only membership operations on the listener's own store."""
        if method not in {"init_collective_dimension", "add_collective_members", "remove_collective_members",
                          "list_collective_members"}:
            raise ValueError("Unsupported collective management operation")
        with self._lock:
            listener = self._listener
            if listener is None or not listener.thread.is_alive():
                raise ValueError("Built-in memory HTTP service is not running")
            listener.httpd.begin_management_call()
        try:
            return getattr(listener.server.api, method)(*args, **kwargs)
        finally:
            listener.httpd.end_management_call()

    def revoke_membership(self, kind: str, subject: str, *, team: str = "", project: str = "") -> None:
        self._record_membership_change(kind, (subject,), team=team, project=project)

    def restore_group_members(self, group: str, templates: Iterable[str]) -> None:
        """Rejoin the installed package's subjects when this owner has memory history."""
        if is_enterprise():
            return
        root = _memory_root()
        if not (root / _REVOCATION_DB).is_file() and not (root / "memory/.shadow/members.db").is_file():
            return
        from jiuwenswarm.common.team_memory_binding import expert_memory_subject

        agents = ("main_agent", *(expert_memory_subject(group, name) for name in templates))
        self._record_membership_change("group_rejoin", agents, group=group)

    def _record_membership_change(self, kind: str, subjects: Iterable[str], *,
                                  team: str = "", project: str = "", group: str = "") -> None:
        with self._lock:
            listener = self._listener
            if listener is None or not listener.thread.is_alive():
                listener = None
                _, options = bundled_memory_http_config()
                org, user = _memory_identity(options)
            else:
                org, user = listener.identity_org, listener.identity_user
            owner = _collective_owner(org, user)
            root = _memory_root()
            root.mkdir(parents=True, exist_ok=True)
            if group:
                from jiuwenswarm.common.team_memory_binding import team_memory_key

                team = team_memory_key(*owner, group)
            with closing(sqlite3.connect(root / _REVOCATION_DB, timeout=1)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "org TEXT, user TEXT, kind TEXT, subject TEXT, team TEXT, project TEXT)"
                )
                db.executemany(
                    "INSERT INTO pending (org, user, kind, subject, team, project) VALUES (?, ?, ?, ?, ?, ?)",
                    [(org, user, kind, subject, team, project) for subject in subjects],
                )
            if listener is not None:
                listener.httpd.begin_management_call()
        if listener is not None:
            try:
                self._replay_membership_changes(listener.server.api, root, owner)
            except Exception as exc:
                if not group:
                    raise
                logger.warning("Memory restoration for group %s is queued for retry (%s)", group, type(exc).__name__)
            finally:
                listener.httpd.end_management_call()

    def _replay_membership_changes(self, api: Any, root: Path, owner: tuple[str, str, str]) -> None:
        from jiuwenswarm.agents.harness.common.memory.team_memory_members import (
            apply_membership_change,
            supports_team_memory_membership,
        )

        path = root / _REVOCATION_DB
        if not path.is_file() or not supports_team_memory_membership():
            return
        with self._revocation_lock, closing(sqlite3.connect(path, timeout=1, isolation_level=None)) as db:
            pending = db.execute(
                "SELECT id, kind, subject, team, project FROM pending WHERE org = ? AND user = ? ORDER BY id",
                (owner[0], owner[2]),
            ).fetchall()
            for event_id, kind, subject, team, project in pending:
                apply_membership_change(api, owner, kind, subject, team, project)
                db.execute("DELETE FROM pending WHERE id = ?", (event_id,))

    def start(self, host_config: dict[str, Any], options: dict[str, Any], *,
              cancelled: Event | None = None) -> dict[str, Any]:
        with self._lock:
            if cancelled is not None and cancelled.is_set():
                return {"running": False}
            if self._closing is not None:
                if not self._closing.done():
                    raise ValueError("Built-in memory HTTP service is still shutting down")
                self._finish_close_locked()
            if self._listener is not None and not self._listener.thread.is_alive():
                self._stop_locked()
            if self._listener is not None:
                return self._startup_result(self._listener)
            if self._starting is not None:
                raise ValueError("Built-in memory HTTP service is still starting")
            startup: Future[None] = Future()
            self._starting = startup
        try:
            return self._complete_startup(host_config, options, startup, cancelled)
        except Exception as exc:
            frame = extract_tb(exc.__traceback__)[-1]
            logger.warning("Managed memory HTTP startup failed (%s at %s:%d in %s)",
                           type(exc).__name__, frame.filename, frame.lineno, frame.name)
            raise ValueError("Could not start the built-in memory HTTP service") from None
        finally:
            with self._lock:
                self._starting = None

    @staticmethod
    def _startup_result(listener: _Listener) -> dict[str, Any]:
        return {"running": True, "base_url": listener.url, "api_key": listener.api_key}

    def _complete_startup(self, host_config: dict[str, Any], options: dict[str, Any],
                          startup: Future[None], cancelled: Event | None) -> dict[str, Any]:
        root = _memory_root()
        root.mkdir(parents=True, exist_ok=True)
        key = token_urlsafe(32)
        org, user = _memory_identity(options)
        server = _build_server(host_config, options, root, key)
        httpd = None
        thread = None
        published = False
        try:
            inherits = _inherits_default_model(options)
            published_defaults = _initial_model_defaults(
                server, _default_model_settings(host_config) if inherits else {}, org, user,
            )
            server.start()
            with self._lock:
                if startup.cancelled() or (cancelled is not None and cancelled.is_set()):
                    return {"running": False}
                self._replay_membership_changes(server.api, root, _collective_owner(org, user))
                if cancelled is not None and cancelled.is_set():
                    return {"running": False}
                httpd = _MemoryHTTPServer((_HOST, 0), _listener_handler(server, org, user))
                thread = Thread(target=httpd.serve_forever, name="managed-memory-http", daemon=True)
                thread.start()
                self._portal_endpoint = _try_publish_portal_endpoint(httpd.server_port)
                self._listener = _Listener(server, httpd, thread, key, org, user, inherits,
                                           published_defaults)
                published = True
                return self._startup_result(self._listener)
        finally:
            if not published:
                try:
                    if httpd is not None:
                        if thread is not None and thread.is_alive():
                            httpd.shutdown()
                            thread.join()
                        httpd.server_close()
                finally:
                    server.close()

    def _stop_locked(self) -> None:
        listener = self._listener
        if listener is not None:
            if self._portal_endpoint is not None:
                try:
                    self._portal_endpoint.remove()
                except OSError as exc:
                    logger.warning("Memory Portal endpoint cleanup failed (%s)", type(exc).__name__)
            self._portal_endpoint = None
            shutdown_future: Future[None] = Future()
            Thread(target=self._close_listener, args=(listener, shutdown_future),
                   name="managed-memory-http-close", daemon=True).start()
            self._closing = shutdown_future
            self._listener = None
        self._finish_close_locked()

    @staticmethod
    def _close_listener(listener: _Listener, shutdown_future: Future[None]) -> None:
        try:
            try:
                if listener.thread.is_alive():
                    listener.httpd.shutdown()
                listener.thread.join()
            finally:
                try:
                    listener.httpd.disconnect_clients()
                finally:
                    try:
                        listener.httpd.server_close()
                    finally:
                        listener.httpd.wait_for_operations()
                        listener.server.close()
        except BaseException as exc:
            shutdown_future.set_exception(exc)
        else:
            shutdown_future.set_result(None)

    def _finish_close_locked(self) -> None:
        shutdown_future = self._closing
        if shutdown_future is not None:
            try:
                shutdown_future.result(timeout=_SHUTDOWN_TIMEOUT)
            except Exception as exc:
                if not shutdown_future.done():
                    raise
                logger.warning("Managed memory HTTP shutdown failed (%s)", type(exc).__name__)
            finally:
                if shutdown_future.done():
                    self._closing = None

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._starting is not None:
                self._starting.cancel()
            self._stop_locked()
            return {"running": False}


managed_memory_http = ManagedMemoryHttp()


def _bundled_memory_plugin_settings(host: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    from jiuwenswarm.agents.harness.common.memory.plugin import MEMORY_PLUGIN_ID
    from jiuwenswarm.server.runtime.extension_package_manager import (
        bundled_memory_plugin_dir,
        read_plugin_package_config,
    )

    package = read_plugin_package_config(bundled_memory_plugin_dir())
    plugins = host.get("plugins", {})
    overrides = plugins.get(MEMORY_PLUGIN_ID, {}) if isinstance(plugins, dict) else None
    if not isinstance(overrides, dict):
        raise ValueError("Plugin configuration must be a mapping")
    return package, overrides


def bundled_memory_http_config() -> tuple[dict[str, Any], dict[str, Any]]:
    from jiuwenswarm.agents.harness.common.memory.plugin import memory_http_server_options

    host = get_config()
    return host, memory_http_server_options(host, *_bundled_memory_plugin_settings(host))


async def open_bundled_memory_portal(host: dict[str, Any]) -> tuple[str, str]:
    """Issue a browser launch link using the plugin's live listener and personal scope."""
    from jiuwenswarm.agents.harness.common.memory.plugin import resolve_memory_plugin_options

    if not supports_managed_memory_portal():
        raise ImportError("Installed JiuwenMemory does not provide the managed HTTP Portal")

    options = resolve_memory_plugin_options(host, *_bundled_memory_plugin_settings(host))
    base_url = options["base_url"]
    await asyncio.to_thread(managed_memory_http.ensure_portal_endpoint, base_url, options["api_key"])
    agent = str(options.get("agent_id") or "main_agent")
    session = str(options.get("session_id") or "")
    async with httpx.AsyncClient(trust_env=False) as client:
        response = await client.post(
            f"{base_url}/portal/api/launch",
            headers={"Origin": base_url, "Authorization": f"Bearer {options['api_key']}"},
            json={"write_target": {"space": "", "agent": agent, "session": session}},
        )
        response.raise_for_status()
        url = response.json()["portal_url"]
    parsed = urlsplit(url)
    if (parsed.scheme, parsed.netloc) != ("http", urlsplit(base_url).netloc):
        raise ValueError("Invalid managed memory Portal origin")
    return agent, url


def start_bundled_memory_http(*, cancelled: Event | None = None) -> None:
    """Start the personal edition listener with host-side model configuration."""
    if not is_enterprise() and (cancelled is None or not cancelled.is_set()):
        managed_memory_http.start(*bundled_memory_http_config(), cancelled=cancelled)


async def warm_bundled_memory_http() -> None:
    """Run one read-only query so the first user turn avoids cold index cost.

    The first ``/v1/search`` after the listener starts pays the backend's
    index/model warm-up (~500ms live). The warm pool already prepares the
    default Web session at startup; issue the same read before a user asks so
    that cost stays off the request path. Any failure is non-fatal: the real
    request still performs its own prefetch.
    """
    if is_enterprise():
        return
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        build_jiuwen_memory_provider,
        memory_provider_identity,
    )
    from jiuwenswarm.agents.harness.common.memory.plugin import (
        memory_plugin_default_enabled,
        mutable_config,
        resolve_memory_plugin_options,
    )

    if not memory_plugin_default_enabled():
        return
    host = get_config()
    provider = None
    try:
        options = resolve_memory_plugin_options(host, *_bundled_memory_plugin_settings(host))
        # Mirror the plugin Rail: select the builtin jiuwen memory and point it at the live listener.
        config = mutable_config(host)
        builtin = config.setdefault("memory", {}).setdefault("builtin", {})
        builtin["provider"] = "jiuwen"
        builtin["jiuwen"] = mutable_config(options)
        provider = build_jiuwen_memory_provider(config)
    except Exception as exc:  # noqa: BLE001 - warm-up is best effort
        logger.debug("Managed memory warm-up skipped: %s", type(exc).__name__)
        return
    identity = memory_provider_identity(config)
    started = time.perf_counter()
    try:
        await provider.initialize(
            user_id=identity["user_id"],
            scope_id=identity["scope_id"],
            session_id=identity["session_id"],
        )
        await provider.prefetch(
            "*",
            user_id=identity["user_id"],
            scope_id=identity["scope_id"],
            agent_id=identity["agent_id"],
            session_id=identity["session_id"],
            project="default",
        )
        logger.info(
            "Managed memory warm-up finished: duration_ms=%.1f",
            (time.perf_counter() - started) * 1000,
        )
    except Exception as exc:  # noqa: BLE001 - a warm-up must never block startup
        logger.debug("Managed memory warm-up failed: %s", type(exc).__name__)
    finally:
        try:
            await provider.shutdown()
        except Exception:  # noqa: BLE001 - cleanup must stay best effort
            logger.debug("Managed memory warm-up shutdown failed", exc_info=True)


def public_memory_plugin_settings() -> dict[str, Any]:
    return {"mode": "http", "managed_http": managed_memory_http.status()}
