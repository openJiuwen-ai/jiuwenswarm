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
from threading import Condition, Lock, Thread
from typing import Any
from urllib.parse import urlsplit

import httpx

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.memory_config import (
    bundled_memory_enabled, external_memory_enabled, uses_personal_memory_service,
)
from jiuwenswarm.common.memory_portal_endpoint import PortalEndpoint, publish_portal_endpoint
from jiuwenswarm.common.paths import get_agent_root_dir
from jiuwenswarm.enterprise import is_enterprise

from jiuwenswarm.server.runtime.managed_memory_models import host_media_defaults

logger = logging.getLogger(__name__)
_HOST = "127.0.0.1"
_MAX_CONNECTIONS = 32
_READ_TIMEOUT = 5.0
_SHUTDOWN_TIMEOUT = 5.0
_REVOCATION_DB = "pending-revocations.sqlite3"
_WRITE_TICKET_HEADER = "X-Jiuwen-Memory-Write-Ticket"
_SCOPED_WRITE_PATHS = {"/v1/add", "/v1/batch_add", "/v1/edit_md_file", "/v1/delete_md_file"}
# MD-file writes carry scope inside "context"; other write endpoints use top-level scope.
_CONTEXT_SCOPED_WRITE_PATHS = {"/v1/edit_md_file", "/v1/delete_md_file"}


def _memory_root() -> Path:
    return get_agent_root_dir() / "memory" / "managed-http"


def _memory_identity(options: dict[str, Any]) -> tuple[str, str]:
    user = str(options.get("user_id") or "__default__")
    return str(options.get("identity_org") or "local"), "developer" if user == "__default__" else user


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
        scope_container = (
            payload.get("context") if target.path in _CONTEXT_SCOPED_WRITE_PATHS else payload
        )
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


def _sync_media_defaults(server, values, org, user):
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import _build_security_provider

    models = getattr(getattr(server, "video_library", None), "models", None)
    update = getattr(models, "update_host_defaults", None)
    if values and callable(update):
        update(values, _build_security_provider(org, user)())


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


def _media_settings(
    host_config: dict[str, Any], options: dict[str, Any], root: Path,
) -> tuple[dict[str, Any], Any]:
    from jiuwen_memory_entry.http_server.__main__ import HttpServer

    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        _initial_sdk_media_globals,
        get_jiuwen_memory_scope,
    )
    from jiuwenswarm.server.runtime.managed_memory_models import PortalModels

    source = options.get("sdk", {})
    globals_source = source.get("globals", {})
    org, user = _memory_identity(options)
    # Bind auto-discovered uploads to the listener's authenticated identity.
    jiuwen = {**options, "scope_id": org, "user_id": user, "space": ""}
    media_config = {**host_config, "memory": {"builtin": {"jiuwen": jiuwen}}}
    portal_models = None
    overrides = {}
    if hasattr(HttpServer, "configure_video_models") and globals_source.get("video_archive") is not False:
        portal_models = PortalModels(root, get_jiuwen_memory_scope(media_config))
        overrides = portal_models.media_globals()
        jiuwen["sdk"] = {**source, "globals": {**globals_source, **overrides}}
    media = {
        k: v for k, v in globals_source.items()
        if k.startswith(("video_", "asr_")) or k == "local_media_roots"
    }
    media.update(_initial_sdk_media_globals(media_config))
    if portal_models is not None:
        media.update(overrides)
        portal_models.prepare_archive(media)
    return media, portal_models


def _build_server(host_config: dict[str, Any], options: dict[str, Any], root: Path, key: str) -> Any:
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _merge_config_over_default

    try:
        media, portal_models = _media_settings(host_config, options, root)
        sdk = _merge_config_over_default({"globals": media})
        if portal_models is not None or media or "video_vision" in sdk["llm"]:
            return _build_configured_server(host_config, options, root, key, sdk, portal_models)
    except Exception as exc:
        from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _agent_default_config

        # Never log model configuration or exception text. Retry once without the optional
        # profile, bypassing adapter auto-discovery of deployment video roots as well.
        logger.warning("Retrying built-in memory without video (%s)", type(exc).__name__)
        sdk = _agent_default_config()
        sdk["globals"]["video_archive"] = False
    return _build_configured_server(host_config, options, root, key, sdk, None)


def _build_configured_server(
    host_config: dict[str, Any], options: dict[str, Any], root: Path, key: str,
    sdk: dict[str, Any], portal_models: Any,
) -> Any:
    from jiuwen_memory_entry.http_server.__main__ import HttpServer, load_config

    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        _inject_sdk_creds_and_root,
        _validate_sdk_extraction,
    )
    from jiuwenswarm.common.config import _merge_config_dict

    org, user = _memory_identity(options)
    source = options.get("sdk", {})
    globals_source = source.get("globals", {})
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
    deferred_video = portal_models is not None and portal_models.prepare_deferred_video(sdk)
    embedding_defaults = portal_models.apply(sdk) if portal_models is not None else None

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

    llm_instances = document_llm_instances(sdk)
    if portal_models is not None:
        # The media panel owns this client, including its key and hot updates.
        llm_instances = [name for name in llm_instances if name != "video_vision"]
    server = HttpServer.build_personal(
        config,
        llm_instances=llm_instances,
        authorize=authorize_configuration,
        security_runtime=security_runtime,
    )
    if portal_models is not None:
        try:
            if server.video_library is not None:
                server.configure_video_models(
                    portal_models.store, authorize_configuration, embedding_defaults=embedding_defaults,
                    **({"require_pair": True} if deferred_video else {}),
                )
        except BaseException:
            server.close()
            raise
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
        self._pending_model: tuple[_Listener, dict[str, Any], dict[str, Any]] | None = None
        self._model_worker: Thread | None = None
        self._pending_local_model: tuple[dict[str, Any], dict[str, Any]] | None = None
        self._local_model_worker: Thread | None = None
        self._listener: _Listener | None = None
        self._portal_endpoint: PortalEndpoint | None = None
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
        return listener.identity_org, "", listener.identity_user

    def schedule_default_model(self, host_config: dict[str, Any]) -> None:
        """Coalesce model updates for the active managed or Local memory service."""
        settings = _default_model_settings(host_config)
        media = host_media_defaults(host_config)
        if not settings and not media:
            return
        listener = self._listener
        if listener is not None:
            if listener.inherits_model or media:
                with self._model_queue_lock:
                    self._pending_model = (listener, settings, media)
                    if self._model_worker is None:
                        self._model_worker = Thread(target=self._drain_model_updates,
                                                    name="managed-memory-model", daemon=True)
                        try:
                            self._model_worker.start()
                        except Exception:
                            self._model_worker = None
                            self._pending_model = None
                            raise
            return
        if not self._local_memory_sync_enabled(host_config):
            return
        with self._model_queue_lock:
            self._pending_local_model = (settings, media)
            if self._local_model_worker is None:
                self._local_model_worker = Thread(
                    target=self._drain_local_model_updates,
                    name="local-memory-model", daemon=True,
                )
                try:
                    self._local_model_worker.start()
                except Exception:
                    self._local_model_worker = None
                    self._pending_local_model = None
                    raise

    @staticmethod
    def _local_memory_sync_enabled(host_config: dict[str, Any]) -> bool:
        """Never start the Local service solely for model sync when its plugin is off."""
        try:
            from jiuwenswarm.agents.harness.common.memory.plugin import memory_plugin_default_enabled

            if not memory_plugin_default_enabled():
                return False
            local = _bundled_local_access(host_config)
            return local is not None and local["configured"] and local["supported"]
        except (ImportError, KeyError, TypeError, ValueError):
            return False

    def _drain_local_model_updates(self) -> None:
        while True:
            with self._model_queue_lock:
                pending = self._pending_local_model
                self._pending_local_model = None
                if pending is None:
                    self._local_model_worker = None
                    return
            try:
                self._sync_local_model_settings(*pending)
            except Exception as exc:  # noqa: BLE001 - Keep credentials out of logs.
                logger.warning("Local memory model update failed (%s)", type(exc).__name__)

    def _sync_local_model_settings(self, settings: dict[str, Any], media: dict[str, Any]) -> None:
        host_config = get_config()
        from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
            get_jiuwen_builtin_config, local_memory_install_id,
        )
        from jiuwen_memory_entry.local.client import ServiceClient
        from jiuwen_memory_entry.local.discovery import live_discovery
        from jiuwen_memory_entry.local.install import select_install
        from .memory_local_service import local_memory_home

        if not self._local_memory_sync_enabled(host_config):
            return
        local = get_jiuwen_builtin_config(host_config)
        install_id = local_memory_install_id(local)
        if not install_id or Path(install_id).name != install_id or install_id in {".", ".."}:
            return
        home = local_memory_home(local)
        instance = live_discovery(home)
        if instance is None:
            return
        install = select_install(home, "jiuwenswarm", install_id=install_id)
        if install is None or install.state != "connected" or not install.connector_id:
            return
        token = (home.installs_dir / install_id / "token").read_text(encoding="utf-8").strip()
        client = ServiceClient(instance, token)
        if token and client.authenticates_installation(install.connector_id):
            if settings:
                client.update_model_defaults(settings)
            if media and callable(getattr(client, "update_media_defaults", None)):
                client.update_media_defaults(media)


    def _drain_model_updates(self) -> None:
        while True:
            with self._model_queue_lock:
                pending = self._pending_model
                self._pending_model = None
                if pending is None:
                    self._model_worker = None
                    return
            try:
                listener, settings, media = pending
                self._sync_model_settings(listener, settings)
                self._sync_listener_media(listener, media)
            except Exception as exc:  # noqa: BLE001 - Isolate Memory failures and log only the exception type.
                logger.warning("Memory default model update failed (%s)", type(exc).__name__)

    def _sync_listener_media(self, expected, values):
        if not values:
            return
        with self._model_lock:
            with self._lock:
                if expected is None or self._listener is not expected or not expected.thread.is_alive():
                    return
                expected.httpd.begin_management_call()
            try:
                _sync_media_defaults(expected.server, values, expected.identity_org, expected.identity_user)
            finally:
                expected.httpd.end_management_call()

    def sync_default_model(self, host_config: dict[str, Any]) -> None:
        """Update only the inherited base; Portal overrides keep their priority."""
        expected = self._listener
        self._sync_model_settings(expected, _default_model_settings(host_config))
        self._sync_listener_media(expected, host_media_defaults(host_config))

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
            root = _memory_root()
            root.mkdir(parents=True, exist_ok=True)
            if group:
                from jiuwenswarm.common.team_memory_binding import team_memory_key

                team = team_memory_key(org, "", user, group)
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
                self._replay_membership_changes(listener.server.api, root, org, user)
            except Exception as exc:
                if not group:
                    raise
                logger.warning("Memory restoration for group %s is queued for retry (%s)", group, type(exc).__name__)
            finally:
                listener.httpd.end_management_call()

    def _replay_membership_changes(self, api: Any, root: Path, org: str, user: str) -> None:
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
                (org, user),
            ).fetchall()
            for event_id, kind, subject, team, project in pending:
                apply_membership_change(api, org, user, kind, subject, team, project)
                db.execute("DELETE FROM pending WHERE id = ?", (event_id,))

    def start(self, host_config: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._closing is not None:
                if not self._closing.done():
                    raise ValueError("Built-in memory HTTP service is still shutting down")
                self._finish_close_locked()
            if self._listener is not None and not self._listener.thread.is_alive():
                self._stop_locked()
            if self._listener is None:
                try:
                    self._listener = self._start_listener(host_config, options)
                except Exception as exc:
                    # Some upstream startup errors include configuration values.
                    logger.warning("Managed memory HTTP startup failed (%s)", type(exc).__name__)
                    raise ValueError("Could not start the built-in memory HTTP service") from None
            return {"running": True, "base_url": self._listener.url, "api_key": self._listener.api_key}

    def _start_listener(self, host_config: dict[str, Any], options: dict[str, Any]) -> _Listener:
        root = _memory_root()
        root.mkdir(parents=True, exist_ok=True)
        key = token_urlsafe(32)
        org, user = _memory_identity(options)
        server = _build_server(host_config, options, root, key)
        httpd = None
        thread = None
        try:
            inherits = _inherits_default_model(options)
            published_defaults = _initial_model_defaults(
                server, _default_model_settings(host_config) if inherits else {}, org, user,
            )
            server.start()
            try:
                _sync_media_defaults(server, host_media_defaults(host_config), org, user)
            except Exception as exc:
                logger.warning("Memory media defaults unavailable (%s)", type(exc).__name__)
            self._replay_membership_changes(server.api, root, org, user)
            httpd = _MemoryHTTPServer((_HOST, 0), _listener_handler(server, org, user))
            thread = Thread(target=httpd.serve_forever, name="managed-memory-http", daemon=True)
            thread.start()
            self._portal_endpoint = _try_publish_portal_endpoint(httpd.server_port)
            return _Listener(server, httpd, thread, key, org, user, inherits,
                             published_defaults)
        except BaseException:
            if httpd is not None:
                if thread is not None and thread.is_alive():
                    httpd.shutdown()
                    thread.join()
                httpd.server_close()
            server.close()
            raise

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
                    listener.httpd.server_close()
                finally:
                    listener.httpd.disconnect_clients()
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
            finally:
                if shutdown_future.done() and shutdown_future.exception() is None:
                    self._closing = None

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
            return {"running": False}


managed_memory_http = ManagedMemoryHttp()


def bundled_memory_plugin_options(host: dict[str, Any]) -> dict[str, Any]:
    """Resolve the same connection and identity options used by the bundled plugin."""
    from jiuwenswarm.agents.harness.common.memory.plugin import resolve_memory_plugin_options

    return resolve_memory_plugin_options(host)


def bundled_memory_http_config(*, host: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    from jiuwenswarm.agents.harness.common.memory.plugin import memory_http_server_options

    if host is None:
        host = get_config()
    return host, memory_http_server_options(host)


async def open_bundled_memory_portal(host: dict[str, Any]) -> tuple[str, str]:
    """Issue a browser launch link using the plugin's live listener and personal scope."""
    if not supports_managed_memory_portal():
        raise ImportError("Installed JiuwenMemory does not provide the managed HTTP Portal")
    if not await asyncio.to_thread(bundled_memory_enabled):
        raise ValueError("The bundled memory plugin is disabled")
    if not managed_memory_http.status()["running"]:
        from .memory_service import bundled_memory_service

        await bundled_memory_service.prepare(host)
    options = await asyncio.to_thread(bundled_memory_plugin_options, host)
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


def _bundled_local_access(host: dict[str, Any]) -> dict[str, Any] | None:
    """Describe the Local configuration without starting the service."""
    if not uses_personal_memory_service():
        return None

    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        get_jiuwen_builtin_config, local_memory_install_id, supports_local_memory,
    )
    from jiuwenswarm.agents.harness.common.memory.plugin import (
        mutable_config,
        plugin_uses_local_memory,
    )

    settings = get_jiuwen_builtin_config(mutable_config(host))
    if not plugin_uses_local_memory(settings):
        return None
    return {
        "mode": "local",
        "configured": bool(local_memory_install_id(settings)),
        "supported": supports_local_memory(),
    }


def bundled_memory_uses_local(host: dict[str, Any]) -> bool:
    """Check the same connection settings that the bundled plugin resolves."""
    return _bundled_local_access(host) is not None


def bundled_memory_available(host: dict[str, Any]) -> bool:
    """Check whether to mount memory without starting the Local service."""
    if external_memory_enabled():
        from jiuwenswarm.agents.harness.common.memory.plugin import external_memory_options

        return external_memory_options(host) is not None
    local = _bundled_local_access(host)
    if local is not None:
        return local["configured"] and local["supported"]
    return uses_personal_memory_service() and managed_memory_http.status()["running"]


def start_bundled_memory_http(*, host: dict[str, Any] | None = None) -> None:
    """Start the personal HTTP listener using the service owner's configuration."""
    if uses_personal_memory_service():
        host, options = bundled_memory_http_config(host=host)
        if bundled_memory_uses_local(host):
            # Local startup requires the plugin's async service owner.
            return
        managed_memory_http.start(host, options)


async def warm_bundled_memory_http(*, host: dict[str, Any] | None = None) -> None:
    """Run one read-only query so the first user turn avoids cold index cost.

    The first ``/v1/search`` after the listener starts pays the backend's
    index/model warm-up (~500ms live). The warm pool already prepares the
    default Web session at startup; issue the same read before a user asks so
    that cost stays off the request path. Any failure is non-fatal: the real
    request still performs its own prefetch.
    """
    if not uses_personal_memory_service():
        return
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        build_jiuwen_memory_provider,
        memory_provider_identity,
    )
    from jiuwenswarm.agents.harness.common.memory.plugin import (
        memory_plugin_default_enabled,
        mutable_config,
    )

    if not await asyncio.to_thread(memory_plugin_default_enabled):
        return
    if host is None:
        host = await asyncio.to_thread(get_config)
    if bundled_memory_uses_local(host):
        return
    provider = None
    try:
        options = await asyncio.to_thread(bundled_memory_plugin_options, host)
        # Use the same live listener as the system plugin.
        config = mutable_config(host)
        builtin = config.setdefault("memory", {}).setdefault("builtin", {})
        builtin["provider"] = "jiuwen"
        builtin["jiuwen"] = mutable_config(options)
        provider = await asyncio.to_thread(build_jiuwen_memory_provider, config)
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
