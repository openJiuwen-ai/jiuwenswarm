# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One-shot HTTP requests for the current WebUI publication. No connection or credential registry."""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, unquote_plus, urlencode

from jiuwenswarm.extensions_v2.management.webui_package_manager import published_package

if TYPE_CHECKING:
    from jiuwenswarm.channels.web.app_web import _SpaStaticHandler

_HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
_MAX_BODY_BYTES = 16 * 1024 * 1024
_HTTP_TIMEOUT_SECONDS = 30
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9-])?")
_REQUEST_FIELDS = {"packageId", "version", "activation", "serviceId", "host", "auth", "method", "path", "body"}


class NativeServiceDenied(ValueError):
    """The request has no matching published service permission."""


def service_hostname(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 253:
        raise NativeServiceDenied
    try:
        address = ipaddress.ip_address(value)
    except ValueError as address_error:
        try:
            # The codec raises on empty labels and on characters IDNA prohibits.
            host = value.encode("idna").decode("ascii").lower().rstrip(".")
        except UnicodeError as exc:
            raise NativeServiceDenied from exc
        if not all(_HOST_LABEL.fullmatch(part) for part in host.split(".")):
            raise NativeServiceDenied from address_error
        return host
    if getattr(address, "scope_id", None):
        raise NativeServiceDenied
    return str(address)


def service_auth(value: object, keys: set[str], header_keys: set[str]) -> dict[str, str]:
    """Accept only credentials bound to the current route, with Latin-1 values for HTTP headers."""
    if not isinstance(value, dict) or set(value) != keys:
        raise NativeServiceDenied
    for name, secret in value.items():
        if not isinstance(secret, str) or not 1 <= len(secret) <= 8192:
            raise NativeServiceDenied
        if any(ord(char) < 32 or ord(char) == 127 for char in secret):
            raise NativeServiceDenied
        if name in header_keys:
            try:
                secret.encode("latin-1")
            except UnicodeEncodeError as exc:
                raise NativeServiceDenied from exc
    return dict(value)


def _policy(publication: Path, request: dict) -> dict:
    fields = ("packageId", "version", "activation", "serviceId")
    if set(request) - _REQUEST_FIELDS or any(
        not isinstance(request.get(key), str) or not 1 <= len(request[key]) <= 256 for key in fields
    ):
        raise NativeServiceDenied
    package = published_package(
        publication, request["packageId"], request["version"], activation=request["activation"],
    )
    service = package and package.get("services", {}).get(request["serviceId"])
    if not service or "http" not in service:
        raise NativeServiceDenied
    return service


def _route(path: object, routes: list[str]) -> tuple[str, str]:
    if not isinstance(path, str) or not path.startswith("/") or "#" in path:
        raise NativeServiceDenied
    if not path.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in path):
        raise NativeServiceDenied
    route, _, query = path.partition("?")
    if 1 + query.count("&") > 1024:
        raise NativeServiceDenied
    decoded = unquote(route, errors="strict")
    if any(part in decoded for part in ("%", "?", "#", "\\", ";", "//")):
        raise NativeServiceDenied
    if any(ord(c) < 32 or ord(c) == 127 for c in decoded) or {".", ".."}.intersection(decoded.split("/")):
        raise NativeServiceDenied
    if not any(decoded.startswith(prefix) for prefix in routes):
        raise NativeServiceDenied
    return decoded, query


def _bind_query(query: str, bindings: dict[str, str]) -> str:
    """Replace each bound name once at its first position, leaving other fields verbatim."""
    pending = bindings.copy()
    fields = []
    for field in query.split("&") if query else ():
        name = unquote_plus(field.partition("=")[0])
        if name not in bindings:
            fields.append(field)
        elif name in pending:
            fields.append(urlencode({name: pending.pop(name)}))
    if pending:
        fields.append(urlencode(pending))
    return "&".join(fields)


def prepare_http(request: dict, policy: dict) -> tuple[str, dict[str, str], bytes | None]:
    path, query = _route(request.get("path"), policy["http"]["routes"])
    bindings = [rule for rule in policy.get("requestBindings", ())
                if rule["phase"] == "http" and path.startswith(rule["path"])]
    keys = {rule["auth"] for rule in bindings}
    provided = request.get("auth")
    auth = service_auth(provided, keys, {rule["auth"] for rule in bindings if rule["in"] == "header"})
    headers = {}
    query_bindings = {}
    body = request.get("body")
    for rule in bindings:
        name, value = rule["name"], auth[rule["auth"]]
        if rule["in"] == "header":
            headers[name] = value
        elif rule["in"] == "query":
            query_bindings[name] = value
        else:
            if not isinstance(body, dict):
                raise NativeServiceDenied
            body[name] = value
    payload = None
    if "body" in request:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body, allow_nan=False).encode("utf-8")
        if len(payload) > _MAX_BODY_BYTES:
            raise NativeServiceDenied
    target = request["path"]
    if query_bindings:
        target = target.partition("?")[0] + "?" + _bind_query(query, query_bindings)
    return target, headers, payload


def read_service_body(handler: _SpaStaticHandler, limit: int) -> object:
    """Read one bounded JSON request with an unambiguous length."""
    lengths = handler.headers.get_all("Content-Length", [])
    if (handler.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
            or handler.headers.get_content_type() != "application/json"):
        raise NativeServiceDenied
    length = int(lengths[0])
    if not 0 < length <= limit:
        raise NativeServiceDenied
    return json.loads(handler.rfile.read(length))


def forward_request(handler: _SpaStaticHandler, publication: Path) -> tuple[int, bytes]:
    """Apply only this request's declared bindings and return no upstream headers or redirects."""
    request = read_service_body(handler, _MAX_BODY_BYTES)
    if not isinstance(request, dict) or request.get("method") not in _HTTP_METHODS:
        raise NativeServiceDenied
    policy = _policy(publication, request)
    target = policy["http"]
    host = service_hostname(request.get("host"))
    path, headers, payload = prepare_http(request, policy)
    client = http.client.HTTPSConnection if target["transport"] == "https" else http.client.HTTPConnection
    conn = client(host, target["port"], timeout=_HTTP_TIMEOUT_SECONDS)
    try:
        conn.request(request["method"], path, body=payload, headers=headers)
        response = conn.getresponse()
        if not 200 <= response.status <= 599:
            raise http.client.HTTPException("Invalid service response status")
        data = response.read(_MAX_BODY_BYTES + 1)
        if len(data) > _MAX_BODY_BYTES or response.length:
            raise http.client.HTTPException("Invalid service response length")
        # Do not hold the publication lock over the network or deliver a retired activation's response.
        if _policy(publication, request) != policy:
            raise NativeServiceDenied
        return response.status, data
    finally:
        conn.close()
