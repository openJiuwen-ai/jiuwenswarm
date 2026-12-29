# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Same-origin browser transport for the personal Memory Portal."""

from __future__ import annotations

import http.client
import re
from http.cookies import CookieError, SimpleCookie
from typing import TYPE_CHECKING, BinaryIO
from urllib.parse import urlsplit

from jiuwenswarm.common.memory_portal_endpoint import read_portal_port

if TYPE_CHECKING:
    from jiuwenswarm.channels.web.app_web import _SpaStaticHandler

CONNECT_TIMEOUT = 5
PAGE_TIMEOUT = 30
API_TIMEOUT = 300
MAX_BODY_BYTES = 4 * 1024 * 1024
STREAM_CHUNK_BYTES = 64 * 1024
PORTAL_DOCUMENT_CSP = (
    "sandbox allow-scripts allow-same-origin allow-forms allow-modals allow-downloads; "
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; connect-src 'self'; "
    "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
)
_RESPONSE_HEADERS = frozenset({
    "content-type", "content-disposition", "content-encoding", "set-cookie",
    "accept-ranges", "content-range", "retry-after",
})
_VIDEO_RESOURCE = r"/v1/portal-videos/resources/[a-zA-Z0-9_-]{1,128}"
_VIDEO_ROUTES = (
    (r"/v1/portal-audios/capabilities", frozenset({"GET"})),
    (r"/v1/portal-audios/memories", frozenset({"GET"})),
    (r"/v1/portal-audios/uploads/[a-f0-9-]{36}", frozenset({"PUT"})),
    (r"/v1/portal-audios/(?:original|evidence)/[a-f0-9-]{36}", frozenset({"GET"})),
    (r"/v1/portal-images/capabilities", frozenset({"GET"})),
    (r"/v1/portal-images/memories", frozenset({"GET"})),
    (r"/v1/portal-images/uploads/[a-fA-F0-9-]{32,36}", frozenset({"PUT"})),
    (r"/v1/portal-images/preview/[a-f0-9]{64}/[a-f0-9]{32}", frozenset({"GET"})),
    (r"/v1/portal-videos/capabilities", frozenset({"GET"})),
    (r"/v1/portal-videos/settings", frozenset({"GET", "POST"})),
    (r"/v1/portal-videos/resources", frozenset({"GET", "POST"})),
    (_VIDEO_RESOURCE, frozenset({"GET"})),
    (rf"{_VIDEO_RESOURCE}/content", frozenset({"PUT"})),
    (rf"{_VIDEO_RESOURCE}/(?:category|ingest|forget|preview|sprite-preview|storyboard)", frozenset({"POST"})),
    (rf"{_VIDEO_RESOURCE}/media/(?:original|poster)", frozenset({"GET"})),
    (rf"{_VIDEO_RESOURCE}/media/(?:sprite|frame)/[a-zA-Z0-9_-]{{1,128}}", frozenset({"GET"})),
)


def is_portal_page(path: str) -> bool:
    return path in {"/portal", "/portal/"}


def _has_dot_segment(path: str) -> bool:
    return any(segment in {".", ".."} for segment in path.split("/"))


def _video_methods(path: str) -> frozenset[str] | None:
    for pattern, methods in _VIDEO_ROUTES:
        if re.fullmatch(pattern, path):
            return methods
    return None


def _request_headers(handler: _SpaStaticHandler, port: int) -> dict[str, str]:
    # Allowlist headers: never promote Swarm credentials to Memory service access.
    headers = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}",
               "X-Memory-Portal-Browser": "1"}
    for key in ("Content-Type", "X-Memory-Portal-Session", "Range"):
        values = handler.headers.get_all(key, [])
        if len(values) > 1:
            raise ValueError("Duplicate Portal request header")
        if values:
            headers[key] = values[0]
    # Standalone Portal sessions may use cookies; never forward host login cookies.
    cookies = SimpleCookie()
    try:
        cookies.load(handler.headers.get("Cookie", ""))
    except CookieError:
        raise ValueError("Invalid Portal cookies") from None
    selected = [cookie.OutputString() for name, cookie in cookies.items() if name.startswith("memory_portal_")]
    if selected:
        headers["Cookie"] = "; ".join(selected)
    return headers


def _content_length(handler: _SpaStaticHandler, *, maximum: int | None = MAX_BODY_BYTES) -> int:
    if handler.headers.get("Transfer-Encoding"):
        raise ValueError("Transfer-Encoding is not supported")
    lengths = handler.headers.get_all("Content-Length", [])
    if len(lengths) > 1 or (handler.command == "PUT" and len(lengths) != 1):
        raise ValueError("Invalid Content-Length")
    length = int(lengths[0]) if lengths else 0
    if length < 0 or (maximum is not None and length > maximum):
        raise ValueError("Invalid Portal request size")
    return length


def _body(handler: _SpaStaticHandler) -> bytes:
    length = _content_length(handler)
    if handler.command != "POST" and length:
        raise ValueError("Unexpected request body")
    body = handler.rfile.read(length)
    if len(body) != length:
        raise ValueError("Incomplete request body")
    return body


class _UploadBody:
    """Read exactly the declared upload length without buffering a video."""

    def __init__(self, source: BinaryIO, length: int) -> None:
        self._source = source
        self._remaining = length

    def read(self, size: int = -1) -> bytes:
        if self._remaining == 0 or size == 0:
            return b""
        limit = STREAM_CHUNK_BYTES if size < 0 else min(size, STREAM_CHUNK_BYTES)
        data = self._source.read(min(self._remaining, limit))
        if not data:
            raise ValueError("Incomplete Portal upload")
        self._remaining -= len(data)
        return data


def _error(handler: _SpaStaticHandler, status: int, code: str, message: str) -> None:
    handler.write_portal_error(status, code, message)


def _response_headers(handler: _SpaStaticHandler, response: http.client.HTTPResponse, length: int | None) -> None:
    handler.send_response(response.status)
    for key, value in response.getheaders():
        if key.lower() not in _RESPONSE_HEADERS:
            continue
        if key.lower() == "set-cookie" and not value.startswith("memory_portal_"):
            continue
        handler.send_header(key, value)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    if length is not None:
        handler.send_header("Content-Length", str(length))
    handler.end_headers()


def _forward(
    handler: _SpaStaticHandler, port: int, path: str, timeout: float, *, stream_response: bool = False,
) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=CONNECT_TIMEOUT)
    response_started = False
    try:
        upload = handler.command == "PUT"
        handler.connection.settimeout(timeout if upload or stream_response else PAGE_TIMEOUT)
        headers = _request_headers(handler, port)
        if upload:
            # Memory validates the resource's declared size and its configured upload limit.
            length = _content_length(handler, maximum=None)
            headers["Content-Length"] = str(length)
            body = _UploadBody(handler.rfile, length)
        else:
            body = _body(handler)
        connection.connect()
        connection.sock.settimeout(timeout)
        connection.request(handler.command, path, body=body, headers=headers)
        response = connection.getresponse()
        if stream_response:
            raw_length = response.getheader("Content-Length")
            length = int(raw_length) if raw_length is not None else None
            response_started = True
            _response_headers(handler, response, length)
            while True:
                data = response.read(STREAM_CHUNK_BYTES)
                if not data:
                    break
                handler.wfile.write(data)
        else:
            data = response.read()
            response_started = True
            _response_headers(handler, response, len(data))
            if handler.command != "HEAD":
                handler.wfile.write(data)
    except ValueError:
        if not response_started:
            _error(handler, 400, "invalid_request", "Invalid Memory Portal request")
    except TimeoutError:
        if not response_started:
            _error(handler, 504, "portal_timeout", "Memory Portal request timed out; check the result before retrying")
    except (OSError, http.client.HTTPException):
        if not response_started:
            _error(handler, 502, "portal_unavailable", "Could not connect to Memory Portal")
    finally:
        connection.close()


def dispatch_portal_proxy(handler: _SpaStaticHandler, *, same_origin: bool) -> bool:
    """Forward fixed browser routes; Memory still authorizes the session and verb."""
    path = urlsplit(handler.path).path
    if not (is_portal_page(path) or path.startswith(("/portal/", "/v1/"))):
        return False
    from jiuwenswarm.enterprise import is_enterprise

    if is_enterprise():
        return False
    # Close rejected requests too: their bodies may not have been consumed.
    handler.close_connection = True
    # Reject dot segments before an HTTP client can normalize them into a different route.
    if _has_dot_segment(path):
        _error(handler, 404, "not_found", "Portal route not found")
        return True
    if not same_origin:
        _error(handler, 403, "forbidden", "Portal requests must use the Swarm page origin")
        return True
    if handler.portal_access_denied():
        return True
    asset = re.fullmatch(r"/portal/(?:assets/)?[a-zA-Z0-9_.-]+", path)
    api = re.fullmatch(r"/v1/[a-z_]+", path)
    is_read = is_portal_page(path) or asset is not None
    is_write = path == "/portal/api/bootstrap" or api is not None
    video_methods = _video_methods(path)
    if not (is_read or is_write or video_methods):
        _error(handler, 404, "not_found", "Portal route not found")
        return True
    methods = video_methods if video_methods else ({"GET", "HEAD"} if is_read else {"POST"})
    if handler.command not in methods:
        _error(handler, 405, "method_not_allowed", "Portal method not allowed")
        return True
    port = read_portal_port()
    if port is None:
        _error(handler, 503, "portal_unavailable", "Memory Portal is not running")
        return True
    _forward(
        handler, port, handler.path, API_TIMEOUT if api or video_methods else PAGE_TIMEOUT,
        stream_response=bool(video_methods and ("/media/" in path or "/preview/" in path or "/original/" in path)),
    )
    return True
