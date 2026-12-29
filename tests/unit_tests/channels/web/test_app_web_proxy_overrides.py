"""The Web UI proxy honours every override its ``_proxy_http`` signature accepts.

The signature merges develop's target, path and SSE options with release's
streaming; each option must take effect rather than be accepted and dropped.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

import pytest

from jiuwenswarm.channels.web.app_web import _SpaStaticHandler

FIRST_EVENT = b"data: one\n\n"
SECOND_EVENT = b"data: two\n\n"


@contextmanager
def _serve(handler) -> Iterator[int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _upstream(seen: list[dict], *, events: threading.Event | None = None):
    """A backend that records each request; with ``events`` it answers with an event stream."""

    class _Upstream(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002 - base signature
            pass

        def _respond_ok(self) -> None:
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            seen.append({"path": self.path, "host": self.headers.get("Host")})
            if events is None:
                self._respond_ok()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(FIRST_EVENT)
            self.wfile.flush()
            events.wait(5)
            self.wfile.write(SECOND_EVENT)

        def do_POST(self) -> None:  # noqa: N802
            seen.append({"path": self.path, "surface": self.headers.get_all("X-Jiuwen-Web-Surface") or []})
            self._respond_ok()

    return _Upstream


@contextmanager
def _proxy(api_port: int, directory: Path, **overrides) -> Iterator[int]:
    """A Web UI server whose every GET/POST goes through ``_proxy_http(**overrides)``."""

    class _Proxy(_SpaStaticHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002 - base signature
            pass

        def do_GET(self) -> None:  # noqa: N802
            self._proxy_http(**overrides)

        def do_POST(self) -> None:  # noqa: N802
            self._proxy_http(**overrides)

    _Proxy.api_target = f"http://127.0.0.1:{api_port}"
    with _serve(partial(_Proxy, directory=str(directory))) as port:
        yield port


def test_a_target_override_sends_the_request_to_that_backend(tmp_path):
    default_seen: list[dict] = []
    other_seen: list[dict] = []
    with _serve(_upstream(default_seen)) as default_port, _serve(_upstream(other_seen)) as other_port:
        with _proxy(default_port, tmp_path, target=f"http://127.0.0.1:{other_port}", path="/api/login") as port:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request("GET", "/idp/login")
            response = connection.getresponse()
            assert response.status == 200 and response.read() == b"ok"
            connection.close()
    assert default_seen == [], "the default backend is not used when a target is given"
    assert [item["path"] for item in other_seen] == ["/api/login"]


def test_proxy_keeps_public_host_for_registered_callback_selection(tmp_path):
    seen: list[dict] = []
    with _serve(_upstream(seen)) as upstream_port:
        with _proxy(upstream_port, tmp_path) as port:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request("GET", "/idp/me")
            assert connection.getresponse().status == 200
            connection.close()
    assert seen[0]["host"] == f"127.0.0.1:{port}"


@pytest.mark.parametrize(
    ("path", "content_type", "connection", "expected_timeout"),
    [
        ("/gateway-api/v1/chat/completions", "text/event-stream", "keep-alive", 60),
        ("/gateway-api/v1/chat/completions?stream=true", "text/event-stream", "close", 60),
        ("/gateway-api/v1/chat/completions", "application/json", "close", 30),
        ("/gateway-api/v1/events", "text/event-stream", "close", 30),
    ],
)
def test_only_chat_sse_extends_the_body_timeout(monkeypatch, path, content_type, connection, expected_timeout):
    """Exercise HTTPConnection.getresponse() with and without socket detachment."""
    handler = object.__new__(_SpaStaticHandler)
    handler.raw_requestline = f"POST {path} HTTP/1.1\r\n".encode()
    handler.rfile = BytesIO(b"Host: localhost\r\n\r\n")
    handler.client_address = ("127.0.0.1", 0)
    handler.wfile = BytesIO()
    assert handler.parse_request()

    upstream, gateway = socket.socketpair()
    with upstream, gateway:
        def connect(conn):
            upstream.settimeout(conn.timeout)
            conn.sock = upstream

        monkeypatch.setattr(http.client.HTTPConnection, "connect", connect)
        gateway.sendall(
            f"HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\nConnection: {connection}\r\n"
            f"Content-Length: {len(FIRST_EVENT)}\r\n\r\n".encode() + FIRST_EVENT
        )
        handler._proxy_http(target="http://gateway", stream_sse=True)
        assert handler.wfile.getvalue().endswith(FIRST_EVENT)
        assert upstream.gettimeout() == expected_timeout


def test_an_event_stream_is_forwarded_as_it_arrives_and_then_closed(tmp_path):
    seen: list[dict] = []
    release = threading.Event()
    try:
        with _serve(_upstream(seen, events=release)) as upstream_port:
            with _proxy(upstream_port, tmp_path, stream_sse=True) as port:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                connection.request("GET", "/api/events")
                response = connection.getresponse()
                assert response.getheader("Connection") == "close", "a stream without length ends with the connection"
                assert response.read(len(FIRST_EVENT)) == FIRST_EVENT, "the first event arrives before the stream ends"
                release.set()
                assert response.read() == SECOND_EVENT
                connection.close()
    finally:
        release.set()


def test_post_with_malformed_content_length_returns_400(tmp_path):
    """A non-numeric Content-Length on a POST is rejected with 400 before reaching upstream."""
    seen: list[dict] = []
    with _serve(_upstream(seen)) as upstream_port:
        with _proxy(upstream_port, tmp_path) as port:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request(
                "POST", "/api/data",
                body=b"whatever",
                headers={"Content-Length": "abc"},
            )
            response = connection.getresponse()
            assert response.status == 400, "malformed Content-Length must yield 400"
            payload = json.loads(response.read())
            assert payload == {"error": "invalid_content_length"}
            connection.close()
    assert seen == [], "the upstream must not be contacted when Content-Length is invalid"


def test_post_with_negative_content_length_returns_400(tmp_path):
    """A negative Content-Length on a POST is rejected with 400 before reaching upstream."""
    seen: list[dict] = []
    with _serve(_upstream(seen)) as upstream_port:
        with _proxy(upstream_port, tmp_path) as port:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request(
                "POST", "/api/data",
                body=b"whatever",
                headers={"Content-Length": "-5"},
            )
            response = connection.getresponse()
            assert response.status == 400, "negative Content-Length must yield 400"
            payload = json.loads(response.read())
            assert payload == {"error": "invalid_content_length"}
            connection.close()
    assert seen == [], "the upstream must not be contacted when Content-Length is negative"
