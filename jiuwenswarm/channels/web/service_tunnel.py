# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web-side tunnels for a published entry's declared native services.

The web server keeps the credentials of every registered connection in memory and writes them on
outbound WebSocket handshakes, WebSocket method parameters and forwarded HTTP requests as the
published manifest declares. The browser holds the connection identifier only.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from http import HTTPStatus
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import parse_qsl, parse_qs, unquote, urlencode, urlparse
from uuid import uuid4

from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.http11 import Request
from websockets.server import ServerProtocol
from websockets.sync.client import connect
from websockets.sync.server import ServerConnection
from websockets.typing import Data
from yarl import URL

from jiuwenswarm.common.model_catalog import display_models
from jiuwenswarm.extensions_v2.management.webui_package_manager import published_native_service

SERVICE_TUNNEL_PATH = "/ws/webui-service"
# The connection API lives under the tunnel's path: whatever routes the socket routes it as well.
SERVICE_CONNECTIONS_PATH = "/ws/webui-service/connections"
# An extension's own request names its service, host and credentials in one body.
SERVICE_REQUESTS_PATH = "/ws/webui-service/requests"
_HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
# Marks a refusal written by this server; an upstream response never carries it.
SERVICE_ERROR_HEADER = "X-WebUI-Service-Error"
SERVICE_ERROR_SOURCE_HEADER = "X-WebUI-Service-Error-Source"
SERVICE_MAPPED_CODE_HEADER = "X-WebUI-Service-Mapped-Code"
SERVICE_AUTH_REVISION_HEADER = "X-WebUI-Service-Auth-Revision"
# The library's debug traces include authentication headers and complete upstream frames.
_wire_logger = logging.Logger(__name__)
_wire_logger.addHandler(logging.NullHandler())
_MODEL_REQUEST_PREFIX = "webui-catalog-"
_MAX_FRAME_BYTES = 16 * 1024 * 1024
_MAX_OPEN_BYTES = 4096
_MAX_REQUEST_BYTES = 64 * 1024
_MAX_BODY_BYTES = 16 * 1024 * 1024
_HTTP_TIMEOUT_SECONDS = 300
_CHUNK_BYTES = 256 * 1024
_CONNECTION_IDLE_SECONDS = 30 * 60
_CONNECTIONS_PER_SESSION = 32
_CONNECTIONS_TOTAL = 1024
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_CONNECTION_ID = re.compile(r"[A-Za-z0-9_-]{43}")
# Browser headers that describe the requested representation; nothing else travels to a service.
_FORWARDED_REQUEST_HEADERS = frozenset({
    "accept", "content-type", "range", "if-range", "if-none-match", "if-modified-since", "cache-control", "pragma",
})
_HOP_BY_HOP_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
    "upgrade",
})
_UNFORWARDED_RESPONSE_HEADERS = _HOP_BY_HOP_HEADERS | {
    "set-cookie", "content-security-policy", SERVICE_ERROR_HEADER.lower(), SERVICE_ERROR_SOURCE_HEADER.lower(),
    SERVICE_MAPPED_CODE_HEADER.lower(), SERVICE_AUTH_REVISION_HEADER.lower(),
}
# The library writes its own handshake; the browser's handshake fields stay on the browser leg.
_UNFORWARDED_HANDSHAKE_HEADERS = _HOP_BY_HOP_HEADERS | {
    "host", "content-length", "sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions",
    "sec-websocket-protocol",
}


class ServiceRequestDenied(ValueError):
    """A service connection request is invalid, unknown or over the limit."""

    status = HTTPStatus.FORBIDDEN
    code = "NATIVE_SERVICE_DENIED"
    source = "host.request"


class NativeServiceDenied(ServiceRequestDenied):
    """The open frame or service authorization is invalid."""


class ConnectionDenied(NativeServiceDenied):
    """The registration cannot be used for this browser session or published entry."""

    source = "host.connection"


class NativeServiceUnknown(ConnectionDenied):
    status = HTTPStatus.NOT_FOUND
    code = "NATIVE_SERVICE_CONNECTION_UNKNOWN"


class NativeServiceLimit(ServiceRequestDenied):
    status = HTTPStatus.TOO_MANY_REQUESTS
    code = "NATIVE_SERVICE_LIMIT"


def _hostname(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 253:
        raise NativeServiceDenied
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        try:
            # The codec raises on empty labels and on characters IDNA prohibits.
            host = value.encode("idna").decode("ascii").lower().rstrip(".")
        except UnicodeError as exc:
            raise NativeServiceDenied from exc
        if not all(_HOST_LABEL.fullmatch(part) for part in host.split(".")):
            raise NativeServiceDenied
        return host
    if getattr(address, "scope_id", None):
        raise NativeServiceDenied
    return str(address)


def _auth(value: object, keys: set[str], header_keys: set[str]) -> dict[str, str]:
    """Read the credentials an extension hands over: keys the bindings name, printable, headers latin-1.

    A subset is valid: a request whose bindings need an absent key is denied when it is made,
    so a login may hand over less than the service uses afterwards.
    """
    if not isinstance(value, dict) or not set(value) <= keys:
        raise NativeServiceDenied
    for name, secret in value.items():
        if not isinstance(secret, str) or not secret or len(secret) > 8192 or any(
                ord(char) < 32 or ord(char) == 127 for char in secret):
            raise NativeServiceDenied
        if name in header_keys:
            try:
                secret.encode("latin-1")
            except UnicodeEncodeError as exc:
                raise NativeServiceDenied from exc
    return dict(value)


def _binding_keys(policy: dict) -> tuple[set[str], set[str]]:
    """The credential keys a service's bindings name, and those written as HTTP headers."""
    bindings = policy.get("requestBindings", ())
    return {item["auth"] for item in bindings}, {item["auth"] for item in bindings if item["in"] == "header"}


def _bound(connection: ServiceConnection, binding: dict) -> str:
    """The current value of a credential a request needs; an absent one denies the request."""
    value = connection.auth.get(binding["auth"])
    if value is None:
        raise NativeServiceDenied
    return value


def web_session(handler) -> str:
    """The browser's login session, read with the gateway's precedence: header, cookie, query.

    An empty string is a browser without a login identity, not an error; its connections are
    reachable from requests without one as well.
    """
    session = handler.headers.get("X-Auth-Session", "").strip()
    if session:
        return session
    for part in "; ".join(handler.headers.get_all("Cookie") or []).split(";"):
        name, _, value = part.strip().partition("=")
        if name == "jiuwenswarm_auth" and value.strip():
            return value.strip()
    values = parse_qs(urlparse(handler.path).query).get("auth_session", [])
    return values[0].strip() if values else ""


def _json_body(handler, limit: int = _MAX_REQUEST_BYTES) -> object:
    length = int(handler.headers.get("Content-Length", "0") or "0")
    if not 0 < length <= limit:
        raise NativeServiceDenied
    try:
        return json.loads(handler.rfile.read(length))
    except ValueError as exc:
        raise NativeServiceDenied from exc


@dataclass(frozen=True, slots=True)
class ServiceOwner:
    package_id: str
    version: str
    activation: str
    service_id: str

    @classmethod
    def from_request(cls, body: object, *fields: str) -> ServiceOwner:
        """Read the owner a service request names; only the service fields it names may accompany it."""
        owner = ("packageId", "version", "activation", "serviceId")
        if not isinstance(body, dict) or not set(body) <= {*owner, *fields}:
            raise NativeServiceDenied
        values = [body.get(key) for key in owner]
        if any(not isinstance(value, str) or not value or len(value) > 256 for value in values):
            raise NativeServiceDenied
        if any(not isinstance(body.get(key, ""), str) or len(body.get(key, "")) > 512
               for key in ("host", "accountId") if key in fields):
            raise NativeServiceDenied
        return cls(*values)


@dataclass(frozen=True, slots=True)
class ServiceConnection:
    connection_id: str
    web_session: str
    owner: ServiceOwner
    host: str
    account_id: str
    policy: dict
    auth: dict[str, str]
    auth_revision: int = 0
    workspace_connection_id: str | None = None

    def bindings(self, phase: str, position: str) -> list[dict]:
        return [item for item in self.policy.get("requestBindings", ())
                if item["phase"] == phase and item["in"] == position]

    def upstream_failure(self, source: str, code: int | str | None) -> dict:
        frame = {"type": "webui.service.failed", "origin": "upstream", "source": source}
        if code is not None:
            frame["rawCode"] = code
            for rule in self.policy.get("errorMappings", ()):
                if rule["source"] == source and rule["code"] == code:
                    frame["mappedCode"] = rule["to"]
                    if rule["to"] == "authRejected":
                        frame["authRevision"] = self.auth_revision
                    break
        return frame


@dataclass(slots=True)
class _Registration:
    connection: ServiceConnection
    last_used: float
    attached: int = 0


class ServiceRegistry:
    """Connections by identifier; credentials stay in this process until the connection ends."""

    def __init__(self) -> None:
        self.connections: dict[str, _Registration] = {}
        self.lock = Lock()

    def register(self, publication: Path, session: str, body: object) -> ServiceConnection:
        """Register a workspace connection; it serves the account the entry signed in."""
        owner = ServiceOwner.from_request(body, "host", "accountId", "auth", "workspaceConnectionId")
        policy = published_native_service(publication, owner.package_id, owner.version, owner.activation,
                                          owner.service_id)
        local = bool(policy) and policy.get("transport") == "local"
        # The host gateway is reached on the server's own target and names neither; a remote service
        # names both its host and the account it serves.
        present = {"host", "accountId"} & body.keys()
        if not policy or present != (set() if local else {"host", "accountId"}):
            raise NativeServiceDenied
        workspace_connection_id = body.get("workspaceConnectionId")
        if "workspaceConnectionId" in body:
            if local or policy.get("transport") not in ("ws", "wss"):
                raise NativeServiceDenied
            workspace = self.find(publication, session, workspace_connection_id)
            if workspace.policy.get("transport") != "local" or workspace.owner != replace(owner, service_id="local"):
                raise NativeServiceDenied
        keys, header_keys = _binding_keys(policy)
        auth = _auth(body.get("auth"), keys, header_keys)
        host = "" if local else _hostname(body["host"])
        with self.lock:
            self._expire()
            owned = sum(1 for item in self.connections.values() if item.connection.web_session == session)
            if owned >= _CONNECTIONS_PER_SESSION or len(self.connections) >= _CONNECTIONS_TOTAL:
                raise NativeServiceLimit
            connection_id = secrets.token_urlsafe(32)
            connection = ServiceConnection(
                connection_id=connection_id, web_session=session, owner=owner, host=host,
                account_id=body.get("accountId", ""), policy=policy, auth=auth,
                workspace_connection_id=workspace_connection_id,
            )
            self.connections[connection_id] = _Registration(connection, time.monotonic())
            return connection

    def _expire(self) -> None:
        """Drop connections nobody attached to since the idle period."""
        now = time.monotonic()
        for connection_id, connection in list(self.connections.items()):
            if (not connection.attached
                    and now - connection.last_used > _CONNECTION_IDLE_SECONDS):
                del self.connections[connection_id]

    def find(self, publication: Path, session: str, connection_id: object) -> ServiceConnection:
        """Resolve a connection for one request and confirm its owner is still the published entry."""
        if not isinstance(connection_id, str) or not _CONNECTION_ID.fullmatch(connection_id):
            raise NativeServiceUnknown
        with self.lock:
            registration = self.connections.get(connection_id)
            if registration is None or registration.connection.web_session != session:
                raise NativeServiceUnknown
            owner = registration.connection.owner
        policy = published_native_service(publication, owner.package_id, owner.version, owner.activation,
                                          owner.service_id)
        if policy is None:
            raise ConnectionDenied
        with self.lock:
            if self.connections.get(connection_id) is not registration:
                raise NativeServiceUnknown
            registration.last_used = time.monotonic()
            return replace(registration.connection, policy=policy)

    def update(self, publication: Path, session: str, connection_id: str, auth: object) -> int:
        connection = self.find(publication, session, connection_id)
        keys, header_keys = _binding_keys(connection.policy)
        replacement = _auth(auth, keys, header_keys)
        # A connection keeps the credential set it was registered with.
        if set(replacement) != set(connection.auth):
            raise NativeServiceDenied
        with self.lock:
            registration = self.connections.get(connection_id)
            if registration is None:
                raise NativeServiceUnknown
            revision = registration.connection.auth_revision + 1
            registration.connection = replace(connection, auth=replacement, auth_revision=revision)
            return revision

    def revoke(self, session: str, connection_id: str) -> None:
        with self.lock:
            registration = self.connections.get(connection_id)
            if registration is not None and registration.connection.web_session == session:
                del self.connections[connection_id]

    def attach(self, connection: ServiceConnection) -> None:
        with self.lock:
            registration = self.connections.get(connection.connection_id)
            if registration is None:
                raise NativeServiceUnknown
            registration.attached += 1

    def detach(self, connection: ServiceConnection) -> None:
        with self.lock:
            registration = self.connections.get(connection.connection_id)
            if registration is not None:
                registration.attached -= 1
                registration.last_used = time.monotonic()


registry = ServiceRegistry()


def register_connection(handler, publication: Path) -> tuple[int, dict]:
    connection = registry.register(publication, web_session(handler), _json_body(handler))
    return HTTPStatus.OK, {"connectionId": connection.connection_id, "authRevision": connection.auth_revision}


def update_connection(handler, publication: Path, connection_id: str) -> tuple[int, dict]:
    body = _json_body(handler)
    if not isinstance(body, dict) or set(body) != {"auth"}:
        raise NativeServiceDenied
    revision = registry.update(publication, web_session(handler), connection_id, body["auth"])
    return HTTPStatus.OK, {"authRevision": revision}


def revoke_connection(handler, connection_id: str) -> tuple[int, dict]:
    registry.revoke(web_session(handler), connection_id)
    return HTTPStatus.OK, {}


class ServiceTunnel:
    """Relay one authorized browser connection and write its credentials as declared."""

    def __init__(self, browser: ServerConnection, upstream, connection: ServiceConnection):
        self.browser = browser
        self.upstream = upstream
        self.connection = connection
        self.local = connection.policy.get("transport") == "local"
        self.pending_catalogs: dict[str, str] = {}
        self.lock = Lock()

    def _deny_request(self, request_id: str, code: str) -> None:
        self.browser.send(json.dumps({
            "type": "res", "id": request_id, "ok": False, "payload": {}, "code": code, "error": code,
        }))
        _send_host_failure(self.browser, "host.request", code)

    def _send_upstream(self, raw: Data) -> None:
        if not isinstance(raw, str):
            if not self.local:
                raise NativeServiceDenied
            self.upstream.send(raw)
            return
        frame = _read_frame(raw)
        params = frame.get("params")
        for binding in self.connection.bindings("ws", "params"):
            if frame.get("type") == "req" and binding["method"] == frame.get("method"):
                if (params is not None and not isinstance(params, dict)) or binding["auth"] not in self.connection.auth:
                    self._deny_request(frame.get("id"), NativeServiceDenied.code)
                    return
                frame["params"] = {**(params or {}), binding["name"]: self.connection.auth[binding["auth"]]}
                params = frame["params"]
                raw = json.dumps(frame)
        if self.local:
            self.upstream.send(raw)
            return
        request_id, method = frame.get("id"), frame.get("method")
        if (frame.get("type") != "req" or not isinstance(request_id, str) or not request_id
                or request_id.startswith(_MODEL_REQUEST_PREFIX) or not isinstance(method, str)):
            raise NativeServiceDenied
        if (method in ("models.replace_all", "models.upsert", "models.delete")
                or method.startswith("webui.service.")):
            self._deny_request(request_id, "NATIVE_SERVICE_PERMISSION")
            return
        if method == "models.list":
            with self.lock:
                if len(self.pending_catalogs) >= 64:
                    self._deny_request(request_id, "NATIVE_SERVICE_BUSY")
                    return
                relay_id = f"{_MODEL_REQUEST_PREFIX}{uuid4().hex}"
                self.pending_catalogs[relay_id] = request_id
            frame["id"] = relay_id
            raw = json.dumps(frame)
        self.upstream.send(raw)

    def _relay_frame(self, raw: str) -> bool:
        """Forward the protocol result before its notification. Return false to retire rejected credentials."""
        frame = _read_frame(raw)
        if frame.get("type") == "webui.service.failed":
            return True  # Only this tunnel may originate a failure control frame.
        payload = frame.get("payload")
        failure = None
        if frame.get("type") == "res":
            identifier = frame.get("id")
            if not self.local and isinstance(identifier, str) and identifier.startswith(_MODEL_REQUEST_PREFIX):
                with self.lock:
                    original_id = self.pending_catalogs.pop(identifier, None)
                if original_id is None:
                    return True
                frame["id"] = original_id
                if frame.get("ok") is True:
                    catalog = display_models(payload)
                    frame["payload"] = catalog
                raw = json.dumps(frame)
            if frame.get("ok") is False:
                code = frame.get("code")
                failure = self.connection.upstream_failure("ws.response", code if isinstance(code, str) else None)
                if "mappedCode" in failure:
                    frame.update(code=failure["mappedCode"], rawCode=code)
                    raw = json.dumps(frame)
        elif frame.get("type") == "event" and frame.get("event") == "chat.error":
            code = payload.get("code") if isinstance(payload, dict) else None
            failure = self.connection.upstream_failure("ws.event", code if isinstance(code, str) else None)
        self.browser.send(raw)
        if failure is not None:
            self.browser.send(json.dumps(failure))
            return failure.get("mappedCode") != "authRejected"
        return True

    def _receive_upstream(self) -> None:
        close_code = 1000
        try:
            for raw in self.upstream:
                try:
                    if isinstance(raw, str):
                        if not self._relay_frame(raw):
                            return
                    elif self.local:
                        self.browser.send(raw)
                    else:
                        raise NativeServiceDenied
                except ConnectionClosed:
                    # The browser stopped consuming the relay; this isn't a failure of the upstream.
                    return
        except ConnectionClosed as exc:
            close_code = 1011
            try:
                code = exc.rcvd.code if exc.rcvd is not None else None
                self.browser.send(json.dumps(self.connection.upstream_failure("ws.close", code)))
            except ConnectionClosed:
                pass
        except (OSError, ValueError):
            close_code = 1011
        finally:
            self.browser.close(close_code)

    def run(self) -> None:
        registry.attach(self.connection)
        receiver = Thread(target=self._receive_upstream, name="webui-service-receive")
        receiver.start()
        try:
            for raw in self.browser:
                self._send_upstream(raw)
        except ServiceRequestDenied as exc:
            _send_host_failure(self.browser, "host.request", exc.code)
            self.browser.close(1008)
        except (ConnectionClosed, OSError, ValueError):
            pass
        finally:
            # Closing the upstream ends the receiver, which owns the browser leg's close frame.
            self.upstream.close()
            receiver.join()
            registry.detach(self.connection)


def _read_frame(raw: Data) -> dict:
    if not isinstance(raw, str):
        raise NativeServiceDenied
    frame = json.loads(raw)
    if not isinstance(frame, dict):
        raise NativeServiceDenied
    return frame


def _send_host_failure(browser: ServerConnection, source: str, code: str) -> None:
    try:
        browser.send(json.dumps({"type": "webui.service.failed", "origin": "host", "source": source, "rawCode": code}))
    except ConnectionClosed:
        pass  # The renderer disposed its workspace before the registration check finished.


def _open_upstream(handler, connection: ServiceConnection, target: str | None):
    """Open the connection using the service's declared transport and bound credentials."""
    if "transport" not in connection.policy:
        # A service that declares HTTP only has no socket to open.
        raise NativeServiceDenied
    local = connection.policy["transport"] == "local"
    headers, params = {}, []
    for binding in connection.policy.get("requestBindings", ()):
        if binding["phase"] == "ws" and binding["in"] == "header":
            headers[binding["name"]] = _bound(connection, binding)
        elif binding["phase"] == "ws" and binding["in"] == "query":
            params.append((binding["name"], _bound(connection, binding)))
    if local:
        # The host gateway sees the browser's handshake as the regular proxy relays it, plus the bound values.
        from jiuwenswarm.channels.web.app_web import _normalize_ws_target

        base = URL(_normalize_ws_target(target or handler.ws_target)).with_path("/ws")
        query = urlparse(handler.path).query
        bound = {name for name, _ in params}
        upstream_url = base.with_query(urlencode(
            [(name, value) for name, value in parse_qsl(query, keep_blank_values=True) if name not in bound]
            + params))
        bound_headers = {name.lower() for name in headers}
        for key, value in handler.headers.items():
            if key.lower() not in _UNFORWARDED_HANDSHAKE_HEADERS and key.lower() not in bound_headers:
                headers[key] = value
    else:
        upstream_url = URL.build(scheme=connection.policy["transport"], host=connection.host,
                                 port=connection.policy.get("port", 19000), path="/ws").with_query(params)
    return connect(
        str(upstream_url), additional_headers=headers, proxy=None, open_timeout=12, close_timeout=2,
        max_size=_MAX_FRAME_BYTES, logger=_wire_logger,
    )


def serve_service_tunnel(handler, publication: Path, target: str | None = None) -> None:
    """Upgrade the accepted HTTP request and connect using the registered connection only."""
    protocol = ServerProtocol(max_size=_MAX_FRAME_BYTES, logger=_wire_logger)
    request = Request(handler.path, Headers(handler.headers.raw_items()))
    # BaseHTTPRequestHandler has already consumed the Upgrade headers. Pass the
    # request through the WebSocket parser before handing it the live socket.
    protocol.receive_data(request.serialize())
    events = protocol.events_received()
    if len(events) != 1 or not isinstance(events[0], Request):
        handler.send_error(HTTPStatus.BAD_REQUEST, "Invalid WebSocket upgrade")
        return

    handler.close_connection = True
    browser = ServerConnection(handler.connection, protocol, close_timeout=2)
    browser.process_event(events[0])
    try:
        browser.handshake()
        first = browser.recv(timeout=8)
        if not isinstance(first, str) or len(first.encode("utf-8")) > _MAX_OPEN_BYTES:
            raise NativeServiceDenied
        frame = _read_frame(first)
        if (set(frame) != {"type", "connectionId"} or frame["type"] != "webui.service.open"
                or not isinstance(frame["connectionId"], str)):
            raise NativeServiceDenied
        connection = registry.find(publication, web_session(handler), frame["connectionId"])
        with _open_upstream(handler, connection, target) as upstream:
            ServiceTunnel(browser, upstream, connection).run()
    except ServiceRequestDenied as exc:
        _send_host_failure(browser, "host.connection", exc.code)
        browser.close(1000)
    except InvalidStatus as exc:
        browser.send(json.dumps(connection.upstream_failure("ws.handshake", exc.response.status_code)))
        browser.close(1000)
    except ConnectionClosed:
        pass
    except (OSError, ValueError, InvalidHandshake):
        browser.close(1011, "Native service unavailable")
    finally:
        browser.close()


def _http_connection(connection: ServiceConnection) -> http.client.HTTPConnection:
    target = connection.policy["http"]
    if target["transport"] == "https":
        from jiuwenswarm.channels.web.app_web import _get_insecure_ssl_context, _get_ssl_verify

        return http.client.HTTPSConnection(
            connection.host, target["port"], timeout=_HTTP_TIMEOUT_SECONDS,
            context=None if _get_ssl_verify() else _get_insecure_ssl_context(),
        )
    return http.client.HTTPConnection(connection.host, target["port"], timeout=_HTTP_TIMEOUT_SECONDS)


def forward_http(handler, publication: Path, connection_id: str, path: str, query: str) -> None:
    """Forward one request inside the declared routes, with the credentials of the connection written on it."""
    connection = registry.find(publication, web_session(handler), connection_id)
    headers = {key: value for key, value in handler.headers.items()
               if key.lower() in _FORWARDED_REQUEST_HEADERS}
    _forward(handler, connection, handler.command, path, query, headers,
             int(handler.headers.get("Content-Length", "0") or "0"), None)


def forward_request(handler, publication: Path) -> None:
    """Forward one request an extension makes itself; the credentials it names live for this request only.

    The JSON value of the request is the body the service receives, under the content type the
    browser would have set for it.
    """
    body = _json_body(handler, _MAX_BODY_BYTES)
    owner = ServiceOwner.from_request(body, "host", "auth", "method", "path", "body")
    policy = published_native_service(publication, owner.package_id, owner.version, owner.activation,
                                      owner.service_id)
    method, path = body.get("method"), body.get("path")
    if (not policy or "http" not in policy or method not in _HTTP_METHODS
            or not isinstance(path, str) or not path.startswith("/")):
        raise NativeServiceDenied
    keys, header_keys = _binding_keys(policy)
    connection = ServiceConnection(
        connection_id="", web_session="", owner=owner, host=_hostname(body["host"]), account_id="",
        policy=policy, auth=_auth(body.get("auth"), keys, header_keys),
    )
    payload = json.dumps(body["body"]).encode("utf-8") if "body" in body else None
    route, _, query = path.partition("?")
    _forward(handler, connection, method, route, query,
             {"Content-Type": "application/json"} if payload is not None else {},
             0 if payload is None else len(payload), payload)


def _forward(
    handler, connection: ServiceConnection, method: str, path: str, query: str, headers: dict[str, str],
    length: int, body: bytes | None,
) -> None:
    """Send one request to the HTTP target of a service and relay its answer.

    A body already in hand is sent as it is; without one, the length names the bytes the browser
    still uploads, in chunks.
    """
    target = connection.policy.get("http")
    decoded = unquote(path)
    # Dot segments could leave the declared prefix once the service normalizes the path.
    if (target is None or not any(decoded.startswith(route) for route in target["routes"])
            or any(part in ("", ".", "..") for part in decoded.rstrip("/").split("/")[1:])):
        raise NativeServiceDenied
    bindings = [item for item in connection.policy.get("requestBindings", ())
                if item["phase"] == "http" and decoded.startswith(item["path"])]
    params = parse_qsl(query, keep_blank_values=True)
    for binding in bindings:
        value = _bound(connection, binding)
        if binding["in"] == "header":
            headers = {key: item for key, item in headers.items() if key.lower() != binding["name"].lower()}
            headers[binding["name"]] = value
        elif binding["in"] == "query":
            params = [pair for pair in params if pair[0] != binding["name"]] + [(binding["name"], value)]
    body_bindings = [item for item in bindings if item["in"] == "body"]
    # A body binding is written into a JSON object; a request without a body carries none.
    if body_bindings and length:
        if length > _MAX_BODY_BYTES:
            raise NativeServiceDenied
        try:
            payload = json.loads(body if body is not None else handler.rfile.read(length))
        except ValueError as exc:
            raise NativeServiceDenied from exc
        if not isinstance(payload, dict):
            raise NativeServiceDenied
        for binding in body_bindings:
            payload[binding["name"]] = _bound(connection, binding)
        body = json.dumps(payload).encode("utf-8")
        headers = {key: item for key, item in headers.items() if key.lower() != "content-type"}
        headers["Content-Type"] = "application/json"
    upstream_path = path + (f"?{urlencode(params)}" if params else "")
    conn = _http_connection(connection)
    try:
        if body is None and method not in ("GET", "HEAD"):
            # Uploads travel in chunks instead of being held in memory.
            conn.putrequest(method, upstream_path, skip_accept_encoding=True)
            for key, value in headers.items():
                conn.putheader(key, value)
            conn.putheader("Content-Length", str(length))
            conn.endheaders()
            remaining = length
            while remaining > 0:
                chunk = handler.rfile.read(min(remaining, _CHUNK_BYTES))
                if not chunk:
                    break
                conn.send(chunk)
                remaining -= len(chunk)
        else:
            conn.request(method, upstream_path, body=body, headers=headers)
        resp = conn.getresponse()
        handler.send_response(resp.status, resp.reason)
        for key, value in resp.getheaders():
            if key.lower() not in _UNFORWARDED_RESPONSE_HEADERS:
                handler.send_header(key, value)
        if connection.connection_id and resp.status >= 400:
            failure = connection.upstream_failure("http.status", resp.status)
            if "mappedCode" in failure:
                handler.send_header(SERVICE_MAPPED_CODE_HEADER, failure["mappedCode"])
            if "authRevision" in failure:
                handler.send_header(SERVICE_AUTH_REVISION_HEADER, str(failure["authRevision"]))
        handler.end_headers()
        if method != "HEAD":
            try:
                chunk = resp.read1(_CHUNK_BYTES)
                while chunk:
                    handler.wfile.write(chunk)
                    chunk = resp.read1(_CHUNK_BYTES)
            except (OSError, http.client.HTTPException):
                return  # the status line is already sent; the short body reports the failure
    finally:
        conn.close()
