"""The Web UI proxy honours every override its ``_proxy_http`` signature accepts.

The signature merges develop's target, path and SSE options with release's
streaming; each option must take effect rather than be accepted and dropped.
"""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


def test_event_stream_case_insensitive_content_type_and_header_dedup(tmp_path):
    """SSE proxy matches parameterized/mixed-case MIME types and strips duplicate Server/Date/Content-Length."""
    from jiuwenswarm.channels.web.app_web import _WebHTTPServer

    assert _WebHTTPServer.request_queue_size >= 128

    release = threading.Event()

    class _ParameterizedSseUpstream(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002 - base signature
            pass

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "Text/Event-Stream; charset=utf-8")
            self.send_header("Content-Length", "99999")
            self.end_headers()
            self.wfile.write(FIRST_EVENT)
            self.wfile.flush()
            release.wait(5)
            self.wfile.write(SECOND_EVENT)

    try:
        with _serve(_ParameterizedSseUpstream) as upstream_port:
            handler = partial(
                type(
                    "_ApiProxy",
                    (_SpaStaticHandler,),
                    {"api_target": f"http://127.0.0.1:{upstream_port}"},
                ),
                directory=str(tmp_path),
            )
            with _serve(handler) as port:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                connection.request("GET", "/api/v1/chat/events")
                response = connection.getresponse()
                assert response.status == 200
                assert response.getheader("Connection") == "close"
                assert response.getheader("Content-Length") is None
                assert len(response.headers.get_all("Server") or []) == 1
                assert len(response.headers.get_all("Date") or []) == 1
                assert response.read(len(FIRST_EVENT)) == FIRST_EVENT
                release.set()
                assert response.read() == SECOND_EVENT
                connection.close()
    finally:
        release.set()
