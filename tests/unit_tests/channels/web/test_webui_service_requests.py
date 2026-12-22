# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Published HTTP declarations and one-shot WebUI requests without a running Gateway."""

import http.client
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jiuwenswarm.channels.web.app_web import SERVICE_REQUESTS_PATH, _SpaStaticHandler
from jiuwenswarm.extensions_v2.management.webui_package_manager import (
    WebUIPackageError,
    WebUIPackageManager,
    published_package,
    read_webui_package,
)


class _Web(_SpaStaticHandler):
    def log_message(self, format, *args):
        pass


@contextmanager
def _server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=3)


def _write_package(root, services, *, entry=True):
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "index.js").write_text("export function register() {}", encoding="utf-8")
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": "test.services", "version": "1.0.0", "domain": "webui"},
        "frontend": {} if services is None else {"services": services},
        "appearance": {"identity": {"name": "Demo"}},
    }
    if entry:
        manifest["frontend"]["entry"] = "assets/index.js"
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _binding(position="header", name="Authorization", path="/account/logout"):
    return {"phase": "http", "in": position, "auth": "token", "name": name, "path": path}


def _iam(port):
    return {
        "http": {"transport": "http", "port": port, "routes": ["/account/"]},
        "requestBindings": [_binding()],
    }


@pytest.mark.parametrize("services", [
    {}, {"s": {}}, {"local": {"transport": "local"}}, {"s": {**_iam(443), "url": "https://other.invalid"}},
    {"s": {**_iam(443), "transport": "ws"}}, {"s": {"transport": "wss", "port": 443}},
    {"s": {**_iam(443), "errorMappings": []}},
    {"s": _iam(True)}, {"s": _iam(65536)}, {"s": _iam(0)},
    {"s": {"http": {"transport": "ftp", "port": 443, "routes": ["/account/"]}}},
    {"s": {"http": {"transport": "https", "port": 443, "routes": ["/a", "/a"]}}},
    {"s": {"http": {"transport": "https", "port": 443, "routes": ["/a/../"]}}},
    {"s": {**_iam(443), "requestBindings": [_binding(path="/outside")]}},
    {"s": {**_iam(443), "requestBindings": [_binding(), _binding(name="authorization")]}},
    {"s": {**_iam(443), "requestBindings": [_binding(name="Host")]}},
    {"s": {**_iam(443), "requestBindings": [_binding("unknown")]}},
    {"s": {**_iam(443), "requestBindings": [{"phase": "ws", "in": "header", "auth": "token", "name": "X-Key"}]}},
    {f"s{i}": _iam(443) for i in range(17)},
])
def test_invalid_declarations_never_publish(tmp_path, services):
    _write_package(tmp_path, services)
    with pytest.raises(WebUIPackageError):
        read_webui_package(tmp_path)


@pytest.mark.parametrize("with_services", [False, True])
def test_legacy_service_field_is_not_an_alias(tmp_path, with_services):
    _write_package(tmp_path, {"iam": _iam(443)} if with_services else None)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["frontend"]["nativeServices"] = {"other": _iam(8090)}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(WebUIPackageError, match="Unknown WebUI frontend field"):
        read_webui_package(tmp_path)


def test_services_require_a_module(tmp_path):
    _write_package(tmp_path, {"iam": _iam(443)}, entry=False)
    with pytest.raises(WebUIPackageError):
        read_webui_package(tmp_path)


@pytest.fixture()
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_WEBUI_BASE_PATH", "/portal")
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "launch")
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    seen = []

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            seen.append((self.command, self.path, dict(self.headers), json.loads(data) if data else None))
            status = 404 if self.path == "/health" else 200
            if self.path.startswith("/account/status/"):
                status = int(self.path.rsplit("/", 1)[1])
            if self.path == "/account/disconnect":
                return
            if self.path == "/account/retire":
                manager.publish_managed({}, commit=lambda: None)
            self.send_response(status)
            self.send_header("X-WebUI-Service-Response", "299")
            self.send_header("X-WebUI-Service-Error", "not-a-host-error")
            self.send_header("Set-Cookie", "other=value")
            self.send_header("Location", "/account/unexpected")
            self.end_headers()
            if self.command != "HEAD" and status != 204:
                self.wfile.write(b"missing" if status == 404 else b'{"ok":true}')

        do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_GET

        def log_message(self, format, *args):
            pass

    with _server(Upstream) as upstream, _server(_Web) as web:
        services = {
            "device": {"http": {"transport": "http", "port": upstream, "routes": ["/health"]}},
            "iam": _iam(upstream),
        }
        services["iam"]["requestBindings"].extend([
            _binding("query", "param", "/account/update"),
            _binding("body", "field", "/account/update"),
        ])
        root = tmp_path / "extension_pkgs" / "test.services" / "1.0.0"
        _write_package(root, services)
        manager = WebUIPackageManager(tmp_path, host_version="0.2.10")
        manager.publish_managed({"test.services": root}, commit=lambda: None)
        pkg = published_package(manager.publication, "test.services", "1.0.0")
        assert pkg["services"] == services
        assert "nativeServices" not in pkg
        payload = {
            "packageId": pkg["id"], "version": pkg["version"], "activation": pkg["activation"],
            "serviceId": "iam", "host": "127.0.0.1", "method": "POST", "path": "/account/login", "auth": {},
        }

        def request(changes=None, *, path=SERVICE_REQUESTS_PATH, headers=None, method="POST", raw=None):
            client = http.client.HTTPConnection("127.0.0.1", web, timeout=4)
            fields = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{web}"}
            try:
                data = raw if raw is not None else json.dumps({**payload, **(changes or {})})
                client.request(method, path, data, headers={**fields, **(headers or {})})
                response = client.getresponse()
                return response.status, response.headers, response.read()
            finally:
                client.close()

        yield request, seen, manager


@pytest.mark.parametrize("vite", [False, True])
def test_plugin_http_without_gateway(service, monkeypatch, vite):
    request, seen, _ = service
    monkeypatch.setattr(_Web, "vite_managed", vite)
    status, headers, body = request(
        {"serviceId": "device", "path": "/health", "method": "GET"},
        path="/portal" + SERVICE_REQUESTS_PATH,
    )
    assert (status, body) == (200, b"missing")
    assert headers["X-WebUI-Service-Response"] == "404"
    assert headers["Cache-Control"] == "no-store"
    assert not headers.get("X-WebUI-Service-Error")
    assert not headers.get("Set-Cookie") and not headers.get("Location")
    for action in ("login", "refresh", "logout"):
        auth = {"token": "example"} if action == "logout" else {}
        status, headers, body = request({"path": f"/account/{action}", "auth": auth, "body": {"action": action}},
                                        headers={"Cookie": "host=only", "Authorization": "host-only"})
        assert status == 200 and headers["X-WebUI-Service-Response"] == "200" and json.loads(body) == {"ok": True}
        assert seen[-1][2].get("Authorization") == auth.get("token")
        assert "Cookie" not in seen[-1][2]
        assert seen[-1][3] == {"action": action}
    status, headers, body = request({"path": "/account/login", "method": "HEAD"})
    assert (status, headers["X-WebUI-Service-Response"], body) == (200, "200", b"")
    assert len(seen) == 5


@pytest.mark.parametrize("device_status", [204, 301, 302, 401, 403, 404, 407, 421, 500, 502, 599])
def test_device_status_is_data_not_the_browser_response_status(service, device_status):
    request, seen, _ = service
    path = f"/account/status/{device_status}"
    status, headers, body = request({"path": path, "body": {"action": "once"}})
    assert status == 200
    assert headers.get_all("X-WebUI-Service-Response") == [str(device_status)]
    assert not headers.get("X-WebUI-Service-Error")
    assert not headers.get("Set-Cookie") and not headers.get("Location")
    assert body == {204: b"", 404: b"missing"}.get(device_status, b'{"ok":true}')
    assert [(method, target, data) for method, target, _, data in seen] == [("POST", path, {"action": "once"})]


def test_missing_device_response_is_a_host_error_without_retry(service):
    request, seen, _ = service
    status, headers, body = request({"path": "/account/disconnect"})
    assert (status, headers["X-WebUI-Service-Error"], body) == (502, "NATIVE_SERVICE_UNAVAILABLE", b"")
    assert not headers.get("X-WebUI-Service-Response")
    assert len(seen) == 1


def test_bindings_override_only_the_current_request(service):
    request, seen, _ = service
    change = {"method": "PUT", "path": "/account/update?param=ignored&keep=good", "auth": {"token": "bound"},
              "body": {"field": "ignored", "keep": 1}}
    assert request(change)[0] == 200
    assert seen[-1][0:2] == ("PUT", "/account/update?param=bound&keep=good")
    assert seen[-1][3] == {"field": "bound", "keep": 1}
    assert request({"path": "/account/login"})[0] == 200
    assert seen[-1][1] == "/account/login" and seen[-1][3] is None


@pytest.mark.parametrize("path,auth", [
    ("/account/login?q=hello%20world&flag&sort=a,b&param=free&empty=&q=%2f&&", {}),
    ("/account/login?", {}),
    ("/account/logout?a=b+c&flag&b=%2B", {"token": "bound"}),
])
def test_without_query_bindings_the_device_receives_the_original_path(service, path, auth):
    request, seen, _ = service
    assert request({"path": path, "auth": auth})[0] == 200
    assert seen[0][1] == path


@pytest.mark.parametrize("query,expected", [
    ("?q=hello%20world&%70aram=old&flag&param&sort=a,b&par%61m=&empty=&q=%2f&&",
     "?q=hello%20world&param=a%2Bb+%26c&flag&sort=a,b&empty=&q=%2f&&"),
    ("?flag&Param=keep&empty=", "?flag&Param=keep&empty=&param=a%2Bb+%26c"),
    ("", "?param=a%2Bb+%26c"),
])
def test_query_binding_replaces_only_matching_fields_once(service, query, expected):
    request, seen, _ = service
    change = {"path": "/account/update" + query, "auth": {"token": "a+b &c"}, "body": {}}
    assert request(change)[0] == 200
    assert seen[0][1] == "/account/update" + expected


@pytest.mark.parametrize("endpoint,auth", [("login", {}), ("update", {"token": "bound"})])
def test_query_field_limit_applies_before_binding(service, endpoint, auth):
    request, seen, _ = service
    path = f"/account/{endpoint}?" + "param&" * 1023 + "flag"
    assert request({"path": path, "auth": auth, "body": {}})[0] == 200
    assert request({"path": path + "&extra", "auth": auth, "body": {}})[0] == 403
    assert len(seen) == 1


def test_rejected_requests_never_contact_upstream(service, monkeypatch):
    request, seen, manager = service
    for change in (
        {"packageId": "other"}, {"activation": "b" * 32}, {"version": "2.0.0"},
        {"serviceId": "unknown"}, {"serviceId": "local"}, {"port": 1}, {"headers": {}},
        {"host": None}, {"host": "http://test.invalid"}, {"host": "invalid:port"},
        {"method": "TRACE"}, {"path": "/other"}, {"path": "/account/../private"},
        {"path": "/account/%2e%2e/private"}, {"path": "/account/a%2fb/../../private"},
        {"path": "/account/%252e%252e/private"}, {"path": "/account/invalid#fragment"},
        {"path": "/account/logout"}, {"path": "/account/logout", "auth": {"token": "x\ny"}},
        {"auth": {"unbound": "no"}}, {"path": "/account/update", "auth": {"token": "x"}, "body": []},
    ):
        status, headers, _ = request(change)
        assert status == 403, change
        assert headers["X-WebUI-Service-Error"] == "NATIVE_SERVICE_DENIED"
        assert not headers.get("X-WebUI-Service-Response")
    for raw in (b"{", b"[]", b"{}"):
        assert request(raw=raw)[0] == 403
    assert request(headers={"Origin": "https://other.invalid"})[0] == 403
    assert request(headers={"Content-Type": "text/plain"})[0] == 403
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "other")
    assert request()[0] == 403
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "launch")
    manager.publish_managed({}, commit=lambda: None)
    assert request()[0] == 403
    assert not seen


@pytest.mark.parametrize("vite", [False, True])
def test_service_access_boundary(service, monkeypatch, vite):
    request, seen, _ = service
    monkeypatch.setattr(_Web, "vite_managed", vite)
    assert request(method="GET")[0] == 404
    assert request(headers={"Connection": "upgrade", "Upgrade": "websocket"})[0] == 404
    assert request(headers={"Host": "remote.invalid", "Origin": "http://remote.invalid"})[0] == 403
    monkeypatch.setattr(_Web, "desktop_token", "locked")
    assert request()[0] == 403
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    assert request()[0] == 404
    assert not seen


def test_retired_activation_cannot_receive_an_inflight_response(service):
    request, seen, _ = service
    status, headers, body = request({"path": "/account/retire"})
    assert status == 403 and headers["X-WebUI-Service-Error"] == "NATIVE_SERVICE_DENIED"
    assert not body and len(seen) == 1


def test_desktop_cookie_authorizes_only_the_host(service, monkeypatch):
    request, seen, _ = service
    monkeypatch.setattr(_Web, "desktop_token", "locked")
    assert request(headers={"Cookie": f"{_Web.desktop_cookie_name}=locked"})[0] == 200
    assert len(seen) == 1 and "Cookie" not in seen[0][2]


@pytest.mark.parametrize("position,first,second", [
    ("header", "Authorization", "authorization"),
    ("query", "user", "user"),
    ("body", "token", "token"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_binding_destinations_are_ambiguous(tmp_path, position, first, second, reverse):
    service = _iam(443)
    broad = _binding(position, first, "/account/")
    narrow = {**_binding(position, second, "/account/logout"), "auth": "other"}
    service["requestBindings"] = [narrow, broad] if reverse else [broad, narrow]
    _write_package(tmp_path, {"service": service})
    with pytest.raises(WebUIPackageError):
        read_webui_package(tmp_path)

    broad["path"] = "/account/login"
    _write_package(tmp_path, {"service": service})
    read_webui_package(tmp_path)
