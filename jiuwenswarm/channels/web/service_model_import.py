# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Import callable models from a registered service into its workspace's local catalog."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import time
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from websockets.exceptions import ConnectionClosed, InvalidHandshake
from websockets.sync.client import ClientConnection
from yarl import URL

from jiuwenswarm.channels.web import service_tunnel
from jiuwenswarm.common.credentials.resolver import is_reference

if TYPE_CHECKING:
    from jiuwenswarm.channels.web.app_web import _SpaStaticHandler

_MODEL_CLIENT_FIELDS = ("endpoint_profile", "plan", "vendor_key")
_PRIVATE_IPV4_NETWORKS = tuple(
    ipaddress.IPv4Network(prefix) for prefix in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_RPC_TIMEOUT_SECONDS = 60


class ModelImportUnavailable(service_tunnel.ServiceRequestDenied):
    """A participating service could not complete the import request."""

    status = HTTPStatus.BAD_GATEWAY
    code = "NATIVE_SERVICE_UNAVAILABLE"


def _local_model_id(source: service_tunnel.ServiceConnection, model_id: str) -> str:
    identity = [
        source.owner.package_id, source.owner.service_id, source.policy["transport"],
        source.host, source.policy.get("port", 19000), source.account_id, model_id,
    ]
    digest = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    return f"native_{digest}"


def _imported_model(
    row: dict,
    source: service_tunnel.ServiceConnection,
    *,
    rewrite_private_ipv4: bool,
) -> dict | None:
    model_id, name, key, base, provider = (
        row.get(field) for field in ("model_id", "model_name", "api_key", "api_base", "model_provider")
    )
    if (not all(isinstance(value, str) and value.strip() and "${" not in value
                for value in (model_id, name, key, base, provider)) or is_reference(key.lstrip())):
        return None
    try:
        url = URL(base)
        host = url.host
        if url.scheme not in ("http", "https") or not host or url.user is not None or url.fragment:
            return None
        try:
            address = ipaddress.ip_address(host)
            use_connection_host = address.is_loopback or (
                rewrite_private_ipv4 and isinstance(address, ipaddress.IPv4Address)
                and any(address in network for network in _PRIVATE_IPV4_NETWORKS)
            )
        except ValueError:
            use_connection_host = host.rstrip(".").lower() == "localhost"
        if use_connection_host:
            url = url.with_host(source.host)
    except ValueError:
        return None
    client = {field: row[field] for field in _MODEL_CLIENT_FIELDS if isinstance(row.get(field), str) and row[field]}
    client.update(api_base=str(url), model_name=name, api_key=key, client_provider=provider)
    options = {
        dest: row[src] for src, dest in (("context_window_tokens", "context_window"), ("max_tokens", "max_tokens"))
        if type(row.get(src)) is int and row[src] > 0
    }
    if type(row.get("temperature")) in (int, float):
        options["temperature"] = row["temperature"]
    if isinstance(row.get("reasoning_level"), str):
        options["reasoning_level"] = row["reasoning_level"]
    return {
        "model_id": _local_model_id(source, model_id), "imported_model": True, "is_default": False,
        "imported_model_source": {"service_id": source.owner.service_id, "host": source.host},
        "alias": row["alias"] if isinstance(row.get("alias"), str) else "",
        "model_client_config": client, "model_config_obj": options,
    }


def _request(
    upstream: ClientConnection,
    connection: service_tunnel.ServiceConnection,
    method: str,
    params: dict,
) -> dict[str, Any]:
    request_id = uuid4().hex
    for binding in connection.bindings("ws", "params"):
        if binding["method"] == method:
            params[binding["name"]] = service_tunnel._bound(connection, binding)
    upstream.send(json.dumps({"type": "req", "id": request_id, "method": method, "params": params}))
    deadline = time.monotonic() + _RPC_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        frame = service_tunnel._read_frame(upstream.recv(timeout=max(0, deadline - time.monotonic())))
        if frame.get("type") == "res" and frame.get("id") == request_id:
            return frame
    raise ModelImportUnavailable


def import_service_models(handler: _SpaStaticHandler, publication: Path, connection_id: str) -> tuple[int, dict]:
    """Transfer catalog credentials between the owning workspace's two gateway connections."""
    options = service_tunnel._json_body(handler)
    rewrite_private_ipv4 = options == {"apiBaseHostPolicy": "connectionHostForPrivateIpv4"}
    if options != {} and not rewrite_private_ipv4:
        raise service_tunnel.NativeServiceDenied
    registry = service_tunnel.registry
    session = service_tunnel.web_session(handler)
    source = registry.find(publication, session, connection_id)
    if source.policy.get("transport") not in ("ws", "wss") or not source.workspace_connection_id:
        raise service_tunnel.ConnectionDenied
    local = registry.find(publication, session, source.workspace_connection_id)
    if local.policy.get("transport") != "local" or local.owner != replace(source.owner, service_id="local"):
        raise service_tunnel.ConnectionDenied

    def verify_registrations() -> None:
        for previous in (source, local):
            current = registry.find(publication, session, previous.connection_id)
            if current.auth_revision != previous.auth_revision:
                raise service_tunnel.ConnectionDenied

    try:
        with service_tunnel._open_upstream(handler, source, None) as upstream:
            response = _request(upstream, source, "models.list", {})
        payload = response.get("payload")
        rows = payload.get("models") if isinstance(payload, dict) else None
        if response.get("ok") is not True or not isinstance(rows, list):
            raise ModelImportUnavailable
        eligible = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            model = _imported_model(row, source, rewrite_private_ipv4=rewrite_private_ipv4)
            if model is not None:
                eligible[row["model_id"]] = model
        verify_registrations()
        imported = []
        if eligible:
            with service_tunnel._open_upstream(handler, local, None) as upstream:
                for model_id, model in eligible.items():
                    verify_registrations()
                    if _request(upstream, local, "models.upsert", {"model": model}).get("ok") is True:
                        imported.append({"modelId": model_id, "localModelId": model["model_id"]})
        return HTTPStatus.OK, {"imports": imported, "failed": len(eligible) - len(imported)}
    except (OSError, InvalidHandshake, ConnectionClosed) as error:
        raise ModelImportUnavailable from error
