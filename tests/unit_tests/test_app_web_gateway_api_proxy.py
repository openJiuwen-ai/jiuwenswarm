from __future__ import annotations

from email.message import EmailMessage
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from jiuwenswarm.channels.web.app_web import (
    _inject_user_web_runtime_config,
    _parse_login_auth_simulate,
    _parse_web_request_timeout_seconds,
    _SpaStaticHandler,
)


def _handler(path: str) -> _SpaStaticHandler:
    handler = object.__new__(_SpaStaticHandler)
    handler.path = path
    handler.web_http_target = "http://gateway:19002"
    return handler


def _document_handler(path: str, accept: str, directory: Path) -> _SpaStaticHandler:
    handler = object.__new__(_SpaStaticHandler)
    handler.path = path
    handler.directory = str(directory)
    headers = EmailMessage()
    if accept:
        headers["Accept"] = accept
    handler.headers = headers
    return handler


def test_gateway_api_is_classified_as_gateway_web_http_route() -> None:
    assert _handler("/gateway-api/v1/chat/completions")._is_web_http_route()


@pytest.mark.parametrize(
    "path",
    [
        "/api/ppt-rsi/task-1/download?artifact_id=art_v0",
        "/api/ppt-rsi/task-1/artifacts/art_v0/slides/0/preview?session_id=s1",
        "/api/ppt-rsi/task-1/artifacts/art_v0/slides/0/thumb?session_id=s1",
    ],
)
def test_ppt_rsi_requests_are_forwarded_to_gateway_web_http(path, monkeypatch) -> None:
    handler = _handler(path)
    handler.api_target = "http://gateway:19000"
    captured: list[tuple[str, str]] = []
    monkeypatch.setattr(handler, "_proxy_http", lambda: captured.append((handler.path, handler.api_target)))

    handler.do_GET()

    assert captured == [(path, "http://gateway:19002")]


def test_gateway_api_prefix_is_rewritten_for_upstream(monkeypatch) -> None:
    handler = _handler("/gateway-api/v1/chat/completions?mode=work")
    captured: dict[str, str] = {}

    def proxy_http() -> None:
        captured["path"] = handler.path
        captured["target"] = handler.api_target

    monkeypatch.setattr(handler, "_proxy_http", proxy_http)
    handler._proxy_web_http()

    assert captured == {
        "path": "/api/v1/chat/completions?mode=work",
        "target": "http://gateway:19002",
    }
    assert handler.path == "/gateway-api/v1/chat/completions?mode=work"


@pytest.mark.parametrize(
    ("edition",),
    [("personal",), ("enterprise",)],
)
def test_user_web_runtime_mode_injection_preserves_property_names(
    edition: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frontend_index = (
        Path(__file__).resolve().parents[2]
        / "jiuwenswarm"
        / "channels"
        / "web"
        / "frontend"
        / "index.html"
    ).read_text(encoding="utf-8")

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("WORKSPACE_QUOTA_ENABLED", "true")
    rendered = _inject_user_web_runtime_config(frontend_index)

    assert f"window.__JIUWENSWARM_EDITION__ = '{edition}'" in rendered
    assert "__JIUWENSWARM_EDITION_VALUE__" not in rendered
    assert "window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = 'true'" in rendered
    assert "__JIUWEN_LOGIN_AUTH_SIMULATE_VALUE__" not in rendered
    assert "window.__WORKSPACE_QUOTA_ENABLED__ = 'true'" in rendered
    assert "__WORKSPACE_QUOTA_ENABLED_VALUE__" not in rendered


def test_login_auth_simulate_config_is_strict_and_defaults_to_true() -> None:
    assert _parse_login_auth_simulate(None) is True
    assert _parse_login_auth_simulate("") is True
    assert _parse_login_auth_simulate(" TRUE ") is True
    assert _parse_login_auth_simulate("false") is False
    with pytest.raises(ValueError, match="期望 true 或 false"):
        _parse_login_auth_simulate("yes")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 15), ("", 15), ("  ", 15), ("60", 60), (" 30 ", 30),
     ("0", 15), ("-1", 15), ("1.5", 15), ("NaN", 15), ("Infinity", 15),
     ("2147483", 2147483), ("2147484", 15), ("9" * 100, 15),
     ("';alert(1)//", 15)],
)
def test_request_timeout_validation_and_html_injection(raw, expected) -> None:
    timeout = _parse_web_request_timeout_seconds(raw)
    assert timeout == expected
    document = "window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__ = '__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS_VALUE__';"
    assert _inject_user_web_runtime_config(
        document, request_timeout_seconds=timeout,
    ) == f"window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__ = '{expected}';"


@pytest.mark.parametrize("path", ["/", "/index.html", "/chat/session-1"])
@pytest.mark.parametrize("accept", ["", "text/html"])
def test_all_document_paths_inject_configured_timeout(tmp_path, path, accept):
    (tmp_path / "index.html").write_text(
        "window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__ = '__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS_VALUE__';"
    )

    class Handler(_SpaStaticHandler):
        request_timeout_seconds = 60

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(tmp_path)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = HTTPConnection(*server.server_address, timeout=5)
    try:
        connection.request("GET", path, headers={"Accept": accept} if accept else {})
        response = connection.getresponse()
        assert response.status == 200
        assert "window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__ = '60'" in response.read().decode()
        assert "no-cache" in response.getheader("Cache-Control")
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

def test_document_request_for_root_and_index(tmp_path: Path) -> None:
    assert _document_handler("/", "text/html", tmp_path)._is_document_request()
    assert _document_handler("/index.html", "text/html", tmp_path)._is_document_request()


def test_document_request_skips_when_accept_header_lacks_html(tmp_path: Path) -> None:
    assert not _document_handler("/", "*/*", tmp_path)._is_document_request()
    assert not _document_handler("/", "", tmp_path)._is_document_request()


def test_document_request_treats_spa_routes_as_document(tmp_path: Path) -> None:
    for path in ("/chat", "/agents", "/sessions/123", "/teams"):
        assert _document_handler(path, "text/html", tmp_path)._is_document_request(), path


def test_document_request_serves_existing_static_files_as_is(tmp_path: Path) -> None:
    (tmp_path / "logo.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc.js").write_text("console.log(1)", encoding="utf-8")
    assert not _document_handler("/logo.svg", "text/html", tmp_path)._is_document_request()
    assert not _document_handler(
        "/assets/index-abc.js", "text/html", tmp_path
    )._is_document_request()


def test_document_request_rejects_path_traversal_as_document(tmp_path: Path) -> None:
    assert not _document_handler(
        "/../etc/passwd", "text/html", tmp_path
    )._is_document_request()
