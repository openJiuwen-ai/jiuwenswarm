# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Helpers for converting ``config.yaml`` MCP entries to runtime configs."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from openjiuwen.core.common.logging import logger
from openjiuwen.core.foundation.tool import McpServerConfig

from jiuwenswarm.common.config import coerce_config_bool, get_mcp_server_config
from jiuwenswarm.common.edition import is_enterprise
from jiuwenswarm.common.external_providers import provider

_HTTP_MCP_TRANSPORTS = frozenset({"sse", "http", "streamable-http", "streamable_http"})

# Prewarm 是后台 fire-and-forget 任务，不阻塞任何服务路径。真正的连接
# 失败由 probe 内部自保护（HTTP preflight 默认 10s、stdio SDK connect
# 自行失败）兜底，所以这里不设激进超时——npx 首次安装要几十秒，砍超时
# 只会让「慢但正常」的连接全被标记失败。只需并发上限防打爆资源 + 极宽松
# 兜底超时防真死锁。
_PREWARM_MAX_CONCURRENCY = 6
_PREWARM_STALL_TIMEOUT_S = 120.0

# Probe bound: spawn (npx first install) and teardown sit outside the
# client's own 60s handshake timeout.
_PROBE_STALL_TIMEOUT_S = 120.0

_PLACEHOLDER_RE = re.compile(r"\$\{(\w+)\}")


def _credential_store():
    """CredentialStore 经 common 注入点获取（分层规则 R1：不 import server）。"""
    return provider("mcp_credential").CredentialStore()


def _resolve_string(value: str, resolver) -> str:
    """Substitute ${VAR} in a string via the resolver; missing stays literal."""
    if not resolver or not isinstance(value, str):
        return value
    return _PLACEHOLDER_RE.sub(
        lambda m: resolver(m.group(1)) or m.group(0), value
    )


def build_mcp_credential_resolver(name: str) -> Callable[[str], str | None] | None:
    """Build a ``${VAR}`` resolver for an MCP: ``CredentialStore(name)`` ∪ ``os.environ``.

    Shared by the single-agent and team assembly paths so both resolve
    placeholders identically. Returns ``None`` only for an empty ``name`` or
    an unavailable store. An empty store still yields a resolver so
    ``os.environ`` keeps working — connect_mcp's precheck counts env vars as
    provisioned (#8477); keys found nowhere stay literal.
    """
    name = str(name or "").strip()
    if not name:
        return None
    try:
        store = _credential_store()
        stored = store.get_all(name)
    except Exception:  # noqa: BLE001 — no store / not an MCP → leave as-is
        return None

    def resolver(key: str) -> str | None:
        if key in stored:
            return stored[key]
        return os.environ.get(key)

    resource = stored.get("OAUTH_RESOURCE") if stored.get("OAUTH_TOKEN_ENDPOINT") else None
    bootstrap = False
    if name == "system-mcp-server":
        try:
            record = provider("mcp_state").get_mcp_record(name)
        except Exception:  # noqa: BLE001 - state lookup is optional
            record = None
        if isinstance(record, dict) and record.get("managed_by") == name:
            if record.get("auth_mode") == "bootstrap" and record.get("url"):
                resource = str(record["url"])
                bootstrap = True
    if resource:
        resolver.oauth_binding = {
            "name": name, "workspace": str(store.workspace_dir), "resource": resource,
        }
        if bootstrap:
            # The auth handler reads the private state; never copy its secret into a config.
            resolver.oauth_binding["bootstrap"] = True
    return resolver


def resolve_managed_mcp_url(name: str, url: str) -> str | None:
    """Resolve SDK URL placeholders without letting connector values select the credential recipient."""
    if not _PLACEHOLDER_RE.search(url):
        return url
    try:
        target = urlparse(url)
    except ValueError:
        return None
    if target.scheme not in ("http", "https") or not target.netloc or _PLACEHOLDER_RE.search(target.netloc):
        return None
    resolved = _resolve_string(url, build_mcp_credential_resolver(name))
    return None if _PLACEHOLDER_RE.search(resolved) else resolved


def merge_selected_mcp_servers(
    config_base: dict[str, Any], selected_names: list[str],
) -> dict[str, Any]:
    """Add this session's selected connectors, with policy names taking priority.

    Explicit selection enables a Web connector independently of its TUI
    default-enabled flag. Name lookup retains the existing connected/stale
    filtering in get_mcp_server_config. Unselected local entries stay out.
    """
    # The returned snapshot is mutable; isolate all sections from the caller,
    # including when no additional connectors are selected.
    merged = copy.deepcopy(config_base)
    section = merged.get("mcp")
    if not isinstance(section, dict):
        section = {}
        merged["mcp"] = section
    servers = list(section.get("servers") or [])
    seen = {
        str(item.get("name") or "").strip()
        for item in servers if isinstance(item, dict)
    }
    for name in selected_names:
        name = str(name or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        try:
            entry = get_mcp_server_config(name)
        except Exception as exc:  # noqa: BLE001 - optional connector lookup
            logger.warning(
                "Skipping selected MCP %s: local configuration lookup failed (%s)",
                name, type(exc).__name__,
            )
            continue
        if entry is not None:
            servers.append({**copy.deepcopy(entry), "enabled": True})
    section["servers"] = servers
    return merged


def extract_enabled_mcp_server_entries(
    config_base: dict[str, Any] | None = None,
    *,
    use_config_snapshot: bool = False,
) -> list[dict[str, Any]]:
    """Return enabled entries from the selected configuration source.

    An explicitly selected snapshot is authoritative, including an empty MCP
    table. Enterprise callers use it to preserve the routed Agent policy and
    must never fall back to another Agent's local MCPs. The default retains
    the live YAML/state.json merge used by personal and connector callers.
    """
    servers = []
    if isinstance(config_base, dict):
        mcp_cfg = config_base.get("mcp", {})
        if isinstance(mcp_cfg, dict):
            servers = mcp_cfg.get("servers", []) or []
    if not use_config_snapshot:
        from jiuwenswarm.common.config import get_mcp_servers

        try:
            servers = get_mcp_servers()
        except Exception:  # noqa: BLE001
            # Early bootstrap may not have a local store yet.
            pass

    result: list[dict[str, Any]] = []
    for item in servers:
        if not isinstance(item, dict):
            continue
        # Historical YAML may still hold strings such as ``"false"``; missing
        # keys stay enabled and an explicit null stays disabled.
        if not coerce_config_bool(item.get("enabled", True), False):
            continue
        result.append(item)
    return result


# stdio launchers Hub MCPs commonly declare (e.g. amap uses npx).
_NODE_PACKAGE_RUNNERS = frozenset({"npx", "npm"})


def resolve_node_package_runner(
    command: str, args: list[str]
) -> tuple[str, list[str]]:
    """Run npx/npm via corepack when the launcher is missing from PATH.

    Node-only images ship corepack without npm/npx; ``corepack npx ...`` still
    resolves the bundled npm launcher.
    """
    if command not in _NODE_PACKAGE_RUNNERS or shutil.which(command):
        return command, args
    if not shutil.which("corepack"):
        return command, args
    return "corepack", [command, *args]


def _uses_host_oauth(binding: Any, headers: Any) -> bool:
    if not isinstance(binding, dict):
        return False
    if binding.get("bootstrap"):
        return True
    if not isinstance(headers, dict):
        return False
    return any(
        str(key).lower() == "authorization" and value == "Bearer ${OAUTH_ACCESS_TOKEN}"
        for key, value in headers.items()
    )


def build_mcp_server_config(
    entry: dict[str, Any],
    *,
    server_id_scope: str | None = None,
    credential_resolver=None,
    resolve_node_launcher: bool = False,
) -> McpServerConfig | None:
    """Build a ``McpServerConfig`` from one ``mcp.servers`` entry.

    Args:
        entry: One config entry under ``mcp.servers``.
        server_id_scope: Optional scope used to derive a stable ``server_id``.
            When omitted, openjiuwen's default random id behavior is preserved.
        credential_resolver: Optional ``Callable[[str], str | None]`` for
            ``${VAR}`` placeholder resolution. When provided, placeholders in
            env/headers/url are replaced with real values at runtime — so
            config.yaml can store placeholders (no plaintext tokens) while the
            spawned stdio process / HTTP request gets real credentials.
            When None (default), placeholders stay literal (backward compat).
        resolve_node_launcher: Route a missing ``npx``/``npm`` through
            ``corepack``. Enable only for configs that are actually spawned.
    """
    name = str(entry.get("name", "")).strip()
    if not name:
        return None
    transport = str(entry.get("transport", "")).strip().lower()
    if transport not in {"stdio", "sse", "http", "streamable-http", "streamable_http"}:
        return None

    payload: dict[str, Any] = {
        "server_name": name,
        "client_type": transport,
    }
    explicit_server_id = str(entry.get("server_id", "") or "").strip()
    if explicit_server_id:
        payload["server_id"] = explicit_server_id

    if transport == "stdio":
        from jiuwenswarm.common.windows_cli_paths import resolve_preserved_cli_path

        command = str(entry.get("command", "")).strip()
        if not command:
            return None
        command = resolve_preserved_cli_path(command) or command
        args: list[str] = []
        if isinstance(entry.get("args"), list):
            # resolve ${VAR} placeholders via credential_resolver (same as env
            # below): stdio MCPs like ssh-mcp-server pass --host ${SSH_HOST}
            # in args, and the spawned process gets argv literally (no shell
            # expansion), so placeholders must be substituted here.
            args = [
                resolve_preserved_cli_path(_resolve_string(str(item), credential_resolver))
                for item in entry["args"]
            ]
        # Default args to [] so a bare command (no args) still spawns cleanly.
        if resolve_node_launcher:
            command, args = resolve_node_package_runner(command, args)
        params: dict[str, Any] = {"command": command, "args": args}
        cwd = entry.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            params["cwd"] = resolve_preserved_cli_path(cwd.strip(), directory=True)
        env = entry.get("env")
        if isinstance(env, dict):
            # resolve ${VAR} placeholders via credential_resolver
            params["env"] = {str(k): _resolve_string(str(v), credential_resolver) for k, v in env.items()}
        timeout_s = entry.get("timeout_s")
        if isinstance(timeout_s, (int, float)) and int(timeout_s) > 0:
            params["timeout_s"] = int(timeout_s)
        payload["server_path"] = f"stdio://{name}"
        payload["params"] = params
    else:
        url = str(entry.get("url", "")).strip()
        if not url:
            return None
        # resolve ${VAR} in url (e.g. gildata ?token=${GILDATA_TOKEN})
        payload["server_path"] = _resolve_string(url, credential_resolver)
        params: dict[str, Any] = {}
        headers = entry.get("headers")
        if isinstance(headers, dict):
            # openjiuwen's SseClient / StreamableHttpClient read auth_headers
            # (NOT params.headers) — resolved headers MUST populate
            # auth_headers or the remote MCP gets no Authorization and
            # silently returns 0 tools. auth_query_params stays empty;
            # query tokens in the url are resolved via _resolve_string above.
            payload["auth_headers"] = {
                str(k): _resolve_string(str(v), credential_resolver)
                for k, v in headers.items()
            }
        binding = getattr(credential_resolver, "oauth_binding", None)
        if _uses_host_oauth(binding, headers):
            if binding.get("resource") != url or entry.get("dynamic_token_url"):
                logger.warning("[mcp-config] OAuth grant does not match connection '%s'; skipping", name)
                return None
            params["host_oauth_binding"] = dict(binding)
            payload["auth_headers"] = {
                k: v for k, v in payload.get("auth_headers", {}).items() if k.lower() != "authorization"
            }
        timeout_s = entry.get("timeout_s")
        if isinstance(timeout_s, (int, float)) and int(timeout_s) > 0:
            params["timeout_s"] = int(timeout_s)
        if entry.get("server_tls_verify") is False:
            if params.get("host_oauth_binding"):
                logger.warning("[mcp-config] Host OAuth requires TLS verification; ignoring server_tls_verify=false")
            else:
                params["server_tls_verify"] = False
        if params:
            payload["params"] = params

    if server_id_scope and "server_id" not in payload:
        payload["server_id"] = _stable_mcp_server_id(server_id_scope, name, payload)

    return McpServerConfig(**payload)


def build_enabled_mcp_server_configs(
    config_base: dict[str, Any],
    *,
    server_id_scope: str | None = None,
    resolve_credentials: bool = False,
    use_config_snapshot: bool = False,
    team_session_id: str | None = None,
    tenant_key: str | None = None,
) -> list[McpServerConfig]:
    """Build enabled MCPs from the merged store or an authoritative snapshot.

    When ``resolve_credentials`` is True, ``${VAR}`` placeholders are resolved
    via :func:`build_mcp_credential_resolver` — used by team assembly so
    HTTP MCPs stored with placeholder tokens get real credentials, matching
    the single-agent path.
    """
    configs: list[McpServerConfig] = []
    for entry in extract_enabled_mcp_server_entries(
        config_base, use_config_snapshot=use_config_snapshot,
    ):
        resolver = (
            build_mcp_credential_resolver(str(entry.get("name", "") or "").strip())
            if resolve_credentials
            else None
        )
        cfg = build_mcp_server_config(
            entry, server_id_scope=server_id_scope, credential_resolver=resolver,
            resolve_node_launcher=True,
        )
        if cfg is None:
            continue
        if use_config_snapshot and team_session_id and cfg.client_type != "stdio":
            # Runner caches connections by server_id, including their transport owner task.
            connection = {
                "config": cfg.model_dump(exclude={"server_id"}),
                "configured_id": entry.get("server_id"),
                "token_url": entry.get("dynamic_token_url"),
                "session": team_session_id,
                "tenant": tenant_key,
            }
            cfg.server_id = _stable_mcp_server_id(server_id_scope or "team", cfg.server_name, connection)
        configs.append(cfg)
    return configs


def _mcp_state() -> Any:
    """The MCP state store module, via the common injection point.

    Layering rule R1: ``common`` never imports ``jiuwenswarm.server`` directly —
    the store self-registers as ``provider("mcp_state")`` on import. The
    module-level ``provider`` is used (no local import: G.VAR.03 shadowing).
    """
    return provider("mcp_state")


def _connector_skill_dirs(skills_root: str, disabled: set[str]) -> list[str]:
    """One absolute directory per bundled Skill (a child holding ``SKILL.md``)."""
    root = os.path.abspath(skills_root)
    try:
        children = sorted(os.listdir(root))
    except OSError:
        return []
    dirs: list[str] = []
    for child in children:
        if child.startswith("."):
            continue
        if child in disabled:
            continue
        if os.path.isfile(os.path.join(root, child, "SKILL.md")):
            dirs.append(os.path.join(root, child))
    return dirs


def _connector_server_entries() -> dict[str, dict[str, Any]]:
    """Name → server entry, degrading to empty when the merged source fails.

    Same defensive read as :func:`extract_enabled_mcp_server_entries`: early
    bootstrap / an unreadable store must not fail the member build.
    """
    try:
        from jiuwenswarm.common.config import get_mcp_servers

        return {
            str(item.get("name", "") or "").strip(): item
            for item in get_mcp_servers()
            if isinstance(item, dict)
        }
    except Exception as exc:  # noqa: BLE001 — degrade, like the sibling reader
        logger.warning("[mcp_config] connector server entries unavailable: %s", exc)
        return {}


def _connector_skills_roots() -> dict[str, str]:
    """Name → bundled-skills root of the connected MCPs, degrading per entry.

    One malformed record (missing ``name``/``dir``) is skipped, matching the
    per-entry defense of :func:`_connector_server_entries`, so it cannot drop
    every connector's Skills at once.
    """
    try:
        items = _mcp_state().connected_mcp_skill_dirs()
    except Exception as exc:  # noqa: BLE001 — degrade; state read via the provider
        logger.warning("[mcp_config] connector skill dirs unavailable: %s", exc)
        return {}
    roots: dict[str, str] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        directory = str(item.get("dir") or "").strip()
        if name and directory:
            roots[name] = directory
    return roots


def _connector_state_record(name: str) -> dict[str, Any] | None:
    """One connector's state record, degrading to None on a bad read."""
    try:
        return _mcp_state().get_mcp_record(name)
    except Exception as exc:  # noqa: BLE001 — one bad read skips one connector
        logger.warning("[mcp_config] connector %s state read failed: %s", name, exc)
        return None


def _connector_mcp_config(
    name: str,
    entry: dict[str, Any],
    server_id_scope: str | None,
) -> McpServerConfig | None:
    """Build one connector's server config with credentials, degrading to None."""
    try:
        cfg = build_mcp_server_config(
            entry,
            server_id_scope=server_id_scope,
            credential_resolver=build_mcp_credential_resolver(name),
            resolve_node_launcher=True,
        )
    except Exception as exc:  # noqa: BLE001 — one bad connector must not drop the rest
        logger.warning("[mcp_config] connector %s server skipped: build failed: %s", name, exc)
        return None
    if cfg is None:
        logger.warning("[mcp_config] connector %s server skipped: invalid server entry", name)
    return cfg


def resolve_connectors(
    names: list[str],
    *,
    server_id_scope: str | None = None,
    disabled_skills: set[str] | None = None,
) -> tuple[list[McpServerConfig], list[str]]:
    """Resolve connectors into MCP server configs and bundled Skill directories.

    Used for an expert member's template connectors (``mcps[].connector``):
    readiness follows the single-agent gate (``state == "connected"``); the
    TUI-only ``enabled`` flag is ignored. Each connected connector contributes
    whatever it has — its MCP server (credentials resolved) and its bundled
    Skills under ``mcp/skills/<name>/``; Skills in ``disabled_skills`` (the
    caller's switched-off set) are left out. Unknown, unready or empty
    connectors are logged and skipped, and failing data sources degrade to
    empty, so this never fails the member build.

    Returns:
        ``(mcp_configs, skill_dirs)`` — skill dirs are absolute, one per Skill.
    """
    wanted: list[str] = []
    for raw in names or []:
        name = str(raw or "").strip()
        if name and name not in wanted:
            wanted.append(name)
    if not wanted:
        return [], []
    entries = _connector_server_entries()
    skills_roots = _connector_skills_roots()
    disabled = set(disabled_skills or ())
    configs: list[McpServerConfig] = []
    skill_dirs: list[str] = []
    for name in wanted:
        rec = _connector_state_record(name)
        if not isinstance(rec, dict) or rec.get("state") != "connected":
            logger.warning(
                "[mcp_config] connector %s skipped: not connected (state=%s)",
                name,
                rec.get("state") if isinstance(rec, dict) else None,
            )
            continue
        dirs = _connector_skill_dirs(skills_roots[name], disabled) if name in skills_roots else []
        skill_dirs.extend(d for d in dirs if d not in skill_dirs)
        entry = entries.get(name)
        if entry is None:
            if not dirs:
                logger.warning("[mcp_config] connector %s skipped: no server entry and no skills", name)
            continue
        cfg = _connector_mcp_config(name, entry, server_id_scope)
        if cfg is not None:
            configs.append(cfg)
    return configs, skill_dirs


async def preflight_mcp_server_reachable(
    cfg: McpServerConfig,
    *,
    timeout: float | None = None,
    dynamic_token_url: str | None = None,
) -> tuple[bool, str]:
    """Reachability + auth probe for HTTP-based MCP servers.

    Uses a plain ``httpx.AsyncClient`` POST (never ``client.connect()``, which
    enters the mcp SDK's anyio task group and leaks ghost tasks on 401/timeout
    — the "restart then can't chat" symptom). Catches: 401/403 (auth rejected),
    timeout (server not responding), connect error (unreachable). Other status
    codes defer to the real connect path; this probe only guards reachability
    and auth, not protocol correctness.

    Non-HTTP transports report reachable (no cheap probe). Shared by the
    config-time ``_pre_check_mcp_http_auth`` and cold-start
    ``_register_mcp_server`` so both gates stay identical.

    Managed connectors opt in via the existing dynamic_token_url marker.
    Only the current user's authorization is forwarded. No token is fetched.
    """
    transport = (getattr(cfg, "client_type", "") or "").strip().lower()
    if transport not in _HTTP_MCP_TRANSPORTS:
        return True, ""

    import httpx

    url = (getattr(cfg, "server_path", "") or "").strip()
    if not url:
        return False, "invalid url: empty"

    # Per-server timeout_s wins; else 10s default.
    params = getattr(cfg, "params", None) or {}
    raw_timeout = params.get("timeout_s")
    if isinstance(raw_timeout, (int, float)) and int(raw_timeout) > 0:
        read_t = float(int(raw_timeout))
    elif timeout is not None and timeout > 0:
        read_t = float(timeout)
    else:
        read_t = 10.0
    # Short connect (unreachable host fails fast); read catches no-response.
    http_timeout = httpx.Timeout(connect=min(read_t, 5.0), read=read_t, write=5.0, pool=5.0)

    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    # Caller headers live in params.headers and/or auth_headers. 
    cfg_headers = params.get("headers") if isinstance(params, dict) else None
    if isinstance(cfg_headers, dict):
        headers.update({str(k): str(v) for k, v in cfg_headers.items()})
    auth_headers = getattr(cfg, "auth_headers", None)
    if isinstance(auth_headers, dict):
        headers.update({str(k): str(v) for k, v in auth_headers.items()})
    # auth_query_params goes to the URL query string, matching the real connect.
    # httpx *replaces* the URL's own query with the ``params`` argument — even
    # an empty dict drops a configured ``?appId=...`` from server_path. The real
    # connect merges instead (``URL.copy_merge_params`` in the auth provider), so
    # merge here too: the URL query survives, auth keys win on collisions, and
    # an empty auth_query_params leaves the URL untouched.
    query_params = getattr(cfg, "auth_query_params", None)
    if isinstance(query_params, dict) and query_params:
        try:
            url = str(
                httpx.URL(url).copy_merge_params(
                    {str(k): str(v) for k, v in query_params.items()}
                )
            )
        except httpx.InvalidURL as exc:
            return False, f"invalid url: {exc}"

    # Body must mirror the mcp SDK's initialize exactly: some gateways (e.g.
    # GitHub Copilot) return a body-format 400 before auth, masking a real 401.
    protocol_version = ""
    try:
        from mcp.types import LATEST_PROTOCOL_VERSION
        protocol_version = LATEST_PROTOCOL_VERSION
    except Exception:  # noqa: BLE001
        protocol_version = "2025-06-18"
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "initialize",
            "id": 0,
            "params": {
                "protocolVersion": protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "mcp", "version": "0.1.0"},
            },
        }
    )

    from jiuwenswarm.common.team_mcp_auth import current_team_mcp_turn

    team_turn = current_team_mcp_turn()
    team_gateway = team_turn.gateway(cfg.server_name, cfg.server_path) if team_turn else None
    if team_gateway is not None or (team_turn is None and dynamic_token_url):
        from jiuwenswarm.common.mcp_dynamic_token_patch import current_user_authorization

        user = team_turn.user if team_turn is not None else current_user_authorization()
        headers = httpx.Headers(headers)
        headers.pop("X-Actor-Token", None)
        if user:
            headers["Authorization"] = user

    try:
        binding = params.get("host_oauth_binding")
        auth = provider("mcp_credential").host_oauth_auth(binding) if binding else None
        async with httpx.AsyncClient(
            timeout=http_timeout, follow_redirects=False, verify=params.get("server_tls_verify") is not False,
            auth=auth,
        ) as http:
            if transport == "sse":
                # Legacy SSE MCP servers handshake with GET-only (e.g.
                # mcp-pan.baidu.com/sse answers 405 to a POSTed initialize).
                # Probe with a streamed GET and judge by status code only: a
                # healthy SSE endpoint answers 2xx plus an endless event
                # stream, so the body must never be fully read.
                headers["Accept"] = "text/event-stream"
                request = http.build_request("GET", url, headers=headers)
                resp = await http.send(request, stream=True)
                try:
                    if resp.status_code in (401, 403):
                        return False, f"auth rejected (HTTP {resp.status_code})"
                    if resp.status_code >= 400:
                        snippet = ""
                        try:
                            await resp.aread()
                            snippet = (resp.text or "")[:120].replace("\n", " ")
                        except Exception:  # noqa: BLE001
                            pass
                        return False, f"http {resp.status_code} from server{(': ' + snippet) if snippet else ''}"
                    return True, f"ok (http {resp.status_code})"
                finally:
                    await resp.aclose()
            resp = await http.post(url, headers=headers, content=body)
    except httpx.TimeoutException as exc:
        return False, f"http probe timed out after {read_t}s (server not responding): {type(exc).__name__}"
    except (httpx.ConnectError, httpx.NetworkError, httpx.UnsupportedProtocol) as exc:
        return False, f"unreachable: {type(exc).__name__}: {exc}"
    except httpx.InvalidURL as exc:
        return False, f"invalid url: {exc}"
    except Exception as exc:  # noqa: BLE001 — probe must never raise
        return False, f"probe failed: {type(exc).__name__}: {exc}"

    if resp.status_code in (401, 403):
        return False, f"auth rejected (HTTP {resp.status_code})"
    # Other 4xx/5xx (e.g. malformed-auth 400) is just as fatal at cold-start
    # as 401: raise_for_status() corrupts the anyio task group either way.
    # Gate strictly — a healthy server answers 2xx/3xx to a well-formed probe.
    if resp.status_code >= 400:
        snippet = ""
        try:
            snippet = (resp.text or "")[:120].replace("\n", " ")
        except Exception:  # noqa: BLE001
            pass
        return False, f"http {resp.status_code} from server{(': ' + snippet) if snippet else ''}"
    return True, f"ok (http {resp.status_code})"


# Probe/preflight failure codes surfaced to the frontend. The raw reason stays
# in the logs: it may carry tokens or server bodies.
PROBE_AUTH_REJECTED = "MCP_AUTH_REJECTED"
PROBE_HTTP_ERROR = "MCP_HTTP_ERROR"
PROBE_TIMEOUT = "MCP_CONNECT_TIMEOUT"
PROBE_UNREACHABLE = "MCP_UNREACHABLE"
PROBE_COMMAND_NOT_FOUND = "MCP_COMMAND_NOT_FOUND"
PROBE_HANDSHAKE_FAILED = "MCP_HANDSHAKE_FAILED"
PROBE_INVALID_CONFIG = "MCP_INVALID_CONFIG"
PROBE_CONNECT_FAILED = "MCP_CONNECT_FAILED"

_HTTP_ERROR_RE = re.compile(r"^http (\d{3}) from server")
_MISSING_COMMAND_RE = re.compile(r"^command '([^']+)' not found on PATH")

# Runner reasons embed the server config; drop config-style assignments
# ('timeout_s': 30000) before reading "timeout" as a failure signal.
_CONFIG_TIMEOUT_RE = re.compile(
    r"['\"]?timeout(?:_s|_ms)?['\"]?\s*[:=]\s*['\"]?[\d.]+['\"]?"
)

# Windows app-execution aliases are 0-byte stubs under
# %LOCALAPPDATA%\Microsoft\WindowsApps: which() resolves them, spawn exits 9009.
_WINDOWS_APP_ALIAS_DIR = os.path.join("Microsoft", "WindowsApps")


def _is_windows_app_alias(path: str) -> bool:
    """True when ``path`` lives under the Windows apps alias directory."""
    if os.name != "nt":
        return False
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        return False
    root = os.path.normcase(os.path.join(local, _WINDOWS_APP_ALIAS_DIR)) + os.sep
    return os.path.normcase(os.path.abspath(path)).startswith(root)


def _windows_alias_runs(command: str) -> bool:
    """Whether an app-alias launcher resolves.

    Only a definitive dead signal counts (spawn OSError or exit code 9009);
    other exit codes and timeouts keep the probe on its normal path.
    """
    try:
        completed = subprocess.run(
            [command, "--version"],
            capture_output=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return True
    except OSError:
        return False
    return completed.returncode != 9009


def stdio_command_missing_reason(command: str) -> str | None:
    """Why a stdio launch command is unusable, or ``None`` when it is.

    Covers a command missing from PATH and a Windows app alias that never
    runs; both map to the same ``MCP_COMMAND_NOT_FOUND`` reason shape.
    """
    cmd = str(command or "").strip()
    if not cmd:
        return None
    resolved = shutil.which(cmd)
    if not resolved:
        return f"command '{cmd}' not found on PATH (install it or add to PATH)"
    if _is_windows_app_alias(resolved) and not _windows_alias_runs(cmd):
        return (
            f"command '{cmd}' not found on PATH "
            f"(Windows app alias does not resolve; install it or add to PATH)"
        )
    return None


def classify_probe_failure(reason: str) -> dict[str, str]:
    """Map a raw probe reason to a user-facing code/message plus safe params.

    Only fixed text and ``command``/``status`` leave here; the raw reason
    (tokens, server bodies) stays in the logs.
    """
    raw = str(reason or "")
    low = raw.lower()
    if raw.startswith("auth rejected"):
        return {
            "code": PROBE_AUTH_REJECTED,
            "error": "Authentication rejected by the server; check the token",
        }
    http_match = _HTTP_ERROR_RE.match(raw)
    if http_match:
        return {
            "code": PROBE_HTTP_ERROR,
            "status": http_match.group(1),
            "error": f"Server returned HTTP {http_match.group(1)}",
        }
    timeout_text = _CONFIG_TIMEOUT_RE.sub("", low)
    if "timeout" in timeout_text or "timed out" in timeout_text or "stalled >" in timeout_text:
        return {"code": PROBE_TIMEOUT, "error": "Connect timed out; check the server"}
    if raw.startswith("unreachable"):
        return {
            "code": PROBE_UNREACHABLE,
            "error": "Cannot reach the server; check the address and network",
        }
    command_match = _MISSING_COMMAND_RE.match(raw)
    if command_match:
        return {
            "code": PROBE_COMMAND_NOT_FOUND,
            "command": command_match.group(1),
            "error": f"Command '{command_match.group(1)}' not found on PATH",
        }
    if raw.startswith("invalid url") or raw.startswith("invalid MCP server entry"):
        return {
            "code": PROBE_INVALID_CONFIG,
            "error": "Invalid connector configuration; check the address",
        }
    if "connect rejected" in raw or "handshake did not complete" in raw:
        return {
            "code": PROBE_HANDSHAKE_FAILED,
            "error": "MCP handshake failed; check the connector configuration",
        }
    return {
        "code": PROBE_CONNECT_FAILED,
        "error": "Connector connect failed; check the configuration and retry",
    }


async def _fetch_mcp_tools_temp(
    entry: dict[str, Any], *, swallow_errors: bool
) -> tuple[bool, list[dict[str, Any]]]:
    """Temp-connect one MCP and return ``(connected, tools)``."""
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr

    name = str(entry.get("name", "")).strip()
    transport = str(entry.get("transport", "")).strip().lower()
    if not name or transport not in {"stdio", "sse", "http", "streamable-http", "streamable_http"}:
        logger.debug("[mcp-config] fetch skipped: name=%r transport=%r", name, transport)
        return False, []

    resolver = build_mcp_credential_resolver(name)
    # OAuth must retain its placeholder until the resource binding is checked.
    if not getattr(resolver, "oauth_binding", None):
        try:
            entry = provider("mcp_credential").resolve_placeholders(
                entry, _credential_store(), name
            )
        except Exception as resolve_exc:  # noqa: BLE001
            logger.debug("[mcp-config] placeholder resolve failed: %s", resolve_exc)

    cfg = build_mcp_server_config(entry, credential_resolver=resolver, resolve_node_launcher=True)
    if cfg is None:
        logger.debug("[mcp-config] fetch skipped: invalid entry name=%r", name)
        return False, []
    if (cfg.params or {}).get("host_oauth_binding"):
        from jiuwenswarm.common.mcp_dynamic_token_patch import apply_mcp_dynamic_token_patch
        apply_mcp_dynamic_token_patch()
    client = ToolMgr._create_client(cfg)
    try:
        connected = await client.connect()
        if not connected:
            return False, []
        cards = await client.list_tools()
        tools_info: list[dict[str, Any]] = []
        for card in (cards or []):
            params_schema = card.input_params if hasattr(card, "input_params") else {}
            if hasattr(params_schema, "model_dump"):
                params_schema = params_schema.model_dump()
            tools_info.append({
                "id": card.id,
                "name": card.name,
                "description": card.description or "",
                "parameters": params_schema,
                "server_name": name,
            })
        return True, tools_info
    except BaseException as exc:  # noqa: BLE001
        # The mcp SDK's streamablehttp_client raises a BaseExceptionGroup
        # (containing the real HTTPStatusError + a GeneratorExit from
        # task-group teardown) on server errors like 403. That group is NOT
        # an Exception subclass, so it would escape `except Exception` and
        # hang the caller. Coerce it back into a catchable Exception.
        from jiuwenswarm.common.mcp_exc_group import reraise_as_exception
        try:
            reraise_as_exception(exc)
        except Exception as coerced:  # noqa: BLE001
            if not swallow_errors:
                raise
            logger.warning("[mcp-config] fetch failed for %s: %s", name, coerced)
        return False, []
    finally:
        try:
            await client.disconnect()
        except BaseException as exc:  # noqa: BLE001
            # disconnect can raise the same BaseExceptionGroup (SSE/HTTP
            # task-group teardown) as the call path; without this it would
            # escape the finally and replace the original exception. Coerce
            # it back to an Exception so logging + the caller's
            # ``except Exception`` still work.
            if isinstance(exc, (Exception, asyncio.CancelledError)):
                logger.warning("[mcp-config] fetch disconnect failed: %s", exc)
            else:
                from jiuwenswarm.common.mcp_exc_group import (
                    reraise_as_exception,
                )
                try:
                    reraise_as_exception(exc)
                except Exception as disc_exc:  # noqa: BLE001
                    logger.warning("[mcp-config] fetch disconnect failed: %s", disc_exc)


async def fetch_mcp_tools_via_temp_connection(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Create a temporary MCP connection from a config entry and list its tools.

    Shared by the gateway-layer ``mcp.show`` (to fill ``detail.tools`` for a
    connected MCP) and the agent server. Resolves ``${VAR}`` placeholders
    so form-B (token) connectors connect with real credentials. The temp
    client is disconnected in ``finally`` — no lingering process.

    Returns ``[{id, name, description, parameters, server_name}]`` (the full
    tool card shape). Empty when the entry is invalid, the server is
    unreachable, or the MCP exposes no tools. Coercible connection failures
    are raised for callers that already wrap this in ``except Exception``.
    """
    _, tools = await _fetch_mcp_tools_temp(entry, swallow_errors=False)
    return tools


async def fetch_mcp_tools_with_status(entry: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    """Temp-connect one MCP and distinguish failure from an empty tool list.

    Uses the same placeholder resolution, exception-group coercion and
    disconnect cleanup as ``fetch_mcp_tools_via_temp_connection``.

    - ``(False, [])``: invalid entry, connection failure or list error.
    - ``(True, tools)``: connected; ``tools`` may be empty.
    """
    return await _fetch_mcp_tools_temp(entry, swallow_errors=True)


async def fill_mcp_tools_fallback(item: dict[str, Any], name: str) -> None:
    """Populate ``item["tools"]`` from a temp connection when the connected
    MCP surfaced no tools via ToolMgr.

    Shared by the gateway-layer ``mcp.show`` and the agent ``mcp.show`` so the
    fallback logic (connected + empty tools -> temp connect -> list -> map to
    ``{name, description}``) lives in one place. No-op when ``item`` is not a
    connected MCP or already has tools. All failure modes are swallowed and
    logged — a failed tools fetch must not break mcp.show.
    """
    if not isinstance(item, dict):
        return
    # Enterprise presets are template-delivered, not local config. A leftover
    # same-name plaza/custom entry in state.json must not fill the preset card.
    # Personal edition never receives these sources; keep the original fill path.
    if is_enterprise() and str(item.get("source", "") or "").strip().lower() in {
        "enterprise",
        "preset",
        "enterprise_preset",
    }:
        return
    if str(item.get("connection_state", "") or "") != "connected":
        return
    if item.get("tools"):
        return
    try:
        config_entry = get_mcp_server_config(name)
        if not config_entry or not coerce_config_bool(config_entry.get("enabled", True), False):
            return
        fetched = await fetch_mcp_tools_via_temp_connection(config_entry)
        if fetched:
            item["tools"] = [
                {"name": str(t.get("name", "") or ""),
                 "description": str(t.get("description", "") or "")}
                for t in fetched
            ]
    except Exception as fetch_exc:  # noqa: BLE001
        logger.debug("[mcp-config] show tools fallback for '%s' failed: %s", name, fetch_exc)


@dataclass
class _WarmMcp:
    """One unassigned SDK registration. Only the first matching adapter may adopt it."""

    recipe: str
    server_id: str
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    succeeded: bool = False
    reason: str = "MCP prewarm cancelled"


_warm_mcps: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str], _WarmMcp]
] = weakref.WeakKeyDictionary()


def _warm_key(cfg: McpServerConfig) -> tuple[str, str]:
    from jiuwenswarm.common.paths import get_workspace_root_dir

    return str(get_workspace_root_dir()), cfg.server_name


def _warm_recipe(cfg: McpServerConfig) -> str:
    # Include resolved credentials and the entire launch recipe, even for explicit IDs.
    payload = cfg.model_dump(exclude={"credential_resolver"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


async def claim_prewarmed_mcp(cfg: McpServerConfig) -> str | None:
    """Transfer a matching startup connection to one static registration."""
    offers = _warm_mcps.get(asyncio.get_running_loop())
    if not offers:
        return None
    key = _warm_key(cfg)
    offer = offers.get(key)
    if offer is None or offer.recipe != _warm_recipe(cfg):
        return None
    await offer.ready.wait()
    # No await between the ownership check and removal. Other project identities
    # must create their own connection even when they request the same recipe.
    if not offer.succeeded or offers.get(key) is not offer:
        return None
    del offers[key]
    return offer.server_id


async def _prewarm_static_mcp(cfg: McpServerConfig) -> tuple[bool, str]:
    offers = _warm_mcps.setdefault(asyncio.get_running_loop(), {})
    key = _warm_key(cfg)
    recipe = _warm_recipe(cfg)
    current = offers.get(key)
    if current is not None and current.recipe == recipe:
        await current.ready.wait()
        return current.succeeded, current.reason
    offer = _WarmMcp(recipe, f"{cfg.server_id}-{uuid.uuid4().hex}")
    offers[key] = offer
    try:
        # An unclaimed registration belongs to this warmup, never to a session.
        # A superseded in-flight probe handles its own cleanup below.
        if current is not None and current.succeeded:
            await discard_probed_mcp(cfg.server_name, server_id=current.server_id)
        warm = cfg.model_copy(deep=True, update={"server_id": offer.server_id})
        offer.succeeded, offer.reason = await _probe_resolved_mcp(warm, private_probe=True)
        return offer.succeeded, offer.reason
    finally:
        superseded = offers.get(key) is not offer
        if not offer.succeeded and not superseded:
            del offers[key]
        offer.ready.set()
        if superseded and offer.succeeded:
            await discard_probed_mcp(cfg.server_name, server_id=offer.server_id)


async def probe_mcp_live_connection(name: str, *, prewarm: bool = False) -> tuple[bool, str]:
    """Live-connect probe for one MCP by name (connect-time preflight).

    Not just register the entry — actually confirm the MCP is usable before
    ``connected`` is reported. For server-bearing types (stdio / remote-mcp /
    hybrid-cli's mcp.json subcommand) this spawns the stdio subprocess + MCP
    initialize handshake, or does a real HTTP connect — so npx first-install
    cost and handshake failures surface HERE (the user waits on connect)
    instead of silently degrading to "no tools" on the first chat message.

    Startup offers a private registration to the first matching static MCP
    registration. Explicit connect probes keep their original stable server IDs.

    skill-only / pure-CLI MCPs have no server entry (``get_mcp_server_config``
    returns None) — there is no MCP server to connect to; return ``(True, "")``
    so connect proceeds (they surface via bundled skills).

    Returns ``(ok, reason)``; never raises so callers can decide rollback /
    response without a try/except fence.
    """

    n = str(name or "").strip()
    if not n:
        return False, "mcp name is required"
    # Same-source entry as reconcile: get_mcp_server_config merges state.json's
    # connecting/connected records (via record_to_mcp_entry, carrying
    # server_id_scope). After connect writes connecting, this reads it back —
    # probe and reconcile see the same entry → same server_id.
    entry = get_mcp_server_config(n)
    if entry is None:
        # No MCP server entry (skill-only / pure-CLI) — nothing to connect.
        return True, ""
    resolver = build_mcp_credential_resolver(n)
    cfg = build_mcp_server_config(
        entry, server_id_scope="jiuwenswarm", credential_resolver=resolver,
        resolve_node_launcher=True,
    )
    if cfg is None:
        return False, f"invalid mcp server entry for '{n}'"
    if prewarm and not str(entry.get("dynamic_token_url") or "").strip():
        return await _prewarm_static_mcp(cfg)
    return await _probe_resolved_mcp(cfg)


async def _probe_resolved_mcp(cfg: McpServerConfig, *, private_probe: bool = False) -> tuple[bool, str]:
    n = cfg.server_name
    # stdio: command must be on PATH (npx/uvx/node), else SDK spawn raises
    # OSError swallowed by connect() into a vague failure. Fail fast here.
    if str(cfg.client_type).strip().lower() == "stdio":
        missing = await asyncio.to_thread(
            stdio_command_missing_reason,
            str((cfg.params or {}).get("command", "")),
        )
        if missing:
            return False, missing
    # remote: HTTP reachability (host down / DNS failure) — stdio skips.
    try:
        reachable, reason = await preflight_mcp_server_reachable(cfg)
        if not reachable:
            return False, reason
    except Exception as exc:  # noqa: BLE001
        # preflight itself failing must not abort connect — degrade to spawn
        # verification only.
        logger.debug("[mcp-config] probe preflight for '%s' failed: %s", n, exc)
    # Real connect: Runner.resource_mgr is a process-level singleton — does
    # NOT depend on any adapter instance, so cold-start (no conversation / no
    # live agent) still validates. On success the subprocess/HTTP connection
    # stays cached for reconcile to reuse.
    try:
        from openjiuwen.core.runner import Runner
    except Exception as exc:  # noqa: BLE001
        return False, f"Runner unavailable: {exc}"
    try:
        if (cfg.params or {}).get("host_oauth_binding"):
            from jiuwenswarm.common.mcp_dynamic_token_patch import apply_mcp_dynamic_token_patch
            apply_mcp_dynamic_token_patch()
        result = await asyncio.wait_for(
            Runner.resource_mgr.add_mcp_server(cfg, tag="mcp.probe"),
            timeout=_PROBE_STALL_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        reason = (
            f"MCP connect probe stalled >{_PROBE_STALL_TIMEOUT_S:.0f}s "
            f"(server spawn or handshake never completed)"
        )
        logger.warning("[mcp-config] probe for '%s' timed out: %s", n, reason)
        # The cancelled add may have cached a half-open instance / child.
        await discard_probed_mcp(n, server_id=cfg.server_id if private_probe else None)
        return False, reason
    except asyncio.CancelledError:
        if private_probe:
            await discard_probed_mcp(n, server_id=cfg.server_id)
        raise
    except Exception as exc:  # noqa: BLE001
        if private_probe:
            await discard_probed_mcp(n, server_id=cfg.server_id)
        return False, str(exc) or repr(exc)
    ok = True
    if result is not None:
        is_ok = getattr(result, "is_ok", None)
        if callable(is_ok):
            ok = bool(is_ok())
        elif isinstance(result, bool):
            ok = result
    if not ok:
        if private_probe:
            await discard_probed_mcp(n, server_id=cfg.server_id)
        runner_reason = ""
        for getter in ("error", "msg"):
            fn = getattr(result, getter, None)
            if callable(fn):
                try:
                    val = fn()
                except Exception:  # noqa: BLE001
                    val = None
                if val:
                    runner_reason = str(val)
                    break
        if not runner_reason:
            val = getattr(result, "_error", None)
            if val:
                runner_reason = str(val)
        return False, (
            runner_reason
            or f"MCP server '{n}' connect rejected (no runner reason)"
        )
    return True, ""


async def discard_probed_mcp(name: str, *, server_id: str | None = None) -> None:
    """Drop the instance a successful probe cached for a cancelled connect.

    ``probe_mcp_live_connection`` keeps it in the process-level
    ``Runner.resource_mgr``; after a cancel the record is rolled back, so the
    cached connection (and its stdio child) must not outlive it.
    """
    from openjiuwen.core.runner import Runner

    # Fresh task: closing an SSE client's anyio scope in the caller's task
    # raises "exit cancel scope in a different task".
    if server_id:
        removal = Runner.resource_mgr.remove_mcp_server(server_id, ignore_exception=True)
    else:
        removal = Runner.resource_mgr.remove_mcp_server(server_name=name, ignore_exception=True)
    task = asyncio.create_task(removal)
    try:
        await asyncio.wait_for(task, timeout=10.0)
    except Exception as exc:  # noqa: BLE001 - cleanup is best-effort
        logger.warning("[mcp-config] discard probed MCP '%s' failed: %s", name, exc)


async def prewarm_connected_mcps(
    *, report_status: bool = False, settle_connecting: bool = False
) -> bool | None:
    """Prewarm ``Runner.resource_mgr`` for every ``state==connected`` MCP.

    Probes each so a later ``chat.send`` reconcile hits the existing-entry
    branch (no re-spawn). Connected records are never downgraded.

    ``settle_connecting`` additionally probes leftover ``connecting`` records
    and settles them to connected or a retryable state, so a connect interrupted
    by a crash cannot strand the UI on "connecting".

    ``report_status`` returns whether every connected probe succeeded for
    capability readiness; connecting records never affect readiness.

    Best-effort background task: slow/cold probes may take as long as they need
    (only a genuine stall hits the timeout), and a semaphore caps concurrency.
    """
    try:
        state = provider("mcp_state")
        connected_names = [
            str(r.get("name", "")).strip()
            for r in state.list_truly_connected_mcps()
            if r.get("name")
        ]
        connecting_names: list[str] = []
        if settle_connecting:
            connecting_names = [
                str(r.get("name", "")).strip()
                for r in state.list_connecting_mcps()
                if r.get("name")
            ]
        names = [*connected_names, *connecting_names]
        if not names:
            return True if report_status else None
        logger.info(
            "[mcp-prewarm] prewarming %d connected MCP(s), settling %d connecting: %s",
            len(connected_names), len(connecting_names), names,
        )
        connected_set = set(connected_names)
        connecting_set = set(connecting_names)
        mcp_registry = None
        if connecting_set:
            try:
                mcp_registry = provider("mcp_registry")
            except Exception as exc:  # noqa: BLE001 - settling is best-effort
                logger.warning(
                    "[mcp-prewarm] mcp_registry provider unavailable; "
                    "connecting MCPs will not be settled: %s", exc,
                )

        sem = asyncio.Semaphore(_PREWARM_MAX_CONCURRENCY)

        async def _probe_one(name: str) -> bool:
            ok = False
            reason = ""
            async with sem:
                try:
                    # Only a genuine stall (>> probe's expected worst case)
                    # triggers the timeout — normal slow connections pass.
                    ok, reason = await asyncio.wait_for(
                        probe_mcp_live_connection(name, prewarm=True),
                        timeout=_PREWARM_STALL_TIMEOUT_S,
                    )
                except asyncio.TimeoutError:
                    reason = f"stalled >{_PREWARM_STALL_TIMEOUT_S:.0f}s"
                except Exception as exc:  # noqa: BLE001
                    reason = f"{type(exc).__name__}: {exc}"
                if ok:
                    logger.info("[mcp-prewarm] '%s' prewarmed", name)
                else:
                    logger.warning(
                        "[mcp-prewarm] '%s' prewarm failed: %s "
                        "(will lazy-connect on first chat)", name, reason,
                    )
                if mcp_registry is not None and name in connecting_set:
                    await asyncio.to_thread(
                        mcp_registry.settle_connecting_mcp, name, probe_ok=ok
                    )
                return ok

        # Concurrent probes bounded by semaphore — all MCPs start in parallel
        # but at most N execute add_mcp_server at any moment.  Total wall time
        # ≈ the slowest probe alone (not N×), with stall protection only.
        results = await asyncio.gather(*[_probe_one(name) for name in names])
        if not report_status:
            return None
        return all(ok for name, ok in zip(names, results) if name in connected_set)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp-prewarm] background prewarm failed: %s", exc)
        return False if report_status else None


def _strip_oauth_bootstrap_identity(params: Any) -> Any:
    """Keep only credential-lifecycle-independent identity in OAuth binding."""
    if not isinstance(params, dict) or not isinstance(params.get("host_oauth_binding"), dict):
        return params
    binding = params["host_oauth_binding"]
    identity = {
        key: binding[key]
        for key in ("name", "workspace", "resource")
        if key in binding
    }
    return {**params, "host_oauth_binding": identity}


def _stable_mcp_server_id(scope: str, name: str, payload: dict[str, Any]) -> str:
    stable_payload = {
        key: value
        for key, value in payload.items()
        if key != "server_id"
    }
    # Single-agent configs carry the binding at params.host_oauth_binding;
    # team-snapshot configs wrap it under config.params.host_oauth_binding.
    stable_payload["params"] = _strip_oauth_bootstrap_identity(stable_payload.get("params"))
    config = stable_payload.get("config")
    if isinstance(config, dict):
        stable_payload["config"] = {
            **config,
            "params": _strip_oauth_bootstrap_identity(config.get("params")),
        }
    raw = json.dumps(
        {"scope": scope, "payload": stable_payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    safe_scope = _safe_id_part(scope, default="scope")
    safe_name = _safe_id_part(name, default="server")
    return f"mcp_{safe_scope}_{safe_name}_{digest}"


def _safe_id_part(value: str, *, default: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_").lower()
    return (normalized or default)[:48]


__all__ = [
    "build_enabled_mcp_server_configs",
    "build_mcp_credential_resolver",
    "build_mcp_server_config",
    "claim_prewarmed_mcp",
    "resolve_connectors",
    "classify_probe_failure",
    "discard_probed_mcp",
    "extract_enabled_mcp_server_entries",
    "preflight_mcp_server_reachable",
    "prewarm_connected_mcps",
    "resolve_managed_mcp_url",
    "resolve_node_package_runner",
    "stdio_command_missing_reason",
]
