# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Process-owned loopback HTTP transport for the personal Work and Code memory Rails."""

import hashlib
import json
import logging
import os
from concurrent.futures import Future
from dataclasses import dataclass, field
from functools import cache
from http.server import ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from socket import SHUT_RDWR, socket
from threading import Condition, Lock, Thread
from typing import Any

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.utils import get_agent_root_dir
from jiuwenswarm.edition import is_enterprise

logger = logging.getLogger(__name__)
_HOST = "127.0.0.1"
_MAX_CONNECTIONS = 32
_READ_TIMEOUT = 5.0
_SHUTDOWN_TIMEOUT = 5.0
_SDK_LOG_ROOTS = {"agent_memory", "agent-memory", "jiuwen_memory", "jiuwen_memory_entry", "jiuwen_memory_adapter"}
_SDK_PROVIDER_LOGGER = "jiuwenswarm.agents.harness.common.memory.external.agent_memory_provider"


def _memory_root(org: str, user: str) -> Path:
    base = get_agent_root_dir() / "memory"
    if (org, user) == ("local", "developer"):
        return base / "managed-http"
    # The document store shares physical Markdown names across SDK scopes.
    # Keep other owners outside the default owner's recursive watch tree.
    owner = hashlib.sha256(json.dumps([org, user]).encode()).hexdigest()
    return base / "managed-http-owners" / owner


def _memory_identity(options: dict[str, Any]) -> tuple[str, str]:
    return str(options.get("identity_org") or "local"), str(options.get("identity_user") or "developer")


class _MemoryHTTPServer(ThreadingHTTPServer):
    """Bound connection handling and track workers independently of server_close."""

    daemon_threads = True

    def __init__(self, address: tuple[str, int], handler: Any) -> None:
        self._idle = Condition()
        self._connections: set[socket] = set()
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

    def wait_for_operations(self) -> None:
        with self._idle:
            self._idle.wait_for(lambda: not self._connections)


def _memory_security(key: str, org: str, user: str) -> Any:
    from jiuwen_memory import api

    security = api.build_configured_security_runtime({
        "security": {"default": {"target": "standard", "params": {"authenticator": {
            "target": "trusted", "params": {"gateway_key": key, "key_store": {"target": "memory"}},
        }}}},
    })
    api.register_trusted_principal(security.authenticator, api.Scope(org=org, user=user))
    return security


def _listener_handler(server: Any, org: str, user: str) -> Any:
    handler = server.handler_cls()

    class LocalMemoryHandler(handler):
        def parse_request(self) -> bool:
            parsed = super().parse_request()
            if parsed and self.command == "POST":
                # The SDK also accepts X-API-Key; this local transport uses Bearer.
                del self.headers["X-API-Key"]
                for name, value in (("X-Org-Id", org), ("X-Principal-Type", "user"), ("X-Principal-Id", user)):
                    del self.headers[name]
                    self.headers[name] = value
            return parsed

    return LocalMemoryHandler


def _apply_model_endpoint(
    settings: dict[str, Any], host: dict[str, Any], overrides: dict[str, Any], namespace: str, sdk_url_env: str,
) -> None:
    """Select a configured endpoint and inherit only its own credentials."""
    url_key = f"{namespace}_base_url"
    key_key = f"{namespace}_api_key"
    model_key = f"{namespace}_model"
    host_url = str(host.get("base_url") or "").rstrip("/")
    # The SDK also ships public fallback URLs. Only an explicitly configured
    # URL can receive personal memory text.
    sdk_url = os.getenv(sdk_url_env, "").rstrip("/")
    url = str(overrides.get(url_key) or host_url or sdk_url).rstrip("/")
    if url and url == host_url:
        key, model = host.get("api_key"), host.get("model")
    elif url and url == sdk_url:
        key, model = settings.get(key_key), settings.get(model_key)
    else:
        key, model = "", ""
    settings[url_key] = url
    settings[key_key] = overrides.get(key_key) or key or ""
    settings[model_key] = overrides.get(model_key) or model or ""


def _bind_instance_endpoints(sdk: dict[str, Any], namespace: str) -> None:
    settings = sdk["globals"]
    url_key = f"{namespace}_base_url"
    for instance in sdk[namespace].values():
        target = instance.get("target") if isinstance(instance, dict) else instance
        params = instance.get("params", {}) if isinstance(instance, dict) else {}
        url = str(params.get(url_key, settings[url_key]) or "").rstrip("/")
        if target in {"openai", "dashscope"} and not url:
            raise ValueError(f"Configure the {namespace} model endpoint before enabling Agent Memory")
        if url != settings[url_key]:
            # A component-specific URL cannot use a key inherited from globals.
            params.setdefault(f"{namespace}_api_key", "")


def _sdk_config(host: dict[str, Any], options: dict[str, Any], root: Path) -> dict[str, Any]:
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import (
        _agent_default_config,
    )

    from jiuwenswarm.agents.harness.common.memory.config import get_embed_config
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        _jiuwenswarm_llm_creds,
        _strip_embeddings_suffix,
        _validate_sdk_extraction,
    )
    from jiuwenswarm.common.config import _merge_config_dict

    sdk = _agent_default_config()
    source = options.get("sdk", {})
    globals_source = source.get("globals", {})
    settings = sdk["globals"]
    embed = dict(get_embed_config() or {})
    embed["base_url"] = _strip_embeddings_suffix(embed.get("base_url") or "")
    # Preserve timeout, dimension and TLS overrides. Resolve transport credentials
    # separately as the endpoint and its key must always travel together.
    for key, value in globals_source.items():
        if key.startswith(("llm_", "embedder_")) and key not in {
            "llm_base_url", "llm_api_key", "llm_model", "embedder_base_url", "embedder_api_key", "embedder_model",
        }:
            settings[key] = value
    _apply_model_endpoint(settings, _jiuwenswarm_llm_creds(host), globals_source, "llm", "JIUWEN_MEMORY_BASE_URL")
    _apply_model_endpoint(settings, embed, globals_source, "embedder", "EMBED_API_BASE")
    for name in ("llm", "embedder", "extractor"):
        if name in source:
            _merge_config_dict(sdk, {name: source[name]})
    _bind_instance_endpoints(sdk, "llm")
    _bind_instance_endpoints(sdk, "embedder")
    _validate_sdk_extraction({"sdk": sdk})
    sdk["markdown_store"]["default"]["params"]["root"] = str(root)
    sdk["kv_store"]["default"] = {"target": "sqlite", "params": {"db_path": str(root / "content.sqlite3")}}
    sdk["audit"]["default"]["params"]["db_path"] = str(root / "audit.sqlite3")
    return sdk


@cache
def _sdk_privacy_filter() -> logging.Filter:
    from jiuwen_memory.common.log import install_privacy_filter

    # The public SDK installer always attaches its singleton. Match that exact
    # object; host-owned filters of the same class can have different policies.
    probe = logging.NullHandler()
    install_privacy_filter(probe)
    return probe.filters[0]


def _filter_memory_handler_record(record: logging.LogRecord) -> bool:
    root = record.name.partition(".")[0]
    if root not in _SDK_LOG_ROOTS and record.name != _SDK_PROVIDER_LOGGER:
        return True

    # Python logging accepts exc_info=False. SDK 0.2.1 expects a tuple or None.
    if record.exc_info is False:
        record.exc_info = None
    if record.exc_info is None and record.exc_text:
        # A host formatter/factory may already have rendered the raw traceback.
        record.exc_text = "*"
    return _sdk_privacy_filter().filter(record)


def _install_memory_log_filter(target: logging.Logger | logging.Handler) -> None:
    from jiuwen_memory.common.log import install_privacy_filter

    if isinstance(target, logging.Logger):
        install_privacy_filter(target)
        return
    native = _sdk_privacy_filter()
    target.acquire()
    try:
        if any(item is native for item in target.filters):
            # The SDK may already have configured this sink. Replace its filter
            # in place, preserving the order and identity of the user's filters.
            target.filters[:] = [
                _filter_memory_handler_record if item is native else item
                for item in target.filters if item is not _filter_memory_handler_record
            ]
        else:
            target.addFilter(_filter_memory_handler_record)
    finally:
        target.release()


def _build_server(sdk: dict[str, Any], org: str, user: str, key: str) -> Any:
    from jiuwen_memory.common.log import base as sdk_logging
    from jiuwen_memory_entry.http_server.__main__ import HttpServer, load_config

    # SDK 0.2.1 setup_logging installs its filter on every agent_memory handler,
    # including sinks shared with the host. Replace only the SDK's local installer
    # before assembly; concurrent builds install the same idempotent callback.
    sdk_logging.install_privacy_filter = _install_memory_log_filter
    for handler in logging.getLogger("agent_memory").handlers:
        _install_memory_log_filter(handler)
    config = load_config([{"memory_api": sdk}])
    return HttpServer.build(config, security_runtime=_memory_security(key, org, user))


@dataclass(frozen=True)
class _Listener:
    server: Any
    httpd: _MemoryHTTPServer
    thread: Thread
    api_key: str = field(repr=False)
    identity_org: str
    identity_user: str
    config_digest: bytes = field(repr=False)

    @property
    def url(self) -> str:
        return f"http://{_HOST}:{self.httpd.server_port}"


class ManagedMemoryHttp:
    """Own the authenticated, process-local HTTP listener for the memory plugin."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._accept_starts = True
        self._listener: _Listener | None = None
        self._retiring: _Listener | None = None
        self._closing: Future[bool] | None = None

    def status(self) -> dict[str, Any]:
        listener = self._listener
        if listener is None or not listener.thread.is_alive():
            return {"running": False}
        return {"running": True, "base_url": listener.url}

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

    def resume(self) -> None:
        """Permit new mounts at the beginning of a new AgentServer lifetime."""
        with self._lock:
            self._accept_starts = True

    def shutdown(self) -> None:
        """Fence off late startup workers before draining the current listener."""
        with self._lock:
            self._accept_starts = False
            self._stop_locked()

    def start(self, host_config: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if not self._accept_starts:
                raise ValueError("AgentServer is shutting down")
            if self._retiring is not None:
                if self._closing is not None and not self._closing.done():
                    raise ValueError("Built-in memory HTTP service is still shutting down")
                self._stop_locked()
            org, user = _memory_identity(options)
            root = _memory_root(org, user)
            try:
                sdk = _sdk_config(host_config, options, root)
                payload = json.dumps((org, user, sdk), sort_keys=True).encode()
                digest = hashlib.sha256(payload).digest()
                active = self._listener
                if active is not None and (active.config_digest != digest or not active.thread.is_alive()):
                    self._stop_locked()
                if self._listener is None:
                    self._listener = self._start_listener(sdk, root, org, user, digest)
            except Exception as exc:  # noqa: BLE001 - sanitize third-party diagnostics
                # SDK errors can contain credentials or the full model configuration.
                logger.warning("Managed memory HTTP startup failed (%s)", type(exc).__name__)
                raise ValueError("Could not start the built-in memory HTTP service") from None
            return {"running": True, **self.connection_options()}

    @staticmethod
    def _start_listener(sdk: dict[str, Any], root: Path, org: str, user: str, digest: bytes) -> _Listener:
        root.mkdir(parents=True, exist_ok=True)
        key = token_urlsafe(32)
        server = _build_server(sdk, org, user, key)
        httpd = None
        try:
            server.start()
            httpd = _MemoryHTTPServer((_HOST, 0), _listener_handler(server, org, user))
            thread = Thread(target=httpd.serve_forever, name="managed-memory-http", daemon=True)
            thread.start()
            return _Listener(server, httpd, thread, key, org, user, digest)
        except BaseException:
            if httpd is not None:
                httpd.server_close()
            server.close()
            raise

    def _stop_locked(self) -> None:
        if self._listener is not None:
            self._retiring, self._listener = self._listener, None
        if self._retiring is None:
            return
        if self._closing is None:
            result: Future[bool] = Future()
            Thread(target=self._close_listener, args=(self._retiring, result),
                   name="managed-memory-http-close", daemon=True).start()
            self._closing = result
        # A timeout leaves this worker in charge. A failed attempt leaves its
        # listener available for cleanup by the next stop/start, never for use.
        closed = self._closing.result(timeout=_SHUTDOWN_TIMEOUT)
        self._closing = None
        if not closed:
            raise ValueError("Could not close the built-in memory HTTP service")
        self._retiring = None

    @staticmethod
    def _close_listener(listener: _Listener, result: Future[bool]) -> None:
        try:
            if listener.thread.is_alive():
                listener.httpd.shutdown()
            listener.thread.join()
            listener.httpd.server_close()
            listener.httpd.disconnect_clients()
            listener.httpd.wait_for_operations()
            listener.server.close()
        except BaseException as exc:  # noqa: BLE001 - publish worker failure without third-party error details
            logger.warning("Managed memory HTTP shutdown failed (%s)", type(exc).__name__)
            result.set_result(False)
        else:
            result.set_result(True)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
            return {"running": False}


managed_memory_http = ManagedMemoryHttp()


def _bundled_memory_plugin_settings(host: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    import yaml

    from jiuwenswarm.agents.harness.common.memory.plugin import (
        MEMORY_PLUGIN_ID,
        bundled_memory_plugin_dir,
    )

    package_dir = bundled_memory_plugin_dir()
    config_file = package_dir / "config.yaml" if package_dir else None
    if config_file is not None and config_file.is_file():
        loaded = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        package = loaded if isinstance(loaded, dict) else {}
    else:
        package = {}
    plugins = host.get("plugins", {})
    overrides = plugins.get(MEMORY_PLUGIN_ID, {}) if isinstance(plugins, dict) else None
    if not isinstance(overrides, dict):
        raise TypeError("Plugin configuration must be a mapping")
    return package, overrides


def start_bundled_memory_http(host: dict[str, Any] | None = None) -> dict[str, str] | None:
    """Start on the first eligible mount and return that generation's connection."""
    from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
        is_builtin_memory_allowed,
    )
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        is_jiuwen_builtin_memory,
    )
    from jiuwenswarm.agents.harness.common.memory.plugin import (
        memory_http_server_options,
    )

    if is_enterprise():
        return None
    config = host if host is not None else get_config()
    if not is_jiuwen_builtin_memory(config) or not is_builtin_memory_allowed(config):
        return None
    if config.get("memory", {}).get("plugin", {}).get("default_enabled", True) is not True:
        return None
    options = memory_http_server_options(config, *_bundled_memory_plugin_settings(config))
    connection = managed_memory_http.start(config, options)
    return {name: connection[name] for name in ("base_url", "api_key", "identity_org", "identity_user")}
