# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-managed OAuth Authorization Code + PKCE flows for remote MCP packages."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlencode, urlsplit
from urllib.request import parse_http_list, parse_keqv_list

from filelock import FileLock

import httpx

from jiuwenswarm.common.mcp_oauth import McpOAuthError
from jiuwenswarm.common.paths import get_workspace_dir
from jiuwenswarm.server.runtime.mcp.credential import CredentialStore
from jiuwenswarm.server.runtime.mcp.paths import resolve_mcp_workspace_dir


_FLOW_TTL_S = 10 * 60
_HTTP_TIMEOUT_S = 20.0
_PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"
_BOOTSTRAP_CLIENT_ID = "agentos-mcp"
_SYSTEM_MCP_NAME = "system-mcp-server"

logger = logging.getLogger(__name__)

# Backward-compatible defaults for packages that predate OAuth declarations.
# New packages declare client metadata; server endpoints always use discovery.
_PROVIDERS: dict[str, dict[str, Any]] = {
    "canva": {
        "mcp_url": "https://mcp.canva.cn/mcp",
        "client_name": "JiuwenSwarm Canva Connector",
        "scope": " ".join(
            [
                "profile:read",
                "design:meta:read",
                "design:content:write",
                "design:content:read",
                "folder:read",
                "folder:write",
                "brandtemplate:content:read",
                "brandtemplate:meta:read",
                "brandtemplate:content:write",
                "comment:write",
                "comment:read",
                "asset:read",
                "asset:write",
                "brandkit:read",
                "help:answers:read",
                "help:answers:write",
            ]
        ),
    }
}

_TOKEN_KEYS = ("access_token", "refresh_token", "expires_in", "token_type", "scope")


@dataclass
class OAuthFlow:
    name: str
    provider: dict[str, Any]
    metadata: dict[str, Any]
    client_id: str
    redirect_uri: str
    state: str
    code_verifier: str
    created_at: float
    status: str = "pending"
    result: dict[str, Any] | None = None
    workspace: str = ""
    tenant_key: str = ""


@dataclass
class OAuthCredentials:
    client_id: str
    access_token: str
    refresh_token: str = ""


def _current_time() -> float:
    return time.time()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _make_pkce() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(64))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _get_json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise McpOAuthError(f"OAuth server returned invalid JSON ({response.status_code})") from exc
    if not isinstance(payload, dict):
        raise McpOAuthError("OAuth server response must be a JSON object")
    return payload


def _authorization_servers(metadata: dict[str, Any]) -> list[str]:
    raw = metadata.get("authorization_servers")
    if isinstance(raw, list):
        return [str(item).rstrip("/") for item in raw if str(item).strip()]
    return []


def _authorization_server_url(mcp_url: str, metadata: dict[str, Any]) -> str:
    servers = _authorization_servers(metadata)
    if not servers:
        parsed = urlsplit(mcp_url)
        if not parsed.scheme.startswith("http") or not parsed.netloc:
            raise McpOAuthError("MCP URL is invalid")
        return f"{parsed.scheme}://{parsed.netloc}"
    if len(servers) != 1:
        raise McpOAuthError("Only one MCP authorization server is supported")
    return servers[0]


def _validate_metadata(metadata: dict[str, Any]) -> None:
    required = ("authorization_endpoint", "token_endpoint", "registration_endpoint")
    missing = [key for key in required if not str(metadata.get(key) or "").strip()]
    if missing:
        raise McpOAuthError(f"OAuth metadata missing: {', '.join(missing)}")
    if "code" not in [str(item) for item in metadata.get("response_types_supported", [])]:
        raise McpOAuthError("OAuth server does not support the authorization code flow")
    if "none" not in [str(item) for item in metadata.get("token_endpoint_auth_methods_supported", [])]:
        raise McpOAuthError("OAuth server does not support public clients")


def _secure_url(value: str) -> str:
    """Accept HTTPS endpoints without embedded credentials or fragments."""
    parsed = urlsplit(value)
    has_userinfo = parsed.username is not None or parsed.password is not None
    valid_origin = parsed.scheme == "https" and bool(parsed.hostname)
    if not valid_origin or has_userinfo or parsed.fragment:
        raise McpOAuthError("OAuth endpoints must be HTTPS URLs without credentials or fragments")
    return value


def _resource_metadata_hint(header: str) -> str | None:
    """Parse Bearer auth parameters without splitting quoted commas."""
    active = False
    for part in parse_http_list(header):
        challenge = re.match(r"^([A-Za-z][A-Za-z0-9_-]*)\s+(.+)$", part)
        if challenge:
            active = challenge.group(1).lower() == "bearer"
            part = challenge.group(2)
        if active and "=" in part:
            params = {key.lower(): value for key, value in parse_keqv_list([part]).items()}
            if "resource_metadata" in params:
                return _secure_url(params["resource_metadata"])
    return None


def _challenge_hint(response: httpx.Response) -> str | None:
    """Only use the resource metadata hint from an authentication challenge."""
    if response.status_code != 401:
        return None
    return _resource_metadata_hint(response.headers.get("WWW-Authenticate", ""))


def _discover_protected_resource(client: httpx.Client, provider: dict[str, Any]) -> dict[str, Any]:
    resource = _secure_url(provider["mcp_url"])
    parsed = urlsplit(resource)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    # Existing built-in providers retain their original discovery contract.
    if not provider.get("package_oauth"):
        response = client.get(origin + _PROTECTED_RESOURCE_PATH)
        if response.status_code == 200:
            return _get_json(response)
    if provider.get("transport") == "sse":
        # Do not buffer an unbounded SSE stream on an unprotected endpoint.
        with client.stream("GET", resource, headers={"Accept": "text/event-stream"}) as response:
            hint = _challenge_hint(response)
    else:
        response = client.post(resource, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "JiuwenSwarm", "version": "1.0"}},
        }, headers={"Accept": "application/json, text/event-stream"})
        hint = _challenge_hint(response)
    candidates = [hint] if hint else list(dict.fromkeys([
        origin + _PROTECTED_RESOURCE_PATH + parsed.path,
        origin + _PROTECTED_RESOURCE_PATH,
    ]))
    for endpoint in candidates:
        response = client.get(endpoint)
        if response.status_code != 200:
            if hint:
                raise McpOAuthError("Advertised OAuth resource metadata is unavailable")
            continue
        metadata = _get_json(response)
        if metadata.get("resource") != resource:
            raise McpOAuthError("OAuth resource metadata does not match the configured MCP URL")
        return metadata
    raise McpOAuthError("OAuth resource discovery failed")


def _discover_authorization_server(client: httpx.Client, resource: str, metadata: dict[str, Any]) -> dict[str, Any]:
    issuer = _secure_url(_authorization_server_url(resource, metadata))
    parsed = urlsplit(issuer)
    endpoint = f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-authorization-server{parsed.path.rstrip('/')}"
    response = client.get(endpoint)
    if response.status_code != 200:
        raise McpOAuthError(f"OAuth metadata fetch failed ({response.status_code})")
    result = _get_json(response)
    _validate_metadata(result)
    if result.get("issuer") and result["issuer"].rstrip("/") != issuer.rstrip("/"):
        raise McpOAuthError("OAuth issuer mismatch")
    for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
        if result.get(key):
            _secure_url(result[key])
    methods = result.get("code_challenge_methods_supported")
    if methods is not None and "S256" not in methods:
        raise McpOAuthError("OAuth server does not support PKCE S256")
    return result


def _register_client(
    client: httpx.Client,
    registration_endpoint: str,
    provider: dict[str, Any],
    redirect_uri: str,
) -> str:
    payload = {
        "client_name": provider["client_name"],
        "application_type": "native",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": provider["scope"],
    }
    response = client.post(registration_endpoint, json=payload)
    if response.status_code not in range(200, 300):
        raise McpOAuthError(f"OAuth client registration failed ({response.status_code})")
    body = _get_json(response)
    client_id = str(body.get("client_id") or "").strip()
    if not client_id:
        raise McpOAuthError("OAuth client registration returned no client_id")
    return client_id


def _parse_callback_url(callback_url: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(callback_url)
        port = parsed.port
    except ValueError as exc:
        raise McpOAuthError("OAuth callback must be a loopback base URL") from exc
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not port:
        raise McpOAuthError("OAuth callback must be a loopback base URL")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise McpOAuthError("OAuth callback must be a loopback base URL")
    return parsed.hostname, port


def load_oauth_credentials(name: str) -> OAuthCredentials | None:
    """Return locally stored OAuth credentials for an MCP package."""
    n = str(name or "").strip()
    if not n:
        return None
    stored = CredentialStore(
        workspace_dir=resolve_mcp_workspace_dir(get_workspace_dir)
    ).get_all(n)
    access_token = stored.get("OAUTH_ACCESS_TOKEN", "")
    client_id = stored.get("OAUTH_CLIENT_ID", "")
    if not access_token or not client_id:
        return None
    return OAuthCredentials(
        client_id=client_id,
        access_token=access_token,
        refresh_token=stored.get("OAUTH_REFRESH_TOKEN", ""),
    )


def _grant_lock(store: CredentialStore, name: str) -> FileLock:
    return FileLock(str(store.grant_lock_path(name)), timeout=60)


def _save_grant(store: CredentialStore, name: str, stored: dict[str, str], body: dict[str, Any], now: float) -> None:
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise McpOAuthError("OAuth token response is missing access_token")
    if str(body.get("token_type", "Bearer")).lower() != "bearer":
        raise McpOAuthError("Unsupported OAuth token type")
    stored = dict(stored)
    stored["OAUTH_ACCESS_TOKEN"] = token
    for key in ("refresh_token", "token_type", "scope"):
        if body.get(key):
            stored[f"OAUTH_{key.upper()}"] = str(body[key])
    stored.pop("OAUTH_EXPIRES_AT", None)
    if body.get("expires_in") is not None:
        try:
            expires = float(body["expires_in"])
            if not 0 < expires < 10 ** 12:
                raise ValueError()
        except (ValueError, TypeError) as exc:
            raise McpOAuthError("Invalid OAuth token expiry") from exc
        stored["OAUTH_EXPIRES_IN"] = str(body["expires_in"])
        stored["OAUTH_EXPIRES_AT"] = str(now + expires)
    store.replace_all(name, stored)


def clear_oauth_credentials(name: str) -> None:
    disconnect_oauth(name)


def access_token_for_request(
    name: str, workspace_dir, resource: str, *, client_factory=None, time_fn=_current_time,
) -> str:
    """Refresh under a shared filesystem lock; never retry a business request."""
    store = CredentialStore(workspace_dir=workspace_dir)
    with _grant_lock(store, name):
        stored = store.get_all(name)
        if stored.get("OAUTH_RESOURCE") != resource or not stored.get("OAUTH_ACCESS_TOKEN"):
            raise McpOAuthError("OAuth connection requires authorization")
        deadline = stored.get("OAUTH_EXPIRES_AT")
        if deadline is None or float(deadline) > time_fn() + 30:
            return stored["OAUTH_ACCESS_TOKEN"]
        refresh = stored.get("OAUTH_REFRESH_TOKEN")
        endpoint = stored.get("OAUTH_TOKEN_ENDPOINT")
        if not refresh or not endpoint:
            raise McpOAuthError("OAuth token expired; reconnect to authorize")
        factory = client_factory or (lambda: httpx.Client(timeout=_HTTP_TIMEOUT_S, follow_redirects=False))
        with factory() as client:
            response = client.post(_grant_endpoint(endpoint, stored, ("/oauth/token",)), data={
                "grant_type": "refresh_token", "refresh_token": refresh,
                "client_id": stored["OAUTH_CLIENT_ID"], "resource": resource,
            })
        if response.status_code != 200:
            if response.status_code == 400 and _get_json(response).get("error") == "invalid_grant":
                try:
                    store.delete_mcp(name)
                except Exception as exc:
                    # Cleanup is best effort here; never mask the refresh failure.
                    logger.warning("[MCP OAuth] Credential cleanup failed (%s)", type(exc).__name__)
            raise McpOAuthError(f"OAuth refresh failed ({response.status_code}); reconnect if authorization expired")
        _save_grant(store, name, stored, _get_json(response), time_fn())
        return store.get_all(name)["OAUTH_ACCESS_TOKEN"]


def _same_origin_endpoint(value: str, resource: str, allowed_paths: tuple[str, ...]) -> str:
    """Allow only a fixed path on the appliance resource origin."""
    error = "OAuth endpoint is outside the authorized resource origin"
    try:
        endpoint = urlsplit(value)
        expected = urlsplit(resource)
        port = endpoint.port
    except ValueError:
        raise McpOAuthError(error) from None
    if endpoint.scheme not in ("http", "https") or not endpoint.hostname or port == 0:
        raise McpOAuthError(error)
    if endpoint.username is not None or endpoint.password is not None:
        raise McpOAuthError(error)
    if endpoint.fragment or endpoint.query or endpoint.path not in allowed_paths:
        raise McpOAuthError(error)
    if (endpoint.scheme, endpoint.netloc) != (expected.scheme, expected.netloc):
        raise McpOAuthError(error)
    return value


def _grant_endpoint(value: str, stored: dict[str, str], paths: tuple[str, ...]) -> str:
    """Apply the appliance rules only to bootstrap grants; keep HTTPS discovery."""
    if stored.get("OAUTH_CLIENT_ID") == _BOOTSTRAP_CLIENT_ID:
        return _same_origin_endpoint(value, stored.get("OAUTH_RESOURCE", ""), paths)
    return _secure_url(value)


def _clear_bootstrap_secret(name: str, workspace: Path, *, expected: str) -> None:
    """Retry cleanup safely without replacing a newer enrollment secret."""
    from jiuwenswarm.server.runtime.mcp.state_store import clear_mcp_bootstrap_secret

    try:
        if not clear_mcp_bootstrap_secret(name, workspace_dir=workspace, expected=expected):
            logger.warning("[MCP OAuth] Bootstrap state was not cleared for %s", name)
    except OSError as exc:
        logger.warning("[MCP OAuth] Bootstrap cleanup failed for %s (%s)", name, type(exc).__name__)


def _bootstrap_record(name: str, workspace: Path, resource: str) -> dict[str, Any]:
    from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record

    if name != _SYSTEM_MCP_NAME:
        return {}
    record = get_mcp_record(name, workspace_dir=workspace)
    if not isinstance(record, dict) or record.get("managed_by") != name:
        return {}
    if record.get("auth_mode") != "bootstrap" or record.get("url") != resource:
        return {}
    return record


def _exchange_bootstrap(
    resource: str, record: dict[str, Any], secret: str, client: httpx.Client,
) -> tuple[dict[str, str], dict[str, Any]]:
    endpoint = _same_origin_endpoint(str(record.get("token_endpoint") or ""), resource, ("/oauth/token",))
    revoke_endpoint = str(record.get("revocation_endpoint") or "")
    if revoke_endpoint:
        try:
            revoke_endpoint = _same_origin_endpoint(revoke_endpoint, resource, ("/oauth/revoke",))
        except McpOAuthError:
            logger.warning("[MCP OAuth] Ignoring invalid bootstrap revocation endpoint")
            revoke_endpoint = ""
    response = client.post(endpoint, data={
        "grant_type": "bootstrap",
        "bootstrap_secret": secret,
        "resource": resource,
    })
    if response.status_code != 200:
        raise McpOAuthError(
            f"Bootstrap enrollment failed ({response.status_code}); reconnect or rotate the connector"
        )
    stored = {
        "OAUTH_CLIENT_ID": _BOOTSTRAP_CLIENT_ID,
        "OAUTH_RESOURCE": resource,
        "OAUTH_TOKEN_ENDPOINT": endpoint,
        "OAUTH_REVOCATION_ENDPOINT": revoke_endpoint,
    }
    return stored, _get_json(response)


def bootstrap_access_token_for_request(
    name: str,
    workspace_dir,
    resource: str,
    *,
    client_factory=None,
    time_fn=_current_time,
) -> str:
    """Exchange once, retry state cleanup when needed, then use normal refresh."""
    store = CredentialStore(workspace_dir=workspace_dir)
    with _grant_lock(store, name):
        stored = store.get_all(name)
        record = _bootstrap_record(name, store.workspace_dir, resource)
        secret = record.get("bootstrap_secret")
        has_grant = stored.get("OAUTH_RESOURCE") == resource and bool(stored.get("OAUTH_ACCESS_TOKEN"))
        if isinstance(secret, str) and secret:
            digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
            if not has_grant or stored.get("OAUTH_BOOTSTRAP_FINGERPRINT") != digest:
                factory = client_factory or (lambda: httpx.Client(timeout=_HTTP_TIMEOUT_S, follow_redirects=False))
                with factory() as client:
                    grant, body = _exchange_bootstrap(resource, record, secret, client)
                grant["OAUTH_BOOTSTRAP_FINGERPRINT"] = digest
                _save_grant(store, name, grant, body, time_fn())
            _clear_bootstrap_secret(name, store.workspace_dir, expected=secret)
        elif not has_grant:
            raise McpOAuthError("Bootstrap MCP connector is missing its enrollment secret")
    return access_token_for_request(
        name, workspace_dir, resource,
        client_factory=client_factory, time_fn=time_fn,
    )


def disconnect_oauth(name: str, workspace_dir=None, *, client_factory=None) -> None:
    """Serialize with refresh/callback, revoke if advertised, always unlink locally."""
    store = CredentialStore(workspace_dir=workspace_dir)
    with _grant_lock(store, name):
        stored = store.get_all(name)
        try:
            endpoint = stored.get("OAUTH_REVOCATION_ENDPOINT")
            if endpoint:
                factory = client_factory or (lambda: httpx.Client(timeout=_HTTP_TIMEOUT_S, follow_redirects=False))
                with factory() as client:
                    for key, hint in (("OAUTH_REFRESH_TOKEN", "refresh_token"), ("OAUTH_ACCESS_TOKEN", "access_token")):
                        if stored.get(key):
                            response = client.post(_grant_endpoint(
                                endpoint, stored, ("/oauth/revoke",),
                            ), data={
                                "token": stored[key], "token_type_hint": hint,
                                "client_id": stored.get("OAUTH_CLIENT_ID", ""),
                            })
                            if response.status_code != 200:
                                logger.warning(
                                    "[MCP OAuth] Remote revocation did not succeed (%s)", response.status_code,
                                )
        except Exception as exc:
            logger.warning("[MCP OAuth] Remote revocation unavailable (%s)", type(exc).__name__)
        finally:
            try:
                store.delete_mcp(name)
            except Exception as exc:
                # Disconnect must not fail on cleanup; Hub uninstall keeps the strict
                # delete_mcp contract so a failed cleanup stays retryable there.
                logger.warning("[MCP OAuth] Credential cleanup failed (%s)", type(exc).__name__)


class HostOAuthAuth(httpx.Auth):
    """Request-time token resolution bound to one workspace and resource."""

    host_oauth = True

    def __init__(self, binding: dict[str, str], headers: dict[str, str] | None = None):
        self.name = binding["name"]
        self.workspace = Path(binding["workspace"])
        self.resource = binding["resource"]
        self.bootstrap = bool(binding.get("bootstrap"))
        self.headers = {k: v for k, v in (headers or {}).items() if k.lower() != "authorization"}

    def validate_url(self, url: httpx.URL) -> None:
        expected = httpx.URL(self.resource)
        if (url.scheme, url.host, url.port) != (expected.scheme, expected.host, expected.port) or url.userinfo:
            raise McpOAuthError("OAuth request target is outside the authorized resource origin")

    def _rejected(self, token: str) -> None:
        store = CredentialStore(workspace_dir=self.workspace)
        with _grant_lock(store, self.name):
            stored = store.get_all(self.name)
            if stored.get("OAUTH_ACCESS_TOKEN") == token:
                # A subsequent request may refresh; never replay the failed call.
                stored["OAUTH_EXPIRES_AT"] = "0"
                store.replace_all(self.name, stored)

    async def async_auth_flow(self, request):
        self.validate_url(request.url)
        if self.bootstrap or self.name == _SYSTEM_MCP_NAME:
            token = await asyncio.to_thread(
                bootstrap_access_token_for_request,
                self.name, self.workspace, self.resource,
            )
        else:
            token = await asyncio.to_thread(
                access_token_for_request, self.name, self.workspace, self.resource,
            )
        request.headers.update(self.headers)
        request.headers["Authorization"] = "Bearer " + token
        response = yield request
        if response.status_code == 401:
            await asyncio.to_thread(self._rejected, token)


class OAuthFlowManager:
    """In-memory pending flows; completed tokens are persisted encrypted."""

    def __init__(
        self,
        workspace_dir=None,
        *,
        time_fn: Callable[[], float] | None = None,
        http_client: Callable[[], httpx.Client] | None = None,
    ):
        self._explicit_workspace = (
            Path(workspace_dir) if workspace_dir is not None else None
        )
        self._time_fn = time_fn or _current_time
        self._lock = threading.Lock()
        self._flows_by_root: dict[str, dict[str, OAuthFlow]] = {}
        self._client_factory = http_client
        if self._explicit_workspace is not None:
            self._load_flows()

    @property
    def _workspace_dir(self) -> Path:
        if self._explicit_workspace is not None:
            return self._explicit_workspace
        return resolve_mcp_workspace_dir(get_workspace_dir)

    @property
    def _flow_path(self) -> Path:
        return self._workspace_dir / "mcp" / "oauth_flows.json"

    @property
    def _flows(self) -> dict[str, OAuthFlow]:
        key = str(self._workspace_dir)
        bucket = self._flows_by_root.get(key)
        if bucket is None:
            bucket = {}
            self._flows_by_root[key] = bucket
        return bucket

    def _load_flows(self) -> None:
        try:
            raw = json.loads(self._flow_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            logger.debug("[MCP OAuth] No persisted flows to restore")
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            logger.warning("[MCP OAuth] Cannot restore persisted flows (%s)", type(exc).__name__)
        else:
            flows = raw.get("flows") if isinstance(raw, dict) else None
            if not isinstance(flows, dict):
                logger.warning("[MCP OAuth] Persisted flows have an invalid structure")
                return
            for flow_id, payload in flows.items():
                if not isinstance(payload, dict):
                    logger.warning("[MCP OAuth] Skipping a persisted flow with an invalid structure")
                    continue
                try:
                    flow = OAuthFlow(
                        name=str(payload["name"]),
                        provider=dict(payload["provider"]),
                        metadata=dict(payload["metadata"]),
                        client_id=str(payload["client_id"]),
                        redirect_uri=str(payload["redirect_uri"]),
                        state=str(payload["state"]),
                        code_verifier=str(payload["code_verifier"]),
                        created_at=float(payload["created_at"]),
                        status=str(payload.get("status") or "pending"),
                        result=payload.get("result"),
                        workspace=str(payload.get("workspace") or ""),
                        tenant_key=str(payload.get("tenant_key") or ""),
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    logger.warning("[MCP OAuth] Skipping an invalid persisted flow (%s)", type(exc).__name__)
                else:
                    self._flows[str(flow_id)] = flow

    def _save_flows(self) -> None:
        payload = {
            "version": 1,
            "flows": {
                flow_id: {
                    "name": flow.name,
                    "provider": flow.provider,
                    "metadata": flow.metadata,
                    "client_id": flow.client_id,
                    "redirect_uri": flow.redirect_uri,
                    "state": flow.state,
                    "code_verifier": flow.code_verifier,
                    "created_at": flow.created_at,
                    "status": flow.status,
                    "result": flow.result,
                    "workspace": flow.workspace,
                    "tenant_key": flow.tenant_key,
                }
                for flow_id, flow in self._flows.items()
            },
        }
        self._flow_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._flow_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._flow_path)

    def _store(self, workspace_dir: Path | None = None) -> CredentialStore:
        return CredentialStore(workspace_dir=workspace_dir or self._workspace_dir)

    def _bound_enterprise_tenant_key(self) -> str:
        if self._explicit_workspace is not None:
            return ""
        from jiuwenswarm.common.edition import is_enterprise

        if not is_enterprise():
            return ""
        try:
            from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
        except ImportError:
            return ""
        return str(TenantContext.current_tenant_key() or "").strip()

    def _new_oauth_state(self) -> str:
        nonce = secrets.token_urlsafe(32)
        tenant_key = self._bound_enterprise_tenant_key()
        if not tenant_key:
            return nonce
        return f"{tenant_key}.{nonce}"

    def _tenant_key_from_state(self, state: str) -> str:
        if self._explicit_workspace is not None:
            return ""
        from jiuwenswarm.common.edition import is_enterprise

        if not is_enterprise():
            return ""
        tenant_key, separator, nonce = str(state or "").rpartition(".")
        if not separator or not tenant_key or not nonce:
            return ""
        return tenant_key

    @staticmethod
    def _oauth_states_match(left: str, right: str) -> bool:
        left_bytes = str(left or "").encode("utf-8")
        right_bytes = str(right or "").encode("utf-8")
        if len(left_bytes) != len(right_bytes):
            return False
        return hmac.compare_digest(left_bytes, right_bytes)

    @staticmethod
    def _validated_callback_tenant_key(tenant_key: str) -> str:
        try:
            from jiuwenswarm.enterprise.tenant.tenant_paths import _require_tenant_key
        except ImportError as exc:
            raise McpOAuthError("OAuth flow is unknown or expired") from exc
        try:
            return _require_tenant_key(tenant_key)
        except ValueError as exc:
            raise McpOAuthError("OAuth flow is unknown or expired") from exc

    def _persisted_enterprise_flow_matches(self, tenant_key: str, state: str) -> bool:
        from jiuwenswarm.common.paths import get_agent_workspace_dir

        workspace = Path(get_agent_workspace_dir(tenant_key))
        flow_path = workspace / "mcp" / "oauth_flows.json"
        if not workspace.is_dir() or not flow_path.is_file():
            return False
        try:
            raw = json.loads(flow_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        flows = raw.get("flows") if isinstance(raw, dict) else None
        if not isinstance(flows, dict):
            return False
        for payload in flows.values():
            if not isinstance(payload, dict):
                continue
            persisted_tenant = str(payload.get("tenant_key") or "").strip()
            if persisted_tenant and persisted_tenant != tenant_key:
                continue
            if self._oauth_states_match(str(payload.get("state") or ""), state):
                return True
        return False

    @contextmanager
    def _callback_tenant_scope(self, state: str) -> Iterator[None]:
        tenant_key = self._tenant_key_from_state(state)
        if not tenant_key:
            yield
            return
        tenant_key = self._validated_callback_tenant_key(tenant_key)
        if not self._persisted_enterprise_flow_matches(tenant_key, state):
            raise McpOAuthError("OAuth flow is unknown or expired")
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        scope = TenantContext.scoped(tenant_key)
        try:
            scope.__enter__()
        except ValueError as exc:
            raise McpOAuthError("OAuth flow is unknown or expired") from exc
        try:
            yield
        except BaseException:
            if not scope.__exit__(*sys.exc_info()):
                raise
        else:
            scope.__exit__(None, None, None)

    def _client(self) -> httpx.Client:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.Client(
            timeout=_HTTP_TIMEOUT_S,
            headers={"Accept": "application/json", "User-Agent": "JiuwenSwarm/1.0"},
            trust_env=True,
        )

    def _prune_locked(self) -> None:
        now = self._time_fn()
        for key, flow in list(self._flows.items()):
            if now - flow.created_at > _FLOW_TTL_S or flow.status in {"complete", "failed"}:
                del self._flows[key]

    @staticmethod
    def _provider(name: str) -> dict[str, Any]:
        from jiuwenswarm.server.runtime.mcp.registry import _resolve_package

        package = _resolve_package(name)
        declaration = package.raw.get("oauth") if package is not None else None
        if declaration is None and name in _PROVIDERS:
            return dict(_PROVIDERS[name])
        if package is not None and (package.credentials_type != "oauth" or package.integration_type != "remote-mcp"):
            raise McpOAuthError(f"MCP '{name}' does not declare remote host OAuth")
        if not isinstance(declaration, dict):
            raise McpOAuthError(f"MCP '{name}' does not support host OAuth without a package declaration")
        client_name = declaration.get("client_name")
        scopes = declaration.get("scopes", [])
        if not isinstance(client_name, str) or not client_name.strip():
            raise McpOAuthError("OAuth client_name must be a non-empty string")
        if not isinstance(scopes, list) or any(
            not isinstance(item, str) or not item or any(c.isspace() for c in item)
            for item in scopes
        ):
            raise McpOAuthError("OAuth scopes must be a list of scope tokens")
        config = package.server_config or {}
        resource = _secure_url(str(config.get("url") or ""))
        headers = config.get("headers") or {}
        if any(str(key).lower() == "authorization" for key in headers):
            raise McpOAuthError("OAuth packages must not supply a static Authorization header")
        return {"mcp_url": resource, "client_name": client_name.strip(), "scope": " ".join(scopes),
                "transport": config.get("type", config.get("transport", "streamable-http")), "package_oauth": True}

    def start(self, name: str, callback_url: str) -> dict[str, Any]:
        """Discover metadata, dynamically register a client, and build the URL."""
        n = str(name or "").strip()
        if not n:
            raise McpOAuthError("MCP name is required")
        _host, port = _parse_callback_url(callback_url)

        provider = self._provider(n)
        flow_id = secrets.token_urlsafe(24)
        state = self._new_oauth_state()
        verifier, challenge = _make_pkce()
        redirect_uri = f"http://127.0.0.1:{port}/mcp/oauth/callback"
        if n == "canva" and not provider.get("package_oauth"):
            redirect_uri = "http://127.0.0.1:19000/mcp/oauth/callback"

        with self._client() as client:
            resource_metadata = _discover_protected_resource(client, provider)
            metadata = _discover_authorization_server(client, provider["mcp_url"], resource_metadata)
            client_id = _register_client(
                client, str(metadata["registration_endpoint"]), provider, redirect_uri
            )

        query = urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": provider["scope"],
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": provider["mcp_url"],
            }
        )
        separator = "&" if "?" in metadata["authorization_endpoint"] else "?"
        authorize_url = f"{metadata['authorization_endpoint']}{separator}{query}"
        flow = OAuthFlow(
            name=n,
            provider=provider,
            metadata=metadata,
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            code_verifier=verifier,
            created_at=self._time_fn(),
            workspace=str(self._workspace_dir),
            tenant_key=self._bound_enterprise_tenant_key(),
        )
        store = self._store()
        with _grant_lock(store, n):
            stored = store.get_all(n)
            provider["generation"] = secrets.token_urlsafe(24)
            stored["OAUTH_GENERATION"] = provider["generation"]
            store.replace_all(n, stored)
        with self._lock:
            self._load_flows()
            self._prune_locked()
            self._flows[flow_id] = flow
            self._save_flows()
        return {
            "auth_required": True,
            "auth_url": authorize_url,
            "flow": flow_id,
            "redirect_uri": redirect_uri,
        }

    def _pop_flow(self, flow_id: str) -> OAuthFlow:
        with self._lock:
            self._prune_locked()
            flow = self._flows.get(flow_id)
            if flow is None:
                self._load_flows()
                flow = self._flows.get(flow_id)
            if flow is None:
                raise McpOAuthError("OAuth flow is unknown or expired")
            if self._time_fn() - flow.created_at > _FLOW_TTL_S:
                self._flows.pop(flow_id, None)
                self._save_flows()
                raise McpOAuthError("OAuth flow expired; retry the connection")
            if flow.status != "pending":
                raise McpOAuthError("OAuth flow is already completed")
            flow.status = "processing"
            self._save_flows()
            return flow

    def _find_flow_by_state(self, state: str) -> tuple[str, OAuthFlow] | None:
        with self._lock:
            self._prune_locked()
            for flow_id, flow in self._flows.items():
                if hmac.compare_digest(flow.state, state):
                    return flow_id, flow
            self._load_flows()
            self._prune_locked()
            for flow_id, flow in self._flows.items():
                if hmac.compare_digest(flow.state, state):
                    if self._time_fn() - flow.created_at > _FLOW_TTL_S:
                        self._flows.pop(flow_id, None)
                        self._save_flows()
                        return None
                    return flow_id, flow
            return None

    def _fail_flow(self, flow_id: str) -> None:
        with self._lock:
            flow = self._flows.get(flow_id)
            if flow is not None:
                flow.status = "failed"
            self._flows.pop(flow_id, None)
            self._save_flows()

    def complete(self, query: dict[str, Any]) -> bool:
        """Validate the callback and exchange the authorization code for tokens."""
        with self._callback_tenant_scope(str(query.get("state") or "")):
            return self._complete_bound(query)

    def _complete_bound(self, query: dict[str, Any]) -> bool:
        flow_id = str(query.get("flow") or "")
        state = str(query.get("state") or "")
        if flow_id:
            flow = self._pop_flow(flow_id)
        else:
            found = self._find_flow_by_state(state)
            if found is None:
                raise McpOAuthError("OAuth flow is unknown or expired")
            flow_id, flow = found
            with self._lock:
                if flow.status != "pending":
                    raise McpOAuthError("OAuth flow is already completed")
                flow.status = "processing"
                self._save_flows()
        try:
            if not hmac.compare_digest(flow.state, state):
                raise McpOAuthError("OAuth state mismatch; retry the connection")
            error = str(query.get("error") or "")
            if error:
                raise McpOAuthError(f"MCP '{flow.name}' authorization failed: {error}")
            code = str(query.get("code") or "")
            if not code:
                raise McpOAuthError("OAuth callback is missing the authorization code")
        except Exception:
            self._fail_flow(flow_id)
            raise

        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": flow.redirect_uri,
            "client_id": flow.client_id,
            "code_verifier": flow.code_verifier,
            "resource": flow.provider["mcp_url"],
        }
        try:
            with self._client() as client:
                response = client.post(str(flow.metadata["token_endpoint"]), data=form)
                if response.status_code != 200:
                    raise McpOAuthError(f"OAuth token exchange failed ({response.status_code})")
                body = _get_json(response)
        except Exception:
            self._fail_flow(flow_id)
            raise
        access_token = str(body.get("access_token") or "")
        if not access_token:
            self._fail_flow(flow_id)
            raise McpOAuthError("OAuth token response is missing access_token")

        try:
            self._persist_grant(flow, body)
        except OSError as exc:  # Includes filelock.Timeout (a TimeoutError).
            self._fail_flow(flow_id)
            raise McpOAuthError("OAuth credential storage failed; retry authorization") from exc
        except Exception:
            self._fail_flow(flow_id)
            raise
        with self._lock:
            flow.status = "complete"
            self._flows.pop(flow_id, None)
            self._save_flows()
        return True

    def _persist_grant(self, flow: OAuthFlow, body: dict[str, Any]) -> None:
        """Reject superseded callbacks while holding the credential lock."""
        workspace = Path(flow.workspace) if flow.workspace else self._workspace_dir
        store = self._store(workspace)
        with _grant_lock(store, flow.name):
            existing = store.get_all(flow.name)
            generation = flow.provider.get("generation")
            if generation and existing.get("OAUTH_GENERATION") != generation:
                raise McpOAuthError("OAuth connection was disconnected or superseded")
            stored = {
                "OAUTH_CLIENT_ID": flow.client_id,
                "OAUTH_RESOURCE": flow.provider["mcp_url"],
                "OAUTH_TOKEN_ENDPOINT": flow.metadata["token_endpoint"],
                "OAUTH_REVOCATION_ENDPOINT": flow.metadata.get("revocation_endpoint", ""),
                "OAUTH_GENERATION": generation or "",
            }
            _save_grant(store, flow.name, stored, body, self._time_fn())


_manager = OAuthFlowManager()


def start_oauth_flow(name: str, callback_url: str) -> dict[str, Any]:
    return _manager.start(name, callback_url)


def complete_oauth_flow(query: dict[str, Any]) -> bool:
    return _manager.complete(query)


def is_host_oauth_mcp(name: str) -> bool:
    from jiuwenswarm.server.runtime.mcp.registry import _resolve_package

    package = _resolve_package(name)
    return package is not None and package.credentials_type == "oauth"


__all__ = [
    "McpOAuthError",
    "OAuthCredentials",
    "OAuthFlowManager",
    "bootstrap_access_token_for_request",
    "clear_oauth_credentials",
    "complete_oauth_flow",
    "is_host_oauth_mcp",
    "load_oauth_credentials",
    "start_oauth_flow",
]
