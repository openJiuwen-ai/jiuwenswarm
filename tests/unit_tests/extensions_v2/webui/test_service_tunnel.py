"""Native WebUI service publication, connection registry, tunnel and HTTP forwarding."""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import httpx
import pytest

from jiuwenswarm.channels.web import app_web, service_tunnel
from jiuwenswarm.channels.web.service_tunnel import (
    SERVICE_CONNECTIONS_PATH, SERVICE_REQUESTS_PATH, SERVICE_TUNNEL_PATH,
    NativeServiceDenied, NativeServiceLimit, NativeServiceUnknown, ServiceRegistry, web_session,
)
from jiuwenswarm.common import config as config_module
from jiuwenswarm.common.model_catalog import display_models
from jiuwenswarm.extensions_v2.management.webui_package_manager import (
    WebUIPackageError, _native_services, prepare_webui_package,
)

OWNER_FIELDS = {"packageId": "test.native", "version": "1.0.0", "activation": "a" * 32}
REMOTE = {"transport": "ws", "requestBindings": [
    {"phase": "ws", "in": "header", "name": "X-User-Id", "auth": "username"},
    {"phase": "ws", "in": "header", "name": "Authorization", "auth": "authorization"},
]}
AUTH = {"username": "visitor", "authorization": "Bearer verification-only"}
HTTP_BINDINGS = [
    {"phase": "http", "in": "header", "path": "/file-api/", "name": "X-User-Id", "auth": "username"},
    {"phase": "http", "in": "header", "path": "/api/", "name": "X-User-Id", "auth": "username"},
    {"phase": "http", "in": "header", "path": "/api/", "name": "Authorization", "auth": "authorization"},
    {"phase": "http", "in": "query", "path": "/file-api/", "name": "token", "auth": "accessToken"},
    {"phase": "http", "in": "body", "path": "/api/", "name": "token", "auth": "accessToken"},
]


def registration(**changes) -> dict:
    body = {"serviceId": "cloud", "host": "127.0.0.1", "accountId": "iam-user", "auth": AUTH,
            **OWNER_FIELDS, **changes}
    return {key: value for key, value in body.items() if value is not None}


def test_stable_service_preserves_public_catalog_metadata():
    models = {"active_model": "model", "models": [
        {"model_name": "model", "model_id": "mdl_one", "api_key": "private", "api_base": "http://private/",
         "context_window_tokens": 65536, "max_tokens": 4096},
    ], "model_groups": [
        {"model_group_id": "mgp_one", "display_name": "Example group", "strategy": "fallback", "is_default": True,
         "routes": [{"model_id": "mdl_one", "route_id": "route", "enabled": True, "rpm": 30,
                     "request_overrides": {"credential": "private"}}]},
    ]}
    public = display_models(models)
    assert public["models"] == [{"model_name": "model", "model_id": "mdl_one", "context_window_tokens": 65536,
                                 "max_tokens": 4096}]
    assert public["model_groups"][0]["routes"] == [
        {"model_id": "mdl_one", "route_id": "route", "enabled": True, "rpm": 30},
    ]
    assert public["active_model"] == "model"
    assert public["model_groups"][0]["is_default"] is True


def test_service_declaration_rejects_request_field_extensions():
    declaration = {"transport": "ws"}
    assert _native_services({"a": declaration}) == {"a": declaration}
    declaration["requestFields"] = {"chat.send": ["profile_id"]}
    with pytest.raises(WebUIPackageError, match="Unknown WebUI native service field"):
        _native_services({"a": declaration})


def test_service_declaration_accepts_every_binding_position():
    declaration = {
        "transport": "wss", "port": 19001,
        "http": {"transport": "https", "port": 19002, "routes": ["/file-api/", "/api/"]},
        "requestBindings": [
            {"phase": "ws", "in": "header", "name": "X-User-Id", "auth": "username"},
            {"phase": "ws", "in": "query", "name": "token", "auth": "accessToken"},
            {"phase": "ws", "in": "params", "method": "chat.send", "name": "tenant", "auth": "tenant"},
            {"phase": "http", "in": "header", "path": "/api/", "name": "Authorization", "auth": "authorization"},
            {"phase": "http", "in": "query", "path": "/file-api/", "name": "token", "auth": "accessToken"},
            {"phase": "http", "in": "body", "path": "/api/", "name": "secret", "auth": "accessToken"},
            # The same header may come from different keys on disjoint paths.
            {"phase": "http", "in": "header", "path": "/file-api/", "name": "X-User-Id", "auth": "other"},
        ],
    }
    assert _native_services({"cloud": declaration}) == {"cloud": declaration}
    local = {"transport": "local",
             "requestBindings": [{"phase": "ws", "in": "header", "name": "X-User-Id", "auth": "username"}]}
    assert _native_services({"local": local}) == {"local": local}


ROUTES = {"transport": "http", "port": 19000, "routes": ["/file-api/", "/api/"]}
_CASES_FILE = (Path(__file__).resolve().parents[4] / "jiuwenswarm/channels/web/frontend/tests"
               / "fixtures/nativeServiceDeclarationCases.json")


@pytest.mark.parametrize("case", json.loads(_CASES_FILE.read_text()), ids=lambda case: case["name"])
def test_shared_publisher_and_browser_declarations(case, tmp_path):
    services = {case["id"]: case["service"]}
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/entry.js").write_text("export function register() {}")
    (tmp_path / "manifest.json").write_text(json.dumps({
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": "test.services", "domain": "webui", "version": "1.0.0"},
        "frontend": {"entry": "assets/entry.js", "entryGate": "account", "nativeServices": services},
    }))
    if case["valid"]:
        assert prepare_webui_package(tmp_path).package.frontend["nativeServices"] == services
    else:
        with pytest.raises(WebUIPackageError):
            prepare_webui_package(tmp_path)


@pytest.mark.parametrize("http,bindings,match", [
    (None, [{"phase": "http", "in": "header", "path": "/api/", "name": "A", "auth": "k"}],
     "outside the HTTP routes"),
    (ROUTES, [{"phase": "ws", "in": "header", "method": "chat.send", "name": "A", "auth": "k"}],
     "Invalid WebUI request binding fields"),
    (ROUTES, [{"phase": "ws", "in": "params", "name": "tenant", "auth": "k"}],
     "Invalid WebUI request binding fields"),
    (ROUTES, [{"phase": "ws", "in": "header", "name": "A", "auth": "k"},
              {"phase": "ws", "in": "header", "name": "A", "auth": "j"}], "Duplicate WebUI request binding"),
    (ROUTES, [{"phase": "ws", "in": "params", "method": "models", "name": "tenant", "auth": "k"}],
     "Invalid WebUI request binding matcher"),
    (ROUTES, [{"phase": "http", "in": "query", "path": "file-api/", "name": "token", "auth": "k"}],
     "Invalid WebUI request binding matcher"),
    (ROUTES, [{"phase": "http", "in": "query", "path": "/api", "name": "token", "auth": "k"}],
     "outside the HTTP routes"),
    (ROUTES, [{"phase": "ws", "in": "header", "name": "A", "auth": "user name"}],
     "Invalid WebUI request binding key or name"),
    (ROUTES, [{"phase": "ws", "in": "header", "name": "X User Id\n", "auth": "k"}],
     "Invalid WebUI request binding key or name"),
    (ROUTES, [{"phase": ["ws"], "in": "header", "name": "A", "auth": "k"}],
     "Invalid WebUI request binding phase or position"),
    (ROUTES, [{"phase": "ws", "in": "cookie", "name": "A", "auth": "k"}],
     "Invalid WebUI request binding phase or position"),
    (ROUTES, [{"phase": "ws"}], "Invalid WebUI request binding phase or position"),
    ({"transport": "http", "port": 19000, "routes": ["/file-api/", "/file-api/"]}, [], "HTTP target"),
])
def test_service_declaration_rejects_invalid_targets_and_bindings(http, bindings, match):
    declaration = {"transport": "ws",
                   **({"http": http} if http else {}),
                   **({"requestBindings": bindings} if bindings is not None else {})}
    with pytest.raises(WebUIPackageError, match=match):
        _native_services({"cloud": declaration})


@pytest.mark.parametrize("rule", [
    {"transport": "local", "http": ROUTES},
    {"transport": "local", "requestBindings": [
        {"phase": "http", "in": "header", "path": "/a/", "name": "A", "auth": "k"}]},
    {"transport": "ws",
     "http": {"transport": "ftp", "port": 1, "routes": ["/a/"]}},
    {"transport": "ws",
     "http": {"transport": "http", "port": True, "routes": ["/a/"]}},
    {"transport": "ws",
     "http": {"transport": "http", "port": 1, "routes": []}},
    {"transport": "ws", "requestBindings": [{}]},
    {"transport": "ws", "requestBindings": {}},
])
def test_service_declaration_rejects_local_http_and_malformed_values(rule):
    with pytest.raises(WebUIPackageError):
        _native_services({"a": rule})


@pytest.fixture
def publication(tmp_path, monkeypatch):
    """A published required entry whose native services each test declares."""
    root = tmp_path / "webui"
    release = "f" * 64
    index = root / "releases" / release / "index.json"
    index.parent.mkdir(parents=True)
    entry = {key: OWNER_FIELDS[key] for key in ("packageId", "version", "activation")}
    current = {"schemaVersion": 1, "indexUrl": f"/webui/releases/{release}/index.json", "requiredEntry": entry}
    (root / "current.json").write_text(json.dumps(current))
    monkeypatch.setattr(app_web, "_get_user_workspace_dir", lambda: tmp_path)

    def publish(services: dict) -> None:
        package = {"id": entry["packageId"], "version": entry["version"], "activation": entry["activation"]}
        index.write_text(json.dumps({"schemaVersion": 1, "packages": [{**package, "nativeServices": services}]}))

    def withdraw() -> None:
        (root / "current.json").write_text(json.dumps({
            "schemaVersion": 1, "indexUrl": f"/webui/releases/{release}/index.json",
        }))

    publish({"cloud": REMOTE})
    return root, publish, withdraw


def test_registration_requires_the_declared_shape(publication):
    root, publish, _ = publication
    registry = ServiceRegistry()
    assert registry.register(root, "", registration())
    publish({"cloud": {**REMOTE, "requestBindings": []}})
    with pytest.raises(NativeServiceDenied):
        registry.register(root, "", registration())
    assert registry.register(root, "", registration(auth={}))
    tenant = {"transport": "local", "requestBindings": [
        {"phase": "ws", "in": "params", "method": "chat.send", "name": "tenant", "auth": "tenant"}]}
    publish({"local": tenant, "cloud": REMOTE})
    # A remote names both its host and its account; the local service names neither.
    for service, auth, changes in (("cloud", AUTH, {"accountId": None}), ("cloud", AUTH, {"host": None}),
                                   ("local", {"tenant": "t"}, {"host": None}),
                                   ("local", {"tenant": "t"}, {"accountId": None})):
        with pytest.raises(NativeServiceDenied):
            registry.register(root, "", registration(serviceId=service, auth=auth, **changes))
    # Header values travel as latin-1; method parameters and bodies carry any text.
    assert registry.register(root, "", registration(serviceId="local", host=None, accountId=None,
                                                    auth={"tenant": "租户 one"}))
    publish({"local": {"transport": "local", "requestBindings": [
        {"phase": "ws", "in": "header", "name": "X-Tenant", "auth": "tenant"}]}})
    with pytest.raises(NativeServiceDenied):
        registry.register(root, "", registration(serviceId="local", host=None, accountId=None,
                                                 auth={"tenant": "租户 one"}))


@pytest.mark.parametrize("auth", [
    {"username": "visitor\nadmin", "authorization": "Bearer x"}, {"username": "visitor", "authorization": ""},
    {"username": "visitor", "authorization": "Bearer x", "extra": "y"},
    {"username": "visitor", "authorization": 1}, [], None,
])
def test_registration_rejects_malformed_credentials(publication, auth):
    with pytest.raises(NativeServiceDenied):
        ServiceRegistry().register(publication[0], "", registration(auth=auth))


def test_registry_keeps_the_credential_set_of_a_connection(publication):
    root, _, _ = publication
    registry = ServiceRegistry()
    # A subset is stored; the requests that need an absent key are denied when they are made.
    connection_id = registry.register(root, "", registration(auth={"username": "visitor"})).connection_id
    registry.update(root, "", connection_id, {"username": "second"})
    with pytest.raises(NativeServiceDenied):
        registry.update(root, "", connection_id, AUTH)
    with pytest.raises(NativeServiceDenied):
        registry.update(root, "", connection_id, {})
    assert registry.find(root, "", connection_id).auth == {"username": "second"}


@pytest.mark.parametrize("rule", [
    {"http": ROUTES, "requestBindings": [
        {"phase": "http", "in": "header", "path": "/api/", "name": "Authorization", "auth": "k"}]},
])
def test_service_declaration_accepts_http_only_services(rule):
    assert _native_services({"iam": rule}) == {"iam": rule}


@pytest.mark.parametrize("rule", [
    {"http": ROUTES, "modelSelection": "name"},
    {"http": ROUTES, "history": "page"},
    {"http": ROUTES, "port": 19000},
    {"requestBindings": [{"phase": "http", "in": "header", "path": "/a/", "name": "A", "auth": "k"}]},
])
def test_service_declaration_rejects_incomplete_services(rule):
    with pytest.raises(WebUIPackageError):
        _native_services({"a": rule})
    with pytest.raises(WebUIPackageError):
        _native_services({"local": {"http": ROUTES}})


@pytest.mark.parametrize("change", [
    {"packageId": "other.package"}, {"version": "9.9.9"}, {"activation": "b" * 32}, {"serviceId": "unknown"},
    {"host": "ws://appliance/ws"}, {"host": ""}, {"token": "x"}, {"serviceId": ["cloud"]}, {"host": 1},
    # The IDNA codec raises on an empty label and on a label of 64 characters; a space fails the label rule.
    {"host": "a..b"}, {"host": "example.com.."}, {"host": "a" * 64 + ".com"}, {"host": "例 子"},
])
def test_registration_rejects_unpublished_owners_and_targets(publication, change):
    with pytest.raises(NativeServiceDenied):
        ServiceRegistry().register(publication[0], "", registration(**change))


def test_registry_scopes_connections_to_their_web_session(publication):
    root, _, withdraw = publication
    registry = ServiceRegistry()
    first = registry.register(root, "session-a", registration()).connection_id
    second = registry.register(root, "session-b", registration()).connection_id
    assert registry.find(root, "session-a", first).connection_id == first
    for session, identifier in (("session-b", first), ("", first), ("session-a", second[::-1]),
                                ("session-a", "not-a-connection")):
        with pytest.raises(NativeServiceUnknown):
            registry.find(root, session, identifier)
    registry.update(root, "session-a", first, {**AUTH, "authorization": "Bearer renewed"})
    assert registry.find(root, "session-a", first).auth["authorization"] == "Bearer renewed"
    with pytest.raises(NativeServiceDenied):
        registry.update(root, "session-a", first, {"authorization": "Bearer renewed"})
    with pytest.raises(NativeServiceUnknown):
        registry.update(root, "session-b", first, AUTH)
    registry.revoke("session-b", first)
    assert registry.find(root, "session-a", first).connection_id == first
    registry.revoke("session-a", first)
    with pytest.raises(NativeServiceUnknown):
        registry.find(root, "session-a", first)
    # The owner must still be the published entry whenever a connection is used.
    withdraw()
    with pytest.raises(NativeServiceDenied):
        registry.find(root, "session-b", second)
    with pytest.raises(NativeServiceDenied):
        registry.register(root, "session-a", registration())


def test_registry_expires_only_unattached_idle_connections(publication, monkeypatch):
    root, _, _ = publication
    registry = ServiceRegistry()
    idle = registry.register(root, "session-a", registration()).connection_id
    attached = registry.register(root, "session-a", registration(host="127.0.0.2"))
    registry.attach(attached)
    monkeypatch.setattr(service_tunnel, "_CONNECTION_IDLE_SECONDS", 0)
    time.sleep(0.01)
    fresh = registry.register(root, "session-a", registration(host="127.0.0.3")).connection_id
    assert set(registry.connections) == {attached.connection_id, fresh}
    with pytest.raises(NativeServiceUnknown):
        registry.find(root, "session-a", idle)
    registry.detach(attached)
    time.sleep(0.01)
    last = registry.register(root, "session-a", registration(host="127.0.0.4")).connection_id
    # The detached and the idle connections both passed the idle period.
    assert set(registry.connections) == {last}


def test_registry_limits_the_connections_of_one_web_session(publication, monkeypatch):
    root, _, _ = publication
    registry = ServiceRegistry()
    monkeypatch.setattr(service_tunnel, "_CONNECTIONS_PER_SESSION", 2)
    first = registry.register(root, "session-a", registration()).connection_id
    registry.register(root, "session-a", registration(host="127.0.0.2"))
    with pytest.raises(NativeServiceLimit):
        registry.register(root, "session-a", registration(host="127.0.0.3"))
    monkeypatch.setattr(service_tunnel, "_CONNECTIONS_TOTAL", 3)
    registry.register(root, "session-b", registration(host="127.0.0.3"))
    with pytest.raises(NativeServiceLimit):
        registry.register(root, "session-c", registration(host="127.0.0.3"))
    registry.revoke("session-a", first)
    assert registry.register(root, "session-a", registration(host="127.0.0.3"))


def test_web_session_follows_the_gateway_precedence():
    class Headers:
        def __init__(self, *values):
            self.values = values

        def get(self, name, default=None):
            return next((value for key, value in self.values if key == name), default)

        def get_all(self, name):
            return [value for key, value in self.values if key == name]

    class Handler:
        path = "/ws/webui-service?auth_session=query-session"
        headers = Headers(("X-Auth-Session", " header-session "))

    assert web_session(Handler()) == "header-session"
    Handler.headers = Headers(("Cookie", "other=1; jiuwenswarm_auth=cookie-session; x=2"))
    assert web_session(Handler()) == "cookie-session"
    Handler.headers = Headers(("Cookie", "a=1"), ("Cookie", "jiuwenswarm_auth=second-cookie"))
    assert web_session(Handler()) == "second-cookie"
    Handler.headers = Headers(("Cookie", "other=1"))
    assert web_session(Handler()) == "query-session"
    Handler.path = "/ws/webui-service"
    assert web_session(Handler()) == ""


class Handler(app_web._SpaStaticHandler):
    """The web server with the production dispatch for native services."""

    @property
    def ws_target(self) -> str:
        return self.server.ws_target

    def do_GET(self):
        if self._is_websocket_upgrade():
            self._proxy_websocket_tunnel()
        elif not self._dispatch_webui_service():
            self.send_error(404)

    def do_POST(self):
        if not self._dispatch_webui_service():
            self.send_error(404)

    do_PUT = do_DELETE = do_POST


class Client(ThreadingHTTPServer):
    def __init__(self, ws_target: str = ""):
        super().__init__(("127.0.0.1", 0), Handler)
        self.ws_target = ws_target
        self.thread = Thread(target=self.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.thread.join()
        self.server_close()

    @property
    def http(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def ws(self) -> str:
        return f"ws://127.0.0.1:{self.server_port}"

    def request(self, method: str, path: str, body=None, session: str = "", headers=None) -> tuple:
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.request(method, self.http + path, json=body, headers={
                **({"X-Auth-Session": session} if session else {}), **(headers or {}),
            })
            return response.status_code, response.json()

    def register(self, session: str = "", **changes) -> str:
        status, payload = self.request("POST", SERVICE_CONNECTIONS_PATH, registration(**changes), session)
        assert status == 200, payload
        assert payload["authRevision"] == 0
        return payload["connectionId"]

    def refusal(self, method: str, path: str) -> str | None:
        """The error code the web server itself wrote, or None for a forwarded response."""
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.request(method, self.http + path)
            return response.headers.get("X-WebUI-Service-Error")

    def raw_status(self, path: str, session: str) -> int:
        """Send the request line as written; an HTTP client would normalize dot segments itself."""
        with socket.create_connection(self.server_address, timeout=10) as sock:
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n"
                         f"X-Auth-Session: {session}\r\n\r\n".encode("ascii"))
            head = b""
            while not head.endswith(b"\r\n\r\n") and len(head) < 65536:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                head += chunk
        return int(head.split(b" ", 2)[1])


@pytest.fixture
def servers(monkeypatch):
    monkeypatch.setattr(service_tunnel, "registry", ServiceRegistry())
    return Client


def assert_host_connection_failure(ws, code):
    from websockets.exceptions import ConnectionClosed

    assert json.loads(ws.recv(timeout=5)) == {
        "type": "webui.service.failed", "origin": "host", "source": "host.connection", "rawCode": code,
    }
    with pytest.raises(ConnectionClosed) as closed:
        ws.recv(timeout=5)
    assert closed.value.rcvd.code == 1000


def test_registered_service_import_is_explicit_and_keeps_model_credentials_on_the_server(
    publication, servers, monkeypatch, tmp_path,
):
    from websockets.sync.client import connect
    from websockets.sync.server import serve

    _, publish, withdraw = publication
    config_path = tmp_path / "config.yaml"
    local_model = {
        "model_id": "mdl_local", "is_default": True,
        "model_client_config": {"model_name": "Local", "client_provider": "OpenAI"},
    }
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: None)
    config_module.dump_yaml_round_trip(config_path, {"models": {"defaults": [local_model]}})
    private_api_base = "http://192.168.1.39:8100/v1"
    policy = {"apiBaseHostPolicy": "connectionHostForPrivateIpv4"}

    def catalog(ws):
        base = {
            AUTH["authorization"]: "http://localhost:8100/v1",
            "Bearer private-model": private_api_base,
            "Bearer renewed": "https://provider.example/v1",
        }[ws.request.headers["Authorization"]]
        for raw in ws:
            request = json.loads(raw)
            assert request["method"] == "models.list"
            ws.send(json.dumps({"id": request["id"], "type": "res", "ok": True, "payload": {"models": [
                {"model_name": "Shared", "model_id": "mdl_one", "model_provider": "OpenAI",
                 "api_base": base, "api_key": "remote-secret", "max_tokens": 4096},
                {"model_name": "Visible only", "model_id": "mdl_two"},
                {"model_name": "Remote reference", "model_id": "mdl_three", "model_provider": "OpenAI",
                 "api_base": base, "api_key": "exec:read-secret"},
            ]}}))

    def save_model(ws):
        for raw in ws:
            request = json.loads(raw)
            assert request["method"] == "models.upsert"
            assert request["params"]["tenant"] == "local-tenant"
            model = request["params"]["model"]
            assert model["model_client_config"]["api_key"] == "remote-secret"
            assert model["model_config_obj"] == {"max_tokens": 4096}
            config_module.upsert_model_resource(model)
            ws.send(json.dumps({"id": request["id"], "type": "res", "ok": True, "payload": {}}))

    with (serve(catalog, "127.0.0.1", 0) as remote, serve(save_model, "127.0.0.1", 0) as local,
          servers(f"ws://127.0.0.1:{local.socket.getsockname()[1]}") as client):
        publish({
            "cloud": {**REMOTE, "port": remote.socket.getsockname()[1]},
            "office": {**REMOTE, "port": remote.socket.getsockname()[1]},
            "local": {"transport": "local", "requestBindings": [
                {"phase": "ws", "in": "params", "method": "models.upsert", "name": "tenant", "auth": "tenant"},
            ]},
        })
        threads = [Thread(target=server.serve_forever, daemon=True) for server in (remote, local)]
        for thread in threads:
            thread.start()
        try:
            target = client.register("browser-a", serviceId="local", host=None, accountId=None, auth={"tenant": "local-tenant"})
            source = client.register("browser-a", workspaceConnectionId=target)
            with connect(client.ws + SERVICE_TUNNEL_PATH + "?auth_session=browser-a",
                         origin=client.http, proxy=None) as ws:
                ws.send(json.dumps({"type": "webui.service.open", "connectionId": source}))
                ws.send(json.dumps({"type": "req", "id": "list", "method": "models.list"}))
                reply = json.loads(ws.recv(timeout=5))
                assert len(reply["payload"]["models"]) == 3
                assert "remote-secret" not in json.dumps(reply) and "local_model_id" not in json.dumps(reply)
            assert config_module.load_yaml_round_trip(config_path)["models"]["defaults"] == [local_model]

            path = f"{SERVICE_CONNECTIONS_PATH}/{source}/models/import"
            assert client.request("POST", path, {}, "browser-b")[0] == 404
            assert client.request("POST", path, {"apiBaseHostPolicy": "unknown"}, "browser-a")[0] == 403
            assert client.request("POST", path, {**policy, "host": "other.example"}, "browser-a")[0] == 403
            unlinked = client.register("browser-a")
            assert client.request("POST", f"{SERVICE_CONNECTIONS_PATH}/{unlinked}/models/import", {}, "browser-a")[0] == 403
            status, result = client.request("POST", path, {}, "browser-a")
            assert status == 200
            assert result["failed"] == 0 and len(result["imports"]) == 1
            reference = result["imports"][0]["localModelId"]
            assert result == {"imports": [{"modelId": "mdl_one", "localModelId": reference}], "failed": 0}
            saved = config_module.load_yaml_round_trip(config_path)["models"]["defaults"]
            assert saved[0] == local_model
            assert saved[1]["model_client_config"]["api_base"] == "http://127.0.0.1:8100/v1"

            assert client.request("PUT", f"{SERVICE_CONNECTIONS_PATH}/{source}",
                                  {"auth": {**AUTH, "authorization": "Bearer private-model"}}, "browser-a")[0] == 200
            assert client.request("POST", path, {}, "browser-a") == (200, result)
            saved = config_module.load_yaml_round_trip(config_path)["models"]["defaults"]
            assert saved[1]["model_client_config"]["api_base"] == private_api_base

            assert client.request("POST", path, policy, "browser-a") == (200, result)
            saved = config_module.load_yaml_round_trip(config_path)["models"]["defaults"]
            assert saved[1]["model_client_config"]["api_base"] == "http://127.0.0.1:8100/v1"

            assert client.request("PUT", f"{SERVICE_CONNECTIONS_PATH}/{source}",
                                  {"auth": {**AUTH, "authorization": "Bearer renewed"}}, "browser-a")[0] == 200
            assert client.request("POST", path, policy, "browser-a") == (200, result)
            other = client.register("browser-a", serviceId="office", host="localhost", workspaceConnectionId=target)
            status, second = client.request("POST", f"{SERVICE_CONNECTIONS_PATH}/{other}/models/import", {}, "browser-a")
            assert status == 200 and second["imports"][0]["modelId"] == "mdl_one"
            second_reference = second["imports"][0]["localModelId"]
            assert second_reference != reference
            saved = config_module.load_yaml_round_trip(config_path)["models"]["defaults"]
            assert [model["model_id"] for model in saved] == ["mdl_local", reference, second_reference]
            assert saved[1]["model_client_config"]["api_base"] == "https://provider.example/v1"
            assert saved[2]["model_client_config"]["api_base"] == "http://localhost:8100/v1"
            assert saved[1]["imported_model_source"] == {"service_id": "cloud", "host": "127.0.0.1"}
            assert saved[2]["imported_model_source"] == {"service_id": "office", "host": "localhost"}
            withdraw()
            assert client.request("POST", path, {}, "browser-a")[0] == 403
        finally:
            remote.shutdown()
            local.shutdown()
            for thread in threads:
                thread.join()


def test_workspace_registration_cannot_bind_another_browser_connection(publication):
    root, publish, _ = publication
    publish({"cloud": REMOTE, "local": {"transport": "local"}})
    registry = ServiceRegistry()
    target = registry.register(root, "browser-a", registration(serviceId="local", host=None, accountId=None, auth={}))
    with pytest.raises(NativeServiceUnknown):
        registry.register(root, "browser-b", registration(workspaceConnectionId=target.connection_id))


def test_web_tunnel_uses_the_registered_credentials(publication, servers):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    from websockets.sync.server import serve

    _, publish, withdraw = publication

    def appliance(ws):
        if (ws.request.headers.get("Authorization") != "Bearer verification-only"
                or ws.request.headers.get("X-User-Id") != "visitor"):
            ws.close(4401)
            return
        ws.send(json.dumps({"type": "event", "event": "hello", "payload": {}}))
        while True:
            try:
                request = json.loads(ws.recv(timeout=5))
            except ConnectionClosed:
                return
            seen.append(request)
            if request["method"] == "echo.identity":
                ws.send(json.dumps({"type": "res", "id": request["id"], "ok": True,
                                    "payload": request["params"]}))
                continue
            if request.get("params", {}).get("failed"):
                ws.send(json.dumps({"type": "res", "id": request["id"], "ok": False, "code": "BUSY",
                                    "error": "catalog unavailable", "payload": {"retryAfter": 3}}))
                continue
            ws.send(json.dumps({
                "type": "res", "id": request["id"], "ok": True, "trace_id": "one",
                "payload": {"models": [{"model_name": "demo", "api_base": "private", "api_key": "private"}]},
            }))

    seen = []
    with serve(appliance, "127.0.0.1", 0) as remote, servers() as client:
        publish({"cloud": {**REMOTE, "port": remote.socket.getsockname()[1], "requestBindings": [
            *REMOTE["requestBindings"],
            {"phase": "ws", "in": "params", "method": "echo.identity", "name": "tenant", "auth": "tenant"},
        ]}})
        thread = Thread(target=remote.serve_forever, daemon=True)
        thread.start()
        try:
            connection_id = client.register(session="session-a", auth={**AUTH, "tenant": "first"})
            with connect(client.ws + SERVICE_TUNNEL_PATH + "?auth_session=session-a",
                         origin=client.http, proxy=None) as ws:
                ws.send(json.dumps({"type": "webui.service.open", "connectionId": connection_id}))
                assert json.loads(ws.recv(timeout=5))["event"] == "hello"
                ws.send(json.dumps({"type": "req", "id": "public-catalog", "method": "models.list",
                                    "params": {}}))
                assert json.loads(ws.recv(timeout=5)) == {
                    "type": "res", "id": "public-catalog", "ok": True, "trace_id": "one",
                    "payload": {"models": [{"model_name": "demo"}], "active_model": ""},
                }
                ws.send(json.dumps({"type": "req", "id": "failed-catalog", "method": "models.list",
                                    "params": {"failed": True}}))
                assert json.loads(ws.recv(timeout=5)) == {
                    "type": "res", "id": "failed-catalog", "ok": False, "code": "BUSY",
                    "error": "catalog unavailable", "payload": {"retryAfter": 3},
                }
                assert json.loads(ws.recv(timeout=5)) == {
                    "type": "webui.service.failed", "origin": "upstream", "source": "ws.response", "rawCode": "BUSY",
                }
                ws.send(json.dumps({"type": "req", "id": "private", "method": "models.replace_all", "params": {}}))
                assert json.loads(ws.recv(timeout=5))["code"] == "NATIVE_SERVICE_PERMISSION"
                assert json.loads(ws.recv(timeout=5)) == {
                    "type": "webui.service.failed", "origin": "host", "source": "host.request",
                    "rawCode": "NATIVE_SERVICE_PERMISSION",
                }
                # Method bindings share the credentials actually used for this socket's handshake.
                ws.send(json.dumps({"type": "req", "id": "one", "method": "echo.identity", "params": {"a": 1}}))
                assert json.loads(ws.recv(timeout=5))["payload"] == {"a": 1, "tenant": "first"}
                status, _ = client.request("PUT", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                           {"auth": {**AUTH, "tenant": "second"}}, "session-a")
                assert status == 200
                ws.send(json.dumps({"type": "req", "id": "two", "method": "echo.identity", "params": {}}))
                assert json.loads(ws.recv(timeout=5))["payload"] == {"tenant": "first"}
                # Only the declared method receives the value.
                ws.send(json.dumps({"type": "req", "id": "three", "method": "models.list", "params": {}}))
                assert json.loads(ws.recv(timeout=5))["id"] == "three"
                assert seen[-1]["params"] == {}
                # A completed handshake keeps the authorization for its socket.
                withdraw()
                ws.send(json.dumps({"type": "req", "id": "four", "method": "echo.identity", "params": {}}))
                assert json.loads(ws.recv(timeout=5))["payload"] == {"tenant": "first"}
            # Reconnecting from an old page is a new authorization decision.
            assert client.request("PUT", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                  {"auth": AUTH}, "session-a")[0] == 403
            for session, frame, code in (
                ("session-a", {"connectionId": connection_id}, "NATIVE_SERVICE_DENIED"),
                ("session-b", {"connectionId": connection_id}, "NATIVE_SERVICE_CONNECTION_UNKNOWN"),
                ("session-a", {"connectionId": connection_id, "host": "x"}, "NATIVE_SERVICE_DENIED"),
            ):
                with connect(client.ws + SERVICE_TUNNEL_PATH + f"?auth_session={session}",
                             origin=client.http, proxy=None) as ws:
                    ws.send(json.dumps({"type": "webui.service.open", **frame}))
                    assert_host_connection_failure(ws, code)
            publish({"cloud": REMOTE})
            with connect(client.ws + SERVICE_TUNNEL_PATH + "?auth_session=session-b",
                         origin=client.http, proxy=None) as ws:
                ws.send(json.dumps({"type": "webui.service.open", "connectionId": connection_id}))
                assert_host_connection_failure(ws, "NATIVE_SERVICE_CONNECTION_UNKNOWN")
            assert client.request("DELETE", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                  session="session-a")[0] == 200
            assert client.request("GET", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}/http/file-api/x",
                                  session="session-a")[0] == 404
        finally:
            remote.shutdown()


def test_local_service_tunnel_relays_through_the_host_target(publication, servers):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    from websockets.sync.server import serve

    _, publish, _ = publication
    seen = {}

    def gateway(ws):
        seen.update(user=ws.request.headers.get("X-User-Id"), cookie=ws.request.headers.get("Cookie"),
                    path=ws.request.path)
        while True:
            try:
                request = ws.recv(timeout=5)
            except ConnectionClosed:
                return
            if not isinstance(request, str):
                ws.send(request)
                continue
            frame = json.loads(request)
            ws.send(json.dumps({"type": "res", "id": frame["id"], "ok": True, "payload": {"echo": frame}}))

    with serve(gateway, "127.0.0.1", 0) as target:
        address = f"http://127.0.0.1:{target.socket.getsockname()[1]}"
        thread = Thread(target=target.serve_forever, daemon=True)
        thread.start()
        with servers(address) as client:
            publish({"local": {"transport": "local", "requestBindings": [
                {"phase": "ws", "in": "header", "name": "X-User-Id", "auth": "username"},
                {"phase": "ws", "in": "query", "name": "tenant", "auth": "tenant"},
            ]}})
            connection_id = client.register(session="session-a", serviceId="local", host=None, accountId=None,
                                            auth={"username": "visitor", "tenant": "first"})
            with connect(client.ws + SERVICE_TUNNEL_PATH + "?auth_session=session-a",
                         origin=client.http, proxy=None, additional_headers={"Cookie": "sid=cookie"}) as ws:
                ws.send(json.dumps({"type": "webui.service.open", "connectionId": connection_id}))
                # The host gateway is not subject to the restrictions of a remote service.
                ws.send(json.dumps({"type": "req", "id": "one", "method": "models.replace_all",
                                    "params": {"tenant": "browser"}}))
                assert json.loads(ws.recv(timeout=5))["payload"]["echo"]["params"] == {"tenant": "browser"}
                ws.send(b"\x00binary")
                assert ws.recv(timeout=5) == b"\x00binary"
            assert seen["user"] == "visitor"
            assert seen["cookie"] == "sid=cookie"
            assert seen["path"] == "/ws?auth_session=session-a&tenant=first"
        target.shutdown()


def test_http_forwarding_writes_bound_credentials_inside_declared_routes(publication, servers):
    _, publish, _ = publication
    seen = []
    replies = {"status": 200}

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            seen.append((self.command, self.path, dict(self.headers), self.rfile.read(length)))
            body = json.dumps({"status": replies["status"]}).encode()
            self.send_response(replies["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "secret=1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as remote, servers() as client:
        thread = Thread(target=remote.serve_forever, daemon=True)
        thread.start()
        try:
            publish({"cloud": {**REMOTE, "http": {"transport": "http", "port": remote.server_port,
                                                  "routes": ["/file-api/", "/api/"]},
                               "requestBindings": [*REMOTE["requestBindings"], *HTTP_BINDINGS]}})
            connection_id = client.register(session="session-a", auth={**AUTH, "accessToken": "access one"})
            base = f"{SERVICE_CONNECTIONS_PATH}/{connection_id}/http"
            # Browser copies of a bound header never reach the service; the bound value does.
            status, payload = client.request(
                "GET", f"{base}/file-api/list-files?dir=a%20b&token=browser", session="session-a",
                headers={"Authorization": "Bearer browser", "Range": "bytes=0-"})
            assert (status, payload) == (200, {"status": 200})
            method, path, headers, body = seen[-1]
            # Authorization is bound on /api/ only, so the browser's copy is dropped here.
            assert (method, path) == ("GET", "/file-api/list-files?dir=a+b&token=access+one")
            assert "Authorization" not in headers
            assert headers["X-User-Id"] == "visitor"
            assert headers["Range"] == "bytes=0-"
            assert "X-Auth-Session" not in headers
            assert client.request("POST", f"{base}/api/thing", {"name": "x"}, "session-a")[0] == 200
            method, path, headers, body = seen[-1]
            assert (json.loads(body), headers["Content-Type"]) == ({"name": "x", "token": "access one"},
                                                                    "application/json")
            assert headers["Authorization"] == "Bearer verification-only"
            assert client.request("PUT", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                  {"auth": {**AUTH, "accessToken": "access two"}}, "session-a")[0] == 200
            assert client.request("GET", f"{base}/api/thing", session="session-a")[0] == 200
            method, path, headers, body = seen[-1]
            assert (path, headers["X-User-Id"]) == ("/api/thing", "visitor")
            assert client.request("GET", f"{base}/file-api/thing?token=browser", session="session-a")[0] == 200
            assert seen[-1][1] == "/file-api/thing?token=access+two"
            # An upstream status passes through unchanged.
            replies["status"] = 401
            assert client.request("GET", f"{base}/file-api/thing", session="session-a") == (401, {"status": 401})
            replies["status"] = 200
            for path, status in (("other/list", 403), ("file-api/../api/x", 403), ("file-api/%2e%2e/api/x", 403),
                                 ("file-api//x", 403), ("file-api/list-files", 200)):
                assert client.raw_status(f"{base}/{path}", "session-a") == status
            assert client.request("GET", f"{base}/file-api/thing?auth_session=session-b")[0] == 404
            assert client.request("POST", f"{base}/api/thing", [1], "session-a")[0] == 403
            assert client.request("PATCH", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}", {},
                                  "session-a")[0] == 404
            # Another web session's revoke leaves the connection in place; revoke is idempotent.
            assert client.request("DELETE", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                  session="session-b")[0] == 200
            assert client.request("GET", f"{base}/file-api/thing", session="session-a")[0] == 200
            assert client.request("DELETE", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                  session="session-a")[0] == 200
            assert client.request("DELETE", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                  session="session-a")[0] == 200
            assert client.request("GET", f"{base}/file-api/thing", session="session-a")[0] == 404
        finally:
            remote.shutdown()


def test_http_forwarding_reports_an_unreachable_service(publication, servers):
    _, publish, _ = publication
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
    with servers() as client:
        publish({"cloud": {**REMOTE, "http": {"transport": "http", "port": closed, "routes": ["/file-api/"]}}})
        connection_id = client.register()
        assert client.request("GET", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}/http/file-api/list-files") == (
            502, {"error": "NATIVE_SERVICE_UNAVAILABLE"})


def test_http_requests_need_a_declared_target_and_route(publication, servers):
    _, publish, _ = publication
    with servers() as client:
        connection_id = client.register()
        status, payload = client.request("GET", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}/http/file-api/x")
        assert (status, payload) == (403, {"error": "NATIVE_SERVICE_DENIED"})
        assert client.request("POST", SERVICE_CONNECTIONS_PATH + "/extra", registration())[0] == 404
        assert client.request("GET", SERVICE_CONNECTIONS_PATH)[0] == 404


def test_requests_with_an_absent_credential_are_denied(publication, servers):
    """A connection may hold a subset of the declared keys; a request needing another one is refused."""
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    _, publish, _ = publication
    seen = []

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            # An upstream cannot pass itself off as a refusal of the web server.
            self.send_header("X-WebUI-Service-Error", "FORGED")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as remote, servers() as client:
        thread = Thread(target=remote.serve_forever, daemon=True)
        thread.start()
        try:
            publish({"cloud": {**REMOTE, "port": remote.server_port,
                               "http": {"transport": "http", "port": remote.server_port,
                                        "routes": ["/public/", "/file-api/"]},
                               "requestBindings": [
                                   *REMOTE["requestBindings"],
                                   # A route may be reachable without any credential.
                                   {"phase": "http", "in": "header", "path": "/file-api/",
                                    "name": "X-User-Id", "auth": "username"},
                               ]}})
            connection_id = client.register(auth={})
            base = f"{SERVICE_CONNECTIONS_PATH}/{connection_id}/http"
            assert client.request("GET", f"{base}/public/health")[0] == 200
            assert seen == ["/public/health"]
            assert client.refusal("GET", f"{base}/public/health") is None
            assert client.request("GET", f"{base}/file-api/list-files") == (403, {"error": "NATIVE_SERVICE_DENIED"})
            assert client.refusal("GET", f"{base}/file-api/list-files") == "NATIVE_SERVICE_DENIED"
            assert client.request("POST", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}/probe")[0] == 404
            # The socket handshake needs both declared headers.
            with connect(client.ws + SERVICE_TUNNEL_PATH, origin=client.http, proxy=None) as ws:
                ws.send(json.dumps({"type": "webui.service.open", "connectionId": connection_id}))
                assert_host_connection_failure(ws, "NATIVE_SERVICE_DENIED")
        finally:
            remote.shutdown()


def test_connection_has_no_model_configuration_copy_endpoint(publication, servers):
    _, publish, _ = publication
    with servers() as client:
        publish({"cloud": {"transport": "ws"}, "local": {"transport": "local"}})
        source = client.register("browser", auth={})
        target = client.register("browser", serviceId="local", host=None, accountId=None, auth={})
        assert client.request("POST", f"{SERVICE_CONNECTIONS_PATH}/{source}/sync-models",
                              {"targetConnectionId": target}, "browser") == (404, {"error": "NATIVE_SERVICE_NOT_FOUND"})


def test_probe_endpoints_are_removed_and_http_only_has_no_socket(publication, servers):
    from websockets.sync.client import connect

    _, publish, _ = publication
    with servers() as client:
        publish({"iam": {"http": ROUTES}})
        connection_id = client.register(serviceId="iam", auth={})
        assert client.request("POST", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}/probe")[0] == 404
        assert client.request("POST", f"{SERVICE_TUNNEL_PATH}/probes")[0] == 404
        with connect(client.ws + SERVICE_TUNNEL_PATH, origin=client.http, proxy=None) as ws:
            ws.send(json.dumps({"type": "webui.service.open", "connectionId": connection_id}))
            assert_host_connection_failure(ws, "NATIVE_SERVICE_DENIED")


def test_extension_requests_carry_their_own_credentials_and_register_nothing(publication, servers):
    """A request made before any sign-in names its host and credentials itself; nothing is kept for a next one."""
    _, publish, _ = publication
    seen = []
    replies = {"status": 200}

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            seen.append((self.command, self.path, dict(self.headers), self.rfile.read(length)))
            body = json.dumps({"status": replies["status"]}).encode()
            self.send_response(replies["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "secret=1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_PUT = do_GET

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as remote, servers() as client:
        thread = Thread(target=remote.serve_forever, daemon=True)
        thread.start()
        try:
            publish({"cloud": {**REMOTE, "port": remote.server_port,
                               "http": {"transport": "http", "port": remote.server_port,
                                        "routes": ["/file-api/", "/api/"]},
                               "requestBindings": [*REMOTE["requestBindings"], *HTTP_BINDINGS]}})
            # No account is signed in yet: the appliance's IAM sees the credentials of this request alone.
            login = {**OWNER_FIELDS, "serviceId": "cloud", "host": "127.0.0.1", "method": "POST",
                     "path": "/api/login?token=browser",
                     "auth": {"username": "visitor", "authorization": "Bearer one-time", "accessToken": "access one"},
                     "body": {"name": "x"}}
            assert client.request("POST", SERVICE_REQUESTS_PATH, login) == (200, {"status": 200})
            method, path, headers, body = seen[-1]
            # The query an extension writes stays; the bindings of the route add headers and the body field.
            assert (method, path) == ("POST", "/api/login?token=browser")
            assert headers["Authorization"] == "Bearer one-time"
            assert headers["X-User-Id"] == "visitor"
            assert headers["Content-Type"] == "application/json"
            assert json.loads(body) == {"name": "x", "token": "access one"}
            # Without a body field the service receives none; a query binding still travels.
            listing = {**login, "method": "GET", "path": "/file-api/list-files?cursor=1"}
            del listing["body"]
            assert client.request("POST", SERVICE_REQUESTS_PATH, listing) == (200, {"status": 200})
            assert seen[-1] == ("GET", "/file-api/list-files?cursor=1&token=access+one", seen[-1][2], b"")
            # The credentials lived for these requests alone: no connection holds them.
            assert service_tunnel.registry.connections == {}
            # Everything the service does not declare is refused before anything leaves the web server.
            denied = (403, {"error": "NATIVE_SERVICE_DENIED"})
            assert client.request("POST", SERVICE_REQUESTS_PATH, {**login, "path": "/other/login"}) == denied
            assert client.request("POST", SERVICE_REQUESTS_PATH, {**login, "auth": {}}) == denied
            assert client.request("POST", SERVICE_REQUESTS_PATH, {**login, "method": "TRACE"}) == denied
            assert client.request("POST", SERVICE_REQUESTS_PATH, {**login, "serviceId": "elsewhere"}) == denied
            assert client.request("POST", SERVICE_REQUESTS_PATH, {**login, "accountId": "iam-user"}) == denied
            assert client.request("POST", SERVICE_REQUESTS_PATH, {**login, "host": "bad host"}) == denied
            assert client.request("POST", SERVICE_REQUESTS_PATH, {**login, "body": [1]}) == denied
            assert client.request("GET", SERVICE_REQUESTS_PATH) == (404, {"error": "NATIVE_SERVICE_NOT_FOUND"})
            assert len(seen) == 2
        finally:
            remote.shutdown()


def test_attached_count_is_thread_safe(publication):
    root, _, _ = publication
    registry = ServiceRegistry()
    connection = registry.register(root, "", registration())
    barrier = threading.Barrier(8)

    def toggle():
        barrier.wait()
        for _ in range(200):
            registry.attach(connection)
            registry.detach(connection)

    threads = [Thread(target=toggle) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert registry.connections[connection.connection_id].attached == 0


@pytest.mark.parametrize("status,mapped", [(401, "authRejected"), (401, None), (403, "access.denied")])
def test_denied_upstream_handshake_is_reported_with_its_own_status(publication, servers, status, mapped):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    from websockets.sync.server import serve

    _, publish, _ = publication
    seen = []

    def reject(ws, request):
        seen.append(request.headers.get("Authorization"))
        return ws.respond(status, "request declined")

    with serve(lambda ws: None, "127.0.0.1", 0, process_request=reject) as remote, servers() as client:
        thread = Thread(target=remote.serve_forever, daemon=True)
        thread.start()
        try:
            rule = {**REMOTE, "port": remote.socket.getsockname()[1]}
            if mapped:
                rule["errorMappings"] = [{"source": "ws.handshake", "code": status, "to": mapped}]
            publish({"work": rule})
            connection_id = client.register(serviceId="work")
            with connect(client.ws + SERVICE_TUNNEL_PATH, proxy=None) as ws:
                ws.send(json.dumps({"type": "webui.service.open", "connectionId": connection_id}))
                expected = {"type": "webui.service.failed", "origin": "upstream",
                            "source": "ws.handshake", "rawCode": status}
                if mapped:
                    expected["mappedCode"] = mapped
                if mapped == "authRejected":
                    expected["authRevision"] = 0
                assert json.loads(ws.recv(timeout=5)) == expected
                with pytest.raises(ConnectionClosed):
                    ws.recv(timeout=5)
            assert seen == [AUTH["authorization"]]
        finally:
            remote.shutdown()


@pytest.mark.parametrize("source,code,mapped", [
    ("ws.response", "EXPIRED", "authRejected"), ("ws.response", "authRejected", None),
    ("ws.response", "CODE", "service.error"), ("ws.response", None, None),
    ("ws.event", "EXPIRED", "authRejected"), ("ws.event", "EXPIRED", None), ("ws.event", None, None),
    ("ws.close", 4403, "authRejected"), ("ws.close", 4403, None),
])
def test_tunnel_preserves_upstream_failures_and_socket_revision(publication, servers, source, code, mapped):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    from websockets.sync.server import serve

    _, publish, _ = publication
    seen = []
    success = {"type": "res", "id": "ready", "ok": True, "payload": {"code": "TOKEN_EXPIRED"}}
    original = {"type": "res", "id": "one", "ok": False, "error": "rejected", "payload": {"detail": 7}}
    if source == "ws.event":
        original = {"type": "event", "event": "chat.error",
                    "payload": {"request_id": "one", "session_id": "web_abc", "error": "rejected"}}
        if code is not None:
            original["payload"]["code"] = code
    elif source == "ws.response" and code is not None:
        original["code"] = code

    def appliance(ws):
        seen.append((ws.request.path, ws.request.headers.get("Authorization")))
        # An upstream cannot manufacture a trusted failure or turn payload data into a renewal.
        ws.send(json.dumps({"type": "webui.service.failed", "origin": "host", "source": "host.connection",
                            "rawCode": "NATIVE_SERVICE_DENIED"}))
        ws.send(json.dumps(success))
        command = json.loads(ws.recv(timeout=5))
        seen.append(command["params"])
        if source == "ws.close":
            ws.close(code)
        else:
            ws.send(json.dumps(original))
            with pytest.raises(ConnectionClosed):
                ws.recv(timeout=5)

    with serve(appliance, "127.0.0.1", 0) as remote, servers() as client:
        thread = Thread(target=remote.serve_forever, daemon=True)
        thread.start()
        try:
            rule = {**REMOTE, "port": remote.socket.getsockname()[1], "requestBindings": [
                *REMOTE["requestBindings"], {"phase": "ws", "in": "query", "auth": "username", "name": "uid"},
                {"phase": "ws", "in": "params", "method": "chat.send", "auth": "username", "name": "user"},
            ]}
            if mapped:
                rule["errorMappings"] = [{"source": source, "code": code, "to": mapped}]
            publish({"work": rule})
            connection_id = client.register(serviceId="work")
            with connect(client.ws + SERVICE_TUNNEL_PATH, proxy=None) as ws:
                ws.send(json.dumps({"type": "webui.service.open", "connectionId": connection_id}))
                assert json.loads(ws.recv(timeout=5)) == success
                assert client.request("PUT", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                      {"auth": {"username": "next", "authorization": "Bearer next"}}) == (
                    200, {"authRevision": 1})
                ws.send(json.dumps({"type": "req", "id": "one", "method": "chat.send", "params": {}}))
                if source != "ws.close":
                    expected = {**original, "rawCode": code, "code": mapped} if source == "ws.response" and mapped else original
                    assert json.loads(ws.recv(timeout=5)) == expected
                expected = {"type": "webui.service.failed", "origin": "upstream", "source": source}
                if code is not None:
                    expected["rawCode"] = code
                if mapped:
                    expected["mappedCode"] = mapped
                if mapped == "authRejected":
                    expected["authRevision"] = 0
                assert json.loads(ws.recv(timeout=5)) == expected
                if mapped == "authRejected" or source == "ws.close":
                    with pytest.raises(ConnectionClosed):
                        ws.recv(timeout=5)
            assert seen == [("/ws?uid=visitor", AUTH["authorization"]), {"user": "visitor"}]
        finally:
            remote.shutdown()


def test_late_file_response_uses_outbound_revision_and_trusted_headers(publication, servers):
    from concurrent.futures import ThreadPoolExecutor

    _, publish, _ = publication
    arrived, release = threading.Event(), threading.Event()
    seen = []

    class Files(BaseHTTPRequestHandler):
        def do_GET(self):
            auth = self.headers.get("Authorization")
            seen.append(auth)
            if self.path.endswith("/delayed"):
                arrived.set()
                release.wait(timeout=5)
            status = 403 if self.path.endswith("/forbidden") else 401
            if auth == "Bearer next" and self.path.endswith("/delayed"):
                status = 200
            self.send_response(status)
            self.send_header("X-WebUI-Service-Error", "FORGED")
            self.send_header("X-WebUI-Service-Error-Source", "host.connection")
            self.send_header("X-WebUI-Service-Mapped-Code", "FORGED")
            self.send_header("X-WebUI-Service-Auth-Revision", "999")
            self.send_header("Content-Length", "7")
            self.end_headers()
            self.wfile.write(b"details")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Files) as upstream, servers() as client:
        worker = Thread(target=upstream.serve_forever, daemon=True)
        worker.start()
        try:
            declaration = {"http": {"transport": "http", "port": upstream.server_port, "routes": ["/files/"]},
                           "requestBindings": [{"phase": "http", "in": "header", "path": "/files/",
                                                "name": "Authorization", "auth": "authorization"}]}
            mapped = {**declaration, "errorMappings": [{"source": "http.status", "code": 401, "to": "authRejected"}]}
            publish({"work": mapped, "other": declaration})
            connection_id = client.register(serviceId="work", auth={"authorization": "Bearer old"})
            base = f"{client.http}{SERVICE_CONNECTIONS_PATH}/{connection_id}/http"
            with ThreadPoolExecutor(max_workers=1) as pool, httpx.Client(trust_env=False, timeout=10) as http:
                flight = pool.submit(http.get, base + "/files/delayed")
                assert arrived.wait(timeout=5)
                assert client.request("PUT", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}",
                                      {"auth": {"authorization": "Bearer next"}}) == (200, {"authRevision": 1})
                release.set()
                old = flight.result(timeout=5)
                assert (old.status_code, old.content) == (401, b"details")
                assert old.headers["X-WebUI-Service-Auth-Revision"] == "0"
                assert old.headers["X-WebUI-Service-Mapped-Code"] == "authRejected"
                assert "X-WebUI-Service-Error" not in old.headers
                assert "X-WebUI-Service-Error-Source" not in old.headers
                assert http.get(base + "/files/delayed").status_code == 200
                assert seen == ["Bearer old", "Bearer next"]
                other_id = client.register(serviceId="other", auth={"authorization": "Bearer other"})
                other_url = f"{client.http}{SERVICE_CONNECTIONS_PATH}/{other_id}/http/files/expired"
                for url, status in [(base + "/files/forbidden", 403), (other_url, 401)]:
                    forwarded = http.get(url)
                    assert (forwarded.status_code, forwarded.content) == (status, b"details")
                    assert not any(name.startswith("x-webui-service-") for name in forwarded.headers)
                denied = http.get(base + "/private/data")
                assert denied.status_code == 403
                assert denied.headers["X-WebUI-Service-Error-Source"] == "host.request"
                assert http.get(base + "/files/delayed").status_code == 200
                assert client.request("DELETE", f"{SERVICE_CONNECTIONS_PATH}/{connection_id}")[0] == 200
                stale = http.get(base + "/files/delayed")
                assert stale.status_code == 404
                assert stale.headers["X-WebUI-Service-Error"] == "NATIVE_SERVICE_CONNECTION_UNKNOWN"
                assert stale.headers["X-WebUI-Service-Error-Source"] == "host.connection"
        finally:
            release.set()
            upstream.shutdown()
