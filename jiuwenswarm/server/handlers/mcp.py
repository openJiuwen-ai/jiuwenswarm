# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""config.yaml 里的 MCP 服务管理，对应 /mcp 命令。

MCP 是给 Agent 接外部工具的一种协议。这条命令负责增删改查配置里的服务。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, NamedTuple

from jiuwenswarm.common.config import (
    coerce_config_bool,
    get_config,
    get_config_yaml_mcp_servers,
    get_mcp_server_config,
    get_mcp_servers,
    remove_mcp_server,
    set_mcp_server_enabled,
    upsert_mcp_server,
)
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.runtime.mcp.sanitize import _mask_sensitive_fields
from jiuwenswarm.enterprise.edition import is_enterprise
from jiuwenswarm.server.runtime.session.session_history import append_history_record

logger = logging.getLogger(__name__)


class McpUpsertTypes(NamedTuple):
    """新增或更新时，成功和失败两种回包类型放在一起，避免参数太多。"""

    ok: str
    fail: str


async def _pre_check_mcp_server(server_payload: dict[str, Any]) -> tuple[bool, str]:
    """Try a temporary connection to verify the MCP server is reachable.

    Uses ``logging.disable(CRITICAL)`` to silence the SDK's verbose
    "Failed to parse JSONRPC message" tracebacks and wraps everything
    in tight timeouts so a broken server cannot block the caller.

    Returns ``(ok, message)``.
    """
    import logging as _logging
    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr

    name = server_payload.get("name", "")
    transport = server_payload.get("transport", "")

    # Build McpServerConfig (same logic as _fetch_mcp_tools_from_config)
    payload: dict[str, Any] = {"server_name": name, "client_type": transport}
    if transport == "stdio":
        command = server_payload.get("command", "")
        if not command:
            return True, "skipped: no command"
        # stdio 预检查改为纯静态校验,静态校验零 spawn、零 anyio。
        if not shutil.which(command):
            return False, f"{name} (stdio) pre-check failed: command not found in PATH: {command}"
        raw_args = server_payload.get("args") or []
        if isinstance(raw_args, list):
            for arg in raw_args:
                if not isinstance(arg, str):
                    continue
                looks_like_path = (
                    arg.startswith(("/", "./", "../", "~"))
                    or arg.endswith((".js", ".mjs", ".cjs", ".json", ".py", ".sh"))
                )
                if looks_like_path and not Path(arg).expanduser().exists():
                    return False, f"{name} (stdio) pre-check failed: file not found: {arg}"
        return True, f"{name} (stdio) pre-check passed (static)"
    else:
        url = server_payload.get("url", "")
        if not url:
            return True, "skipped: no url"
        payload["server_path"] = url
        params = {}
        if server_payload.get("server_tls_verify") is False:
            params["server_tls_verify"] = False
        if isinstance(server_payload.get("headers"), dict):
            params["headers"] = {str(k): str(v) for k, v in server_payload["headers"].items()}
        if params:
            payload["params"] = params

    cfg = McpServerConfig(**payload)
    client = ToolMgr._create_client(cfg)
    _logging.disable(_logging.CRITICAL)
    try:
        connected = await asyncio.wait_for(client.connect(), timeout=15.0)
        if not connected:
            return False, f"{name} ({transport}) pre-check failed: connection refused"
        return True, f"{name} ({transport}) pre-check passed"
    except asyncio.TimeoutError:
        return False, f"{name} ({transport}) pre-check failed: connection timed out"
    except Exception as exc:
        return False, f"{name} ({transport}) pre-check failed: {exc}"
    finally:
        _logging.disable(_logging.NOTSET)
        try:
            await asyncio.wait_for(client.disconnect(), timeout=5.0)
        except Exception as exc:  # noqa: BLE001
            # disconnect runs anyio task-group teardown which raises an
            # ExceptionGroup (Exception subclass) on SSE/HTTP streamable
            # clients. The pre-check already returns a (ok, msg) tuple, so
            # just swallow the disconnect error.
            logger.debug(
                "[mcp] pre-check disconnect for %s failed: %r", name, exc,
            )


async def _pre_check_mcp_http_auth(
    server_payload: dict[str, Any]
) -> tuple[bool, str]:
    """Config-time HTTP probe: reject bad auth (401/403), timeouts, and
    unreachable hosts before writing config.yaml. Delegates to
    ``preflight_mcp_server_reachable`` (shared with cold-start) so both
    gates stay identical. See that function for the anyio-corruption
    rationale.
    """
    from jiuwenswarm.common.mcp_config import (
        build_mcp_credential_resolver,
        build_mcp_server_config,
        preflight_mcp_server_reachable,
    )

    name = str(server_payload.get("name", "") or "").strip()
    transport = str(server_payload.get("transport", "") or "").strip().lower()
    cfg = build_mcp_server_config(
        server_payload, server_id_scope="jiuwenswarm",
        credential_resolver=build_mcp_credential_resolver(name),
    )
    if cfg is None:
        return False, f"{name} ({transport}) pre-check failed: invalid config entry"
    ok, reason = await preflight_mcp_server_reachable(cfg)
    if ok:
        return True, f"{name} ({transport}) pre-check passed: {reason}"
    return False, f"{name} ({transport}) pre-check failed: {reason}"


async def _fetch_mcp_tools_from_config(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Create a temporary MCP connection from config entry and list tools.

    Thin delegate to the shared :func:`fetch_mcp_tools_via_temp_connection`
    so the gateway-layer ``mcp.show`` and the agent-layer command.mcp paths
    use one implementation (placeholder resolve, anyio exception-group
    coercion, disconnect cleanup all live in one place)."""
    from jiuwenswarm.common.mcp_config import fetch_mcp_tools_via_temp_connection
    return await fetch_mcp_tools_via_temp_connection(entry)


async def _collect_mcp_server_tools(
    item: dict[str, Any],
    name: str,
    fetch_tools: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]] | None = None,
) -> list[dict[str, Any]]:
    """Collect MCP tool cards from ToolMgr, falling back to a temp connection."""
    tools_info: list[dict[str, Any]] = []
    try:
        from openjiuwen.core.runner import Runner
        resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
        if resource_registry is not None:
            tool_mgr = resource_registry.tool()
            server_ids = list(tool_mgr.get_mcp_server_ids(name))
            if not server_ids:
                for sid, res in getattr(tool_mgr, "_mcp_server_resources", {}).items():
                    if getattr(res.config, "server_name", "") == name:
                        server_ids.append(sid)
            from jiuwenswarm.common.mcp_config import (
                filter_mcp_server_ids_for_current_tenant,
            )

            seen_tool_names: set[str] = set()
            for sid in filter_mcp_server_ids_for_current_tenant(server_ids):
                for _tid in tool_mgr.get_mcp_tool_ids(sid):
                    _t = getattr(tool_mgr, "_tools", {}).get(_tid)
                    if _t is not None and hasattr(_t, "card"):
                        card = _t.card
                        if card.name in seen_tool_names:
                            continue
                        seen_tool_names.add(card.name)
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
    except Exception as exc:
        logger.debug("[command.mcp] show tools from ToolMgr failed: %s", exc)
    if not tools_info and coerce_config_bool(item.get("enabled", True), False):
        try:
            tools_info = await (fetch_tools or _fetch_mcp_tools_from_config)(item)
        except Exception as exc:
            logger.warning("[command.mcp] show tools from temp connection failed: %s", exc)
    return tools_info


def _normalize_mcp_payload(
        params: dict[str, Any], current: dict[str, Any] | None = None
) -> dict[str, Any]:
    merged = dict(current or {})
    merged.update(params)
    name = str(merged.get("name", "")).strip()
    transport = str(merged.get("transport", "")).strip().lower()
    if not name:
        raise ValueError("MCP server name is required")
    if transport not in {"stdio", "sse", "http", "streamable-http", "streamable_http"}:
        raise ValueError("transport must be one of stdio|sse|http")

    payload: dict[str, Any] = {
        "name": name,
        # Missing key keeps the historical default (enabled); an explicit
        # null stays disabled, matching the old bool() semantics.
        "enabled": coerce_config_bool(merged.get("enabled", True), False),
        "transport": transport,
    }
    if transport == "stdio":
        command = str(merged.get("command", "")).strip()
        if not command:
            raise ValueError("stdio transport requires command")
        payload["command"] = command
        args = merged.get("args")
        if isinstance(args, list):
            payload["args"] = [str(item) for item in args]
        else:
            # openjiuwen's StdioServerParameters requires args as a list;
            # None fails validation. Default [] for a bare command.
            payload["args"] = []
        cwd = merged.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            payload["cwd"] = cwd.strip()
        env = merged.get("env")
        if isinstance(env, dict):
            payload["env"] = {str(k): str(v) for k, v in env.items()}
    else:
        url = str(merged.get("url", "")).strip()
        if not url:
            raise ValueError(f"{transport} transport requires url")
        payload["url"] = url
        headers = merged.get("headers")
        if isinstance(headers, dict):
            payload["headers"] = {str(k): str(v) for k, v in headers.items()}
        if "server_tls_verify" in merged:
            payload["server_tls_verify"] = merged["server_tls_verify"] is not False
        timeout_s = merged.get("timeout_s")
        if isinstance(timeout_s, (int, float)):
            payload["timeout_s"] = int(timeout_s)
    return payload


def _normalize_mcp_add_payload(params: dict[str, Any]) -> dict[str, Any]:
    return _normalize_mcp_payload(params)


def _normalize_mcp_update_payload(params: dict[str, Any]) -> dict[str, Any]:
    name = str(params.get("name", "")).strip()
    if not name:
        raise ValueError("MCP server name is required")
    current = get_mcp_server_config(name)
    if current is None:
        raise KeyError(f"MCP server '{name}' not found")
    return _normalize_mcp_payload(params, current=current)


async def _persist_and_probe_mcp(
    services,
    request: AgentRequest,
    payload: dict[str, Any],
    old_item: dict[str, Any] | None,
    types: McpUpsertTypes,
    item: dict[str, Any] | None = None,
    *,
    force_reload: bool = False,
) -> AgentResponse:
    """Shared add/update persistence + live-connect probe.

    Unchanged re-upsert stays ``connected`` (no probe, no reload). A
    changed/new MCP is written ``connecting``, then probed before reload:
    on failure roll back and return ``types.fail`` without reloading;
    on success flip to ``connected`` and reload. config.yaml legacy stock
    skips the probe (no connection_state, state.json-only rollback).
    """
    name = str(payload.get("name", "") or "").strip()
    # old_item may carry internal fields (e.g. server_id_scope) the
    # normalized payload never emits — diff only the payload's fields,
    # else a state.json MCP always looks changed and gets needlessly probed.
    if old_item is None:
        config_changed = True
    else:
        old_relevant = {k: old_item[k] for k in payload if k in old_item}
        config_changed = old_relevant != payload
    if not config_changed and not force_reload:
        logger.info("[command.mcp] add/update skipped reload: '%s' config unchanged", name)
    # config.yaml legacy stock has no connection_state and no state.json
    # rollback target — skip the probe; keep the direct write+reload path.
    is_config_yaml = any(
        str(s.get("name", "")).strip() == name
        for s in get_config_yaml_mcp_servers()
    )
    upsert_mcp_server(
        payload,
        state="connected" if is_config_yaml
        else ("connecting" if config_changed else "connected"),
    )
    if not config_changed:
        resp_payload: dict[str, Any] = {
            "type": "updated", "name": payload["name"], "applied": True,
        }
        if item is not None:
            resp_payload["item"] = item
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=resp_payload,
        )
    if is_config_yaml:
        probe_ok, probe_reason = True, ""
    else:
        probe_ok, probe_reason = (
            await services.agent_manager.probe_mcp_live_connection(name)
            if name else (True, "")
        )
    if not probe_ok:
        logger.warning("[command.mcp] live-probe failed: %s", probe_reason)
        from jiuwenswarm.common.mcp_config import (
            PROBE_AUTH_REJECTED,
            classify_probe_failure,
        )
        failure = classify_probe_failure(probe_reason)
        try:
            from jiuwenswarm.server.runtime.mcp.registry import (
                rollback_failed_connect,
            )
            rollback_failed_connect(
                name, wipe_credentials=failure["code"] == PROBE_AUTH_REJECTED,
            )
        except Exception as rollback_exc:  # noqa: BLE001
            logger.warning("[command.mcp] rollback '%s' failed: %s", name, rollback_exc)
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={**failure, "type": types.fail, "name": payload["name"]},
        )
    if not is_config_yaml:
        try:
            from jiuwenswarm.server.runtime.mcp.state_store import set_mcp_state
            set_mcp_state(name, state="connected")
        except Exception as state_exc:  # noqa: BLE001
            logger.warning("[command.mcp] flip '%s' to connected failed: %s", name, state_exc)
    applied = True
    error_message = ""
    try:
        await services.agent_manager.reload_agents_config(get_config(), None)
    except Exception as reload_exc:  # noqa: BLE001
        applied = False
        error_message = str(reload_exc)
        logger.warning("[command.mcp] reload after %s failed: %s", types.fail, reload_exc)
    resp_payload = {
        "type": types.ok,
        "name": payload["name"],
        "applied": applied,
    }
    if error_message:
        resp_payload["error"] = error_message
    if item is not None:
        resp_payload["item"] = item
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=True,
        payload=resp_payload,
    )


class _McpConfigUnavailable(Exception):
    """企业版 /mcp 取配置抛错（映射 MCP_CONFIG_UNAVAILABLE）。"""


def _normalize_mcp_names(value: Any) -> list[str]:
    """Normalize a request/snapshot MCP name list while preserving order."""
    if not isinstance(value, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _normalize_mcp_description(value: Any, language: str) -> str:
    """Normalize a plain or localized MCP description for display."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        zh = str(value.get("zh") or "").strip()
        en = str(value.get("en") or "").strip()
        return (en if language == "en" else zh) or zh or en
    return ""


def _mcp_description_language() -> str:
    """Return the UI-facing language used to pick localized descriptions."""
    try:
        from jiuwenswarm.enterprise.config.preferred_language import (
            configured_preferred_language,
        )

        language = str(configured_preferred_language() or "").strip().lower()
        return "en" if language.startswith("en") else "zh"
    except Exception:  # noqa: BLE001
        return "zh"


def _enrich_mcp_descriptions(items: list[dict[str, Any]]) -> None:
    """Attach display descriptions using config/state first, marketplace second."""
    language = _mcp_description_language()
    catalog: dict[str, dict[str, str]] | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        description = _normalize_mcp_description(item.get("description"), language)
        if not description:
            name = str(item.get("name") or "").strip()
            if name:
                if catalog is None:
                    try:
                        from jiuwenswarm.server.runtime.mcp.marketplace import (
                            installed_mcp_descriptions,
                        )

                        catalog = installed_mcp_descriptions()
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("[command.mcp] installed descriptions unavailable: %s", exc)
                        catalog = {}
                description = _normalize_mcp_description(catalog.get(name), language)
                if not description:
                    try:
                        from jiuwenswarm.server.runtime.mcp.registry import (
                            get_connector_catalog_display,
                        )

                        _, display_desc = get_connector_catalog_display(name)
                        description = _normalize_mcp_description(display_desc, language)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("[command.mcp] connector description unavailable: %s", exc)
                        description = ""
        if description:
            item["description"] = description
        else:
            item.pop("description", None)


def _resolve_visible_mcp_entry(name: str) -> dict[str, Any] | None:
    """Resolve one non-template MCP entry from live config, package, or state."""
    try:
        entry = get_mcp_server_config(name)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[command.mcp] config lookup for %r failed: %s", name, exc)
        entry = None
    if isinstance(entry, dict):
        return dict(entry)
    try:
        from jiuwenswarm.server.runtime.mcp.registry import build_config_entry

        entry = build_config_entry(name)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[command.mcp] package config for %r failed: %s", name, exc)
        entry = None
    if isinstance(entry, dict):
        return dict(entry)
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import (
            get_mcp_record,
            record_to_mcp_entry,
        )

        record = get_mcp_record(name)
        if isinstance(record, dict):
            entry = record_to_mcp_entry(name, record)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[command.mcp] state lookup for %r failed: %s", name, exc)
        entry = None
    if isinstance(entry, dict):
        return dict(entry)
    return None


def _list_visible_self_mcp_names() -> list[str]:
    """List installed connector packages and registered state MCPs, deduplicated."""
    names: list[str] = []
    seen: set[str] = set()
    try:
        from jiuwenswarm.server.runtime.mcp.registry import (
            is_stale_marketplace_record,
            list_local_packages,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[command.mcp] registry unavailable for visible MCPs: %s", exc)
        return names
    try:
        for package in list_local_packages():
            name = str(getattr(package, "package_id", "") or "").strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[command.mcp] installed package scan failed: %s", exc)
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import list_registered_mcps

        for record in list_registered_mcps():
            name = str(record.get("name", "") or "").strip()
            if not name or name in seen:
                continue
            try:
                if is_stale_marketplace_record(name, record):
                    continue
            except Exception:  # noqa: BLE001
                pass
            seen.add(name)
            names.append(name)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[command.mcp] state MCP scan failed: %s", exc)
    return names


async def _resolve_enterprise_web_mcp_entries(request: Any) -> list[dict[str, Any]]:
    """Resolve enterprise MCP entries with per-session enabled state.

    The visible set combines template MCPs, installed connector packages and
    registered state MCPs, plus any explicitly session-enabled names. Disabled
    installed connectors stay visible with ``enabled=False``; an explicit
    request ``mcp`` list reflects the Web client's current switch state before
    the next chat.send persists the session equipment snapshot.
    """
    from jiuwenswarm.enterprise.config.effective.apply_mcp import mcp_entity_to_server_entry
    from jiuwenswarm.enterprise.config.effective.loader import load_effective_enterprise_config
    from jiuwenswarm.enterprise.config.effective.schemas import TemplateRefSlot
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_equipment

    session_id = request.session_id or "default"
    params = request.params if isinstance(getattr(request, "params", None), dict) else {}
    has_requested_mcp = isinstance(params.get("mcp"), list)
    requested_names = _normalize_mcp_names(params.get("mcp"))
    equipment = get_session_equipment(session_id)
    try:
        enterprise = await load_effective_enterprise_config(request, [TemplateRefSlot.MCP])
    except Exception as exc:  # noqa: BLE001
        raise _McpConfigUnavailable(str(exc)) from exc

    template_entries: dict[str, dict[str, Any]] = {}
    if enterprise is not None:
        for entity in (getattr(enterprise, "mcp", None) or []):
            entry = mcp_entity_to_server_entry(entity)
            if entry and str(entry.get("name", "")).strip():
                if isinstance(entity, dict):
                    template_description = entity.get("description")
                    if template_description not in (None, "", {}):
                        entry["description"] = template_description
                template_entries[str(entry["name"]).strip()] = entry

    # Explicit client selection wins (Web switch state before chat.send);
    # otherwise use the persisted snapshot, falling back to template entries
    # for legacy sessions that never wrote session_equipment.
    if has_requested_mcp:
        enabled_names = requested_names
    elif equipment:
        enabled_names = _normalize_mcp_names(equipment.get("mcp", []))
    else:
        enabled_names = list(template_entries.keys())
    enabled_set = set(enabled_names)

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name, template_entry in template_entries.items():
        entries.append({**template_entry, "enabled": name in enabled_set})
        seen.add(name)
    for name in enabled_names:
        if name in seen:
            continue
        entry = _resolve_visible_mcp_entry(name)
        if entry is None:
            logger.warning("[command.mcp] enterprise visible MCP %r unresolved; skipped", name)
            continue
        entries.append({**entry, "enabled": True})
        seen.add(name)
    for name in _list_visible_self_mcp_names():
        if name in seen:
            continue
        entry = _resolve_visible_mcp_entry(name)
        if entry is None:
            logger.warning("[command.mcp] enterprise installed MCP %r unresolved; skipped", name)
            continue
        entries.append({**entry, "enabled": name in enabled_set})
        seen.add(name)
    _enrich_mcp_descriptions(entries)
    return entries


_MCP_HISTORY_EVENT_TYPE = "chat.command.mcp"
_MCP_HISTORY_ACTIONS = frozenset({"list", "show"})
_MCP_HISTORY_SERVER_FIELDS = (
    "name",
    "transport",
    "enabled",
    "url",
    "description",
    "tool_count",
    "tool_count_status",
)


def _mcp_history_command_line(action: str, name: str) -> str:
    """Build the canonical /mcp command line stored in history."""
    if action == "show":
        return f"/mcp show {name}" if name else "/mcp show"
    if action == "list":
        return "/mcp list"
    return "/mcp"


def _compact_mcp_history_server_item(item: Any) -> dict[str, Any] | None:
    """Keep only fields the /mcp card renders for one server entry."""
    if not isinstance(item, dict):
        return None
    compact: dict[str, Any] = {}
    for key in _MCP_HISTORY_SERVER_FIELDS:
        value = item.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip()
            if not value:
                continue
        compact[key] = value
    name = compact.get("name")
    if not isinstance(name, str) or not name:
        return None
    return compact


def _compact_mcp_history_tool_item(tool: Any) -> dict[str, Any] | None:
    """Keep only fields the /mcp tool list renders for one tool."""
    if not isinstance(tool, dict):
        return None
    name = str(tool.get("name") or "").strip()
    if not name:
        return None
    compact: dict[str, Any] = {"name": name}
    description = tool.get("description")
    if isinstance(description, str) and description.strip():
        compact["description"] = description.strip()
    return compact


def _compact_mcp_history_payload(payload: Any) -> dict[str, Any] | None:
    """Reduce a /mcp list/detail response to the persisted card payload."""
    if not isinstance(payload, dict):
        return None
    payload_type = str(payload.get("type") or "").strip()
    if payload_type == "list":
        raw_items = payload.get("items")
        items: list[dict[str, Any]] = []
        if isinstance(raw_items, list):
            for raw_item in raw_items:
                item = _compact_mcp_history_server_item(raw_item)
                if item is not None:
                    items.append(item)
        return {"type": "list", "items": items}
    if payload_type == "detail":
        item = _compact_mcp_history_server_item(payload.get("item"))
        if item is None:
            return None
        compact: dict[str, Any] = {"type": "detail", "item": item}
        raw_tools = payload.get("tools")
        if isinstance(raw_tools, list):
            tools: list[dict[str, Any]] = []
            for raw_tool in raw_tools:
                tool = _compact_mcp_history_tool_item(raw_tool)
                if tool is not None:
                    tools.append(tool)
            compact["tools"] = tools
        return compact
    return None


async def persist_command_mcp_history(request: Any, response: AgentResponse) -> None:
    """Persist one Web /mcp list/show interaction without localized copy.

    The stored record keeps the canonical command line plus either the compact
    structured payload or the error code; the Web client rebuilds the rendered
    message and card in the current language after a refresh.
    """
    try:
        if (getattr(request, "channel_id", "") or "") != "web":
            return
        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        action = str(params.get("action", "list")).strip().lower()
        if action not in _MCP_HISTORY_ACTIONS:
            return
        session_id = str(getattr(request, "session_id", "") or "").strip()
        request_id = str(getattr(request, "request_id", "") or "").strip()
        if not session_id or session_id == "default" or not request_id:
            return
        name = str(params.get("name", "")).strip()
        command_line = _mcp_history_command_line(action, name)
        payload = response.payload if isinstance(getattr(response, "payload", None), dict) else {}
        extra: dict[str, Any] = {
            "command_name": "mcp",
            "command_input": command_line,
        }
        if getattr(response, "ok", False):
            compact = _compact_mcp_history_payload(payload)
            if compact is None:
                return
            extra["mcp_payload"] = compact
        else:
            code = str(payload.get("code") or "").strip()
            if not code:
                return
            extra["mcp_error_code"] = code
        from jiuwenswarm.server.runtime.session.history_io import run_history_io

        await run_history_io(
            append_history_record,
            session_id=session_id,
            request_id=request_id,
            channel_id="web",
            role="assistant",
            content=command_line,
            timestamp=time.time(),
            event_type=_MCP_HISTORY_EVENT_TYPE,
            extra=extra,
            mode=str(params.get("mode") or "agent"),
            wait_for_write=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[command.mcp] persist /mcp history failed: %s", exc)


async def _command_mcp_enterprise_web_response(request: Any) -> AgentResponse:
    """Build the enterprise Web /mcp response from the session MCP state."""
    from jiuwenswarm.common.mcp_config import fetch_mcp_tools_with_status

    params = request.params or {}
    action = str(params.get("action", "list")).strip().lower()
    name = str(params.get("name", "")).strip()

    def _ok(payload: dict[str, Any]) -> AgentResponse:
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id, ok=True, payload=payload,
        )

    def _err(code: str, message: str) -> AgentResponse:
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id, ok=False,
            payload={"error": message, "code": code},
        )

    try:
        entries = await _resolve_enterprise_web_mcp_entries(request)
        enabled_entries = [entry for entry in entries if entry.get("enabled") is True]
        if action == "list":
            resp = _ok({"type": "list", "items": [_mask_sensitive_fields(e) for e in entries]})
        elif action == "show" and not name:
            resp = _ok({"type": "list", "items": [_mask_sensitive_fields(e) for e in enabled_entries]})
        elif action == "show":
            entry = next((e for e in enabled_entries if str(e.get("name", "")).strip() == name), None)
            if entry is None:
                raise KeyError(f"MCP server '{name}' not found")
            masked = _mask_sensitive_fields(entry)
            connected, tools = await fetch_mcp_tools_with_status(entry)
            masked["tool_count"] = len(tools) if connected else 0
            masked["tool_count_status"] = "ok" if connected else "unavailable"
            resp = _ok({
                "type": "detail",
                "item": masked,
                "tools": tools if connected else [],
            })
        elif action == "list_tools":
            if not name:
                raise ValueError("MCP server name is required")
            entry = next((e for e in enabled_entries if str(e.get("name", "")).strip() == name), None)
            if entry is None:
                raise KeyError(f"MCP server '{name}' not found")
            connected, tools = await fetch_mcp_tools_with_status(entry)
            if not connected:
                resp = _err("MCP_INTERNAL", f"MCP server '{name}' is unavailable")
            else:
                resp = _ok({"type": "tools", "server_name": name, "tools": tools})
        else:
            raise ValueError("Unsupported action for enterprise web /mcp")
    except _McpConfigUnavailable as exc:
        resp = _err("MCP_CONFIG_UNAVAILABLE", str(exc))
    except KeyError as exc:
        resp = _err("MCP_NOT_FOUND", str(exc))
    except ValueError as exc:
        resp = _err("MCP_BAD_REQUEST", str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("[AgentWebSocketServer] enterprise command.mcp failed: %s", exc)
        resp = _err("MCP_INTERNAL", str(exc))
    await persist_command_mcp_history(request, resp)
    return resp


async def _handle_command_mcp_enterprise_web(ctx: RequestContext) -> None:
    """企业版 Web /mcp：只读 list/show/list_tools，按会话可见集合取数。"""
    await ctx.sink.send_response(await _command_mcp_enterprise_web_response(ctx.request))


async def handle_command_mcp(ctx: RequestContext) -> None:
    request = ctx.request
    services = ctx.services
    # 企业版 Web 通道走会话级只读取数（模板 MCP + 会话装备名单）；
    # 个人版网页、TUI/ACP 与内部调用保持下方进程级实现。
    if is_enterprise() and (request.channel_id or "") == "web":
        await _handle_command_mcp_enterprise_web(ctx)
        return
    try:
        params = request.params or {}
        action = str(params.get("action", "list")).strip().lower()

        if action == "list":
            items = [_mask_sensitive_fields(item) for item in get_mcp_servers()]
            _enrich_mcp_descriptions(items)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "type": "list",
                    "items": items,
                    **({"cache": items.cache} if hasattr(items, "cache") else {}),
                },
            )
        elif action == "show":
            name = str(params.get("name", "")).strip()
            if name:
                item = get_mcp_server_config(name)
                if item is None or not coerce_config_bool(item.get("enabled", True), False):
                    raise KeyError(f"MCP server '{name}' not found")
                masked = _mask_sensitive_fields(item)
                _enrich_mcp_descriptions([masked])
                tools_info = await _collect_mcp_server_tools(item, name)
                masked["tool_count"] = len(tools_info)
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"type": "detail", "item": masked, "tools": tools_info},
                )
            else:
                enabled_items = [
                    _mask_sensitive_fields(item)
                    for item in get_mcp_servers()
                    if coerce_config_bool(item.get("enabled", True), False)
                ]
                _enrich_mcp_descriptions(enabled_items)
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"type": "list", "items": enabled_items},
                )
        elif action == "add":
            server_payload = _normalize_mcp_add_payload(params)

            # Reject a broken MCP entry before it is persisted to config.yaml;
            # a bad entry (e.g. wrong Bearer → HTTP 401) surviving to
            # cold-start corrupts the anyio task group ("restart then can't
            # chat" symptom).
            pre_check_failed = False
            if coerce_config_bool(server_payload.get("enabled", True), False):
                _need_pre_check = False
                _transport = str(server_payload.get("transport", "") or "").strip().lower()
                if _transport == "stdio":
                    # Static-only probe (zero spawn): verify command in PATH
                    # and arg paths exist, catching typos like "pyhton".
                    _need_pre_check = bool(server_payload.get("command", ""))
                elif _transport in ("sse", "http", "streamable-http", "streamable_http"):
                    # HTTP-family always probed via pure httpx (never
                    # client.connect(), which leaks on 401/timeout).
                    _need_pre_check = True
                if _need_pre_check:
                    if _transport == "stdio":
                        check_ok, check_msg = await _pre_check_mcp_server(server_payload)
                    else:
                        check_ok, check_msg = await _pre_check_mcp_http_auth(server_payload)
                    if not check_ok:
                        logger.warning("[command.mcp] add pre-check failed: %s", check_msg)
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload={
                                "type": "add_failed",
                                "name": server_payload["name"],
                                "error": check_msg,
                            },
                        )
                        pre_check_failed = True
                    else:
                        logger.info("[command.mcp] add pre-check ok: %s", check_msg)

            if not pre_check_failed:
                name = server_payload.get("name", "")
                old_item = get_mcp_server_config(name) if name else None
                from jiuwenswarm.server.runtime.mcp.control import mcp_change_guard

                async with mcp_change_guard(services.agent_manager, name):
                    resp = await _persist_and_probe_mcp(services,
                        request, server_payload, old_item,
                        types=McpUpsertTypes(ok="added", fail="add_failed"),
                        force_reload=bool(params.get("force_reload", False)),
                    )
        elif action in {"enable", "disable"}:
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("MCP server name is required")
            enabled = action == "enable"

            # 读取旧状态以判断 enabled 是否真的变化（容忍读取失败/不存在，
            # 此时回退为"按变化处理"，由 set_mcp_server_enabled 自己
            # 校验存在性并在缺失时抛 KeyError 交外层统一处理）。
            old_enabled = None
            try:
                old_item = get_mcp_server_config(name)
                if old_item is not None:
                    old_enabled = coerce_config_bool(old_item.get("enabled", True), False)
            except Exception:  # noqa: BLE001
                old_enabled = None

            # set_mcp_server_enabled 双查(state.json 优先，兜底 config.yaml)，
            # 在 server 不存在时抛 KeyError，由外层统一返回 MCP_NOT_FOUND。
            from jiuwenswarm.server.runtime.mcp.control import mcp_change_guard

            async with mcp_change_guard(services.agent_manager, name):
                item = set_mcp_server_enabled(name, enabled)

                # 只有 enabled 状态真的改变才需要 reload；无法判断旧状态时保守 reload。
                config_changed = (old_enabled is None) or (old_enabled != enabled)
                if not config_changed:
                    logger.info(
                        "[command.mcp] %s skipped reload: '%s' already %s",
                        action, name, "enabled" if enabled else "disabled",
                    )

                applied = True
                error_message = ""
                if config_changed:
                    try:
                        await services.agent_manager.reload_agents_config(get_config(), None)
                    except Exception as reload_exc:  # noqa: BLE001
                        applied = False
                        error_message = str(reload_exc)
                        logger.warning("[command.mcp] reload after %s failed: %s", action, reload_exc)

            payload = {
                "type": "enabled" if enabled else "disabled",
                "name": name,
                "applied": applied,
                "item": _mask_sensitive_fields(item),
            }
            if error_message:
                payload["error"] = error_message
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        elif action in {"remove", "delete"}:
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("MCP server name is required")
            # remove_mcp_server 双查(state.json 优先，兜底 config.yaml)，
            # 在 server 不存在时抛 KeyError，由外层统一返回 MCP_NOT_FOUND，
            # 且不会触发 reload（删除不存在 = 无变化）。
            from jiuwenswarm.server.runtime.mcp.control import mcp_change_guard

            async with mcp_change_guard(services.agent_manager, name):
                removed = remove_mcp_server(name)
                applied = True
                error_message = ""
                try:
                    await services.agent_manager.reload_agents_config(get_config(), None)
                except Exception as reload_exc:  # noqa: BLE001
                    applied = False
                    error_message = str(reload_exc)
                    logger.warning("[command.mcp] reload after remove failed: %s", reload_exc)
            payload = {
                "type": "removed",
                "name": name,
                "applied": applied,
                "item": _mask_sensitive_fields(removed),
            }
            if error_message:
                payload["error"] = error_message
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        elif action == "update":
            normalized = _normalize_mcp_update_payload(params)

            # Same config-time pre-check as add: reject before upserting
            # (avoid cold-start 401 → anyio corruption). Kept from develop's
            # HTTP/stdio pre-check enhancement; the upsert target switched
            # to upsert_mcp_server (state.json-routing) to match the
            # dynamic-loading MCP feature on the feature branch.
            pre_check_failed = False
            if coerce_config_bool(normalized.get("enabled", True), False):
                _transport = str(normalized.get("transport", "") or "").strip().lower()
                if _transport in ("sse", "http", "streamable-http", "streamable_http"):
                    check_ok, check_msg = await _pre_check_mcp_http_auth(normalized)
                elif _transport == "stdio":
                    check_ok, check_msg = await _pre_check_mcp_server(normalized)
                else:
                    check_ok, check_msg = True, "skipped"
                if not check_ok:
                    logger.warning("[command.mcp] update pre-check failed: %s", check_msg)
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={
                            "type": "update_failed",
                            "name": normalized["name"],
                            "error": check_msg,
                        },
                    )
                    pre_check_failed = True

            if not pre_check_failed:
                upd_name = normalized.get("name", "")
                old_item = get_mcp_server_config(upd_name) if upd_name else None
                from jiuwenswarm.server.runtime.mcp.control import mcp_change_guard

                async with mcp_change_guard(services.agent_manager, upd_name):
                    resp = await _persist_and_probe_mcp(services,
                        request, normalized, old_item,
                        types=McpUpsertTypes(ok="updated", fail="update_failed"),
                        item=_mask_sensitive_fields(normalized),
                        force_reload=bool(params.get("force_reload", False)),
                    )
        elif action == "inspect_inventory":
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("MCP server name is required")
            if name != "rea":
                raise ValueError("inspect_inventory is only supported for rea")
            from jiuwenswarm.server.runtime.mcp import apps as mcp_apps

            tools = await mcp_apps.list_app_tools(name)
            call_result = await mcp_apps.call_diagnostic_tool(
                name,
                "binary_session",
                {},
            )
            from jiuwenswarm.common.rea_mcp_probe import (
                binary_session_from_call_result,
                run_functional_tool_probes,
            )

            functional_probes = await run_functional_tool_probes(
                lambda tool, arguments: mcp_apps.call_diagnostic_tool(
                    name,
                    tool,
                    arguments,
                ),
                tools,
            )
            binary_session = binary_session_from_call_result(call_result)
            if functional_probes:
                binary_session["functional_probes"] = functional_probes
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "type": "inventory",
                    "server_name": name,
                    "tools": tools,
                    "binary_session_result": call_result,
                    "functional_probe_results": functional_probes,
                },
            )
        elif action == "list_tools":
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("MCP server name is required")
            tools_info: list[dict[str, Any]] = []
            # 1) Try from ToolMgr (already registered)
            try:
                from openjiuwen.core.runner import Runner
                resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
                if resource_registry is not None:
                    tool_mgr = resource_registry.tool()
                    server_ids = list(tool_mgr.get_mcp_server_ids(name))
                    if not server_ids:
                        for sid, res in getattr(tool_mgr, "_mcp_server_resources", {}).items():
                            if getattr(res.config, "server_name", "") == name:
                                server_ids.append(sid)
                    from jiuwenswarm.common.mcp_config import (
                        filter_mcp_server_ids_for_current_tenant,
                    )

                    seen_tool_names: set[str] = set()
                    for sid in filter_mcp_server_ids_for_current_tenant(server_ids):
                        tool_ids = tool_mgr.get_mcp_tool_ids(sid)
                        for tid in tool_ids:
                            tool = getattr(tool_mgr, "_tools", {}).get(tid)
                            if tool is not None and hasattr(tool, "card"):
                                card = tool.card
                                if card.name in seen_tool_names:
                                    continue
                                seen_tool_names.add(card.name)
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
            except Exception as exc:
                logger.debug("[command.mcp] list_tools from ToolMgr failed: %s", exc)
            # 2) If no tools found, try temporary MCP connection from config
            if not tools_info:
                try:
                    config_entry = get_mcp_server_config(name)
                    if config_entry and coerce_config_bool(config_entry.get("enabled", True), False):
                        tools_info = await _fetch_mcp_tools_from_config(config_entry)
                except Exception as exc:
                    logger.warning("[command.mcp] list_tools from temp connection failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"type": "tools", "tools": tools_info, "server_name": name},
            )
        else:
            raise ValueError("Unsupported action, must be one of " \
                             "list|show|add|update|enable|disable|remove|inspect_inventory|list_tools")
    except KeyError as exc:
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(exc), "code": "MCP_NOT_FOUND"},
        )
    except ValueError as exc:
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(exc), "code": "MCP_BAD_REQUEST"},
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("[AgentWebSocketServer] command.mcp failed: %s", exc)
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(exc), "code": "MCP_INTERNAL"},
        )
    await persist_command_mcp_history(request, resp)
    await ctx.sink.send_response(resp)
