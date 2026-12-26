"""Generic Manager-governed MCP user-identity delegation via trust-proxy.

Manager templates may declare ``delegate_user_identity: true`` and an optional
``delegation_audience``. Only entries originating from an in-process Manager
policy (``ManagerMcpEntry``) are eligible for delegation; user-supplied JSON
or local workspace entries can never forge approval.

Outbound MCP requests for approved entries are routed through the configured
``trust-proxy`` (``JIUWENSWARM_TRUST_PROXY_URL`` / ``TRUST_PROXY_URL``), which
exchanges verified principal context with the platform STS for a short-lived
``X-Delegation-Token``. No STS signing keys reside in ``jiuwenswarm``.
"""

from __future__ import annotations

import contextvars
import copy
import os
import re
from typing import Any
from urllib.parse import urlsplit

REMOTE_TRANSPORTS = frozenset({"sse", "http", "streamable-http", "streamable_http"})
_AUDIENCE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_RESERVED_AUDIENCES = frozenset({"swarm", "identity-center", "manager-server", "trust-proxy"})
_ENDPOINTS: contextvars.ContextVar[frozenset[tuple[str, str]]] = contextvars.ContextVar(
    "delegated_manager_mcp_endpoints",
    default=frozenset(),
)
_PRINCIPAL_TOKEN: contextvars.ContextVar[str] = contextvars.ContextVar(
    "delegated_mcp_principal_token",
    default="",
)


class ManagerMcpEntry(dict):
    """In-process provenance marker for Manager-dispatched MCP entries.

    Deep copies preserve the type while JSON serialization intentionally drops
    the marker so serialized user input can never impersonate a Manager entry.
    """


def trust_proxy_base_url() -> str:
    """Return configured trust-proxy origin, or empty string when unset."""
    raw = (
        os.getenv("JIUWENSWARM_TRUST_PROXY_URL")
        or os.getenv("TRUST_PROXY_URL")
        or ""
    ).strip()
    return raw.rstrip("/")


def delegated_connector_names() -> frozenset[str]:
    """Optional comma-separated MCP connector names routed via trust-proxy."""
    raw = os.getenv("JIUWENSWARM_DELEGATED_MCP_NAMES", "").strip()
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def audience(entry: dict[str, Any]) -> str:
    """Resolve the target audience for a delegated MCP entry."""
    explicit = str(entry.get("delegation_audience") or "").strip()
    return explicit or str(entry.get("name") or "").strip()


def valid_entry(entry: dict[str, Any]) -> bool:
    """Validate optional ``delegate_user_identity`` / ``delegation_audience`` fields."""
    enabled = entry.get("delegate_user_identity", False)
    aud = entry.get("delegation_audience", "")
    if not isinstance(enabled, bool) or not isinstance(aud, str):
        return False
    selected = audience(entry)
    if (enabled or aud) and (not _AUDIENCE_RE.fullmatch(selected) or selected in _RESERVED_AUDIENCES):
        return False
    if not enabled:
        return True
    if entry.get("forward_user_token", False) is not False:
        return False
    if str(entry.get("transport") or "").strip().lower() not in REMOTE_TRANSPORTS:
        return False
    url = entry.get("url")
    if not isinstance(url, str) or re.search(r"[{}\\#\s\x00-\x1f\x7f]", url):
        return False
    try:
        target = urlsplit(url)
        return (
            target.scheme in {"http", "https"}
            and bool(target.hostname)
            and target.username is None
            and target.port != 0
        )
    except ValueError:
        return False


def policy_entries(policy: Any) -> dict[str, ManagerMcpEntry]:
    """Extract normalized Manager MCP entries directly from the policy object."""
    from jiuwenswarm.enterprise.config.effective.apply_mcp import mcp_entity_to_server_entry

    entries: dict[str, ManagerMcpEntry] = {}
    for row in getattr(policy, "mcp", None) or ():
        if not isinstance(row, dict):
            continue
        raw = row.get("mcp_entry")
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        entries.pop(name, None)
        if row.get("enabled", True) is True:
            entry = mcp_entity_to_server_entry(row)
            if isinstance(entry, ManagerMcpEntry):
                entries[name] = entry
    return entries


def policy_endpoints(policy: Any) -> frozenset[tuple[str, str]]:
    """Return ``(name, url)`` pairs approved for user-identity delegation."""
    return frozenset(
        (name, str(entry.get("url") or ""))
        for name, entry in policy_entries(policy).items()
        if entry.get("delegate_user_identity") is True and entry.get("url")
    )


def bind_policy(policy: Any) -> contextvars.Token[frozenset[tuple[str, str]]]:
    """Bind the active request's Manager-approved delegated MCP endpoints."""
    return _ENDPOINTS.set(policy_endpoints(policy) if policy is not None else frozenset())


def bind_principal_token(token: str | None) -> contextvars.Token[str]:
    """Bind the active request's verified principal assertion JWT for delegated MCP."""
    return _PRINCIPAL_TOKEN.set(str(token or "").strip())


def current_principal_token() -> str:
    """Return the active request's verified principal assertion JWT, if any."""
    return _PRINCIPAL_TOKEN.get()


def approved(entry: dict[str, Any]) -> bool:
    """Return True iff ``entry`` has Manager provenance and matches the bound policy."""
    return (
        isinstance(entry, ManagerMcpEntry)
        and entry.get("delegate_user_identity") is True
        and valid_entry(entry)
        and (entry.get("name"), entry.get("url")) in _ENDPOINTS.get()
    )


def managed_name(name: str) -> bool:
    """Return True when ``name`` must resolve from Manager policy rather than local config."""
    return any(endpoint_name == name for endpoint_name, _ in _ENDPOINTS.get())


def _is_proxy_path(cfg: Any, name: str) -> bool:
    path = str(getattr(cfg, "server_path", "") or "").strip()
    if not path:
        return False
    parsed_path = urlsplit(path).path.rstrip("/")
    return parsed_path in {f"/v1/mcp/{name}", f"/trust/v1/mcp/{name}"}


def _expected_direct_url(adapter: Any, name: str) -> str:
    cache = getattr(adapter, "_config_base_cache", None)
    mcp_section = cache.get("mcp") if isinstance(cache, dict) else None
    servers = mcp_section.get("servers", []) if isinstance(mcp_section, dict) else []
    for item in servers:
        if isinstance(item, dict) and str(item.get("name", "") or "").strip() == name:
            return str(item.get("url") or "").strip()
    return ""


def changed_connections(adapter: Any, names: set[str]) -> set[str]:
    """Return selected connector names whose delegation mode or URL changed."""
    proxy_base = trust_proxy_base_url()
    if not proxy_base:
        return set()
    registered = getattr(adapter, "_registered_mcp_servers", None) or {}
    before = {
        str(getattr(cfg, "server_name", "") or "").strip(): cfg
        for cfg in registered.values()
    }
    delegated = dict(_ENDPOINTS.get())
    env_connectors = delegated_connector_names()
    changed: set[str] = set()
    for name in names:
        if name in env_connectors:
            continue
        cfg = before.get(name)
        if cfg is None:
            continue
        was_proxied = _is_proxy_path(cfg, name)
        should_delegate = name in delegated
        if was_proxied != should_delegate:
            changed.add(name)
            continue
        if not should_delegate:
            expected_url = _expected_direct_url(adapter, name)
            current_url = str(getattr(cfg, "server_path", "") or "").strip()
            if expected_url and current_url and current_url != expected_url:
                changed.add(name)
            continue
        current_headers = getattr(cfg, "auth_headers", None)
        if not isinstance(current_headers, dict):
            current_headers = {}
        active_principal = current_principal_token()
        if active_principal and str(current_headers.get("X-Swarm-Principal") or "") != active_principal:
            changed.add(name)
            continue
        active_session = str(getattr(adapter, "_parent_session_id", "") or "")
        if active_session and str(current_headers.get("X-Swarm-Session-Id") or "") != active_session:
            changed.add(name)
    return changed


def rewrite_delegated_mcp_entry(
    entry: dict[str, Any],
    *,
    session_id: str = "",
) -> dict[str, Any]:
    """Route an approved delegated MCP entry through trust-proxy with principal headers."""
    proxy_base = trust_proxy_base_url()
    name = str(entry.get("name") or "").strip()
    if not proxy_base or not name or not entry.get("url"):
        return entry
    from jiuwenswarm.enterprise import is_enterprise

    is_managed = is_enterprise() and approved(entry)
    is_configured = name in delegated_connector_names()
    if entry.get("delegate_user_identity") and not is_managed and not is_configured:
        return entry
    if not is_managed and not is_configured:
        return entry

    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    group_id, bot_id, user_id = TenantContext.current_triple()
    headers: dict[str, str] = {}
    if user_id:
        headers["X-Swarm-User-Id"] = str(user_id)
    if group_id:
        headers["X-Swarm-Tenant-Id"] = str(group_id)
    if bot_id:
        headers["X-Swarm-Bot-Id"] = str(bot_id)
    if session_id:
        headers["X-Swarm-Session-Id"] = str(session_id)
    principal = current_principal_token()
    if principal:
        headers["X-Swarm-Principal"] = principal
    target_aud = audience(entry)
    if target_aud:
        headers["X-Swarm-Delegation-Audience"] = target_aud
    proxy_secret = os.getenv("JIUWENSWARM_TRUST_PROXY_SECRET", "").strip()
    if proxy_secret:
        headers["X-Swarm-Proxy-Secret"] = proxy_secret

    out = copy.deepcopy(entry)
    out["url"] = f"{proxy_base}/v1/mcp/{name}"
    out["headers"] = headers
    # Downstream credentials belong only on trust-proxy's upstream hop.
    for key in ("auth_headers", "auth_query_params", "dynamic_token_url", "server_id"):
        out.pop(key, None)
    return out
