# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Same-origin browser transport for the personal Memory Portal."""

from __future__ import annotations

import http.client
import re
from http.cookies import CookieError, SimpleCookie
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from jiuwenswarm.common.memory_portal_endpoint import read_portal_port

if TYPE_CHECKING:
    from jiuwenswarm.channels.web.app_web import _SpaStaticHandler

CONNECT_TIMEOUT = 5
PAGE_TIMEOUT = 30
API_TIMEOUT = 300
MAX_BODY_BYTES = 4 * 1024 * 1024
PORTAL_DOCUMENT_CSP = (
    "sandbox allow-scripts allow-same-origin allow-forms allow-modals allow-downloads; "
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; "
    "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
)
_RESPONSE_HEADERS = frozenset({"content-type", "content-disposition", "content-encoding", "set-cookie"})


def is_portal_page(path: str) -> bool:
    return path in {"/portal", "/portal/"}


def _has_dot_segment(path: str) -> bool:
    return any(segment in {".", ".."} for segment in path.split("/"))


def _request_headers(handler: _SpaStaticHandler, port: int) -> dict[str, str]:
    # Allowlist headers: never promote Swarm credentials to Memory service access.
    headers = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}",
               "X-Memory-Portal-Browser": "1"}
    for key in ("Content-Type", "X-Memory-Portal-Session"):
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


def _body(handler: _SpaStaticHandler) -> bytes:
    if handler.headers.get("Transfer-Encoding"):
        raise ValueError("Transfer-Encoding is not supported")
    lengths = handler.headers.get_all("Content-Length", [])
    if len(lengths) > 1:
        raise ValueError("Invalid Content-Length")
    length = int(lengths[0]) if lengths else 0
    if not 0 <= length <= MAX_BODY_BYTES:
        raise ValueError("Invalid Portal request size")
    if handler.command != "POST" and length:
        raise ValueError("Unexpected request body")
    body = handler.rfile.read(length)
    if len(body) != length:
        raise ValueError("Incomplete request body")
    return body


def _error(handler: _SpaStaticHandler, status: int, code: str, message: str) -> None:
    handler.write_portal_error(status, code, message)


def _forward(handler: _SpaStaticHandler, port: int, path: str, timeout: float) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=CONNECT_TIMEOUT)
    try:
        handler.connection.settimeout(PAGE_TIMEOUT)
        headers = _request_headers(handler, port)
        body = _body(handler)
        connection.connect()
        connection.sock.settimeout(timeout)
        connection.request(handler.command, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
    except ValueError:
        _error(handler, 400, "invalid_request", "Invalid Memory Portal request")
        return
    except TimeoutError:
        _error(handler, 504, "portal_timeout", "Memory Portal request timed out; check the result before retrying")
        return
    except (OSError, http.client.HTTPException):
        _error(handler, 502, "portal_unavailable", "Could not connect to Memory Portal")
        return
    finally:
        connection.close()
    handler.send_response(response.status)
    for key, value in response.getheaders():
        if key.lower() not in _RESPONSE_HEADERS:
            continue
        if key.lower() == "set-cookie" and not value.startswith("memory_portal_"):
            continue
        handler.send_header(key, value)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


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
    if not (is_read or is_write):
        _error(handler, 404, "not_found", "Portal route not found")
        return True
    if handler.command not in ({"GET", "HEAD"} if is_read else {"POST"}):
        _error(handler, 405, "method_not_allowed", "Portal method not allowed")
        return True
    port = read_portal_port()
    if port is None:
        _error(handler, 503, "portal_unavailable", "Memory Portal is not running")
        return True
    _forward(handler, port, handler.path, API_TIMEOUT if api else PAGE_TIMEOUT)
    return True
